"""Read report annotations locally and fetch bounded, public source pages."""

from dataclasses import dataclass
from io import BytesIO
import ipaddress
import json
import re
import socket
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup
import certifi
from pypdf import PdfReader
import tldextract
import urllib3

EXTRACT = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None,
                                include_psl_private_domains=True)
MEDIA = re.compile(r'\.(?:avif|png|gif|bmp|jpe?g|webp|svg|tiff?|mp[34]|mov|webm)(?:$|[?#])', re.I)
PRIVATE = re.compile(r'(?:^|[?&])(?:signature|sig|token|key|access_token|auth|x-amz-[^=]+)=', re.I)
MAX_REPORT = 32 * 1024 * 1024
MAX_PAGE = 2 * 1024 * 1024


class TemporarySourceError(Exception):
    """An upstream gateway or public web server is temporarily unavailable."""


class PublisherError(ValueError):
    """A non-retryable HTTP response. Keep URLs and page text out of logs."""

    def __init__(self, status):
        super().__init__(f'publisher HTTP {int(status)}')


class NoSources(ValueError):
    """A readable report contained no usable public source links."""


def source_failure(exc):
    """Only these categories are safe to report to the operator."""
    if isinstance(exc, TemporarySourceError):
        return 'temporary HTTP error'
    if isinstance(exc, (ConnectionError, urllib3.exceptions.NewConnectionError,
                        urllib3.exceptions.ProtocolError)):
        return 'connection'
    if isinstance(exc, (TimeoutError, urllib3.exceptions.TimeoutError)):
        return 'timeout'
    if isinstance(exc, socket.gaierror) and exc.errno == socket.EAI_AGAIN:
        return 'temporary DNS error'
    return ''


def space(value):
    return ' '.join(str(value or '').split())


def domain(url):
    parts = EXTRACT(urlsplit(url).hostname or '')
    return parts.top_domain_under_public_suffix or parts.fqdn


def public_url(raw):
    if not isinstance(raw, str) or not 8 <= len(raw) <= 2048 or re.search(r'[\x00-\x20\\]', raw):
        return ''
    try:
        p = urlsplit(raw)
        host = (p.hostname or '').encode('idna').decode().lower().rstrip('.')
        if (p.scheme not in ('http', 'https') or p.username is not None or
                p.port not in (None, 443 if p.scheme == 'https' else 80) or
                not re.fullmatch(r'[a-z0-9.-]+', host) or not EXTRACT(host).suffix or
                host == 'pimeyes.com' or host.endswith('.pimeyes.com') or PRIVATE.search(p.query)):
            return ''
        return urlunsplit((p.scheme, host, p.path or '/', p.query, ''))
    except (ValueError, UnicodeError):
        return ''


def lens_image(url):
    """Only share a public HTTPS report image. Skip signed links and private parameters."""
    link = public_url(url)
    if not link or link != url or not link.startswith('https://'):
        return ''
    parts = urlsplit(link)
    if parts.path == '/' or (parts.query and not re.fullmatch(
            r'(?:id|w|h|width|height|quality|q)=\d+(?:&(?:w|h|width|height|quality|q)=\d+)*',
            parts.query, re.I)):
        return ''
    return link


@dataclass(frozen=True)
class Lead:
    url: str
    images: tuple = ()


def report_url(raw):
    # The export sometimes HTML-escapes query separators in PDF annotations.
    return public_url(raw.replace('&amp;', '&')) if isinstance(raw, str) else ''


def split_index(text, links):
    """Validate the printed source-first index against the trailing annotations.

    The gallery above it uses the opposite order. Never let the image at the
    end of an index row become the credit for the next row's source.
    """
    rows = re.findall(r'(source|image)\s*URL:\s*(https?://\S+)', text, re.I)
    if not rows or len(rows) % 2 or len(rows) > len(links):
        return links, []
    tail = links[-len(rows):]
    for i, ((label, printed), uri) in enumerate(zip(rows, tail)):
        if label.lower() != ('image' if i % 2 else 'source'):
            return links, []
        if printed.endswith(('...', '…')):
            # Truncation can cut through an HTML entity in the printed URL.
            prefix = printed.removesuffix('...').removesuffix('…')
            if not (uri.startswith(prefix) or uri.replace('&', '&amp;').startswith(prefix)):
                return links, []
        elif report_url(printed) != uri:
            return links, []
    return links[:-len(rows)], list(zip(tail[::2], tail[1::2]))


def read_report(data):
    """Preserve the report's image/source pairs. Ignore internal jumps and summaries."""
    if len(data) > MAX_REPORT or not data.startswith(b'%PDF-'):
        raise ValueError('Choose a downloaded PimEyes PDF of at most 32 MiB.')
    reader = PdfReader(BytesIO(data), strict=False)
    if reader.is_encrypted or len(reader.pages) > 150:
        raise ValueError('The report is locked or too long.')
    pages = {}
    for page in reader.pages:
        links = []
        refs = page.get('/Annots')
        for obj in (refs.get_object() if refs else []):
            annotation = obj.get_object()
            action = annotation.get('/A')
            if action is None:
                continue
            action = action.get_object()
            if action.get('/S') != '/URI':
                continue
            uri = report_url(action.get('/URI'))
            if uri:
                links.append(uri)
        # Only decode the page text if it could affect the result. A labelled
        # pair can change the classification of an extensionless image.
        ambiguous_pairs = len(links) % 2 == 0 and any(
            not MEDIA.search(link) for link in links[::2])
        text = ''
        if not refs or ambiguous_pairs:
            try:
                text = page.extract_text() or ''
            except Exception:
                pass  # Unreadable font maps can still have usable annotations.
        if not links and not refs:
            links = [u for raw in re.findall(r'https?://[^\s<>"\]]+', text)
                     if (u := report_url(raw.rstrip('.,;)')))]
        links, index = split_index(text, links)
        indexed = {image for _, image in index}
        pairs = len(re.findall(r'Image\s*URL\s*Source\s*URL', text, re.I))
        ordered_pairs = pairs > 0 and len(links) == pairs * 2
        pending = []
        for i, url in enumerate(links):
            if MEDIA.search(url) or url in indexed or (ordered_pairs and i % 2 == 0):
                pending.append(url)
                continue
            images = pages.setdefault(url, [])
            for image in pending:
                if image not in images:
                    images.append(image)
            pending.clear()
        for source, image in index:
            if not MEDIA.search(source):
                images = pages.setdefault(source, [])
                if image not in images:
                    images.append(image)
    if not pages:
        raise NoSources('No public source page links found. Check the PDF export.')
    return [Lead(url, tuple(images)) for url, images in pages.items()]


def get_html(url, cancel):
    """Pin the public address on each hop, including redirects. No cookie jar or proxies."""
    for _ in range(5):
        if cancel.is_set() or not (url := public_url(url)):
            raise ValueError('Cancelled or invalid source URL')
        p = urlsplit(url)
        https = p.scheme == 'https'
        port = 443 if https else 80
        ips = [ipaddress.ip_address(row[4][0])
               for row in socket.getaddrinfo(p.hostname, port, type=socket.SOCK_STREAM)]
        if not ips or any(not ip.is_global or ip.is_multicast for ip in ips):
            raise ValueError('Nonpublic source')
        ip = str(min(ips, key=lambda addr: addr.version))
        if https:
            pool = urllib3.HTTPSConnectionPool(ip, port, assert_hostname=p.hostname,
                                              server_hostname=p.hostname, cert_reqs='CERT_REQUIRED',
                                              ca_certs=certifi.where())
        else:
            pool = urllib3.HTTPConnectionPool(ip, port)
        with pool:
            response = pool.urlopen(
                'GET', urlunsplit(('', '', p.path, p.query, '')),
                headers={'Host': p.hostname, 'User-Agent': 'MirrorResearch/1.0',
                         'Accept': 'text/html, application/xhtml+xml', 'Accept-Encoding': 'identity'},
                redirect=False, retries=False, preload_content=False,
                timeout=urllib3.Timeout(connect=3, read=8, total=11))
            try:
                if response.status in (301, 302, 303, 307, 308):
                    url = urljoin(url, response.headers['location'])
                    continue
                if response.status in (502, 503, 504) and 'Retry-After' not in response.headers:
                    raise TemporarySourceError()
                if response.status != 200:
                    raise PublisherError(response.status)
                if ('html' not in response.headers.get('Content-Type', '').lower()
                        or response.headers.get('Content-Encoding', 'identity') != 'identity'):
                    raise ValueError('Source is unavailable or is not HTML')
                data = response.read(MAX_PAGE + 1, decode_content=False)
                if len(data) > MAX_PAGE:
                    raise ValueError('Page exceeds 2 MiB')
                return url, data
            finally:
                response.close()
    raise ValueError('Too many redirects')


@dataclass(frozen=True)
class Page:
    url: str
    text: str
    portraits: tuple = ()
    headings: tuple = ()
    links: tuple = ()
    person_names: tuple = ()
    matched_image: bool = False


def image_key(url):
    # Extensionless image endpoints often encode the asset ID in the query.
    p = urlsplit(url)
    return p.hostname, unquote(p.path), p.query


def profile_credit(tag):
    """Only an individual portrait card can connect an author credit to an image."""
    card = tag.find_parent(class_='author-info')
    if card is None or 'avatar' not in tag.get('class', ()) or len(card.select('img')) != 1:
        return ''
    credits = card.select('a[rel~="author"]')
    if len(credits) != 1:
        return ''
    name = space(credits[0].get_text(' '))
    return name if 2 <= len(name.split()) <= 7 and len(name) <= 80 else ''


def parse_page(url, data, images=()):
    soup = BeautifulSoup(data, 'html.parser')
    headings = [space(tag.get_text(' ')) for tag in soup.select('title,h1')][:8]
    portraits, links, extra, people = [], [], [], []
    paths = {image_key(img) for img in images}
    matched_tags = {}
    matched_image = False
    for tag in soup.select('script[type="application/ld+json"]')[:10]:
        try:
            raw = json.loads(tag.get_text())
            for obj in (raw if isinstance(raw, list) else [raw]):
                if isinstance(obj, dict) and obj.get('@type') == 'Person' and isinstance(obj.get('name'), str):
                    people.append(space(obj['name']))
        except (ValueError, RecursionError):
            continue
    for tag in soup.select('meta[name="description"], meta[property="og:description"]'):
        extra.append(space(tag.get('content'))[:500])
    for tag in soup.select('script,style,template,noscript,svg,form,nav,footer,[hidden]'):
        tag.decompose()
    for tag in soup.select('img') if paths else []:
        srcs = [tag.get(k, '') for k in ('src', 'data-src', 'data-original')]
        srcs.extend(item.strip().split(' ')[0] for item in tag.get('srcset', '').split(','))
        for src in filter(None, srcs):
            try:
                candidate = public_url(urljoin(url, src))
            except ValueError:
                continue
            if candidate and image_key(candidate) in paths and urlsplit(candidate).path != '/':
                matched_image = True
                matched_tags.setdefault(image_key(candidate), []).append(tag)
                alt = space(tag.get('alt'))
                figure = tag.find_parent('figure')
                caption = figure.find('figcaption') if figure else None
                if alt:
                    portraits.append(alt[:220])
                if caption:
                    portraits.append(space(caption.get_text(' '))[:400])
                break
    for tags in matched_tags.values():
        if len(tags) == 1 and (credit := profile_credit(tags[0])) and credit not in portraits:
            portraits.append(credit)
    for tag in soup.select('a[href]')[:500]:
        try:
            link = public_url(urljoin(url, tag['href']))
        except ValueError:
            continue
        if link and link != url and not MEDIA.search(link) and link not in links:
            links.append(link)
    body = space(soup.get_text(' ', strip=True))
    return Page(url, space(' '.join([*portraits, *headings, *extra, body]))[:60000],
                tuple(portraits), tuple(headings), tuple(links), tuple(people), matched_image)


def fetch_page(lead, cancel):
    url, data = get_html(lead.url, cancel)
    return parse_page(url, data, lead.images)


def warm_reader():
    """Compile the HTML selectors and load the bundled domain list offline."""
    url = 'https://example.org/'
    domain(url)
    parse_page(url, b'<html></html>', (url + 'image.jpg',))

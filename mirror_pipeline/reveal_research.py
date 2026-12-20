"""A single visit's private evidence, fast name path and parallel research workers."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from difflib import SequenceMatcher
import hashlib
import re
import secrets
import threading
import time
import unicodedata

import reveal_codex as codex
from mirror_agents import ASTRA, SLOTS, STANDARD, ULTRA
from mirror_terminal import log
from reveal_sources import Lead, MEDIA, PublisherError, domain, fetch_page, lens_image, public_url, source_failure, space

SOURCE_SECTIONS = ('Photo galleries and captions', 'Newsroom articles', 'Event recaps',
                   'Individual profiles', 'Project showcases', 'Organization features',
                   'Exhibition programs', 'Magazine and archive articles')
SOURCE_RETRIES = 2

TOPICS = ('Projects and prototypes on the linked portfolio',
          'Open-source contributions and published software releases',
          'Publications, essays and credited writing',
          'Talks, workshops and published conference programs',
          'Interviews and demonstrations of a creative process',
          'Exhibitions, performances and production credits',
          'Competitions, prizes and publicly documented achievements',
          'Credited collaborations and individual contributions to group projects')
# Before there is a supported name, each specialist explores one distinct
# publisher section. After attribution, the same slots take on research topics.
ASTRA_SECTIONS = SOURCE_SECTIONS + (
    'Festival screening guides and filmmaker introductions',
    'Conference speaker directories and session portraits',
    'Award announcements and recipient profiles',
    'Published interviews and Q&A introductions',
    'Artist residency showcases and public demonstrations',
    'Production credits and behind-the-scenes stills',
    'Official exhibition catalogs and artist statements',
    'Studio case studies and design credits',
    'Published workshop programs and instructor credits',
    'Launch announcements and creator spotlights',
    'Performing arts playbills and cast biographies',
    'Public collection records and maker biographies',
)
ASTRA_TOPICS = (
    'Portfolio projects — verify a titled work and what the creator made',
    'Software releases — check original release notes for a credited contribution',
    'Writing — verify a byline and subject of an original essay or book',
    'Conference talks — verify a session title and speaker role in the program',
    'Interviews — find a first-person account of a creative decision',
    'Exhibitions — check venue catalogs for a specific work shown',
    'Awards — distinguish winning from a nomination or shortlist in official results',
    'Collaborations — isolate the individual contribution in a group project',
    'Film — verify an exact crew role in a screening program or film credits',
    'Live performance — distinguish performing, directing and production in playbills',
    'Sound — verify recording, composition or sound design credits in liner notes',
    'Visual design — check an original commission for specific design deliverables',
    'Teaching — verify instruction in published workshops or tutorials',
    'Research — check authorship and a concrete contribution in published proceedings',
    'Collections — verify an accession or acquisition in a public museum record',
    'Fabrication — find documented materials and techniques in a build log',
    'Interactive systems — check a technical demo for how the audience participates',
    'Residencies — verify a public output documented by a host institution',
    'Public installations — verify a specific commissioned site work in a public art archive',
    'Project history — trace a documented prototype change across published versions',
)
SPECIALTIES = {topic.split(' — ', 1)[0]: topic for topic in ASTRA_TOPICS}
PROFILE_PATH = re.compile(r'/(people|profiles?|members?|authors?|artists?|bio|staff|faculty|team|students?)/', re.I)
BAD_DISPLAY = re.compile(
    r'(?i)(?:https?[:/]|www\.|@|[\w-]+\.[a-z]{2,}\b|\[\d+\]|[<>]|'
    r'(?:\d[\s()+.-]*){9}|\b(?:address|phone number|email|resides at|lives at|'
    r'net worth|salary|diagnos\w*|married|spouse|boyfriend|girlfriend|religion|'
    r'born on|date of birth|sexual\w*|porn\w*|suicid\w*|arrest\w*)\b)')


def key(s):
    return ' '.join(re.findall(r'\w+', unicodedata.normalize('NFKC', s).casefold()))


def allowed(text, limit):
    return (0 < len(text) <= limit and not BAD_DISPLAY.search(text) and
            not any(unicodedata.category(ch).startswith('C') for ch in text))


def check_evidence(raw, page, task):
    """The fetched document must independently contain the model's supporting passage."""
    quote, linkage = space(raw['quote']), space(raw['linkage'])
    if (raw['confidence'] != 'high' or space(raw['ambiguity']) or not linkage or
            not 4 <= len(quote) <= 900 or quote not in page.text or
            public_url(raw['source']) != page.url):
        return None
    return dict(source=page.url, quote=quote, linkage=linkage[:700], task=task,
                confidence='high', ambiguity='')


def candidate_rank(entry):
    """Compare source support, without inferring a probability from a search result."""
    return entry['direct'], len(entry['publishers']), entry['profile']


def subject_caption(caption, norm):
    """Keep explicit photography and writing credits out of subject evidence."""
    text = key(caption)
    if f' {norm} ' not in f' {text} ':
        return False
    before, _, after = text.partition(norm)
    return not (re.search(r'\b(?:by|photographer|photography|photo credit|courtesy of|copyright|author)\s*$',
                          before) or re.match(r'^\s+(?:photographer|author)\b', after)
                or '©' in caption or re.search(r'\b(?:and|with|from left|left to right)\b|[&;]', caption, re.I))


def subject_support(page, norm):
    if page.portraits:
        return any(subject_caption(c, norm) for c in page.portraits)
    return any(key(h) == norm for h in (*page.headings, *page.person_names))


class ShownFacts:
    """Bounded session history. Only a fresh qualifying name can unlock saved lines."""
    def __init__(self, *, replay=False):
        self.salt = secrets.token_bytes(32)
        self.recent = deque(maxlen=128)
        self.saved = {} if replay else None

    def clear(self):
        self.recent.clear()
        if self.saved is not None:
            self.saved.clear()

    def name_key(self, name):
        # Be stricter than the loose punctuation matching used for evidence quotes.
        return self.digest(unicodedata.normalize('NFC', space(name)).casefold())

    def save(self, run):
        if (self.saved is None or not run.name or not run.anchors or run.demo or run.frozen
                or run.cancel.is_set() or run.consent.get('publicReveal') is not True):
            return
        rows = []
        for fact in run.visible_facts():
            proofs = [(e['source'], e['quote']) for e in fact['evidence']
                      if e.get('source') and e.get('quote')]
            if proofs:
                rows.append((fact['text'], proofs))
        if rows:
            index = self.name_key(run.name)
            self.saved.pop(index, None)
            self.saved[index] = rows
            if len(self.saved) > self.recent.maxlen:
                del self.saved[next(iter(self.saved))]

    def restore(self, run):
        if (self.saved is None or not run.anchors or run.demo
                or run.consent.get('publicReveal') is not True):
            return
        rows = self.saved.get(self.name_key(run.name))
        if not rows or run.visible_facts():
            return
        now = round(time.monotonic() - run.started, 4)
        norm = key(run.name)
        restored = []
        for text, proofs in rows:
            fingerprints = {self.digest(key(text))}
            fingerprints.update(self.digest('quote\0' + key(quote)) for _, quote in proofs)
            run.previous.update(fingerprints)
            restored.append(dict(id=secrets.token_hex(6), text=text, who=norm, name=run.name,
                                 evidence=[dict(source=url, quote=quote) for url, quote in proofs],
                                 state='shown', shownAt=now, fingerprints=fingerprints, restored=True))
        # A runner-up may already have waiting facts when it becomes the winner.
        run.facts[:0] = restored
        run.timings.setdefault('firstFact', now)
        run.timings['restored'] = now

    def digest(self, value):
        return hashlib.blake2b(value.encode(), key=self.salt, digest_size=16).digest()

    def sources(self, name, urls):
        return {self.digest(key(name) + '\0' + url) for url in urls}

    def previous(self, name, urls):
        anchors = self.sources(name, urls)
        return {item for known, facts in self.recent if anchors & known for item in facts}

    def remember(self, name, urls, facts):
        if name and urls and facts:
            self.recent.append((self.sources(name, urls), frozenset(facts)))


@dataclass
class RetryState:
    """Only these flags survive into another attempt of the same tracked visit."""
    checked: bool = False
    single_only: bool = False


class Visit:
    def __init__(self, *, capture_id=None, demo=False, history=None, visit_id=None, steady_at=None):
        self.id = visit_id or secrets.token_hex(12)
        self.created = time.time()
        self.started = time.monotonic() if steady_at is None else steady_at
        self.capture_id, self.demo = capture_id, demo
        self.agent_mode = STANDARD
        self.hidden = False
        self.lock = threading.RLock()
        self.cancel = threading.Event()
        self.changed = threading.Condition(self.lock)
        self.version = 0
        self.revision = 0  # Displayed identity changes, independent of visit and event IDs.
        self.phase, self.note = 'intake', ''
        self.approvals = []
        self.photos, self.hashes, self.selected = [], [], []
        self.frames = ()  # Freshest first. Only a tracked retake inherits these bytes.
        self.retry_state = RetryState()
        self.hint = ''
        self.confirmed = False
        self.rejected = set()
        self.frozen = None
        self.report_pending = False
        self.consent = {}
        self.history = history
        self.previous, self.delivered = set(), set()
        self.pdf_hash = None
        self.lens_image = None
        self.source_retries, self.source_issue = 0, ''
        self.name, self.names, self.facts = '', {}, []
        self.review_enabled = False
        self.review_credit = None
        self.timings, self.tasks = {}, {}
        self.painted_ms = None
        self.deadline_reported = False
        self.report_after_ns = None
        self.pages, self.anchors = {}, {}
        self.research = None
        self.review = None
        self.scratch = None

    def elapsed(self):
        return round(time.monotonic() - self.started, 2)

    def notify(self):
        with self.changed:
            self.version += 1
            self.changed.notify_all()

    def status(self, phase, note=''):
        with self.lock:
            if not self.cancel.is_set() and (phase, note) != (self.phase, self.note):
                self.phase, self.note = phase, note
                if phase in ('retrying', 'exhausted') and note == 'start_timeout' and self.timings.get('photoCount', 0) > 1:
                    self.retry_state.single_only = True
                    log('PIMEYES', 'Batch did not start. Using one fresh photo per try on this Chrome connection.')
                if phase == 'retrying':
                    if note in ('no_match', 'unresolved') and not self.technical_failure(note):
                        self.retry_state.checked = True
                    if self.retry_state.single_only:
                        self.frames = self.frames[:1]
                elif phase == 'exhausted' and self.technical_failure(note):
                    if self.retry_state.checked:
                        log('STAGE', 'Showing the earlier completed search outcome after a final timeout or error.')
                    else:
                        log('STAGE', f'No visitor message. Technical failure on the final attempt ({note}).')
                self.notify()

    def technical_failure(self, reason):
        if reason in ('picker_timeout', 'start_timeout'):
            return True
        if reason != 'unresolved':
            return False
        if self.source_issue and 'firstSource' not in self.timings:
            return True
        # A failed reader must not override another reader's completed check.
        return (any(k in self.timings for k in ('firstNameRead', 'firstWorkRead'))
                and not any(k in self.timings for k in ('firstNameResponse', 'firstWorkResponse')))

    def stop(self):
        with self.lock:
            self.cancel.set()
            self.clear_review()
            self.phase = 'ended'
            self.notify()
            if self.research:
                self.research.close()
                self.research = None
            if self.scratch:
                self.scratch.cleanup()
                self.scratch = None
            if self.history:
                if not self.frozen:
                    self.history.remember(self.name, self.anchors, self.delivered)
                self.previous.clear()
                self.delivered.clear()
            self.name = ''
            self.frames = ()
            self.hint = ''
            self.rejected.clear()
            self.frozen = None
            self.review_credit = None
            self.consent = {}  # Drop the reference even for a read-only participant grant.
            for collection in (self.pages, self.anchors, self.facts, self.names, self.approvals,
                               self.photos, self.hashes, self.selected, self.tasks):
                collection.clear()
            self.pdf_hash = None
            self.lens_image = None

    def hide_for_absence(self, hidden):
        with self.lock:
            if self.hidden != hidden:
                self.hidden = hidden
                if hidden:
                    self.clear_review()
                self.notify()

    def clear_review(self):
        with self.lock:
            if self.review:
                self.review.cancel.set()
                self.review = None
                self.notify()

    def display_rows(self):
        # Participant-approved rows never enter evidence, history or follow-up research.
        rows = self.visible_facts()
        if self.review and self.review.shown and self.consent.get('publicReveal') is True:
            pos = self.review.position
            rows[pos:pos] = self.review.shown
        return rows

    def screen(self):
        with self.lock:
            if self.cancel.is_set():
                return {}
            if self.hidden:
                return {'visit': self.id, 'phase': 'hidden'}
            if not self.name:
                # A final technical error cannot erase a completed search.
                if self.phase == 'exhausted' and not self.retry_state.checked and self.technical_failure(self.note):
                    return {'visit': self.id, 'phase': 'blocked'}
                return {'visit': self.id, 'phase': self.phase}
            if self.frozen:
                return dict(self.frozen)
            visible = self.display_rows()
            view = {'visit': self.id, 'name': self.name, 'facts': [f['text'] for f in visible]}
            if visible and visible[0].get('restored'):
                view['flash'] = sum(bool(f.get('restored')) for f in visible)
            if self.revision:
                view['revision'] = self.revision
            return view

    def visible_facts(self):
        who = key(self.name)
        return [f for f in self.facts if f['state'] == 'shown' and f['who'] == who]

    def sent(self, lines, revision=0):
        """Only suppress a line after it has actually gone out to the owning display."""
        with self.lock:
            if self.cancel.is_set() or self.revision != revision or self.hidden:
                return
            now = round(time.monotonic() - self.started, 4)
            outgoing = set(lines)
            for f in self.visible_facts():
                if f['text'] in outgoing:
                    f.setdefault('sentAt', now)
                    self.timings.setdefault('firstFactSent', now)
                    if self.history:
                        self.delivered.update(f['fingerprints'])

    def line_painted(self, index, revision=0):
        with self.lock:
            visible = self.display_rows()
            if (type(index) is not int or not 0 <= index < len(visible)
                    or type(revision) is not int or self.revision != revision
                    or self.hidden or self.cancel.is_set()):
                raise ValueError('No visible line.')
            now = round(time.monotonic() - self.started, 4)
            visible[index].setdefault('paintedAt', now)
            self.timings.setdefault('firstFactPainted', now)

    def identify(self, name, evidence, page):
        """Show a supported candidate immediately. The reviewer may correct it later."""
        name = space(name)
        norm = key(name)
        if (not isinstance(evidence, dict) or not isinstance(evidence.get('quote'), str) or
                not allowed(name, 80) or not 2 <= len(norm.split()) <= 7 or
                f" {norm} " not in f" {key(evidence['quote'])} " or any(c.isdigit() for c in name)):
            return
        direct = any(key(p) == norm for p in page.portraits)
        profile = any(key(p) == norm for p in (*page.headings, *page.person_names))
        if direct and profile and evidence.keys() == {'source', 'quote'}:
            # Locally extracted image credit with a matching heading or Person record.
            evidence = dict(evidence, confidence='high', ambiguity='', linkage='Exact report image credit.')
        if not {'source', 'quote', 'linkage', 'confidence', 'ambiguity'} <= evidence.keys():
            return
        proof = check_evidence(evidence, page, evidence.get('task'))
        if not proof:
            return
        if self.review_enabled and not subject_support(page, norm):
            # Two syndicated copies of a byline still identify only the writer.
            if page.portraits or re.search(r'\b(?:by|photography|photographer|author|credit|courtesy of)\s+'
                    + re.escape(norm) + r'\b', key(page.text)):
                return
        with self.lock:
            if self.cancel.is_set():
                return
            self.pages[page.url] = page
            item = self.names.setdefault(norm, dict(name=name, evidence=[], direct=False,
                                                    publishers=set(), profile=False))
            if all(e['source'] != page.url for e in item['evidence']):
                item['evidence'].append(proof)
                item['publishers'].add(domain(page.url))
            item['direct'] |= direct
            item['profile'] |= profile
            if self.review_enabled:
                self.apply_review()
            current = key(self.name)
            if current and current != norm:
                self.timings.setdefault('conflictingCandidate', round(time.monotonic() - self.started, 4))
            # Only this candidate's rank can increase. Ties keep the current display stable.
            if not self.review_enabled and (not current or candidate_rank(item) > candidate_rank(self.names[current])):
                return self.choose(norm)
            if current == norm and page.url not in self.anchors:
                self.anchors[page.url] = page
                if self.history:
                    self.previous.update(self.history.previous(self.name, [page.url]))
            self.notify()

    def apply_review(self):
        """Apply only positive evidence. No verdict can blank the screen."""
        if self.confirmed or self.cancel.is_set() or self.consent.get('publicReveal') is not True:
            return
        current = key(self.name)
        options = {}
        for norm, item in self.names.items():
            if norm in self.rejected:
                continue
            credits = {e['source'] for e in item['evidence']}
            supported = any(subject_support(self.pages[url], norm) for url in credits)
            # A verified subject passage can start the display and discovery
            # immediately. Require extra support only to replace a visible name.
            if current and norm != current and not supported and len(item['publishers']) < 2:
                continue
            reviewed = bool(self.review_credit and self.review_credit[0] == norm
                            and self.review_credit[1] in credits)
            options[norm] = reviewed and supported, supported, candidate_rank(item), norm == current
        if not options:
            return
        winner = max(options, key=options.get)
        if options[winner][0]:
            self.timings.setdefault('astraApproved', round(time.monotonic() - self.started, 4))
        if current != winner:
            self.choose(winner, correction=bool(current))

    def choose(self, norm, *, correction=False):
        with self.lock:
            if norm not in self.names or self.cancel.is_set():
                raise ValueError('Name unavailable.')
            entry = self.names[norm]
            now = round(time.monotonic() - self.started, 4)
            if self.name:
                if not correction and candidate_rank(entry) <= candidate_rank(self.names[key(self.name)]):
                    raise ValueError('Candidate has no stronger source support.')
                if self.history and not self.frozen:
                    self.history.remember(self.name, self.anchors, self.delivered)
                self.previous.clear()
                self.delivered.clear()
                self.clear_review()
                self.revision += 1
                self.timings['nameUpdated'] = now
                self.timings.pop('nameUpdatedPainted', None)
            self.frozen = None
            self.frames = ()
            self.name = entry['name']
            self.timings.setdefault('name', now)
            if self.review_enabled:
                log('DISPLAY', f'{"Correction" if correction else "Name"} ready at +{now:.2f} s. Waiting for display confirmation.')
            self.anchors = {e['source']: self.pages[e['source']] for e in entry['evidence']}
            if self.history:
                self.previous = self.history.previous(self.name, self.anchors)
                self.history.restore(self)
            if self.research:
                self.research.expand(self.name, list(self.anchors.values()))
            for f in self.facts:
                if f['who'] == norm and f['state'] == 'waiting':
                    self.publish(f)
            self.notify()

    def publish(self, fact):
        if self.history:
            fact['fingerprints'] = {self.history.digest(key(fact['text']))}
            for evidence in fact['evidence']:
                fact['fingerprints'].add(self.history.digest('quote\0' + key(evidence['quote'])))
            if fact['fingerprints'] & self.previous:
                fact['state'] = 'repeat'
                return
        now = round(time.monotonic() - self.started, 4)
        self.timings.setdefault('firstFact', now)
        fact['state'] = 'shown'
        fact['shownAt'] = now
        if self.research:
            self.research.follow_up(fact)

    def finding(self, name, raw, evidence, linked):
        text = space(raw['text'])
        who, normalized = key(name), key(text)
        if not allowed(text, 150) or raw.get('category') not in {
                'project', 'writing', 'talk', 'award', 'education', 'public_work'}:
            return
        # Do not let invented counts or dates survive a paraphrase.
        if not set(re.findall(r'\d+', text)) <= set(re.findall(r'\d+', evidence['quote'])):
            return
        with self.lock:
            if self.cancel.is_set() or who not in self.names or not normalized:
                return
            if not linked:
                return
            for f in self.facts:
                if f['who'] == who and (key(f['text']) == normalized or
                        SequenceMatcher(None, key(f['text']), normalized).ratio() > .88):
                    if f['text'] == text and len(f['evidence']) < 3 and evidence not in f['evidence']:
                        f['evidence'].append(evidence)
                    return
            fact = dict(id=secrets.token_hex(6), text=text, who=who, name=name, evidence=[evidence],
                        state='waiting')
            self.facts.append(fact)
            if key(self.name) == who:
                self.publish(fact)
            self.notify()


class Research:
    # Bound retained diagnostics and the number of different supporting passages
    # that can drive recursive web searches within one selected identity.
    MAX_HISTORY = 256
    MAX_LEADS = 1024
    QUIET_SECONDS = 5
    MAX_QUIET_SECONDS = 60
    IDLE_TOPICS = (
        'Museum and gallery catalog entries for exhibited work',
        'Project documentation describing materials or techniques',
        'Published festival programs and screening credits',
        'Design or production roles in credited commissions',
        'Official course materials and published tutorials by the creator',
        'Open studio demonstrations and recorded artist talks',
        'Institutional archives of early projects and prototypes',
        'Technical documentation of tools the creator built',
        'Exhibition reviews that discuss a specific credited work',
        'Public collection records that identify an artwork and its maker',
        'Published proceedings crediting a specific contribution',
        'Documented updates or later versions of a public project',
    )

    def __init__(self, run, workers, model, *, continuous=False, on_unresolved=None,
                 review_model=None, image_search=None):
        self.run, self.model = run, model
        self.review_model = review_model
        self.review_passes = 0
        self.review_pages = set()
        self.scouting = False
        self.leads = {}
        self.done = False
        self.image_search = image_search
        self.on_unresolved = on_unresolved
        self.continuous = continuous
        self.closed = threading.Event()
        self.discovery_cancel = threading.Event()
        self.finished = deque()
        self.explored = set()
        self.recent = deque(maxlen=codex.MAX_LINES)
        self.batch = None
        self.timer = None
        self.idle_delay = self.QUIET_SECONDS
        self.idle_index = 0
        self.idle_blocked = False
        self.specialists = model == ULTRA
        self.assigned = {}
        self.inboxes = {}
        self.handoffs = 0
        self.verifying = {}
        self.workers = workers = min(workers, SLOTS[ASTRA if self.specialists else STANDARD])
        self.fetch = ThreadPoolExecutor(max_workers=min(workers * 2, 16), thread_name_prefix='pages')
        self.agents = ThreadPoolExecutor(max_workers=workers, thread_name_prefix='research')
        self.urgent = deque()
        self.pending = deque()
        self.active_agents = self.peak_agents = 0
        self.active_discovery = self.peak_discovery = 0
        self.jobs = 0
        self.number = 0
        self.name_publishers = set()
        self.scout_tokens = [threading.Event() for _ in range(workers)]
        self.source_urls = set()

    def reset_discovery(self):
        """Drop every pending handoff before changing the subject or ending a visit."""
        self.discovery_cancel.set()
        self.cancel_idle()
        self.assigned.clear()
        self.inboxes.clear()
        self.handoffs = 0
        self.verifying.clear()
        self.batch = None
        self.explored.clear()
        self.recent.clear()

    def close(self):
        with self.run.lock:
            if self.closed.is_set():
                return
            self.closed.set()
            for token in self.scout_tokens:
                token.set()
            self.source_urls.clear()
            self.leads.clear()
            self.reset_discovery()
            self.urgent.clear()
            self.pending.clear()
            for task, item in list(self.run.tasks.items()):
                if item['status'] == 'queued':
                    item.update(status='cancelled', finished=round(time.monotonic() - self.run.started, 4))
                    self.retain_finished(task)
                    self.jobs -= 1
            self.run.notify()
        for pool in (self.fetch, self.agents):
            pool.shutdown(wait=False, cancel_futures=True)

    def cancel_idle(self):
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None

    def retain_finished(self, task):
        if self.continuous:
            self.finished.append(task)
            if len(self.finished) > self.MAX_HISTORY:
                self.run.tasks.pop(self.finished.popleft(), None)

    def schedule_idle(self):
        """One low-priority search after a quiet interval, never a polling loop."""
        if (self.run.frozen or self.idle_blocked or self.timer is not None or len(self.explored) >= self.MAX_LEADS
                or self.idle_index >= self.MAX_LEADS):
            return
        self.timer = threading.Timer(self.idle_delay, self.probe, args=(self.number,))
        self.timer.daemon = True
        self.timer.start()

    def probe(self, last_task):
        run = self.run
        with run.lock:
            # cancel() can race a timer already waiting for the visit lock.
            if (self.timer is None or self.number != last_task or self.jobs or not run.name
                    or run.cancel.is_set() or self.closed.is_set()):
                return
            self.timer = None
            year, angle = divmod(self.idle_index, len(self.IDLE_TOPICS))
            topic = self.IDLE_TOPICS[angle]
            if year:
                topic += f' published in {time.localtime(run.created).tm_year - year + 1}'
            self.idle_index += 1
            self.idle_delay = min(self.idle_delay * 2, self.MAX_QUIET_SECONDS)
            self.submit('discovery', topic, self.discover, run.name, topic, list(self.recent),
                        follow_up=True)

    def submit(self, kind, label, function, *args, follow_up=False, token=None, role=None):
        run = self.run
        with run.lock:
            if run.cancel.is_set() or self.closed.is_set():
                return
            self.cancel_idle()
            self.jobs += 1
            self.number += 1
            task = str(self.number)
            run.tasks[task] = dict(label=label, kind=kind, status='queued',
                                   queued=round(time.monotonic() - run.started, 4))
            if kind in ('discovery', 'verify', 'parallel'):
                run.tasks[task]['revision'] = run.revision
                token = self.discovery_cancel
            if role:
                self.assigned[role] = task
                run.tasks[task]['role'] = role
            if not run.report_pending:
                run.phase = 'research'
            if kind in ('source', 'verify') or (not self.specialists and kind in ('astra', 'lens')):
                self.fetch.submit(self.worker, task, function, args, token)
            else:
                # Pick work when the slot opens. Discovery can start immediately
                # ahead of queued extractions without exceeding the shared cap.
                if self.specialists and kind in ('name', 'astra', 'lens'):
                    enqueue = self.urgent.append
                    if kind == 'lens':
                        self.scout_tokens[-1].set()
                else:
                    enqueue = self.pending.append if kind == 'full' or follow_up else self.pending.appendleft
                enqueue((task, function, args, token))
                self.agents.submit(self.next_agent)

    def next_agent(self):
        with self.run.lock:
            if self.run.cancel.is_set() or not (self.urgent or self.pending):
                return
            job = (self.urgent or self.pending).popleft()
        self.worker(*job, agent_slot=True)

    def worker(self, task, function, args, token=None, *, agent_slot=False):
        run = self.run
        with run.lock:
            if run.cancel.is_set() or self.closed.is_set():
                return
            kind = run.tasks[task]['kind']
            role = run.tasks[task].get('role')
            revision = run.tasks[task].get('revision')
            cancel = token or self.closed
            current = revision is None or revision == run.revision
            agent = agent_slot and current and not cancel.is_set()
            started = round(time.monotonic() - run.started, 4)
            run.tasks[task].update(status='running', started=started)
            if agent:
                self.active_agents += 1
                self.peak_agents = max(self.peak_agents, self.active_agents)
                if kind == 'scout':
                    run.timings.setdefault('firstScout', started)
            if agent and kind == 'discovery':
                run.timings.setdefault('firstDiscovery', started)
                self.active_discovery += 1
                self.peak_discovery = max(self.peak_discovery, self.active_discovery)
                if self.active_discovery == 8:
                    run.timings.setdefault('eightDiscoveryActive', started)
        status = 'cancelled'
        try:
            if current and not run.cancel.is_set() and not cancel.is_set():
                if kind == 'name' and run.name and not run.frozen:
                    status = 'skipped'
                else:
                    function(task, *args, cancel=cancel)
                    status = 'done'
        except codex.JobError as exc:
            status = str(exc)
        except Exception as exc:
            status = 'Unavailable (' + type(exc).__name__ + ')'
        finally:
            with run.lock:
                if agent:
                    self.active_agents -= 1
                if agent and kind == 'discovery':
                    self.active_discovery -= 1
                finished = round(time.monotonic() - run.started, 4)
                if task in run.tasks:
                    if cancel.is_set():
                        status = 'cancelled'
                    if kind == 'astra' and status not in ('done', 'cancelled'):
                        run.timings['astraFailed'] = finished
                    run.tasks[task].update(status=status, finished=finished)
                    self.retain_finished(task)
                self.jobs -= 1
                if role and self.assigned.get(role) == task:
                    del self.assigned[role]
                    if role in self.inboxes and not cancel.is_set():
                        self.schedule_handoff(role)
                if kind in ('source', 'astra', 'lens'):
                    self.maybe_review()
                if kind == 'discovery' and revision == run.revision and status not in ('done', 'cancelled'):
                    # A model, account or network error is not a signal to spend
                    # more requests. Only fresh evidence re-enables idle probes.
                    self.idle_blocked = True
                self.settle(finished)
                run.notify()

    def settle(self, finished):
        """A pending PDF can add sources. Background reviewers never hold up retries."""
        run = self.run
        if run.report_pending or run.cancel.is_set() or self.closed.is_set() or self.done:
            return
        if not run.name and self.on_unresolved and not any(
                t['status'] in ('running', 'queued') and t['kind'] not in ('astra', 'lens')
                for t in run.tasks.values()):
            self.complete(finished)
            self.close()
        elif not self.jobs:
            if self.continuous and run.name:
                self.schedule_idle()
            else:
                self.complete(finished)

    def maybe_review(self):
        # Start on the first publisher read. Coalesce later sources into at
        # most one more pass, with only one active reviewer at a time.
        run = self.run
        if (not run.review_enabled or self.review_passes >= 2 or run.confirmed or self.done
                or self.closed.is_set() or run.cancel.is_set() or not any(
                    (url, tuple(page.portraits)) not in self.review_pages for url, page in run.pages.items())):
            return
        if self.review_passes and any(t['kind'] in ('source', 'astra', 'lens')
                and t['status'] in ('running', 'queued') for t in run.tasks.values()):
            return
        self.review_passes += 1
        self.submit('astra', 'Check attribution', self.review)

    def review(self, task, *, cancel):
        run = self.run
        with run.lock:
            if cancel.is_set() or run.cancel.is_set() or run.consent.get('publicReveal') is not True:
                return
            run.timings.setdefault('astraStarted', round(time.monotonic() - run.started, 4))
            pages = dict(run.pages)
            self.review_pages.update((url, tuple(page.portraits)) for url, page in pages.items())
            quotes = {}
            for item in run.names.values():
                for proof in item['evidence']:
                    quotes.setdefault(proof['source'], set()).add(proof['quote'])
            ordered = sorted(pages.values(), key=lambda p: (not p.portraits, p.url not in quotes, p.url))
            records = [dict(url=p.url, captions=p.portraits[:6], headings=[h[:240] for h in p.headings[:4]],
                            people=[n[:100] for n in p.person_names[:6]], text=p.text[:1800],
                            passages=sorted(quotes.get(p.url, ()))[:3]) for p in ordered[:16]]
        verdict = codex.review_sources(records, cancel, self.review_model)
        with run.lock:
            if cancel.is_set() or run.cancel.is_set() or run.consent.get('publicReveal') is not True:
                return
            run.timings['astraReviewed'] = round(time.monotonic() - run.started, 4)
            norm = key(space(verdict.get('name')))
            url = public_url(verdict.get('source'))
            if (not norm or url not in {record['url'] for record in records}
                    or run.pages.get(url) != pages[url] or not subject_support(pages[url], norm)
                    or not check_evidence(verdict, pages[url], task)
                    or f' {norm} ' not in f" {key(space(verdict['quote']))} "):
                run.timings['astraUnresolved'] = run.timings['astraReviewed']
                return
            run.review_credit = (norm, url)
            run.identify(verdict['name'], dict(verdict, task=task), pages[url])

    def complete(self, finished):
        # Under the visit lock. Only the last job can request another capture.
        run = self.run
        run.timings['researchComplete'] = finished
        self.done = True
        if self.on_unresolved and not run.name:
            completed = sum(t['kind'] in ('name', 'full') and t['status'] == 'done' for t in run.tasks.values())
            log('RESEARCH', f'No supported name · pages read {len(run.pages)} · reader jobs completed {completed} · '
                f'pages with report image {sum(p.matched_image for p in run.pages.values())} · '
                f'pages with image credits {sum(bool(p.portraits) for p in run.pages.values())}.')
            self.on_unresolved(run, 'unresolved')
        else:
            run.status('complete')

    def begin(self, leads, *, early=False):
        # Let likely local credits and independent publishers start first.
        # Ordering affects scheduling only. Every lead still gets checked.
        leads = list(leads)
        first, rest, seen = [], [], set()
        for lead in sorted(leads, key=lambda item: not (item.images and PROFILE_PATH.search(item.url))):
            publisher = domain(lead.url)
            (rest if publisher in seen else first).append((publisher, lead))
            seen.add(publisher)
        with self.run.lock:
            if self.run.cancel.is_set() or self.closed.is_set():
                self.close()
                return
            self.run.research = self
            self.run.review_enabled = bool(self.review_model and not self.run.demo)
            self.run.report_pending = early
            ordered = first + rest
            pairs = [lead for _, lead in ordered if lead.images]
            if (pairs and self.continuous and not self.run.demo
                    and self.run.consent.get('publicReveal') is True):
                if not self.scouting:
                    self.scouting = True
                    sections = ASTRA_SECTIONS if self.specialists else SOURCE_SECTIONS
                    for i, token in enumerate(self.scout_tokens):
                        self.submit('scout', sections[i], self.scout, pairs[i % len(pairs)],
                                    sections[i], token=token)
                # Only the verified report may authorize a public image for Google.
                if (not early and not self.run.lens_image and self.image_search and self.run.review_enabled
                        and self.run.consent.get('googleLens') is True):
                    image = next((img for lead in leads for img in lead.images if lens_image(img)), None)
                    if image:
                        self.run.lens_image = image
                        self.submit('lens', 'Google Lens · public report image', self.lens, image)
            for publisher, lead in ordered:
                prior = self.leads.get(lead.url)
                if prior and set(lead.images) <= set(prior.images):
                    continue
                self.leads[lead.url] = lead
                self.source_urls.add(lead.url)
                self.submit('source', 'Read ' + publisher, self.source, lead)
            if not early:
                self.run.phase = 'research'
                self.settle(round(time.monotonic() - self.run.started, 4))
            self.run.notify()

    def lens(self, task, image, *, cancel):
        run = self.run
        with run.lock:
            if cancel.is_set() or run.cancel.is_set() or run.hidden:
                return
            run.timings['lensStarted'] = round(time.monotonic() - run.started, 4)
        urls = self.image_search(run, image)
        with run.lock:
            if cancel.is_set() or run.cancel.is_set() or run.consent.get('googleLens') is not True:
                return
            run.timings['lensFinished'] = round(time.monotonic() - run.started, 4)
            # A Google suggestion is only a lead. The publisher must actually
            # embed the report image with a credit, just like a scout result.
            added = 0
            for raw in urls:
                url = public_url(raw)
                if not url or url in self.source_urls or '?' in url or MEDIA.search(url):
                    continue
                self.source_urls.add(url)
                publisher = domain(url)
                self.submit('source', 'Check image · ' + publisher, self.source,
                            Lead(url, (image,)), publisher)
                added += 1
                if added == 4:
                    break
            run.tasks[task]['returned'] = added

    def scout(self, task, lead, section, *, cancel):
        hint = self.run.hint
        urls = codex.find_sources(lead.url, section, cancel, self.model, **({'hint': hint} if hint else {}))
        publisher = domain(lead.url)
        with self.run.lock:
            if cancel.is_set() or (self.run.name and not self.run.frozen) or self.closed.is_set():
                return
            for raw in urls[:2]:
                url = public_url(raw)
                if (not url or url in self.source_urls or domain(url) != publisher
                        or '?' in url or MEDIA.search(url)):
                    continue
                self.source_urls.add(url)
                self.submit('source', 'Check image · ' + publisher, self.source,
                            Lead(url, lead.images), publisher)

    def read_lead(self, lead, cancel):
        # Retry only the original, bounded public GET. No browser or model retries.
        run = self.run
        for attempt in range(SOURCE_RETRIES + 1):
            if cancel.is_set() or run.cancel.is_set():
                return None
            try:
                return fetch_page(lead, cancel if self.continuous else run.cancel)
            except Exception as exc:
                reason = source_failure(exc)
                retry = bool(reason) and attempt < SOURCE_RETRIES
                with run.lock:
                    if cancel.is_set() or run.cancel.is_set():
                        return None
                    run.source_issue = reason or (str(exc) if isinstance(exc, PublisherError)
                                                  else 'unavailable or rejected page')
                    if retry:
                        run.source_retries += 1
                    run.notify()
                if not retry:
                    raise

    def source(self, task, lead, alternate_publisher=None, *, cancel):
        run = self.run
        if alternate_publisher:
            if run.name and not run.review_enabled:
                return
            page = fetch_page(lead, cancel)
            if domain(page.url) != alternate_publisher or not page.matched_image:
                return
        else:
            page = self.read_lead(lead, cancel)
        if page is None:
            return
        if not page.text and not page.matched_image:
            raise ValueError('Empty source')
        with run.lock:
            if run.cancel.is_set() or cancel.is_set() or self.leads.get(lead.url, lead) != lead:
                return
            run.timings.setdefault('firstSource', round(time.monotonic() - run.started, 4))
            if not page.text or (alternate_publisher and not page.portraits):
                return
            if run.review_enabled:
                run.pages[page.url] = page
                self.maybe_review()
            # Make room for direct readers and, in the shared team, review and Lens.
            slots = 4 if self.specialists else 2
            for token in self.scout_tokens[-slots:]:
                token.set()
        # A report image embedded with its exact full-name credit on a matching
        # profile can be shown before the first model request finishes.
        for alt in page.portraits:
            if (len(alt.split()) in (2, 3, 4) and all(w[0].isupper() for w in alt.split())
                    and any(key(h) == key(alt) for h in page.headings)
                    and all(w.replace('-', '').replace("'", '').isalpha() for w in alt.split())
                    and (alt in page.person_names or PROFILE_PATH.search(page.url))
                    and not set(key(alt).split()) & {'page', 'team', 'staff', 'photo', 'profile',
                                                     'university', 'news', 'faculty', 'department'}):
                with run.lock:
                    if cancel.is_set():
                        return
                    run.identify(alt, dict(source=page.url, quote=alt, linkage='Exact report image credit and page heading.',
                                          confidence='high', ambiguity='', task=task), page)
        publisher = domain(page.url)
        with run.lock:
            # A slow or failed fetch never reserves one of the three short reads.
            if ((not run.name or run.frozen) and len(self.name_publishers) < 3
                    and publisher not in self.name_publishers):
                self.name_publishers.add(publisher)
                self.submit('name', 'Name · ' + publisher, self.analyze, page, True, bool(alternate_publisher))
            self.submit('full', 'Work · ' + publisher, self.analyze, page, False, bool(alternate_publisher))

    def analyze(self, task, page, quick, require_credit=False, *, cancel):
        run = self.run
        stage = 'firstName' if quick else 'firstWork'
        with run.lock:
            if (cancel.is_set() or run.cancel.is_set() or (quick and run.name and not run.frozen)
                    or (run.review_enabled and run.pages.get(page.url) != page)):
                return
            run.timings.setdefault(stage + 'Read', round(time.monotonic() - run.started, 4))
            exclude = sorted(run.rejected)
        answer = codex.read_source(page, cancel, self.model, name_only=quick,
                                   **({'exclude': exclude} if exclude else {}))
        with run.lock:
            if run.cancel.is_set() or cancel.is_set() or (run.review_enabled and run.pages.get(page.url) != page):
                return
            run.timings.setdefault(stage + 'Response', round(time.monotonic() - run.started, 4))
            identity = answer if quick else answer['identity']
            proof = check_evidence(identity, page, task)
            if not proof:
                run.tasks[task]['note'] = (space(identity.get('ambiguity'))[:240]
                                            or 'No exact name passage verified.')
                return
            name = space(identity['name'])
            if require_credit and not any(f' {key(name)} ' in f' {key(p)} ' for p in page.portraits):
                return
            run.identify(name, proof, page)
            for candidate in answer.get('findings', [])[:codex.MAX_LINES]:
                evidence = check_evidence(candidate, page, task)
                if evidence:
                    run.finding(name, candidate, evidence, linked=True)

    def guide(self, action):
        """Called with the visit lock after authenticating a phone command."""
        run = self.run
        if action == 'correct':
            run.confirmed = True
            run.rejected.discard(key(run.name))
            if run.frozen:
                run.frozen = None
                self.expand(run.name, list(run.anchors.values()))
            return
        if action == 'incorrect':
            run.confirmed = False
            run.rejected.add(key(run.name))
            run.clear_review()
            run.frozen = run.screen()
            run.review_credit = None
            self.reset_discovery()
        if run.name and not run.frozen:
            self.submit('discovery', 'Operator suggestion', self.discover, run.name,
                        'Look for independently documented public work matching the operator keywords.', [])
            return
        # Re-read the original evidence with the new context. Keep the current
        # frame on screen until an alternative earns a supported correction.
        for page in list(run.pages.values())[:4]:
            self.submit('name', 'Recheck subject', self.analyze, page, True)
        for lead in list(self.leads.values())[:2]:
            self.submit('scout', 'Other credits', self.scout, lead, 'Alternative subject credits and event captions')

    def expand(self, name, pages):
        run = self.run
        with run.lock:
            if run.cancel.is_set() or self.closed.is_set() or not pages:
                return
            for token in self.scout_tokens:
                token.set()
            # Report reads can still change the ranking. Only the old identity's
            # web searches and verification jobs lose their cancellation token.
            self.reset_discovery()
            self.discovery_cancel = threading.Event()
            self.idle_delay = self.QUIET_SECONDS
            self.idle_index = 0
            self.idle_blocked = False
            if self.continuous:
                for fact in reversed(run.facts):
                    if fact['who'] == key(name) and fact['state'] == 'shown':
                        self.new_lead(fact)
                        if len(self.recent) == codex.MAX_LINES:
                            break
                self.recent.reverse()
            prior = list(self.recent)
            run.timings['discoveryQueued'] = round(time.monotonic() - run.started, 4)
            for topic in reversed(ASTRA_TOPICS if self.specialists else TOPICS):
                role = topic.split(' — ', 1)[0] if self.specialists else None
                if prior or run.previous:
                    topic = 'Look for lesser-known or earlier examples of ' + topic.lower()
                self.submit('discovery', topic, self.discover, name, topic, prior, role=role)

    def new_lead(self, fact):
        # Many short lines can come from one passage. Explore it only once.
        evidence = fact['evidence'][0]
        source, quote = evidence['source'], evidence['quote']
        digest = hashlib.blake2b((source + '\0' + key(quote)).encode(), digest_size=16).digest()
        if digest in self.explored or len(self.explored) >= self.MAX_LEADS:
            return None
        self.explored.add(digest)
        lead = dict(text=fact['text'], source=source, quote=quote)
        self.recent.append(lead)
        return lead

    def schedule_handoff(self, role):
        # Called under the visit lock. A busy recipient picks up its entire
        # inbox in one subsequent turn. Never run two copies of that role.
        self.submit('discovery', 'Handoff · ' + role, self.discover, self.run.name,
                    SPECIALTIES[role], [], follow_up=True, role=role)

    def route(self, sender, recipient, lead):
        # Only the choice of specialty comes from the model. Construct the
        # message here from a locally checked, published passage.
        if (not isinstance(recipient, str) or recipient not in SPECIALTIES or sender == recipient
                or self.handoffs >= len(SPECIALTIES)):
            return
        inbox = self.inboxes.setdefault(recipient, [])
        if len(inbox) >= codex.MAX_LINES:
            return
        inbox.append(dict(lead, sender=sender))
        self.handoffs += 1
        log('SWARM', f'{sender} → {recipient} · verified lead')
        if recipient not in self.assigned:
            self.schedule_handoff(recipient)

    def follow_up(self, fact):
        """Prioritize newly published, verified leads over the quiet-period timer."""
        run = self.run
        with run.lock:
            if (not self.continuous or self.closed.is_set() or run.cancel.is_set() or run.frozen
                    or fact['who'] != key(run.name) or fact['state'] != 'shown'):
                return
            lead = self.new_lead(fact)
            if not lead:
                return
            self.idle_delay = self.QUIET_SECONDS
            self.idle_blocked = False
            proof = fact['evidence'][0]
            if self.specialists and 'sender' in proof:
                self.route(proof['sender'], proof['pass_to'], lead)
                return
            # Collect adjacent publications until a worker takes the batch. No
            # artificial delay and no timer firing when the sources go quiet.
            if self.batch is None or len(self.batch) == codex.MAX_LINES:
                self.batch = []
                run.timings.setdefault('firstFollowUpQueued', round(time.monotonic() - run.started, 4))
                self.submit('discovery', 'Related work', self.discover, run.name,
                            'Trace the verified work to other credited projects, publications or events.',
                            self.batch, follow_up=True)
            self.batch.append(lead)

    def anchors(self, name, leads):
        # Include the actual supporting passage even when it is deep on a page.
        evidence = {e['source']: e for e in self.run.names[key(name)]['evidence']}
        pages = list(self.run.anchors.values())
        anchors = []
        for page in pages if len(pages) <= 3 else [pages[0], *pages[-2:]]:
            proof = evidence[page.url]
            start = max(0, page.text.find(proof['quote']) - 350)
            anchors.append(dict(url=page.url, quote=proof['quote'], linkage=proof['linkage'],
                                headings=page.headings[:3], context=page.text[start:start+1300]))
        if leads:
            anchors[0]['verified_work'] = leads
        return anchors

    def discover(self, task, name, topic, leads, *, cancel):
        run = self.run
        with run.lock:
            if cancel.is_set() or run.cancel.is_set():
                return
            if self.batch is leads:
                self.batch = None
            anchors = self.anchors(name, leads)
            options = {'hint': run.hint} if run.hint else {}
            role = run.tasks[task].get('role')
            if role:
                inbox = self.inboxes.pop(role, [])
                if inbox:
                    log('SWARM', f'{role} · received {len(inbox)} verified lead(s)')
                options['team'] = dict(role=role, roles=list(SPECIALTIES), inbox=inbox,
                                       known=[f['text'] for f in run.visible_facts()[-12:]])
        answer = codex.discover(name, anchors, topic, cancel, self.model, **options)
        with run.lock:
            if cancel.is_set() or run.cancel.is_set():
                return
            run.timings.setdefault('firstDiscoveryResponse', round(time.monotonic() - run.started, 4))
            run.tasks[task]['returned'] = len(answer['findings'])
            if not answer['findings']:
                run.tasks[task]['note'] = (space(answer['identity'].get('ambiguity'))[:240]
                                            or 'No finding returned.')
            if key(space(answer['identity']['name'])) != key(name):
                return
            by_url = {}
            for candidate in answer['findings'][:codex.MAX_LINES]:
                url = public_url(candidate['source'])
                if url:
                    by_url.setdefault(url, []).append(candidate)
            for url, candidates in by_url.items():
                request = (task, role, candidates)
                if url in self.verifying:
                    self.verifying[url].append(request)
                    continue
                batch = [request]
                if self.specialists:
                    self.verifying[url] = batch
                self.submit('verify', 'Check · ' + domain(url), self.verify, name, url, batch)

    def verify(self, task, name, url, batch, *, cancel):
        run = self.run
        with run.lock:
            page = run.pages.get(url)
        try:
            page = page or fetch_page(Lead(url), cancel)
        finally:
            # A correction may have started another check of the same URL.
            with run.lock:
                if self.verifying.get(url) is batch:
                    del self.verifying[url]
        if cancel.is_set() or f" {key(name)} " not in f" {key(page.text)} ":
            return
        with run.lock:
            if cancel.is_set() or run.cancel.is_set():
                return
            linked = any(page.url == a.url or page.url in a.links or a.url in page.links
                         for a in run.anchors.values())
            if not linked:
                return
            for agent, role, candidates in batch:
                for candidate in candidates:
                    evidence = check_evidence(candidate, page, agent)
                    if evidence:
                        evidence['checkedBy'] = task
                        if role:
                            evidence.update(sender=role, pass_to=candidate.get('pass_to', ''))
                        run.finding(name, candidate, evidence, linked=True)

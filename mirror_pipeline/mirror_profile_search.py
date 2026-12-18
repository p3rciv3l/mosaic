#!/usr/bin/env python3
"""Draft a profile for a participant who asked to be looked up by name.

  mirror_profile_search.py "Full Name" --hint "NYU ITP, New York" --consented

Runs one Claude request with the web search tool and prints a draft: the name as publicly
written and short factual lines, each with its source. Nothing reaches the mirror from
here; mirror_station.py lets the participant drop lines before anything is displayed.

Each run is a paid API call. Credentials: `ant auth login`, or ANTHROPIC_API_KEY.
"""

import argparse
import json
import sys

from mirror_state import MAX_FACT_LEN, MAX_NAME

MODEL = 'claude-opus-5-5'
FALLBACK_BETA = 'server-side-fallback-2026-07-01'   # a declined request is retried on another model
FALLBACK_MODELS = {'claude-opus-5-5', 'claude-sonnet-5-5'}
MAX_SEARCHES = 6      # hard cap on web searches per person
MAX_RESUMES = 4       # a long search turn can pause; resume it this many times at most
MAX_FACTS = 15
# List prices, read from the pricing page on 2026-12-18. Only used for the usage line.
PRICES = {'claude-opus-5-5': (4.00, 20.00), 'claude-sonnet-5-5': (2.00, 10.00),
          'claude-haiku-5-5': (0.10, 0.50)}     # USD per million tokens (input, output)
SEARCH_FEE = 0.01                               # USD per web search ($10 per 1,000)

SYSTEM = """\
You are preparing a short on-screen profile for an art installation about what the public \
web says about a person. A visitor has stepped up, given their own name and one detail to \
tell them apart from namesakes, and asked to see what you find. They will read every line \
and can remove any of them before it is shown on a screen other visitors can see.

Search the public web and report what you find about this specific person.

Getting the right person matters most. Many people share a name. Include a fact only when \
its source clearly ties it to the person who matches the detail given. If you cannot tell \
which person a result is about, leave it out. If nothing can be tied to them with \
confidence, return an empty facts list, set "confident" to false and say why in "note".

What to include: their public professional and creative footprint. Work, study, projects, \
publications, talks, exhibitions, press mentions, public profiles they evidently run, and \
a city if they state it publicly in that context.

What to leave out, even when it is easy to find, because the screen is public and a wrong \
match would expose a stranger: home or street addresses, phone numbers, email addresses, \
birth dates, relatives or partners, anyone else's details, health, finances, legal or \
immigration matters, religion, sexual orientation, political views, and anything taken \
from people-search or data-broker listings.

Write each fact as one short line of at most 90 characters, in sentence case, stating only \
what the source says, with the URL it came from. Give the 5 to 15 most distinctive facts, \
most distinctive first.

End your reply with a single JSON object and nothing after it:
{"name": "<the name as publicly written>", "confident": true, "note": "<one sentence>", \
"facts": [{"text": "<line>", "source": "<url>"}]}"""


class SearchError(Exception):
    """The search could not produce a draft. The message is safe to show the operator."""


def extract_json(text):
    """Return the last JSON object in `text` that has a "facts" key."""
    decoder = json.JSONDecoder()
    start = text.rfind('{')
    while start != -1:
        try:
            candidate, _ = decoder.raw_decode(text[start:])
        except ValueError:
            candidate = None
        if isinstance(candidate, dict) and 'facts' in candidate:
            return candidate
        start = text.rfind('{', 0, start)
    raise SearchError('the search returned no draft that could be read')


def tidy_draft(raw, asked_name):
    """Validate model output into {'name', 'confident', 'note', 'facts': [{'text', 'source'}]}."""
    name = raw.get('name')
    if not isinstance(name, str) or not name.strip():
        name = asked_name
    facts = []
    for item in raw.get('facts') or []:
        if isinstance(item, str):
            item = {'text': item}
        if not isinstance(item, dict):
            continue
        text = ' '.join(str(item.get('text') or '').split())[:MAX_FACT_LEN]
        source = str(item.get('source') or '').strip()
        if text:
            facts.append({'text': text,
                          'source': source if source.startswith(('http://', 'https://')) else ''})
    return {
        'name': ' '.join(name.split())[:MAX_NAME],
        'confident': raw.get('confident') is True,
        'note': ' '.join(str(raw.get('note') or '').split())[:300],
        'facts': facts[:MAX_FACTS],
    }


def explain(exc):
    """Turn an SDK exception into one line the operator can act on."""
    import anthropic
    if isinstance(exc, anthropic.AuthenticationError):
        return 'not signed in to the Claude API. Run `ant auth login` or set ANTHROPIC_API_KEY'
    if isinstance(exc, anthropic.PermissionDeniedError):
        return f'this account is not allowed to make this request: {exc.message}'
    if isinstance(exc, anthropic.RateLimitError):
        return 'rate limited by the API. Wait a minute and try again'
    if isinstance(exc, anthropic.APIStatusError):
        return f'API error {exc.status_code}: {exc.message}'
    if isinstance(exc, anthropic.APIConnectionError):
        return 'could not reach the Claude API. Check the network'
    if isinstance(exc, (TypeError, anthropic.CredentialsError)):
        return 'no Claude API credentials found. Run `ant auth login` or set ANTHROPIC_API_KEY'
    return f'Claude client error: {exc}'


def cost_line(usage):
    rates = PRICES.get(usage['model'])
    if rates:
        dollars = ((usage['input_tokens'] * rates[0] + usage['output_tokens'] * rates[1]) / 1e6
                   + usage['searches'] * SEARCH_FEE)
        spent = f'about ${dollars:.2f} at list prices'
    else:
        spent = 'price not known for this model'
    return (f"{usage['model']}: {usage['input_tokens']:,} input + {usage['output_tokens']:,} output "
            f"tokens, {usage['searches']} web searches ({spent})")


def draft_profile(name, hint, client=None, model=MODEL, max_searches=MAX_SEARCHES):
    """Search the web for `name` (told apart by `hint`). Returns the tidy draft plus 'usage'."""
    import anthropic
    request = {
        'model': model,
        'max_tokens': 16000,
        'system': SYSTEM,
        'thinking': {'type': 'adaptive'},
        'output_config': {'effort': 'medium'},
        'tools': [{'type': 'web_search_20260318', 'name': 'web_search', 'max_uses': max_searches}],
    }
    if model in FALLBACK_MODELS:
        request.update(betas=[FALLBACK_BETA], fallbacks='default')
    messages = [{'role': 'user',
                 'content': f'Name: {name}\nDetail they gave to tell them apart: {hint}'}]
    usage = {'model': model, 'input_tokens': 0, 'output_tokens': 0, 'searches': 0}
    text = ''
    try:
        if client is None:
            client = anthropic.Anthropic()
        for _ in range(MAX_RESUMES + 1):
            with client.beta.messages.stream(messages=messages, **request) as stream:
                response = stream.get_final_message()
            usage['input_tokens'] += response.usage.input_tokens or 0
            usage['output_tokens'] += response.usage.output_tokens or 0
            server_tools = getattr(response.usage, 'server_tool_use', None)
            usage['searches'] += getattr(server_tools, 'web_search_requests', 0) or 0
            text += ''.join(block.text for block in response.content if block.type == 'text')
            if response.stop_reason != 'pause_turn':
                break
            # The server paused a long search turn: send it back unchanged to continue.
            messages.append({'role': 'assistant', 'content': response.content})
        else:
            raise SearchError('the search kept pausing and did not finish')
    except (anthropic.AnthropicError, TypeError) as exc:
        raise SearchError(explain(exc)) from None
    if response.stop_reason == 'refusal':
        raise SearchError('the model declined to run this search')
    if response.stop_reason == 'max_tokens':
        raise SearchError('the answer was cut off before the draft was complete')
    draft = tidy_draft(extract_json(text), name)
    draft['usage'] = usage
    return draft


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('name')
    parser.add_argument('--hint', required=True, help='one detail to tell them apart: school, city, job')
    parser.add_argument('--consented', action='store_true',
                        help='confirm the person named asked for this search')
    parser.add_argument('--model', default=MODEL)
    parser.add_argument('--json', action='store_true', help='print the draft as JSON')
    args = parser.parse_args()
    if not args.consented:
        parser.error('--consented is required: only search for someone who asked to be looked up')
    try:
        draft = draft_profile(args.name, args.hint, model=args.model)
    except SearchError as exc:
        raise SystemExit(f'Search failed: {exc}') from None
    print(cost_line(draft['usage']), file=sys.stderr)
    if args.json:
        print(json.dumps(draft, indent=2))
        return 0
    print(f"{draft['name']}  (sure it is the right person: {'yes' if draft['confident'] else 'NO'})")
    if draft['note']:
        print(f"  {draft['note']}")
    for number, fact in enumerate(draft['facts'], 1):
        print(f"{number:>3}. {fact['text']}\n      {fact['source']}")
    return 0


if __name__ == '__main__':
    sys.exit(main())

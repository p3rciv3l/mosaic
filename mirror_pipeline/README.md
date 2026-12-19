# Mirror pipeline

[Operator guide](../README.md) · [Offline preview](static/waterfall-preview.html)

## Code map

| Stage | Entry points |
| --- | --- |
| Mac launch, status and shutdown | Root `mosaic`, `mirror_terminal.py` |
| Wireless rehearsal | `mirror_ipad.py`, `static/pair.html`, `static/wireless.html`, root `index.html` and `ipad*.js` |
| Visit, consent, cancellation and local event stream | `mirror_reveal.py` |
| Frame reader, stability and selection | `mirror_capture.py`, `mirror_presence.py`, `mirror_live.py`, wireless `mirror_foreground.py` |
| Existing Chrome session | `mirror_playwright.py` → `SessionBrowser` |
| One-visit launchers | `mirror_desktop.py` → `PlaywrightBrowser` |
| Report download, verification and public sources | `read_report_link.js`, `mirror_download.py`, `reveal_sources.py` |
| Evidence ranking, return memory and Luna Fast jobs | `reveal_research.py`, `reveal_codex.py` |
| Participant display | `static/reveal.html` |

Use `--playwright` for browser searches. Bare `--live` can select the older
agent driver. Decline optional cookies. Stop on sign-in, new terms, verification,
ambiguous controls or an uncertain submission. Never replay a submitted photo.
Wireless visits allow up to four tries. After a confirmed miss or a retryable
pre-search failure, tracking continues for three seconds before selection
of a fresh frame can begin. Departure cancels a pending retry.

One qualifying source can reveal a name. Rank exact image credit first, then
distinct publisher domains, then a matching heading or Person record. Ties keep
the current name. A stronger candidate cancels old discovery, replaces the
lines and increments the display revision. A match can be wrong.

Eight Luna Fast slots are shared across extraction and discovery. Verified
passages trigger immediate follow-ups. When work runs out, one new topic starts
after 5 seconds, backing off to 60 seconds. Discovery errors suspend idle work
until new evidence arrives. Each selection allows 1,024 follow-up passages and
1,024 idle probes. Long visits consume account capacity. Use `--minutes N` for
a hard visit limit.

## Checks from this directory

```sh
uv run --locked --offline python -B -m unittest test_terminal test_ipad test_foreground test_live_feed test_presence test_visual_absence test_reveal test_session_browser test_return_visits test_candidate_ranking test_continuous_research test_research_latency
node --test test_ipad_ui.mjs test_reveal_ui.mjs test_choose_frame.mjs
uv run --locked --offline python -B benchmark_research.py
```

These use synthetic fixtures. Full Python discovery also launches disposable
Chrome profiles for browser tests. `benchmark_return_display.benchmark(context)`
uses a supplied visible Playwright context and one local tab.

## Separate utilities

The name-based station uses `mirror_queue.py --demo-only --watch incoming --priority-inbox priority-incoming`,
`mirror_display.py` and `mirror_station.py` in three terminals. It retains check-ins
by default. `--delete-on-leave` applies only to that station. The standalone
recorder `mirror_capture.py` writes bursts to `captures/`. `mirror_visit_cache.py`
stores return-ID records on disk. Neither archive is cleared by ending an
integrated visit. Avoid competing camera readers.

# Mirror pipeline

[Operator guide](../README.md) · [Offline preview](static/waterfall-preview.html)

## Code map

| Stage | Entry points |
| --- | --- |
| Mac launch, status and shutdown | Root `mosaic`, `mirror_terminal.py` |
| Wireless rehearsal | `mirror_ipad.py`, `static/pair.html`, `static/wireless.html`, root `index.html` and `ipad*.js` |
| Mac laptop preview | `mosaic local`, `mirror_ipad.py --mac`, loopback-only WebRTC signaling with the local web app |
| Visit, consent, cancellation and local event stream | `mirror_reveal.py` |
| Frame reader, stability and selection | `mirror_capture.py`, `mirror_presence.py`, `mirror_live.py`, wireless `mirror_foreground.py` |
| Existing Chrome session | `mirror_playwright.py` → `SessionBrowser` |
| Google Lens agent and standalone search | `mirror_lens.py`, `mosaic lens`, `mirror_playwright.py` → `search_lens` |
| Verified Chrome selections and 24-hour cleanup | `mirror_uploads.py`, `mosaic uploads` |
| One-visit launchers | `mirror_desktop.py` → `PlaywrightBrowser` |
| Report download, verification and public sources | `read_report_link.js`, `mirror_download.py`, `reveal_sources.py` |
| Evidence ranking, return memory and Luna Fast jobs | `reveal_research.py`, `reveal_codex.py` |
| Participant-approved details on the Mac | `mirror_parallel.py`, `mirror_ipad.py`, `static/wireless.html` |
| Participant display | `static/reveal.html` |

Use `--playwright` for browser searches. Bare `--live` can select the older
agent driver. Decline optional cookies. Stop on sign-in, new terms, verification,
ambiguous controls or an uncertain submission. Never replay a submitted photo.
Wireless visits allow up to four tries. After a confirmed miss or a retryable
pre-search failure, tracking continues for three seconds before selection
of a fresh frame can begin. Departure cancels a pending retry.
If Chrome disconnects, the next authorized attempt can reattach once
before selecting a file. Recheck consent and the fresh tab after attachment.
A failed reattachment requires a restart. Never replay a submitted search.

After Chrome accepts the file, `record_upload` verifies its SHA-256 against
the handoff digest. Live Mac launchers save the bytes in a private folder
outside the checkout. The user LaunchAgent `local.mosaic.expire-uploads`
runs macOS `find` at login and every minute, limited to Mosaic files in that
folder whose modification time is at least 24 hours old. The local dashboard
only reads its two-minute memory buffer. Rehearsals never enable the archive.

Mac and iPad live visits start an ephemeral Astra thread alongside the
Luna scouts. Its single `google_lens_search` call uses one eligible public
image URL from a verified report. The browser thread owns the extra tab
on the existing Chrome connection. Skip unsafe links, missing permission
and unverified reports. The Google page receives no local photo. Only a new
Lens result ID qualifies for reading links. Astra selects up to four indices
from the first 20 distinct eligible publisher links. Check those pages with
the same image and caption checks as the Luna scouts. A Google challenge
or browser failure pauses Lens until the session ends. Luna continues.

`mosaic lens` runs a standalone search on a pasted public image URL or a
selected report from Downloads. It also accepts an explicit report path
or image URL. It opens a separate Chrome connection and leaves the tab open.
The manual command does not touch a live visit or start the research pool.

Candidates from these live visits stay private until a separate text-only Astra job checks
the original pages. It sees supporting passages and captions without
vote counts or a preferred name. It must return a high-confidence name
and exact quote from a page that also supports that candidate locally.
Require a subject caption, a matching profile heading or Person record,
or corroboration across publishers. Withhold ambiguous and disputed
results. A failed review cannot unlock cached lines or discovery.
The older one-visit desktop launcher retains its original source ranking and revision behavior.
Matches can be wrong.

Eight Luna Fast slots are shared across extraction and discovery. Verified
passages trigger immediate follow-ups. When work runs out, one new topic starts
after 5 seconds, backing off to 60 seconds. Discovery errors suspend idle work
until new evidence arrives. Each selection allows 1,024 follow-up passages and
1,024 idle probes. Long visits consume account capacity. Use `--minutes N` for
a hard visit limit.

Participant page reads share the same worker limit. Each uses an ephemeral
Codex job with Parallel MCP's anonymous `web_fetch` tool. Only a matching full
page result can supply review choices. The local dashboard handles consent
and withdrawal. The iPad receives only selected lines. The built-in Luna
search jobs run unchanged.

## Checks from this directory

```sh
uv run --locked --offline python -B -m unittest test_lens test_astra test_mac test_uploads test_participant test_terminal test_ipad test_foreground test_live_feed test_presence test_visual_absence test_reveal test_session_browser test_return_visits test_candidate_ranking test_continuous_research test_research_latency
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

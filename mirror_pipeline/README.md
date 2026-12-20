# Mirror pipeline

[Operator guide](../README.md) · [Offline preview](static/waterfall-preview.html)

## Code map

| Stage | Entry points |
| --- | --- |
| Mac launch, status and shutdown | Root `mosaic`, `mirror_terminal.py` |
| Local search updates and rollback | `mirror_update.py`, [live updates](LIVE_UPDATES.md) |
| Wireless phone controls | `mirror_control.py`, `static/control.html`, Mac dashboard QR |
| Wireless rehearsal | `mirror_ipad.py`, `static/pair.html`, `static/wireless.html`, root `index.html` and `ipad*.js` |
| Mac laptop preview | `mosaic local`, `mirror_ipad.py --mac`, loopback-only WebRTC signaling with the local web app |
| Visit, consent, cancellation and local event stream | `mirror_reveal.py` |
| Frame reader, stability and selection | `mirror_capture.py`, `mirror_presence.py`, `mirror_live.py`, wireless `mirror_foreground.py` |
| Existing Chrome session | `mirror_playwright.py` → `SessionBrowser` |
| Google Lens agent and standalone search | `mirror_lens.py`, `mosaic lens`, `mirror_playwright.py` → `search_lens` |
| Verified Chrome selections and 24-hour cleanup | `mirror_uploads.py`, `mosaic uploads` |
| One-visit launchers | `mirror_desktop.py` → `PlaywrightBrowser` |
| Report download, verification and public sources | `read_report_link.js`, `mirror_download.py`, `reveal_sources.py` |
| Team selection, evidence ranking and research jobs | `mirror_agents.py`, `reveal_research.py`, `reveal_codex.py` |
| Participant-approved details on the Mac | `mirror_parallel.py`, `mirror_ipad.py`, `static/wireless.html` |
| Participant display | `static/reveal.html` |

Use `--playwright` for browser searches. Bare `--live` can select the older
agent driver. Decline optional cookies. Stop on sign-in, new terms, verification,
ambiguous controls or an uncertain submission. Never replay an uncertain search.
Wireless visits allow up to four tries. After a confirmed miss or a retryable
pre-search failure, tracking continues for three seconds before selection
of a fresh frame can begin. Live Mac and iPad visits clear after three
seconds without the tracked face or body. Departure cancels a pending retry.
Each new attempt can submit the new JPEG followed by earlier JPEGs from
the same tracked visit in one file selection. Single-file pickers receive
only the newest image. A tracking gap discards earlier photos and hints.
If a batch never reaches Start Search, use one fresh image per attempt until
Chrome reconnects. Only this picker setting carries over between visitors.
A final timeout preserves an earlier no-match outcome during continuous
tracking. Departure, reset or lost tracking discards that outcome.
If Chrome disconnects, each authorized attempt can reattach once
before selecting a file. Recheck consent and the fresh tab after attachment.
A 15-second connection timeout uses the existing pre-upload retry path.
Refusal stops reconnection. Never replay a submitted search.

Before upload, `verified_batch` checks each file against its handoff digest.
After Chrome accepts the selection, `record_upload` verifies the new photo.
Live Mac launchers save the new bytes in a private folder
outside the checkout. The user LaunchAgent `local.mosaic.expire-uploads`
runs macOS `find` at login and every minute, limited to Mosaic files in that
folder whose modification time is at least 24 hours old. The local dashboard
only reads its two-minute memory buffer. Rehearsals never enable the archive.

For live Mac and iPad visits, Playwright reads eligible public publisher links
in Best Matches while the report is pending. The same research pool merges
new and richer PDF sources. The reader verifies the report's source-first
index separately from its image-first gallery. An exact avatar can carry the
credit from its own author card if that card has a single image and one
explicit author link and the image occurs only once. A byline elsewhere on
the page cannot supply that credit. Paired links start publisher searches.
An ephemeral Astra Fast thread can call `google_lens_search` with one eligible public
image URL from a verified report. The browser thread owns the extra tab
on the existing Chrome connection. Skip unsafe links, missing permission
and unverified reports. The Google page receives no local photo. Only a new
Lens result ID qualifies for reading links. Astra selects up to four indices
from the first 20 distinct eligible publisher links. Check those pages with
the same image and caption checks as the publisher searches. A Google challenge
or browser failure pauses Lens until the session ends. Other research continues.

`mosaic lens` runs a standalone search on a pasted public image URL or a
selected report from Downloads. It also accepts an explicit report path
or image URL. It opens a separate Chrome connection and leaves the tab open.
The manual command does not touch a live visit or start the research pool.

Display and discovery start on the first high-confidence subject credit
with a verified quote, even if the credit is in the body of one article.
An ambiguous passage, conflicting image credit or byline alone is insufficient.
A separate text-only Astra Fast job starts with the first
publisher read. It sees passages and captions without vote counts or a
preferred name. A replacement needs a verified subject credit or corroboration
from independent publishers. An inconclusive review cannot clear the display. Neither the reviewer
nor Lens delays a retry once the report and primary checks have finished.
Both Luna and Astra request the priority service tier.
The older one-visit desktop launcher retains its original source ranking and revision behavior.
Matches can be wrong.

The default team shares eight Luna Fast slots across extraction and discovery.
The phone switch and `mosaic agents astra` save the choice in
`~/Library/Application Support/Mosaic/agents.txt`. The receiver reads it at
the first frame selection and pins it alongside the search build on retakes.
The Astra team shares 20 slots including Lens and review. Local HTTP fetching
and quote verification stay separate. Direct name reads, Lens and review
get priority over pending topic searches.

The Astra preset requests `gpt-6.3-astra`, `ultra` reasoning and `priority`
service. Codex handles Ultra as an orchestration setting. With nested agents
disabled, the local CLI can send `xhigh` on individual model requests.
Mosaic assigns the roles and controls the per-visit concurrency limit.

In Astra mode, discovery jobs can choose another specialty in `pass_to`.
Mosaic checks the source, quote and connection to the selected person before
forwarding the published finding. Each turn gets the role's inbox and up to
12 recent findings to avoid repeating work. A busy role collects messages for
one follow-up turn. Concurrent requests to verify the same URL share a fetch.
The reviewer never receives team messages.

The team can forward up to 20 leads for the current selection, with up to six
pending per specialty. A passage can trigger only one follow-up. Rejecting or
replacing a name, wiping the display or ending the visit cancels old work and
clears pending messages. The public display never waits for a reply.

Verified passages trigger immediate follow-ups. When work runs out, one new topic starts
after 5 seconds, backing off to 60 seconds. Discovery errors suspend idle work
until new evidence arrives. Each selection allows 1,024 follow-up passages and
1,024 idle probes. Long visits consume account capacity. Use `--minutes N` for
a hard visit limit.

Participant page reads share the same worker limit. Each uses an ephemeral
Codex job with Parallel MCP's anonymous `web_fetch` tool. Only a matching full
page result can supply review choices. The local dashboard handles consent
and withdrawal. The iPad receives only selected lines.

## Checks from this directory

```sh
uv run --locked --offline python -B -m unittest test_agents test_control test_early_search test_update test_lens test_astra test_mac test_uploads test_participant test_terminal test_ipad test_foreground test_live_feed test_presence test_visual_absence test_reveal test_session_browser test_return_visits test_candidate_ranking test_continuous_research test_research_latency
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

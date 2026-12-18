# Mosaic mirror

[Open Mosaic on the iPad](https://p3rciv3l.github.io/mosaic/) · [Preview without a camera](https://p3rciv3l.github.io/mosaic/mirror_pipeline/static/waterfall-preview.html)

Mosaic pairs an iPad front camera with a Mac over Wi-Fi. The iPad draws the
mirror while the Mac selects a steady frame. The wireless app only shows
fictional results. It does not run a face search, save photos or use the microphone.

## Rehearse wirelessly

1. Complete the Mac setup below once. Double-click **Start Wireless.command**
   and keep Terminal open. Allow local network access if prompted.
2. Scan the QR code with the iPad Camera and open it in Safari. You can also
   open the iPad link above and type the Mac's code. Codes expire in 15 minutes.
3. Tap **Start camera**, allow camera access, check framing, then tap **Connect**.
   A temporary tab exchanges encrypted connection details with the Mac and closes.
   Keep the mirror tab in the foreground. The screen stays black between visits.
4. Stand alone in view, hold still, then step away for 10 seconds. The fictional
   text should clear and a fresh arrival should trigger a new selection.
   Close the iPad tab or press Control-C in Terminal to stop. Reconnect with a fresh code.

GitHub Pages serves the app over HTTPS. The pairing key is in the URL fragment
and stays out of the request to GitHub. Media and mirror updates use a direct
WebRTC connection without a relay. Use a trusted network that allows traffic
between devices, including TCP 8879 for pairing and UDP for video. The devices
can be in different rooms. Guest and campus networks may isolate clients even
when both devices show the same Wi-Fi name. If needed, use a private Wi-Fi router.

For framing diagnostics run `uv run --locked python mirror_ipad.py --select-only --open`
from `mirror_pipeline/` instead of the launcher. [Engineering notes](mirror_pipeline/README.md)

## Set up the Mac

Install [uv](https://docs.astral.sh/uv/). Run commands from `mirror_pipeline/`.
Install dependencies with `uv sync --locked`.
If either detector is missing from `models/`, run
`uv run --locked python mirror_capture.py --download-model`.

## Rehearse locally

Confirm the camera number or stream first. A Meet tile needs a virtual camera
or a stream that OpenCV can read. Share only the mirror window with the iPad.
Screen sharing alone does not forward a participant's switch press.

| Test | Command |
| --- | --- |
| Fictional reveal, camera off | `uv run --locked --offline python mirror_reveal.py --open` |
| Camera selection diagnostics | `uv run --locked --offline python mirror_reveal.py --source 0 --select-only --open` |
| Real feed, fictional reveal | `uv run --locked --offline python mirror_reveal.py --source 0 --open` |

Replace `0` with the confirmed source. The diagnostics clear after 2.5 seconds.
The integrated reveal tolerates brief motion and clears after 10 continuous
seconds away. Multiple people, a large jump or a failed feed can interrupt sooner.
Detection cannot verify identity. Keep one person in view.

## Run approved visits

Confirm consent to capture, search, public display and redisplay within this
session. Use the signed-in, visible Chrome window with local debugging on
`127.0.0.1:9222` and a signed-in Codex CLI. Leave debugging enabled.

```sh
uv run --locked python mirror_reveal.py --live --playwright --source 0 --open
```

**This command enables real searches.** After a fresh selection, the labeled
Space switch authorizes one upload. For stills, replace `--source 0` with
`--stills first.jpg second.jpg`. Each still needs its own confirmation.
Escape ends the current visit. Ctrl+C stops the server and clears session memory.

A fresh supported full-name match restores saved findings together and starts
new research. Namesakes can retrieve each other's results. Use distinct names per
session. Up to 128 names' verified lines, quotes and URLs stay in memory.
Downloaded reports and external service records persist separately.

## One-visit launchers

These use a dedicated Playwright profile. **Sign in to Mirror.command** prepares
it. **Start Mirror.command** is for one prearranged participant. **Start Desktop
Test.command** is the owner's private self-test. Both start a real search on
the first steady selection within 60 seconds, without a switch. Each launch
has separate memory. Use the multi-visit command above for return testing.

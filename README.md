# Mosaic mirror

[Open Mosaic on the iPad](https://p3rciv3l.github.io/mosaic/) · [Preview without a camera](https://p3rciv3l.github.io/mosaic/mirror_pipeline/static/waterfall-preview.html)

Mosaic pairs an iPad front camera with a Mac over Wi-Fi. The iPad draws the
mirror while the Mac selects a steady frame. No microphone is used.

| Mac launcher | What happens after full screen starts |
| --- | --- |
| **Start Wireless.command** | Local rehearsal with fictional results. No photo upload or saved captures. |
| **Start Wireless Live.command** | Staffed installation. A steady foreground face starts one automatic PimEyes search for that visit, followed by public research. |
| **Start Wireless Live Preview.command** | The same real searches with a mirrored camera preview on the iPad only. Tap **Hide camera** or **Show camera** to toggle the preview. |

## Rehearse wirelessly

1. Complete the Mac setup below once. Double-click **Start Wireless.command**
   and keep Terminal open. Allow local network access if prompted.
2. Scan the QR code with the iPad Camera and open it in Safari. You can also
   open the iPad link above and type the Mac's code. Codes expire in 15 minutes.
3. Tap **Start camera**, allow camera access, check framing, then tap **Connect**.
   A temporary tab exchanges encrypted connection details with the Mac and closes.
   Tap **Enter full screen**. Keep the mirror tab in the foreground. The screen
   stays black between visits. iPadOS can still show its camera privacy indicator.
4. Center your face and hold still. Other people can stay in the background.
   Move away for 10 seconds. The fictional text should clear and a fresh
   foreground arrival should trigger a new selection.
   Close the iPad tab or press Control-C in Terminal to stop. Reconnect with a fresh code.

GitHub Pages serves the app over HTTPS. The pairing key is in the URL fragment
and stays out of the request to GitHub. Media and mirror updates use a direct
WebRTC connection without a relay. Use a trusted network that allows traffic
between devices, including TCP 8879 for pairing and UDP for video. The devices
can be in different rooms. Guest and campus networks may isolate clients even
when both devices show the same Wi-Fi name. If needed, use a private Wi-Fi router.

For framing diagnostics run `uv run --locked python mirror_ipad.py --select-only --open`
from `mirror_pipeline/` instead of the launcher. [Engineering notes](mirror_pipeline/README.md)

## Run live wireless visits

**Obtain verbal consent before anyone enters camera view.** Explain that the
system sends their selected photo to PimEyes, researches public sources and
displays the name and findings, including on return during this session.
Matches can be wrong. Reports and external service records can persist.
The software cannot check consent or distinguish namesakes.

1. Stop any rehearsal. Keep regular visible Chrome signed into PimEyes with
   remote debugging enabled on port 9222. Sign in to the Codex CLI.
2. Open **Start Wireless Live.command**. Allow Chrome's connection prompt if
   shown. Keep the dedicated search tab untouched. Scan the new QR from the
   **Live visits** window. The Mac shows elapsed seconds from the first steady
   frame through photo selection, search start, results and report verification.
3. In Safari tap **Start camera**, **Connect**, then **Start live · full screen**.
   This arms the whole session. Keep the setup operator out of view. There is no
   per-person button. Every fresh steady foreground arrival can start a real
   search and consume account capacity.
4. The participant faces the iPad and stays through the reveal. Background people
   can remain. Mosaic weighs face size, position and pose. If two faces compete,
   one can move closer. The Mac requests a camera-resolution still over the
   paired connection and checks the face position and sharpness before upload.
   The selected crop excludes other detected faces.
   After selection, MediaPipe tracks the participant’s body and face. A head
   turn, fidget or second face does not start another search. The visit clears
   after both the tracked body and face have been missing for 10 continuous
   seconds. Tracking uses geometry and can confuse people who trade places or
   overlap. A blocked request is never replayed within the same visit.
5. If the Mac shows **Photo too blurry**, improve the light or move closer.
   Click **Retry with a fresh photo** on the Mac and stay in view. Mosaic
   waits for the tracked face to steady again. This option
   requires an explicit quality rejection before a standard search started.
   Submitted searches, no matches and uncertain outcomes cannot be retried.
   If the picker fails to open within 6 seconds, no photo is selected.
   If **Start Search** stays unavailable for 15 seconds after photo selection,
   the Mac shows **Search didn’t start** and stops that attempt.
6. Leaving full screen keeps the mirror and searches active. Tap **Resume full
   screen** or **Disconnect**. You can also close the iPad tab or press
   Control-C in Terminal to end the session. Restart
   the launcher for a new live pairing. Keep Chrome debugging enabled.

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

## Run local-camera visits with a switch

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

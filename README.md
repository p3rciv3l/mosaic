# Mosaic mirror

[Open Mosaic on the iPad](https://p3rciv3l.github.io/mosaic/) · [Preview without a camera](https://p3rciv3l.github.io/mosaic/mirror_pipeline/static/waterfall-preview.html)

Mosaic pairs an iPad front camera with a Mac over Wi-Fi. The iPad draws the
mirror while the Mac selects a steady frame. No microphone is used.

## One-command startup

Run **`mosaic`** in Terminal on the configured Mac. Allow the connection in
regular Chrome if prompted. Get verbal consent before anyone enters view.
Scan the QR on the iPad, allow camera access if asked, then tap **Start live**.
The preview stays on the iPad until that tap. Mosaic connects and requests
full screen. If Safari shows **Full screen**, tap it to hide the controls.
Once the iPad display is ready, Mosaic waits 10 seconds before looking for
a steady face. Setup frames are discarded. Tracking works with the toolbar
visible. Each visit can send up to two fresh photos to PimEyes.

For a Home Screen launch, open [Mosaic](https://p3rciv3l.github.io/mosaic/?v=17)
in iPad Safari, choose **Share → Add to Home Screen**, and leave **Open as Web App**
on if offered. Launch the Mosaic icon and enter the current code from the Mac.
Tap **Start camera** and **Connect**. If Safari shows a pairing reply, copy it,
return to Mosaic and paste it into the reply field. Tap **Start live**.
This avoids Safari’s fullscreen exit button. iPadOS controls the status bar and
camera indicator. Scanning with the Camera app still opens the Safari flow.

Keep Terminal open. It shows pairing, video health, visit and attempt numbers,
search and PDF timings, research activity, display confirmations and departure.
The first image and source pair in a verified report starts up to eight Luna
workers while the Mac reads the original pages. They look for other pages from
the same publisher. The Mac checks the image links locally and retries transient
page failures twice. A supported name starts research into public work.
Closing the iPad tab ends that visit. Leave the Mac running
and scan its new QR code to reconnect with the same Chrome attachment.
Use Ctrl+C in the original Terminal or `mosaic stop` to end the session.

In either live mode, open **Recent uploads** on the [Mac dashboard](http://127.0.0.1:8879/)
to inspect the exact JPEGs selected in Chrome. Click **Refresh** to see later
attempts. Each photo expires two minutes after selection, including no-match
attempts. The review copies stay in Mac memory across iPad reconnects and are
cleared on shutdown. The panel closes when you switch tabs. This timer applies
only to local review copies. PimEyes controls its own retention.

| Command | Use |
| --- | --- |
| `mosaic` | Live installation with the camera preview and test messages hidden |
| `mosaic preview` | Same live pipeline with the mirrored front camera, countdowns and status visible on the iPad |
| `mosaic --rehearse` | Local rehearsal with fictional results |
| `mosaic status` | Check the current session from another Terminal window |
| `mosaic stop` | Disconnect the iPad and stop the current receiver |
| `mosaic check` | Check setup and test the research scheduler locally without uploading a photo |

Running the same command again opens the current dashboard and follows its
progress. Stop the receiver before changing modes. The alias `mosaic --preview`
also works.

| Mac launcher | What happens after full screen starts |
| --- | --- |
| **Start Wireless.command** | Local rehearsal with fictional results. No photo upload or saved captures. |
| **Start Wireless Live.command** | Staffed installation. A steady face starts a search. One retry uses a fresh photo. |
| **Start Wireless Live Preview.command** | The same real searches with a mirrored camera preview, attempt count and departure countdown on the iPad. Tap **Hide camera** or **Show camera** to toggle the preview. |

## Rehearse wirelessly

1. Complete the Mac setup below once. Double-click **Start Wireless.command**
   and keep Terminal open. Allow local network access if prompted.
2. Scan the QR code with the iPad Camera and open it in Safari. You can also
   open the iPad link above and type the Mac's code. Codes expire in 15 minutes.
3. Allow camera access if asked, check framing, then tap **Start rehearsal**.
   A temporary tab exchanges encrypted connection details with the Mac and closes.
   If you typed a code manually, tap **Start camera**, **Connect**, then **Enter
   full screen**. Keep Safari in the foreground. The screen stays black between
   visits. iPadOS can still show its camera privacy indicator.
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
system can send up to two photos per visit to PimEyes, research public sources and
display the name and findings, including on return during this session.
Explain that the operator can review each upload on the Mac for two minutes.
Matches can be wrong. Reports and external service records can persist.
The software cannot check consent or distinguish namesakes.

1. Stop any rehearsal. Keep regular visible Chrome signed into PimEyes with
   remote debugging enabled on port 9222. Sign in to the Codex CLI.
2. Open **Start Wireless Live.command**. Allow Chrome's connection prompt if
   shown. Keep the dedicated search tab untouched. Scan the new QR from the
   **Live visits** window. The Mac shows elapsed seconds from the first steady
   frame through photo selection, search start, results and report verification.
3. Tap **Start live** on the iPad. For manual codes, tap **Start camera**,
   **Connect**, then **Start live · full screen**. Either path arms the whole
   session after a single 10-second countdown. There is no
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
5. When PimEyes reports no match or rejects a blurry photo, Mosaic waits
   five seconds before looking for a fresh steady photo of the same visitor. It also
   retries if the picker never opens or the search button never becomes ready.
   It stops after two total attempts, on departure, or when a submission is
   uncertain. Verification, new terms, sign-in and report errors stop the run.
   Both live modes show “You are hard to find.” in red for 20 seconds
   only after a final no-match or photo-quality rejection. A fresh arrival
   after the previous face and torso have been gone for 0.6 seconds interrupts
   this message and starts a new visit. Browser and connection errors do not
   trigger it. The iPad shows “Result found.” while the Mac checks the image
   link. When the page contains that image, the iPad shows “Image found.” and
   the public page title if available. A supported name replaces the source.
   The Mac shows each attempt. In preview mode the iPad also shows the reason,
   a 10-second walk-away countdown, and the start of the next visit.
6. Leaving full screen keeps the mirror active. Keep Safari in the foreground.
   A stalled feed or missed check-ins pause new captures. Mosaic allows up to
   30 seconds for either to recover while the channel stays open. Closing the
   tab, switching apps, tapping **Disconnect** or losing the connection ends
   that pairing. The Mac shows the reason and a fresh QR code.
7. Leave Terminal and regular Chrome open with debugging enabled. Reconnecting
   the iPad keeps the approved Chrome connection and in-memory findings.
   A fresh supported full-name match can restore findings, logged as `CACHE`.
   Namesakes can share results. Stopping Mosaic clears session memory.
   Restarting Mosaic or Chrome can require another approval.

## Set up the Mac

Install [uv](https://docs.astral.sh/uv/), regular Google Chrome and the Codex CLI.
Run `codex login`, sign in to PimEyes and enable Chrome debugging on port 9222.
From the repository root run `./mosaic check` or `./mosaic`. Dependencies are
installed from the lockfile and missing detector models are downloaded and
verified at startup. To run from any directory, add a link on your PATH once
with `mkdir -p ~/.local/bin && ln -s "$PWD/mosaic" ~/.local/bin/mosaic`.
Keep the folder in place after linking. The standalone Python commands below
run from `mirror_pipeline/`.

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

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
visible. Each visit can capture up to four photos for PimEyes. Retries include
earlier photos while multi-photo searches work and tracking stays continuous.

For a Home Screen launch, open [Mosaic](https://p3rciv3l.github.io/mosaic/?v=19)
in iPad Safari, choose **Share → Add to Home Screen**, and leave **Open as Web App**
on if offered. Launch the Mosaic icon and enter the current code from the Mac.
Tap **Start camera** and **Connect**. If Safari shows a pairing reply, copy it,
return to Mosaic and paste it into the reply field. Tap **Start live**.
This avoids Safari’s fullscreen exit button. iPadOS controls the status bar and
camera indicator. Scanning with the Camera app still opens the Safari flow.

Keep Terminal open. It shows pairing, video health, visit and attempt numbers,
search and PDF timings, research activity, display confirmations and departure.
The Mac checks public publisher links as soon as they appear in Best Matches
and adds any new sources from the verified PDF. When an image and source
are paired, the selected team looks for other pages from the
same publisher. The Mac retries transient page failures twice.
In live iPad and Mac modes, Astra Fast can also start a Google Lens search
after report verification. Playwright opens a temporary Google Images tab
on the existing regular Chrome connection and submits the first eligible
public HTTPS image link in that report once. The camera photo, full frame
and PDF stay out of Lens.
There is no Google search when PimEyes returns no report or no eligible image.
If Google requests verification, Mosaic leaves the tab open for the operator.
A challenge or browser failure pauses Lens for this session. Other research continues.

The Lens agent selects up to four additional publisher pages. The Mac requires
the exact report image URL and a credit on the page. Copies hosted under a
different URL can be missed. The first supported name can appear immediately.
Astra Fast independently checks publisher text and captions in the background.
It can correct the name later when the evidence supports someone else. An
inconclusive review leaves the display alone. Mistakes are possible. Mosaic
does not infer race or gender from appearance or names.
Closing the iPad tab ends that visit. Leave the Mac running
and scan its new QR code to reconnect with the same Chrome attachment.
Use Ctrl+C in the original Terminal or `mosaic stop` to end the session.

Run **`mosaic uploads`** to open the last 24 hours of photos in Finder, even
after shutdown. Press Space to preview a file. Mosaic saves the exact JPEG or
PNG accepted by Chrome in live Playwright sessions, including retries and
no matches. A saved file confirms selection, not a completed search. The
[Mac dashboard](http://127.0.0.1:8879/) shows the last two minutes of wireless
selections under **Recent uploads**. This in-memory view clears on shutdown.

The private folder is `~/Library/Application Support/Mosaic/Uploads/`.
Time Machine excludes it. A Mac login job removes expired copies every minute
while awake and signed in, and catches up on login or when you open the folder
with `mosaic uploads`. Originals, downloaded reports and PimEyes records are
separate. Keep the folder and filenames unchanged for automatic cleanup.

| Command | Use |
| --- | --- |
| `mosaic` | Live installation with the camera preview and test messages hidden |
| `mosaic preview` | Same live pipeline with the mirrored front camera, countdowns and status visible on the iPad |
| `mosaic local` | Live camera, preview and results on this Mac, with the same search and review pipeline |
| `mosaic local demo` | Mac camera with fictional results and no photo uploads |
| `mosaic local status` | Show the Mac preview's latest progress |
| `mosaic local stop` | Stop only the Mac preview |
| `mosaic lens` | Paste a public image link or choose a saved report and search once in regular Chrome |
| `mosaic --rehearse` | Local rehearsal with fictional results |
| `mosaic status` | Check the current session from another Terminal window |
| `mosaic agents` | Show the saved team for the next visitor |
| `mosaic agents astra` | Switch to 20 Astra Ultra + Fast specialists |
| `mosaic agents standard` | Restore eight Luna Fast workers with separate Astra review and Lens |
| `mosaic update` | Test and apply local search changes for the next visitor without disconnecting the iPad |
| `mosaic rollback` | Restore the previous search build for future visitors during this session |
| `mosaic uploads` | Review the last 24 hours of Chrome selections in Finder |
| `mosaic stop` | Disconnect the iPad and stop the current receiver |
| `mosaic check` | Check setup and test the research scheduler locally without uploading a photo |

Running the same command again opens the current dashboard and follows its
progress. Stop the receiver before changing modes. The alias `mosaic --preview`
also works.

## Choosing the research team

Use the **Astra Ultra + Fast** switch on the phone or run `mosaic agents astra`
on the Mac. The setting survives restarts and applies to the next visitor in
`mosaic`, `mosaic preview` and `mosaic local`. An ongoing visit keeps its team
through every retry. Turn it off or run `mosaic agents standard` to go back.
The standard team is the default.

The Astra team shares up to 20 simultaneous jobs across publisher searches,
direct reads, Lens, attribution checks and follow-ups. Once a name has
support, specialists cover different kinds of work, including software,
exhibitions, publications and film credits. Each specialist can send another
specialist a verified lead. For example, Film can send Awards a festival
screening to check against prize records. Watch for **SWARM** lines in the
receiver's Terminal. They show which roles exchanged leads, without naming
the visitor. The attribution reviewer works independently.

Ultra reasoning and Fast priority can use significantly
more of your plan. More agents do not guarantee a faster or better match.

## Phone control

Open the [phone QR code](http://127.0.0.1:8879/control-qr) on the Mac or
expand **Phone control** on the [Mac dashboard](http://127.0.0.1:8879/).
Scan it with your phone. Keep the QR private. Anyone
with it can operate the display for the rest of this receiver session.
Use trusted Wi-Fi because these controls use local HTTP. The phone reconnects
when you return to the page. After a Mac receiver restart, scan a new code.

The phone shows its connection to the Mac, the iPad feed and search progress
separately. The Mac dashboard also shows the frame rate. If the Chrome search
tab closes before photo selection, Mosaic opens a fresh tab once on the same
connection. It never repeats an upload to recover a closed tab.

- **Correct** locks the displayed name for this visitor.
- **Incorrect** keeps the display in place while the team checks other subjects.
- **Search hint** guides the team's searches with a short public clue approved
  by the visitor. It stays off the iPad and out of the source reader's prompt.
- **Wipe & restart** clears the display and starts a fresh search without
  re-pairing. It does not delete archived photos or external service records.

## Updating during a session

Run `mosaic update` from another Terminal after saving local search changes.
The current visitor keeps the same build through all retries. The next
visitor gets the checked update. A receiver started before this feature
needs one restart and pairing. Camera, connection and browser asset changes
still require a restart or page reload. See [live updates](mirror_pipeline/LIVE_UPDATES.md).

## Search one image with Google Lens

Run **`mosaic lens`** in Terminal. Paste a public HTTPS image link or enter
the number of a report from Downloads. Reports from both receivers appear
by time, newest first. If there are several eligible images, choose one
by number in report order. Press Enter without a selection to cancel.
You can also run `mosaic lens path/to/report.pdf`.

Use only images approved for Google Lens. This command opens a separate
connection to regular Chrome and may ask you to click **Allow**. It leaves
the Google results or verification prompt open. It starts no camera, creates
no PimEyes search and sends no results to the display.

| Mac launcher | What happens after full screen starts |
| --- | --- |
| **Start Wireless.command** | Local rehearsal with fictional results. No photo upload or saved captures. |
| **Start Wireless Live.command** | Staffed installation. A steady face starts a search. Up to three retries use fresh photos. |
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
system can take up to four photos per visit and send earlier photos again on
each PimEyes retry. It can send one public report image link per verified report
to Google Lens, research public sources with operator hints and display the name
and findings, including on return during this session.
Include 24 hours of photo storage on this Mac for operator review, even when
there is no match. Older iPad pages show a correction during pairing. Tap
**Continue pairing** after reading it.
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
   after both the tracked body and face have been missing for three continuous
   seconds. Tracking uses geometry and can confuse people who trade places or
   overlap. A blocked request is never replayed within the same visit.
5. Mosaic tries up to four times per person. After a no-match, rejected photo,
   picker or start timeout, or a finished report with no verified name, it
   waits three seconds for the person to move, then looks for a fresh steady photo.
   Each search uses the latest photo first. The third try can include three
   photos in one submission. A single-file picker uses only the latest photo.
   If a multi-photo selection times out before Start Search, Mosaic uses one
   fresh photo per try until Chrome reconnects. The timeout counts toward the four tries.
   A long video gap drops earlier photos and hints from subsequent tries.
   A source URL or image alone does not end the search. A supported name stops
   retries and public findings can continue to appear. Departure cancels
   pending retries. An uncertain submission, sign-in prompt, terms change or
   verification challenge stops automatic submission.
   If the connection to Chrome has dropped before a new upload, Mosaic tries
   to reconnect once per fresh attempt. Click **Allow** on the Mac within
   15 seconds if prompted. A timeout before upload permits a fresh attempt.
   If Chrome explicitly refuses the connection, restart Mosaic when idle.
   After four unsuccessful tries the iPad shows “You are hard to find.” in red
   until the next person arrives. A final timeout preserves that outcome if
   an earlier check completed without a match during continuous tracking.
   If no check completed and the final attempt fails technically, only the
   operator sees the error. After a failed match, a new arrival can start once
   the previous face and torso have both been gone for 0.6 seconds.
   Preview mode shows the current try, the reason for a retry, the countdown
   to the next photo and departure.
6. Leaving full screen keeps the mirror active. Keep Safari in the foreground.
   A stalled feed or missed check-ins pause new captures. Mosaic allows up to
   30 seconds for either to recover while the channel stays open. Closing the
   tab, switching apps, tapping **Disconnect** or losing the connection ends
   that pairing. The Mac shows the reason and a fresh QR code.
7. Keep the Mac lid open and leave Terminal and regular Chrome open with
   debugging enabled. Sleep can disconnect Chrome even when iPad video resumes.
   Mosaic can bring its own search tab forward when it needs the picker. Reconnecting
   the iPad keeps the approved Chrome connection and in-memory findings.
   A fresh supported full-name match can restore findings, logged as `CACHE`.
   Namesakes can share results. Stopping Mosaic clears session memory.
   Restarting Mosaic or Chrome can require another approval.

## Optional participant details

During a wireless live visit, wait for the name on the iPad. On the Mac, open
**Optional participant details** and let the participant supply their own
public HTTPS page. It can include either or both of these plain-text lines,
each in a separate paragraph.

```text
Mosaic location: North Bay, ON

Mosaic family: Sister J., Father T.
```

The participant approves sending the page to Codex and Parallel, checks the
name on the mirror, and selects each line to show. Use a city or area and
family roles with optional initials. No home address or relative lookup runs.
**Remove from mirror** withdraws the lines. A changed match or the end of
the visit clears them. They stay out of return memory and follow-up research.

This uses the Mac's Codex login and Parallel's free, rate-limited page fetch.
No Parallel key is needed. Both providers can receive the URL and page contents.
Use only a page already intended for public viewing. Staff must check consent
and page ownership. Mosaic cannot verify either.

## Set up the Mac

Install [uv](https://docs.astral.sh/uv/), regular Google Chrome and the Codex CLI.
Run `codex login`, sign in to PimEyes and enable Chrome debugging on port 9222.
From the repository root run `./mosaic check` or `./mosaic`. Dependencies are
installed from the lockfile and missing detector models are downloaded and
verified at startup. To run from any directory, add a link on your PATH once
with `mkdir -p ~/.local/bin && ln -s "$PWD/mosaic" ~/.local/bin/mosaic`.
Keep the folder in place after linking. The standalone Python commands below
run from `mirror_pipeline/`.

## Test live on this Mac

Run **`mosaic local`**. In the [local Chrome window](http://127.0.0.1:8880/)
click **Start camera**, check the framing, then **Start live**. Allow camera
access and Chrome debugging if prompted. Keep the preview visible. No QR code
or iPad is needed. The camera preview and display use the files in this checkout.
The Mac listens only on loopback port 8880, separately from the wireless receiver
on port 8879. If both are armed, both can start real searches.

Local refers to the camera and display. Live searches still use PimEyes, public
report image links with Google Lens, and online research. Obtain the same verbal
consent as for wireless live visits, including 24-hour local photo review.
After the 10-second setup countdown, a visitor can trigger four searches with
three seconds between failed tries. **Disconnect** releases the camera.
Use `mosaic local stop` to shut down the Mac preview.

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

Confirm consent to capture, search, 24-hour local photo review, public display
and redisplay within this session. Use the signed-in, visible Chrome window with local debugging on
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
Test.command** is the owner's private self-test. Confirm consent for 24-hour
local photo review before launch. Both start a real search on
the first steady selection within 60 seconds, without a switch. Each launch
has separate memory. Use the multi-visit command above for return testing.

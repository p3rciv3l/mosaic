# Update the search while the iPad stays connected

Start Mosaic as usual with `mosaic` or `mosaic preview`. A receiver started before live updates were installed needs one restart and pairing to enable them.

Keep the receiver running. Save the search changes in your trusted local checkout on the Mac. In a second Terminal window, run `mosaic update`. No GitHub push or iPad action is needed. The command runs offline search tests, checks the files, and prints a short build ID. A failed check leaves the running build in place.

The next visitor gets the new build. Anyone already on screen keeps the original build through every retry. The WebRTC connection, camera and Chrome session stay open.

Run `mosaic rollback` to switch future visitors back to the previous build. Mosaic keeps one previous build in memory for this session. Rollback leaves the files on disk alone. Restore the desired source on disk before restarting.

For a live Mac camera preview, use `mosaic local update` and `mosaic local rollback`. Fictional rehearsals have no live search to update.

## What can change during a session

- Research, model calls, source reading and Lens helpers in `reveal_research.py`, `reveal_codex.py`, `reveal_sources.py` and `mirror_lens.py`
- Per-search Playwright functions, pre-upload Chrome reconnection and the report reader in `read_report_link.js`

Receivers that already support updates route each new attempt through its visit's
version of the pre-upload checks. This lets an existing session recover from a
timed-out Chrome approval on the next new visit. A build without that feature
keeps its previous behavior, including after rollback. The Chrome worker thread,
used attempt IDs and upload consent remain with the receiver. Open the Mac lid
and approve Chrome on the Mac when prompted.

Keep the existing interfaces to the receiver and its session history intact. The running Chrome session manager and launch settings stay as they were at startup. Changes to the receiver, camera tracking, session management, dependencies or startup options require a restart. Browser pages and scripts need a page reload to change. The command does not check for changes to every file outside the list above.

The command sends only a file digest or rollback instruction to the Mac's loopback address. Mosaic loads Python from the Mac's local checkout. Review changes before running the command. It does not fetch or deploy code from GitHub.

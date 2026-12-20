"""Operator event stream. Only anonymous counters and stage labels are printed."""

import argparse
import json
import time
from urllib.request import urlopen

from mirror_agents import ASTRA, LABELS

STAGES = {
    'mac_ready': 'Mac preview ready. Click Start camera in the Mosaic window.',
    'waiting': 'Scan the QR in Safari on the iPad.',
    'Connecting': 'Pairing the iPad over Wi-Fi.',
    'paired': 'Video connected. Waiting for the iPad display to start.',
    'starting': 'Setup countdown. Photo selection is paused.',
    'stalled': 'Waiting for video or iPad check-ins to resume. Timeout after 30 s.',
    'opening': 'Loading face and body trackers.',
    'position': 'Ready for the next visitor.',
    'face_camera': 'Waiting for a clear, front-facing view.',
    'multiple': 'Two faces compete. Move the intended visitor closer.',
    'low_resolution': 'Waiting for more detail. Improve the light or move closer.',
    'steady': 'Face detected. Checking stability.',
    'capturing': 'Checking the full-resolution photo.',
    'intake': 'Preparing the selected photo.',
    'browser': 'Preparing Chrome.',
    'opening_picker': 'Waiting for the upload picker.',
    'uploaded': 'Photo selected. Waiting for Start Search.',
    'searching': 'Waiting for search results.',
    'results': 'Results page loaded. Checking report availability.',
    'report_pending': 'Waiting for PimEyes to generate the PDF.',
    'reading': 'Reading public source links from the verified PDF.',
    'research': 'Checking public sources and supporting evidence.',
    'unresolved': 'No verified information about the visitor.',
    'exhausted': 'All four tries finished. Message stays up until the next visitor.',
    'sending': 'Sending the result. Waiting for the iPad to confirm display.',
    'revealed': 'iPad confirmed the name is on screen.',
    'retrying': 'Giving the visitor time to move.',
    'recapturing': 'Waiting for a new steady photo of the same visitor.',
    'no_match': 'No usable match.',
    'poor_quality': 'Photo rejected for quality.',
    'picker_timeout': 'Chrome did not open the picker.',
    'start_timeout': 'Start Search never became available.',
    'blocked': 'Attempt stopped. See the browser error above. No automatic retry.',
    'wait_clear': 'Waiting for departure.',
    'not_shown': 'Visit ended without a display confirmation.',
    'complete': 'Source checks ended without a supported name. Nothing to display.',
    'Fictional reveal': 'Local rehearsal displayed.',
}
TERMINAL = {'no_match', 'poor_quality', 'picker_timeout', 'start_timeout'}
GUIDANCE = {'steady', 'position', 'multiple', 'face_camera', 'low_resolution'}
MILESTONES = {
    'selected': 'Frame selected',
    'fileSelected': 'Photo selected in Chrome',
    'searchStarted': 'Search started',
    'resultsVisible': 'Results visible',
    'publicLinks': 'Visible source links sent to research',
    'reportRequested': 'PDF requested',
    'pdfVerified': 'PDF verified',
    'report': 'Report parsed',
    'firstScout': 'Luna source search started',
    'firstSource': 'First source read',
    'lensStarted': 'Astra Lens session started',
    'lensFinished': 'Astra Lens session finished',
    'astraStarted': 'Astra checking publisher credits',
    'astraReviewed': 'Astra review finished',
    'astraApproved': 'Astra and publisher evidence agree',
    'astraFailed': 'Attribution check unavailable. Other research continues',
    'astraUnresolved': 'No supported correction from Astra',
    'firstDiscovery': 'Parallel discovery started',
    'firstFactPainted': 'First finding displayed on iPad',
}


def log(label, text):
    print(f'{time.strftime("%H:%M:%S")}  {label:<10}  {text}', flush=True)


class Console:
    def __init__(self):
        self.stage = self.visit = self.research = None
        self.source_status = None
        self.last_video = self.last_hint = None
        self.last_count = self.countdown = 0
        self.remaining = self.restored = 0
        self.reported = set()

    def update(self, state, now):
        stage = state.get('status', 'waiting')
        timings = state.get('timings', {})
        if stage == 'searching' and 'resultsVisible' in timings:
            stage = 'results'
        if stage in ('waiting', 'mac_ready') and self.stage != stage:
            self.visit = self.last_hint = None
            self.restored = self.countdown = 0
            if state.get('nextMode') in LABELS:
                log('RESEARCH', 'Next visitor · ' + LABELS[state['nextMode']])
            if state.get('disconnected'):
                log('SESSION', state['disconnected'])
        visit = state.get('visits', 0)
        attempt = state.get('attempt', 1)
        key = (visit, attempt)
        if visit and key != self.visit and stage not in GUIDANCE:
            self.visit = key
            self.research = self.stage = None
            self.source_status = None
            self.restored = 0
            self.reported.clear()
            log('VISIT', f'{visit}  ·  attempt {attempt} of {state["limit"]}')
            if state.get('agentMode') in LABELS:
                log('RESEARCH', LABELS[state['agentMode']])
        # Very short stages may finish between polls. Keep their elapsed times
        # available both here and when an operator joins via mosaic status.
        if visit and key == self.visit:
            for field, label in MILESTONES.items():
                if field in timings and field not in self.reported:
                    self.reported.add(field)
                    if field == 'firstScout' and state.get('agentMode') == ASTRA:
                        label = 'Astra source search started'
                    log('TIMING', f'{label} at +{timings[field]:.2f} s.')
        if stage != self.stage and (stage not in GUIDANCE or self.last_hint is None or now-self.last_hint >= 1):
            self.stage = stage
            if stage in GUIDANCE:
                self.last_hint = now
            cause = STAGES.get(state.get('retryReason'), '')
            detail = STAGES.get(stage, stage.replace('_', ' ').capitalize())
            if stage in TERMINAL and attempt == state.get('limit'):
                detail += ' Retry limit reached. Waiting for departure.'
            if stage == 'revealed' and state.get('painted') is not None:
                detail += f' +{state["painted"]/1000:.2f} s from the steady frame.'
            log('STAGE', (cause + ' ' + detail).strip())

        remaining = state.get('remaining', 0)
        if remaining and remaining != self.remaining:
            action = 'Next photo' if stage == 'retrying' else 'Tracking starts'
            log('COUNTDOWN', f'{action} in {remaining} s.')
        self.remaining = remaining
        restored = state.get('restored', 0)
        if restored and restored != self.restored:
            log('CACHE', f'Restored {restored} saved finding(s) after a fresh name match.')
            self.restored = restored

        empty = int(state.get('empty', 0))
        tracking = state.get('tracking')
        if empty != self.countdown:
            self.countdown = empty
            if empty:
                log('DEPARTURE', f'Out of view {empty} / {state["clearAfter"]:g} s.')
            elif tracking in ('body', 'face'):
                log('RETURN', 'Visitor back in view. Keeping this visit.')
            else:
                log('CLEARED', 'Previous visit cleared. Ready for a fresh visitor.')
        if state.get('research') is not None:
            stats = state['research']
            source = stats.get('sourceRetries', 0), stats.get('sourceIssue', '')
            if source[1] and self.source_status != source:
                self.source_status = source
                log('SOURCE', f'Last issue · {source[1]}  ·  page retries {source[0]}')
            summary = (state['activeWorkers'], stats['jobs'], stats['lines'], stats['peak'],
                       stats['errors'], stats.get('workerErrors', 0))
            if summary != self.research:
                previous_errors = self.research[-1] if self.research else 0
                self.research = summary
                active, jobs, lines, peak, errors, worker_errors = summary
                log('RESEARCH', f'{active}/{state["workers"]} workers active  ·  peak {peak}  ·  '
                                f'jobs outstanding {jobs}  ·  lines displayed {lines}  ·  '
                                f'source errors {errors-worker_errors}  ·  worker errors {worker_errors}')
                if worker_errors and not previous_errors:
                    log('CHECK', 'A research worker failed. Check Codex login, model access and usage limits.')
        if not state.get('size'):
            self.last_video = None
            return
        if self.last_video is None or now-self.last_video >= 10:
            count = state['count']
            fps = '' if self.last_video is None else f'  ·  {(count-self.last_count)/(now-self.last_video):.1f} fps'
            self.last_video, self.last_count = now, count
            elapsed = f' +{state["elapsed"]:.1f} s' if 'elapsed' in state else ''
            log('VIDEO', f'{state["size"]}{fps}  ·  {count} frames  ·  {state.get("skipped", 0)} skipped  ·  '
                         f'faces {state.get("visible", 0)}  ·  tracking {tracking or "idle"}  ·  '
                         f'{stage.replace("_", " ")}{elapsed}')


def follow(url, once):
    console = Console()
    while True:
        try:
            with urlopen(url+'status', timeout=3) as response:
                state = json.load(response)
        except (OSError, ValueError):
            log('SESSION', 'Receiver disconnected.')
            return
        console.update(state, time.monotonic())
        if once:
            return
        time.sleep(.3)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('url')
    parser.add_argument('--once', action='store_true')
    options = parser.parse_args()
    try:
        follow(options.url, options.once)
    except KeyboardInterrupt:
        pass

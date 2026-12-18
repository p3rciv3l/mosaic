"""Replace handle_capture() when the next stage is ready. No network or research."""

import json
from pathlib import Path
from datetime import datetime, timezone

from mirror_queue import put_json


def handle_capture(manifest_path):
    """Idempotent dummy handoff, keyed by captureId. Reads metadata, not image pixels."""
    manifest_path = Path(manifest_path)
    manifest = json.loads(manifest_path.read_text('utf-8'))
    if manifest.get('status', 'complete') != 'complete':
        raise ValueError('dummy handoff only accepts complete bursts')
    receipt = manifest_path.parent / 'dummy-receipt.json'
    if receipt.exists():
        return json.loads(receipt.read_text('utf-8'))
    result = {
        'captureId': manifest['captureId'],
        'status': 'awaiting_participant_information',
        'imageCount': len(manifest['frames']),
        'bestImage': manifest['bestImage'],
        'receivedAt': datetime.now(timezone.utc).isoformat(),
    }
    put_json(receipt, result)
    return result

"""Exercise the live reader with generated frames, no camera or model required."""

from queue import Queue
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from mirror_capture import LatestFrame, observations
from mirror_live import follow
from mirror_presence import Config, Person


CONFIG = Config(dwell=.24, shots=5, interval=.03, dropout=.2)
PERSON = Person(.2, .1, .6, .8)


class FakeCamera:
    """A frame becomes available when the test pushes its timestamp and color."""
    def __init__(self):
        self.queue = Queue()
        self.now = 100.
        self.released = threading.Event()

    def read(self):
        packet = self.queue.get(timeout=3)
        if packet is None:
            return False, None
        self.now, value = packet
        return True, np.full((48, 64, 3), value, dtype=np.uint8)

    def release(self):
        self.released.set()


class LiveFeedTests(unittest.TestCase):
    def test_drain_during_inference_returns_only_newest_unconsumed_frame(self):
        camera = FakeCamera()
        with patch('mirror_capture.time', monotonic=lambda: camera.now):
            reader = LatestFrame(camera)
            try:
                camera.queue.put((100.01, 1))
                _, first = reader.read(timeout=1)
                # The consumer is still working on frame 1 while another
                # 20 frames arrive. There must be no queue of old frames.
                for value in range(2, 22):
                    camera.queue.put((100. + value/60, value))
                with reader.condition:
                    self.assertTrue(reader.condition.wait_for(lambda: reader.sequence == 21, timeout=1))
                stamp, latest = reader.read(timeout=1)
                self.assertAlmostEqual(stamp, 21/60)
                self.assertEqual(int(first[0, 0, 0]), 1)
                self.assertEqual(int(latest[0, 0, 0]), 21)
                with self.assertRaisesRegex(RuntimeError, 'stalled'):
                    reader.read(timeout=.01)
            finally:
                camera.queue.put(None)
                reader.close()
        self.assertTrue(camera.released.is_set())

    def realtime_frames(self, stamps, lag):
        stop = threading.Event()
        clock = SimpleNamespace(now=100.)
        with (patch('cv2.VideoCapture') as camera, patch('mirror_capture.PersonDetector') as model,
              patch('mirror_capture.LatestFrame') as reader,
              patch('mirror_capture.time', monotonic=lambda: clock.now)):
            camera.return_value.isOpened.return_value = True
            reader.return_value.origin = 100.
            packets = iter(enumerate(stamps))

            def read():
                index, stamp = next(packets)
                clock.now = 100. + stamp
                return stamp, index

            def detect(index):
                clock.now += lag.get(index, 0.)
                return [PERSON]

            reader.return_value.read.side_effect = read
            model.return_value.detect.side_effect = detect
            feed = observations('0', None, CONFIG, 30, stop, realtime=True)
            result = []
            try:
                for stamp, value, _ in feed:
                    result.append((stamp, value))
                    if value == len(stamps) - 1:
                        break
            finally:
                feed.close()
            reader.return_value.close.assert_called_once()
            model.return_value.close.assert_called_once()
            return result

    def test_stale_inference_cannot_revive_an_old_frame(self):
        self.assertEqual(self.realtime_frames([0., .32], {0: .3}), [(100.32, 1)])

    def test_jitter_near_target_rate_preserves_frames_without_catchup_bursts(self):
        frames = self.realtime_frames([0., .033, .067, .100, .133, .167, .500, .504, .534], {})
        self.assertEqual([value for _, value in frames], [0, 1, 2, 3, 4, 5, 6, 8])

    def test_no_previous_visit_survives_a_long_feed_stall(self):
        args = SimpleNamespace(capture=CONFIG, source='0', detector=None, fps=30, upload_count=1)
        frame = np.zeros((48, 64, 3), dtype=np.uint8)
        packets = [(i/30, frame, [PERSON]) for i in range(10)] + [(1.25, frame, [PERSON])]
        events = []
        with (patch('mirror_live.observations', return_value=(packet for packet in packets)),
              patch('mirror_live.FaceDetector') as detector):
            detector.return_value.rectangles.return_value = [dict(x=.1, y=.1, w=.6, h=.6)]
            follow(args, threading.Event(), lambda event, *rest: events.append(event))
        self.assertEqual(events.count('selected'), 1)
        self.assertEqual(events[-1], 'interrupted')


if __name__ == '__main__':
    unittest.main()

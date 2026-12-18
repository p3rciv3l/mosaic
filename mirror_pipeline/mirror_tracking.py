"""Local face rectangles only: no recognition, embeddings, storage, or network calls."""

import threading


class FaceTracker:
    def __init__(self):
        self.lock = threading.Lock()
        self.detector = None

    def detect(self, jpeg):
        import cv2
        import numpy as np
        if not jpeg:
            raise ValueError('empty camera frame')
        try:
            frame = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
        except cv2.error:
            raise ValueError('invalid camera frame') from None
        if frame is None:
            raise ValueError('invalid camera frame')
        return self.rectangles(frame)

    def rectangles(self, frame):
        """Run directly on a small BGR frame when Python already owns the camera."""
        import cv2
        height, width = frame.shape[:2]
        if width > 640 or height > 640:
            raise ValueError('camera frame must be at most 640px per side')
        with self.lock:
            if self.detector is None:
                self.detector = cv2.CascadeClassifier(
                    cv2.data.haarcascades + 'haarcascade_frontalface_default.xml')
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            boxes = self.detector.detectMultiScale(gray, 1.15, 5, minSize=(35, 35))
        return [{'x': float(x / width), 'y': float(y / height),
                 'w': float(w / width), 'h': float(h / height)} for x, y, w, h in boxes]

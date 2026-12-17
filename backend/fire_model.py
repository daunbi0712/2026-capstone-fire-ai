"""Flame detection with fire_detector.pt (Ultralytics YOLO detect, classes: smoke / fire).

Runs once per video and stores raw boxes down to RAW_CONF_FLOOR together with cheap
per-frame image statistics (brightness, saturation, motion) used for the night-mode
switch and for camera diagnosis (frozen picture, blocked lens). Thresholds are applied
later in fusion.py so settings changes need no re-inference.
"""
import os
import threading
from pathlib import Path

import numpy as np

from fusion import RAW_CONF_FLOOR


def video_meta(cap):
    import cv2
    fps = cap.get(cv2.CAP_PROP_FPS)
    count = cap.get(cv2.CAP_PROP_FRAME_COUNT)
    w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    duration = float(count / fps) if fps and count and count > 0 else 0.0
    return {'fps': float(fps), 'width': w, 'height': h, 'duration': duration}


def frame_stats(frame, prev_gray):
    import cv2
    small = cv2.resize(frame, (64, 36))
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    sat = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)[:, :, 1]
    diff = float(np.abs(gray.astype(np.int16) - prev_gray.astype(np.int16)).mean()) if prev_gray is not None else None
    return gray, {'luma': round(float(gray.mean()), 2), 'std': round(float(gray.std()), 2),
                  'sat': round(float(sat.mean()), 2), 'diff': None if diff is None else round(diff, 3)}


class FireDetector:
    def __init__(self):
        self.weights = Path(os.getenv('FIRE_FIRE_WEIGHTS', Path(__file__).parent / 'models/fire.pt'))
        self.model = None
        self.lock = threading.Lock()

    @property
    def status(self):
        return {'loaded': self.model is not None, 'weights_available': self.weights.is_file()}

    def _ensure(self):
        """Load the weights once (call with self.lock held) and return the fire class ids."""
        from ultralytics import YOLO
        if self.model is None:
            if not self.weights.is_file():
                raise RuntimeError('불꽃 가중치 파일이 없습니다: FIRE_FIRE_WEIGHTS 확인')
            self.model = YOLO(str(self.weights))
        ids = [i for i, name in self.model.names.items() if str(name).lower() == 'fire']
        if not ids:
            raise RuntimeError('모델에 fire 클래스가 없습니다')
        return ids

    def _boxes(self, frame, ids):
        h, w = frame.shape[:2]
        result = self.model.predict(frame, conf=RAW_CONF_FLOOR, imgsz=640, device='cpu',
                                    verbose=False, classes=ids)[0]
        boxes = []
        if result.boxes is not None:
            for conf, xyxy in zip(result.boxes.conf.cpu().numpy(), result.boxes.xyxy.cpu().numpy()):
                x1, y1, x2, y2 = [float(v) for v in xyxy]
                x1, x2 = float(np.clip(x1 / w, 0, 1)), float(np.clip(x2 / w, 0, 1))
                y1, y2 = float(np.clip(y1 / h, 0, 1)), float(np.clip(y2 / h, 0, 1))
                if x2 > x1 and y2 > y1:
                    boxes.append({'c': round(float(conf), 4), 'x': round(x1, 4), 'y': round(y1, 4),
                                  'w': round(x2 - x1, 4), 'h': round(y2 - y1, 4)})
        return boxes

    def detect_frame(self, frame, prev_gray=None):
        """One BGR frame (webcam) -> (gray for the next motion diff, {boxes, luma, sat, diff, std})."""
        with self.lock:
            ids = self._ensure()
            gray, stats = frame_stats(frame, prev_gray)
            return gray, {'boxes': self._boxes(frame, ids), **stats}

    def analyze(self, path):
        import cv2

        with self.lock:
            ids = self._ensure()
            cap = cv2.VideoCapture(str(path))
            frames, prev = [], None
            try:
                if not cap.isOpened():
                    raise ValueError('영상을 열 수 없습니다')
                meta = video_meta(cap)
                fps = meta['fps']
                if not np.isfinite(fps) or fps <= 0:
                    raise ValueError('영상 FPS를 읽을 수 없습니다')
                stride = max(1, round(fps / 2))
                index = 0
                while cap.grab():
                    if index % stride:
                        index += 1
                        continue
                    if len(frames) >= 1800:
                        raise ValueError('분석 한도 1800개 샘플 초과: 약 15분 이하 영상으로 나눠 주세요')
                    ok, frame = cap.retrieve()
                    if not ok:
                        raise ValueError('영상 프레임을 읽을 수 없습니다')
                    prev, stats = frame_stats(frame, prev)
                    boxes = self._boxes(frame, ids)
                    frames.append({'t': round(index / fps, 3), 'boxes': boxes, **stats})
                    index += 1
            finally:
                cap.release()
            if not frames:
                raise ValueError('분석할 프레임이 없습니다')
            return {'meta': meta, 'interval': stride / fps, 'frames': frames}


fire_detector = FireDetector()
# Separate instance for the webcam so a long video analysis does not block live frames.
fire_live = FireDetector()

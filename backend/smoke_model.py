"""Smoke segmentation (YOLO-seg). Stores every region down to RAW_CONF_FLOOR with its own
area; confidence/area/ROI rules are applied afterwards in fusion.py."""
import os
import threading
from pathlib import Path

import numpy as np

from fusion import RAW_CONF_FLOOR


class SmokeDetector:
    def __init__(self):
        self.weights = Path(os.getenv('FIRE_SMOKE_WEIGHTS', Path(__file__).parent / 'models/smoke.pt'))
        self.model = None
        self.lock = threading.Lock()

    @property
    def status(self):
        return {'loaded': self.model is not None, 'weights_available': self.weights.is_file()}

    def analyze(self, path):
        import cv2
        from ultralytics import YOLO

        with self.lock:
            if self.model is None:
                if not self.weights.is_file():
                    raise RuntimeError('연기 가중치 파일이 없습니다: FIRE_SMOKE_WEIGHTS 확인')
                self.model = YOLO(str(self.weights))
            ids = [i for i, name in self.model.names.items() if str(name).lower() in {'yan', 'smoke'}]
            if not ids:
                raise RuntimeError('모델에 yan 또는 smoke 클래스가 없습니다')
            cap = cv2.VideoCapture(str(path))
            frames = []
            try:
                if not cap.isOpened():
                    raise ValueError('영상을 열 수 없습니다')
                fps = cap.get(cv2.CAP_PROP_FPS)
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
                    h, w = frame.shape[:2]
                    result = self.model.predict(frame, conf=RAW_CONF_FLOOR, imgsz=640, device='cpu',
                                                verbose=False, classes=ids)[0]
                    regions = []
                    if result.masks is not None and result.boxes is not None:
                        for conf, cls, poly in zip(result.boxes.conf.cpu().numpy(), result.boxes.cls.cpu().numpy(),
                                                   result.masks.xy):
                            if int(cls) not in ids or len(poly) < 3:
                                continue
                            area = float(cv2.contourArea(poly.astype(np.float32))) / float(w * h) * 100.0
                            simplified = cv2.approxPolyDP(poly.astype(np.float32), 2.0, True).reshape(-1, 2)
                            if len(simplified) < 3:
                                simplified = poly
                            regions.append({'c': round(float(conf), 4), 'area_pct': round(area, 4), 'polygon': [
                                {'x': round(float(np.clip(x / w, 0, 1)), 4), 'y': round(float(np.clip(y / h, 0, 1)), 4)}
                                for x, y in simplified]})
                    frames.append({'t': round(index / fps, 3), 'regions': regions})
                    index += 1
            finally:
                cap.release()
            if not frames:
                raise ValueError('분석할 프레임이 없습니다')
            return {'interval': stride / fps, 'frames': frames}


smoke_detector = SmokeDetector()

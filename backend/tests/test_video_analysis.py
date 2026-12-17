import threading
import time

import numpy as np
import pytest

cv2 = pytest.importorskip('cv2')

from video_analysis import analyze_visual  # noqa: E402


class FakeFire:
    def __init__(self, fail_at=None):
        self.lock = threading.Lock()
        self.fail_at = fail_at
        self.calls = 0

    def _ensure(self):
        return [0]

    def _boxes(self, frame, ids):
        self.calls += 1
        if self.fail_at is not None and self.calls >= self.fail_at:
            raise RuntimeError('boom')
        time.sleep(0.02)
        return [{'c': 0.9, 'x': 0.1, 'y': 0.1, 'w': 0.2, 'h': 0.2, 'v': int(frame[0, 0, 0])}]


class FakeSmoke:
    def __init__(self, broken=False):
        self.lock = threading.Lock()
        self.broken = broken

    def _ensure(self):
        if self.broken:
            raise RuntimeError('no weights')
        return [0]

    def _regions(self, frame, ids):
        time.sleep(0.02)
        return [{'c': 0.5, 'area_pct': 2.0, 'polygon': [], 'v': int(frame[0, 0, 0])}]


@pytest.fixture
def video(tmp_path):
    path = tmp_path / 'clip.avi'
    out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'MJPG'), 10, (64, 48))
    for i in range(30):  # 3 s at 10 fps -> stride 5 -> 6 samples
        out.write(np.full((48, 64, 3), i * 8, np.uint8))
    out.release()
    return path


def test_both_parts_same_frames_in_order(video):
    res, errors = analyze_visual(video, FakeFire(), FakeSmoke())
    assert errors == {}
    fire, smoke = res['fire']['frames'], res['smoke']['frames']
    assert [f['t'] for f in fire] == [f['t'] for f in smoke] == [0.0, 0.5, 1.0, 1.5, 2.0, 2.5]
    # each part saw the frame belonging to its own timestamp
    assert [f['boxes'][0]['v'] for f in fire] == [f['regions'][0]['v'] for f in smoke]
    assert res['fire']['meta']['fps'] == 10 and res['smoke']['interval'] == 0.5
    assert {'luma', 'sat', 'diff', 'std'} <= set(fire[1])


def test_one_model_missing_keeps_other(video):
    res, errors = analyze_visual(video, FakeFire(), FakeSmoke(broken=True))
    assert 'smoke' not in res and 'smoke' in errors
    assert len(res['fire']['frames']) == 6


def test_model_failing_midway_keeps_other(video):
    res, errors = analyze_visual(video, FakeFire(fail_at=3), FakeSmoke())
    assert 'fire' not in res and 'fire' in errors
    assert len(res['smoke']['frames']) == 6

import os
import tempfile

os.environ.setdefault('FIRE_DATA_DIR', tempfile.mkdtemp())

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402


def jpeg():
    img = np.full((240, 320, 3), 90, np.uint8)
    return cv2.imencode('.jpg', img)[1].tobytes()


def stub_models(monkeypatch, fire_on):
    """fire_on(i) -> bool: whether frame i shows a flame box."""
    n = {'i': 0}

    def fire(frame, prev=None):
        i = n['i']
        n['i'] += 1
        boxes = [{'c': 0.9, 'x': .4, 'y': .4, 'w': .2, 'h': .2}] if fire_on(i) else []
        return None, {'boxes': boxes, 'luma': 120, 'sat': 80, 'diff': 3, 'std': 30}

    monkeypatch.setattr(main.fire_live, 'detect_frame', fire)
    monkeypatch.setattr(main.smoke_live, 'detect_frame', lambda frame: {'regions': []})
    monkeypatch.setattr(main, 'LIVE_MIN_GAP', 0.5)  # frames in a test arrive instantly; space them 0.5 s apart


def test_live_frame_raises_and_updates_one_event(monkeypatch):
    stub_models(monkeypatch, lambda i: i >= 2)
    c = TestClient(main.app)
    s = 'test-raise'
    out = [c.post(f'/api/live/frame?session={s}', content=jpeg(), headers={'Content-Type': 'image/jpeg'}).json()
           for _ in range(8)]
    # frames 2,3 are flame hits but not yet confirmed (3 consecutive needed)
    assert out[3]['timeline'][-1]['fire']['active'] is False
    assert out[4]['timeline'][-1]['fire']['active'] is True
    assert out[4]['timeline'][-1]['level'] != 'normal'
    assert out[4]['event_id'] is not None
    assert len({o['event_id'] for o in out[4:]}) == 1  # one episode -> one event, updated in place
    assert out[-1]['timeline'][-1]['fire']['boxes'] and not out[-1]['timeline'][0]['fire']['boxes']
    ev = [e for e in c.get('/api/events').json() if e['id'] == out[-1]['event_id']][0]
    assert ev['live'] and ev['camera'] == main.WEBCAM_LABEL and ev['clip'] is None
    assert ev['parts'] == ['fire'] and ev['snapshot_url']
    assert c.get(ev['snapshot_url']).status_code == 200
    assert c.post(f'/api/live/stop?session={s}').status_code == 204
    assert s not in main.LIVE


def pcm(seconds=5.0, amp=0.1):
    t = np.arange(int(16000 * seconds)) / 16000
    return (np.sin(2 * np.pi * 440 * t) * amp * 32767).astype('<i2').tobytes()


def test_live_audio_keyword_raises_alarm_with_frames(monkeypatch):
    stub_models(monkeypatch, lambda i: False)
    seen = {}

    def fake_chunk(samples, noise_comp=True, rate=16000):
        seen['n'] = len(samples)
        return {'rms': 0.07, 'transcript': '불이야 살려줘', 'sound_events': []}

    monkeypatch.setattr(main, 'analyze_chunk', fake_chunk)
    c = TestClient(main.app)
    s = 'test-audio'
    r = c.post(f'/api/live/audio?session={s}', content=pcm()).json()
    assert seen['n'] == 80000
    assert {m['word'] for m in r['matches']} >= {'불이야', '살려줘'}
    f = c.post(f'/api/live/frame?session={s}', content=jpeg()).json()
    last = f['timeline'][-1]
    assert last['audio']['active'] and last['audio']['score'] == 1.0
    assert last['parts'] == ['audio'] and last['level'] != 'normal'
    ev = [e for e in c.get('/api/events').json() if e['id'] == f['event_id']][0]
    assert ev['parts'] == ['audio']
    logs = c.get('/api/audio-logs').json()
    assert logs[0]['camera'] == main.WEBCAM_LABEL and logs[0]['live'] and logs[0]['matches']
    c.post(f'/api/live/stop?session={s}')


def test_live_audio_bad_input(monkeypatch):
    c = TestClient(main.app)
    assert c.post('/api/live/audio?session=x', content=b'').status_code == 400
    assert c.post('/api/live/audio?session=x', content=b'\x00' * 3).status_code == 400   # odd byte count
    assert c.post('/api/live/audio?session=x', content=pcm(0.2)).status_code == 400       # too short
    assert c.post('/api/live/audio?session=x', content=pcm(20)).status_code == 413        # too long


def test_live_frame_quiet_and_bad_input(monkeypatch):
    stub_models(monkeypatch, lambda i: False)
    c = TestClient(main.app)
    r = c.post('/api/live/frame?session=test-quiet', content=jpeg()).json()
    assert r['timeline'][-1]['level'] == 'normal' and r['event_id'] is None
    assert r['size'] == {'width': 320, 'height': 240}
    assert c.post('/api/live/frame?session=test-quiet', content=b'not an image').status_code == 400
    assert c.post('/api/live/frame?session=test-quiet', content=b'').status_code == 400

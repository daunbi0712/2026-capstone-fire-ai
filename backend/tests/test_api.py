import os
import tempfile

os.environ.setdefault('FIRE_DATA_DIR', tempfile.mkdtemp())

from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402


def make_client(monkeypatch):
    monkeypatch.setattr(main, 'start_job', lambda vid: True)
    return TestClient(main.app)


def seed_raw(vid, n=20):
    frames = [{'t': i * 0.5, 'boxes': [{'c': 0.9, 'x': .4, 'y': .4, 'w': .1, 'h': .1}] if 4 <= i < 12 else [],
               'luma': 120, 'sat': 80, 'diff': 4, 'std': 30} for i in range(n)]
    smoke = [{'t': i * 0.5, 'regions': []} for i in range(n)]
    main.save_raw(vid, {'meta': {'fps': 30, 'width': 640, 'height': 360, 'duration': 10.0},
                        'fire': {'interval': 0.5, 'frames': frames}, 'smoke': {'interval': 0.5, 'frames': smoke},
                        'audio': {'has_audio': True, 'rms': 0.05, 'chunks': [
                            {'start': 2, 'end': 10, 'rms': .05, 'transcript': '불이야 도와줘', 'sound_events': []}]}})


def test_keywords_seeded_and_test_endpoint(monkeypatch):
    c = make_client(monkeypatch)
    words = {k['word'] for k in c.get('/api/keywords').json()}
    assert '불이야' in words
    r = c.post('/api/keywords/test', json={'text': '부리야 살려줘'}).json()
    assert {m['word'] for m in r['matches']} >= {'불이야', '살려줘'}
    k = c.post('/api/keywords', json={'word': '가스누출', 'severity': 'warning', 'category': 'urgent', 'aliases': ['가스 샌다']})
    assert k.status_code == 201
    assert c.post('/api/keywords', json={'word': '가스누출'}).status_code == 409
    assert c.delete(f"/api/keywords/{k.json()['id']}").status_code == 204


def test_settings_roundtrip_and_clamp(monkeypatch):
    c = make_client(monkeypatch)
    r = c.put('/api/settings', json={'fire': {'conf': 9}, 'smoke': {'area_pct': 2.5}}).json()
    assert r['fire']['conf'] == 0.95 and r['smoke']['area_pct'] == 2.5
    assert c.get('/api/settings').json()['smoke']['area_pct'] == 2.5
    c.put('/api/settings', json={'fire': {'conf': 0.3}, 'smoke': {'area_pct': 1.0}})


def test_camera_events_and_review(monkeypatch):
    c = make_client(monkeypatch)
    vid = c.post('/api/cameras', files={'file': ('clip.mp4', b'not-a-real-video', 'video/mp4')}).json()['id']
    seed_raw(vid)
    main.refuse(vid)
    state = c.get(f'/api/cameras/{vid}/state').json()
    assert state['timeline'][6]['level'] in ('warning', 'danger')
    evs = [e for e in c.get('/api/events').json() if e['camera_id'] == vid]
    assert len(evs) == 1 and evs[0]['status'] == 'unconfirmed'
    ev = evs[0]
    assert ev['clip']['start'] <= max(0.0, ev['start'] - 10) + 1e-6
    assert c.patch(f"/api/events/{ev['id']}", json={'status': 'confirmed'}).json()['status'] == 'confirmed'
    main.refuse(vid)   # reviewed events survive a recompute
    assert len([e for e in c.get('/api/events').json() if e['camera_id'] == vid]) == 1
    assert c.get('/api/audio-logs').json()[0]['matches']
    assert c.get(f'/api/cameras/{vid}/file', headers={'Range': 'bytes=0-3'}).status_code == 206
    assert c.delete(f'/api/cameras/{vid}').status_code == 204
    assert not [e for e in c.get('/api/events').json() if e['camera_id'] == vid]


def test_bad_upload_rejected(monkeypatch):
    c = make_client(monkeypatch)
    assert c.post('/api/cameras', files={'file': ('a.txt', b'x', 'text/plain')}).status_code == 415

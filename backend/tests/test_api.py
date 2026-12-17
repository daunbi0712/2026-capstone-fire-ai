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


def upload(c):
    return c.post('/api/cameras', files={'file': ('clip.mp4', b'not-a-real-video', 'video/mp4')}).json()


def test_delete_removes_files_and_keeps_labels_unique(monkeypatch):
    c = make_client(monkeypatch)
    a, b = upload(c), upload(c)
    path = main.video_path(main._row(a['id']))
    # a half-read download (paused player) must not block the delete
    stream = main._ranged(path, 'video/mp4', None)
    assert path.is_file() and stream.status_code == 200
    assert c.delete(f"/api/cameras/{a['id']}").status_code == 204
    assert not path.exists()
    assert a['id'] not in {x['id'] for x in c.get('/api/cameras').json()}
    assert c.delete(f"/api/cameras/{a['id']}").status_code == 404
    new = upload(c)
    assert new['label'] != b['label']
    for x in (b, new):
        c.delete(f"/api/cameras/{x['id']}")


def test_delete_refused_while_analyzing(monkeypatch):
    c = make_client(monkeypatch)
    vid = upload(c)['id']
    monkeypatch.setitem(main.JOBS, vid, {'running': True, 'stage': 'fire', 'errors': []})
    assert c.delete(f'/api/cameras/{vid}').status_code == 409
    assert main.video_path(main._row(vid)).is_file()
    main.JOBS[vid]['running'] = False
    assert c.delete(f'/api/cameras/{vid}').status_code == 204


def test_bad_upload_rejected(monkeypatch):
    c = make_client(monkeypatch)
    assert c.post('/api/cameras', files={'file': ('a.txt', b'x', 'text/plain')}).status_code == 415


def test_run_job_vision_and_audio_together(monkeypatch):
    c = make_client(monkeypatch)
    vid = c.post('/api/cameras', files={'file': ('clip.mp4', b'not-a-real-video', 'video/mp4')}).json()['id']
    frames = [{'t': i * 0.5, 'boxes': [], 'luma': 120, 'sat': 80, 'diff': 4, 'std': 30} for i in range(6)]

    def fake_visual(path, fire, smoke):
        return {'fire': {'meta': {'fps': 30, 'duration': 3.0}, 'interval': 0.5, 'frames': frames}}, \
            {'smoke': RuntimeError('no weights')}

    monkeypatch.setattr(main, 'analyze_visual', fake_visual)
    monkeypatch.setattr(main, 'analyze_video_audio', lambda path, nc: {'has_audio': False, 'rms': 0, 'chunks': []})
    main.JOBS[vid] = {'running': True, 'stage': 'queued', 'errors': [], 'started': main.now()}
    main._run_job(vid)
    raw = main.load_raw(vid)
    assert raw['meta']['duration'] == 3.0 and len(raw['fire']['frames']) == 6 and raw['audio']['has_audio'] is False
    assert 'smoke' not in raw
    job = main.JOBS[vid]
    assert not job['running'] and len(job['errors']) == 1 and job['errors'][0].startswith('연기 분석 실패')

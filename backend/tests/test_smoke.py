from fastapi.testclient import TestClient
import main


def test_smoke_persistence_and_failure(monkeypatch):
    client = TestClient(main.app)
    video_id = client.post('/api/videos', files={'file': ('clip.mp4', b'video', 'video/mp4')}).json()['id']
    route = f'/api/videos/{video_id}/smoke'
    assert client.get(route).json() is None
    annotation = {'kind': 'smoke', 'time_seconds': 0, 'shape': {'polygon': [
        {'x': 0, 'y': 0}, {'x': 1, 'y': 0}, {'x': 1, 'y': 1}]}}
    client.post(f'/api/videos/{video_id}/annotations', json=annotation)
    result = {'detected': True, 'max_smoke_ratio_pct': 15, 'frames': [{'time_seconds': 0}]}
    monkeypatch.setattr(main.smoke_detector, 'analyze', lambda path: dict(result))
    response = client.post(route)
    assert response.status_code == 200
    assert client.get(route).json() == response.json()
    assert client.get('/api/detections').json()[0]['smoke']['video_id'] == video_id
    assert len(client.get(f'/api/videos/{video_id}/annotations').json()) == 1
    def fail(path):
        raise ValueError('invalid video')
    monkeypatch.setattr(main.smoke_detector, 'analyze', fail)
    assert client.post(route).status_code == 422
    assert client.get(route).json() == response.json()
    assert client.post('/api/videos/missing/smoke').status_code == 404

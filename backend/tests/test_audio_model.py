import io, wave
import numpy as np
from fastapi.testclient import TestClient
import main

def wav_bytes():
    buf=io.BytesIO()
    with wave.open(buf,'wb') as w:
        w.setnchannels(1);w.setsampwidth(2);w.setframerate(16000)
        w.writeframes(np.zeros(16000,dtype='<i2').tobytes())
    return buf.getvalue()

def test_audio_inference_persists(monkeypatch):
    monkeypatch.setattr(main.detector,'analyze',lambda samples,rate: {'transcript':'불이야 도와줘','sound_events':[]})
    c=TestClient(main.app)
    k=c.post('/api/keywords',json={'word':'불이야','severity':'high'})
    assert k.status_code in (201,409)
    r=c.post('/api/audio/analyze?camera_id=TEST-001',files={'file':('clip.wav',wav_bytes(),'audio/wav')})
    assert r.status_code==201,r.text
    data=r.json()
    assert data['detected'] is True
    assert any(x['word']=='불이야' for x in data['matches'])
    assert any(x['id']==data['log_id'] for x in c.get('/api/audio-logs').json())
    assert any(x['id']==data['detection_id'] and x['audio']['detected'] for x in c.get('/api/detections').json())

def test_invalid_audio_rejected():
    c=TestClient(main.app)
    r=c.post('/api/audio/analyze',files={'file':('x.wav',b'bad','audio/wav')})
    assert r.status_code==422

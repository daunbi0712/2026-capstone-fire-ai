from fastapi.testclient import TestClient
from main import app

def test_mvp():
 c=TestClient(app)
 assert c.get('/api/health').json()['ok']
 w='테스트불이야'
 k=c.post('/api/keywords',json={'word':w,'severity':'high'});assert k.status_code in (201,409)
 a=c.post('/api/audio-logs',json={'camera_id':'CCTV-1','transcript':w+'!','sound_type':'speech'})
 assert any(x['word']==w for x in a.json()['matches'])
 v=c.post('/api/videos',files={'file':('test.mp4',b'test-video','video/mp4')});assert v.status_code==201
 vid=v.json()['id'];assert c.get('/api/videos/'+vid+'/file').status_code==200
 ann=c.post('/api/videos/'+vid+'/annotations',json={'kind':'fire','time_seconds':2,'shape':{'box':{'x':.1,'y':.1,'width':.2,'height':.3}}});assert ann.status_code==201
 assert len(c.get('/api/videos/'+vid+'/annotations').json())==1
 assert c.post('/api/detections',json={'camera_id':'CCTV-1','fire':{'detected':True}}).status_code==201
 assert c.get('/api/detections').json()[0]['fire']['detected']

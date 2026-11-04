import os, sqlite3, uuid, json, io, wave, threading
import numpy as np
from audio_model import detector
from smoke_model import smoke_detector
from pathlib import Path
from datetime import datetime,timezone
from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from typing import Literal

ROOT=Path(os.getenv('FIRE_DATA_DIR',Path(__file__).parent/'data'));ROOT.mkdir(parents=True,exist_ok=True)
VIDEOS=ROOT/'videos';VIDEOS.mkdir(exist_ok=True)
DB=ROOT/'app.db'
def connect():
 c=sqlite3.connect(DB);c.row_factory=sqlite3.Row;return c
def query(sql,args=()):
 with connect() as c:return [dict(r) for r in c.execute(sql,args).fetchall()]
def execute(sql,args=()):
 with connect() as c:
  cur=c.execute(sql,args);c.commit();return cur.lastrowid,cur.rowcount
def now():return datetime.now(timezone.utc).isoformat()
with connect() as c:
 c.executescript('''CREATE TABLE IF NOT EXISTS videos(id TEXT PRIMARY KEY,name TEXT,filename TEXT,mime TEXT,created_at TEXT);
 CREATE TABLE IF NOT EXISTS annotations(id INTEGER PRIMARY KEY,video_id TEXT,kind TEXT,time_seconds REAL,shape TEXT,confidence REAL);
 CREATE TABLE IF NOT EXISTS keywords(id INTEGER PRIMARY KEY,word TEXT UNIQUE,severity TEXT);
 CREATE TABLE IF NOT EXISTS audio_logs(id INTEGER PRIMARY KEY,camera_id TEXT,transcript TEXT,sound_type TEXT,matches TEXT,created_at TEXT);
 CREATE TABLE IF NOT EXISTS detections(id INTEGER PRIMARY KEY,camera_id TEXT,fire TEXT,smoke TEXT,audio TEXT,created_at TEXT);''')
app=FastAPI(title='Fire MVP API')
with connect() as c:
 c.execute('CREATE TABLE IF NOT EXISTS smoke_results(video_id TEXT PRIMARY KEY,result TEXT,created_at TEXT)')
app.add_middleware(CORSMiddleware,allow_origins=['http://localhost:5173','http://127.0.0.1:5173'],allow_methods=['*'],allow_headers=['*'])
class Keyword(BaseModel):
 word:str=Field(min_length=1,max_length=80)
 severity:Literal['low','medium','high']='medium'
class Audio(BaseModel):
 camera_id:str=Field(min_length=1)
 transcript:str=Field(max_length=5000)
 sound_type:Literal['speech','scream','explosion','other']='speech'
class Annotation(BaseModel):
 kind:Literal['fire','smoke']
 time_seconds:float=Field(ge=0)
 shape:dict
 confidence:float|None=Field(default=None,ge=0,le=1)
class Detection(BaseModel):
 camera_id:str=Field(min_length=1)
 fire:dict|None=None
 smoke:dict|None=None
 audio:dict|None=None
@app.get('/api/health')
def health():return {'ok':True,'model_connected':True,'audio_model':detector.status}

@app.get('/api/audio/model-status')
def audio_model_status():return detector.status
@app.get('/api/videos')
def videos():return [{**v,'url':f"/api/videos/{v['id']}/file"} for v in query('SELECT id,name,mime,created_at FROM videos ORDER BY created_at DESC')]
@app.post('/api/videos',status_code=201)
async def upload(file:UploadFile=File(...)):
 ext={'video/mp4':'.mp4','video/webm':'.webm','video/ogg':'.ogv'}.get(file.content_type)
 if not ext:raise HTTPException(415,'MP4/WebM/Ogg 영상만 지원')
 ident=str(uuid.uuid4());dest=VIDEOS/(ident+ext);size=0
 try:
  with dest.open('wb') as out:
   while chunk:=await file.read(1024*1024):
    size+=len(chunk)
    if size>100*1024*1024:raise HTTPException(413,'100MB 제한')
    out.write(chunk)
  if size==0:raise HTTPException(400,'빈 파일')
  execute('INSERT INTO videos VALUES(?,?,?,?,?)',(ident,Path(file.filename or 'video').name[:200],dest.name,file.content_type,now()))
 except Exception:
  dest.unlink(missing_ok=True);raise
 finally:await file.close()
 return {'id':ident}
@app.get('/api/videos/{ident}/file')
def video_file(ident:str):
 r=query('SELECT * FROM videos WHERE id=?',(ident,))
 if not r:raise HTTPException(404,'영상 없음')
 return FileResponse(VIDEOS/r[0]['filename'],media_type=r[0]['mime'])

@app.get('/api/smoke/model-status')
def smoke_model_status():return smoke_detector.status

@app.get('/api/videos/{ident}/smoke')
def smoke_result(ident:str):
 if not query('SELECT id FROM videos WHERE id=?',(ident,)):raise HTTPException(404,'영상 없음')
 rows=query('SELECT result FROM smoke_results WHERE video_id=?',(ident,))
 return json.loads(rows[0]['result']) if rows else None

@app.post('/api/videos/{ident}/smoke')
def analyze_smoke(ident:str):
 rows=query('SELECT * FROM videos WHERE id=?',(ident,))
 if not rows:raise HTTPException(404,'영상 없음')
 try:result=smoke_detector.analyze(VIDEOS/rows[0]['filename'])
 except ValueError as e:raise HTTPException(422,str(e)) from e
 except (ImportError,OSError,RuntimeError) as e:
  raise HTTPException(503,f'연기 모델 실행 실패. requirements-smoke.txt 설치 및 가중치 확인: {str(e)[:200]}') from e
 ts=now();result.update(video_id=ident,created_at=ts)
 summary={k:v for k,v in result.items() if k!='frames'}
 with connect() as c:
  c.execute('INSERT OR REPLACE INTO smoke_results VALUES(?,?,?)',(ident,json.dumps(result),ts))
  c.execute('INSERT INTO detections(camera_id,fire,smoke,audio,created_at) VALUES(?,?,?,?,?)',
            ('uploaded-video:'+ident,'null',json.dumps(summary),'null',ts))
 return result
@app.get('/api/videos/{ident}/annotations')
def annotations(ident:str):
 return [{**r,'shape':json.loads(r['shape'])} for r in query('SELECT * FROM annotations WHERE video_id=? ORDER BY time_seconds',(ident,))]
@app.post('/api/videos/{ident}/annotations',status_code=201)
def annotation_add(ident:str,a:Annotation):
 if not query('SELECT id FROM videos WHERE id=?',(ident,)):raise HTTPException(404,'영상 없음')
 if a.kind=='fire':
  b=a.shape.get('box');valid=isinstance(b,dict) and all(isinstance(b.get(k),(int,float)) for k in ('x','y','width','height')) and b['x']>=0 and b['y']>=0 and b['width']>0 and b['height']>0 and b['x']+b['width']<=1 and b['y']+b['height']<=1
 else:
  poly=a.shape.get('polygon');valid=isinstance(poly,list) and len(poly)>=3 and all(isinstance(pt,dict) and all(isinstance(pt.get(k),(int,float)) and 0<=pt[k]<=1 for k in ('x','y')) for pt in poly)
 if not valid:raise HTTPException(422,'정규화된 박스 또는 3점 이상의 다각형이 필요')
 i,_=execute('INSERT INTO annotations(video_id,kind,time_seconds,shape,confidence) VALUES(?,?,?,?,?)',(ident,a.kind,a.time_seconds,json.dumps(a.shape),a.confidence))
 return {'id':i}
@app.delete('/api/annotations/{ident}',status_code=204)
def annotation_delete(ident:int):
 _,n=execute('DELETE FROM annotations WHERE id=?',(ident,))
 if not n:raise HTTPException(404,'표시 정보 없음')
@app.get('/api/keywords')
def keywords():return query('SELECT * FROM keywords ORDER BY id DESC')
@app.post('/api/keywords',status_code=201)
def keyword_add(k:Keyword):
 word=k.word.strip()
 if not word:raise HTTPException(422,'빈 단어')
 try:i,_=execute('INSERT INTO keywords(word,severity) VALUES(?,?)',(word,k.severity))
 except sqlite3.IntegrityError:raise HTTPException(409,'중복 단어')
 return {'id':i,'word':word,'severity':k.severity}
@app.patch('/api/keywords/{ident}')
def keyword_edit(ident:int,k:Keyword):
 try:_,n=execute('UPDATE keywords SET word=?,severity=? WHERE id=?',(k.word.strip(),k.severity,ident))
 except sqlite3.IntegrityError:raise HTTPException(409,'중복 단어')
 if not n:raise HTTPException(404,'단어 없음')
 return {'id':ident,**k.model_dump()}
@app.delete('/api/keywords/{ident}',status_code=204)
def keyword_delete(ident:int):
 _,n=execute('DELETE FROM keywords WHERE id=?',(ident,))
 if not n:raise HTTPException(404,'단어 없음')
@app.post('/api/audio-logs',status_code=201)
def audio_add(a:Audio):
 matched=[k for k in keywords() if k['word'].casefold() in a.transcript.casefold()]
 ts=now();i,_=execute('INSERT INTO audio_logs(camera_id,transcript,sound_type,matches,created_at) VALUES(?,?,?,?,?)',(a.camera_id,a.transcript,a.sound_type,json.dumps(matched,ensure_ascii=False),ts))
 return {'id':i,'matches':matched,'created_at':ts}
@app.get('/api/audio-logs')
def audio_logs():return [{**r,'matches':json.loads(r['matches'])} for r in query('SELECT * FROM audio_logs ORDER BY id DESC LIMIT 100')]
@app.post('/api/detections',status_code=201)
def detection_add(d:Detection):
 if d.fire is None and d.smoke is None and d.audio is None:raise HTTPException(422,'탐지 결과 없음')
 ts=now();i,_=execute('INSERT INTO detections(camera_id,fire,smoke,audio,created_at) VALUES(?,?,?,?,?)',(d.camera_id,json.dumps(d.fire),json.dumps(d.smoke),json.dumps(d.audio),ts))
 return {'id':i,'created_at':ts}
@app.get('/api/detections')
def detections():return [{**r,**{k:json.loads(r[k]) for k in ('fire','smoke','audio')}} for r in query('SELECT * FROM detections ORDER BY id DESC LIMIT 100')]


@app.post('/api/audio/analyze', status_code=201)
async def analyze_audio(file:UploadFile=File(...), camera_id:str='CCTV-001'):
 """Analyze a mono/stereo 16-bit PCM WAV clip, persist results and match DB keywords."""
 if not camera_id.strip() or len(camera_id)>100:
  raise HTTPException(422,'camera_id 값 확인 필요')
 # Limit upload before parsing; no unbounded reads.
 raw=await file.read(8*1024*1024+1)
 await file.close()
 if len(raw)>8*1024*1024:raise HTTPException(413,'오디오 8MB 제한')
 try:
  with wave.open(io.BytesIO(raw),'rb') as wav:
   channels,rate,width,count=wav.getnchannels(),wav.getframerate(),wav.getsampwidth(),wav.getnframes()
   if channels not in (1,2) or width!=2 or rate<8000 or rate>48000 or count<=0 or count/rate>30:
    raise ValueError('지원하지 않는 WAV 형식')
   samples=np.frombuffer(wav.readframes(count),dtype='<i2').astype(np.float32)/32768.0
   if channels==2:samples=samples.reshape(-1,2).mean(axis=1)
   if rate!=16000:
    # Linear interpolation is sufficient for an MVP, use scipy resample_poly for production.
    n=max(1,round(len(samples)*16000/rate))
    samples=np.interp(np.arange(n)*rate/16000,np.arange(len(samples)),samples).astype(np.float32)
 except (wave.Error,EOFError,ValueError) as e:
  raise HTTPException(422,'16-bit PCM WAV 파일만 지원 (30초 이하)') from e
 try:
  from fastapi.concurrency import run_in_threadpool
  result=await run_in_threadpool(detector.analyze,samples,16000)
 except (ImportError,OSError,RuntimeError,ValueError) as e:
  raise HTTPException(503,f'음향 모델 실행 실패: {type(e).__name__}: {str(e)[:250]}') from e
 transcript=result['transcript']
 matched=[k for k in keywords() if k['word'].casefold() in transcript.casefold()]
 events=result['sound_events']
 sound_type=('scream' if any('scream' in x['label'].lower() for x in events)
             else 'explosion' if any('explosion' in x['label'].lower() for x in events)
             else 'other' if events else 'speech')
 ts=now()
 log_id,_=execute('INSERT INTO audio_logs(camera_id,transcript,sound_type,matches,created_at) VALUES(?,?,?,?,?)',
                  (camera_id,transcript,sound_type,json.dumps(matched,ensure_ascii=False),ts))
 audio={'detected':bool(matched or events),'transcript':transcript,
        'matches':matched,'sound_events':events,'log_id':log_id}
 detection_id,_=execute('INSERT INTO detections(camera_id,fire,smoke,audio,created_at) VALUES(?,?,?,?,?)',
                        (camera_id,'null','null',json.dumps(audio,ensure_ascii=False),ts))
 return {'log_id':log_id,'detection_id':detection_id,'camera_id':camera_id,
         'created_at':ts,**audio}

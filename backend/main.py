"""CCTV AI fire-watch API: cameras (uploaded videos), fused detections, events, settings."""
import asyncio
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, File, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

import fusion
from audio_model import analyze_chunk, analyze_video_audio, detector
from fire_model import fire_detector, fire_live
from smoke_model import smoke_detector, smoke_live
from video_analysis import analyze_visual

ROOT = Path(os.getenv('FIRE_DATA_DIR', Path(__file__).parent / 'data'))
ROOT.mkdir(parents=True, exist_ok=True)
VIDEOS = ROOT / 'videos'
SNAPS = ROOT / 'snapshots'
RETRAIN = ROOT / 'retrain'
for d in (VIDEOS, SNAPS, RETRAIN / 'images', RETRAIN / 'labels'):
    d.mkdir(parents=True, exist_ok=True)
DB = ROOT / 'app.db'
CLIP_PAD = 10.0  # seconds kept before / after an alarm
WEBCAM_ID = 'webcam'  # events.video_id for alarms raised by the live webcam
WEBCAM_LABEL = '웹캠'

DEFAULT_KEYWORDS = [
    ('불이야', 'warning', 'fire', ['부리야', '불이에']), ('불났어', 'warning', 'fire', ['불나써']),
    ('연기', 'caution', 'fire', []), ('타는 냄새', 'warning', 'fire', ['타는냄새']),
    ('소화기', 'caution', 'fire', []), ('119', 'caution', 'fire', ['일일구']),
    ('살려줘', 'warning', 'urgent', ['살려주세요']), ('도와줘', 'caution', 'urgent', ['도와주세요']),
    ('뜨거워', 'warning', 'urgent', []), ('대피해', 'warning', 'urgent', ['대피하세요']),
]


def connect():
    c = sqlite3.connect(DB, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def query(sql, args=()):
    with connect() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def execute(sql, args=()):
    with connect() as c:
        cur = c.execute(sql, args)
        c.commit()
        return cur.lastrowid, cur.rowcount


def now():
    return datetime.now(timezone.utc).isoformat()


def _columns(c, table):
    return {r[1] for r in c.execute(f'PRAGMA table_info({table})')}


def init_db():
    with connect() as c:
        c.executescript('''
        CREATE TABLE IF NOT EXISTS videos(id TEXT PRIMARY KEY,name TEXT,filename TEXT,mime TEXT,created_at TEXT);
        CREATE TABLE IF NOT EXISTS keywords(id INTEGER PRIMARY KEY,word TEXT UNIQUE,severity TEXT);
        CREATE TABLE IF NOT EXISTS raw_results(video_id TEXT PRIMARY KEY,data TEXT,updated_at TEXT);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT);
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,video_id TEXT,kind TEXT,level TEXT,
          start_sec REAL,end_sec REAL,peak_sec REAL,peak_risk REAL,status TEXT DEFAULT 'unconfirmed',
          snapshot TEXT,retrain INTEGER DEFAULT 0,created_at TEXT,reviewed_at TEXT);''')
        if 'label' not in _columns(c, 'videos'):
            c.execute('ALTER TABLE videos ADD COLUMN label TEXT')
        kcols = _columns(c, 'keywords')
        if 'category' not in kcols:
            c.execute("ALTER TABLE keywords ADD COLUMN category TEXT DEFAULT 'fire'")
        if 'aliases' not in kcols:
            c.execute("ALTER TABLE keywords ADD COLUMN aliases TEXT DEFAULT '[]'")
        c.execute("UPDATE keywords SET severity='caution' WHERE severity='low'")
        c.execute("UPDATE keywords SET severity='warning' WHERE severity IN ('medium','high')")
        if c.execute('SELECT COUNT(*) FROM keywords').fetchone()[0] == 0:
            for w, sev, cat, al in DEFAULT_KEYWORDS:
                c.execute('INSERT INTO keywords(word,severity,category,aliases) VALUES(?,?,?,?)',
                          (w, sev, cat, json.dumps(al, ensure_ascii=False)))
        c.commit()


init_db()

app = FastAPI(title='Fire Watch API')
app.add_middleware(CORSMiddleware, allow_origins=['http://localhost:5173', 'http://127.0.0.1:5173'],
                   allow_methods=['*'], allow_headers=['*'])


# ------------------------------------------------------------ realtime push (WebSocket)
CLIENTS = set()
LOOP = None


@app.on_event('startup')
async def _startup():
    global LOOP
    LOOP = asyncio.get_running_loop()


async def _send(ws, msg):
    try:
        await ws.send_json(msg)
    except Exception:
        CLIENTS.discard(ws)


def broadcast(msg):
    if LOOP is None:
        return
    for ws in list(CLIENTS):
        asyncio.run_coroutine_threadsafe(_send(ws, msg), LOOP)


@app.websocket('/ws')
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    CLIENTS.add(ws)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        CLIENTS.discard(ws)


# ------------------------------------------------------------ settings & keywords
def get_settings():
    rows = query("SELECT value FROM settings WHERE key='main'")
    return fusion.sanitize(json.loads(rows[0]['value']) if rows else {})


def put_settings(data):
    execute("INSERT OR REPLACE INTO settings(key,value) VALUES('main',?)", (json.dumps(data, ensure_ascii=False),))


def kw_row(r):
    return {'id': r['id'], 'word': r['word'], 'severity': r['severity'], 'category': r.get('category') or 'fire',
            'aliases': json.loads(r.get('aliases') or '[]')}


def get_keywords():
    return [kw_row(r) for r in query('SELECT * FROM keywords ORDER BY id')]


class Keyword(BaseModel):
    word: str = Field(min_length=1, max_length=80)
    severity: Literal['caution', 'warning'] = 'warning'
    category: Literal['fire', 'urgent'] = 'fire'
    aliases: list[str] = Field(default_factory=list, max_length=20)


class SentenceIn(BaseModel):
    text: str = Field(max_length=2000)


def _clean_aliases(k):
    seen, out = set(), []
    for a in k.aliases:
        a = a.strip()
        if a and a != k.word.strip() and a not in seen:
            seen.add(a)
            out.append(a[:80])
    return out


# ------------------------------------------------------------ raw results & analysis jobs
RAW_CACHE = {}
JOBS = {}
JOB_LOCK = threading.Lock()
EVENT_LOCK = threading.Lock()


def load_raw(vid):
    if vid in RAW_CACHE:
        return RAW_CACHE[vid]
    rows = query('SELECT data,updated_at FROM raw_results WHERE video_id=?', (vid,))
    raw = json.loads(rows[0]['data']) if rows else {}
    raw['_updated'] = rows[0]['updated_at'] if rows else None
    RAW_CACHE[vid] = raw
    return raw


def save_raw(vid, raw):
    raw['_updated'] = now()
    body = {k: v for k, v in raw.items() if k != '_updated'}
    execute('INSERT OR REPLACE INTO raw_results VALUES(?,?,?)', (vid, json.dumps(body), raw['_updated']))
    RAW_CACHE[vid] = raw


def probe_meta(path):
    try:
        import cv2
        cap = cv2.VideoCapture(str(path))
        try:
            from fire_model import video_meta
            return video_meta(cap) if cap.isOpened() else {}
        finally:
            cap.release()
    except Exception:
        return {}


def video_path(row):
    return VIDEOS / row['filename']


def make_snapshot(vid, path, ep):
    """Save the frame at the peak of an alarm with the detections drawn on it."""
    try:
        import cv2
        cap = cv2.VideoCapture(str(path))
        try:
            cap.set(cv2.CAP_PROP_POS_MSEC, ep['peak_t'] * 1000)
            ok, frame = cap.read()
        finally:
            cap.release()
        if not ok:
            return None
        return draw_snapshot(vid, frame, ep['peak'])
    except Exception:
        return None


def draw_snapshot(vid, frame, peak, name=None):
    """Draw a timeline sample's boxes/regions on a BGR frame and save it as a JPEG snapshot."""
    try:
        import cv2
        import numpy as np
        frame = frame.copy()
        h, w = frame.shape[:2]
        for r in peak['smoke']['regions']:
            pts = np.array([[p['x'] * w, p['y'] * h] for p in r['polygon']], dtype=np.int32)
            cv2.polylines(frame, [pts], True, (60, 140, 255), max(2, w // 400))
        for b in peak['fire']['boxes']:
            x1, y1 = int(b['x'] * w), int(b['y'] * h)
            x2, y2 = int((b['x'] + b['w']) * w), int((b['y'] + b['h']) * h)
            cv2.rectangle(frame, (x1, y1), (x2, y2), (45, 45, 235), max(2, w // 300))
        if w > 640:
            frame = cv2.resize(frame, (640, int(h * 640 / w)))
        name = name or f'{vid}_{uuid.uuid4().hex[:8]}.jpg'
        cv2.imwrite(str(SNAPS / name), frame, [cv2.IMWRITE_JPEG_QUALITY, 82])
        return name
    except Exception:
        return None


def refuse(vid):
    """Recompute timeline + alarm events for a camera. Reviewed events are kept."""
    rows = query('SELECT * FROM videos WHERE id=?', (vid,))
    if not rows:
        return
    raw = load_raw(vid)
    if not any(raw.get(k) for k in ('fire', 'smoke', 'audio')):
        return
    built = fusion.build_timeline(raw, get_settings(), get_keywords(), vid)
    episodes = fusion.build_episodes(built['timeline'], built['interval'])
    with EVENT_LOCK:
        if not query('SELECT 1 FROM videos WHERE id=?', (vid,)):  # deleted while we were computing
            return
        old = query('SELECT * FROM events WHERE video_id=?', (vid,))
        reviewed = [e for e in old if e['status'] != 'unconfirmed']
        for e in old:
            if e['status'] == 'unconfirmed':
                if e['snapshot']:
                    (SNAPS / e['snapshot']).unlink(missing_ok=True)
                execute('DELETE FROM events WHERE id=?', (e['id'],))
        for ep in episodes:
            if any(ep['start'] <= r['end_sec'] + 2 and ep['end'] >= r['start_sec'] - 2 for r in reviewed):
                continue
            snap = make_snapshot(vid, video_path(rows[0]), ep)
            execute('INSERT INTO events(video_id,kind,level,start_sec,end_sec,peak_sec,peak_risk,snapshot,created_at) '
                    'VALUES(?,?,?,?,?,?,?,?,?)',
                    (vid, ','.join(ep['parts']), ep['level'], ep['start'], ep['end'], ep['peak_t'],
                     ep['peak_risk'], snap, now()))


def refuse_all_async():
    def work():
        for r in query('SELECT id FROM videos'):
            try:
                refuse(r['id'])
            except Exception:
                pass
        broadcast({'type': 'refresh'})
    threading.Thread(target=work, daemon=True).start()


def start_job(vid):
    with JOB_LOCK:
        job = JOBS.get(vid)
        if job and job['running']:
            return False
        JOBS[vid] = {'running': True, 'stage': 'queued', 'errors': [], 'started': now()}
    threading.Thread(target=_run_job, args=(vid,), daemon=True).start()
    broadcast({'type': 'refresh'})
    return True


def _run_job(vid):
    job = JOBS[vid]
    try:
        rows = query('SELECT * FROM videos WHERE id=?', (vid,))
        if not rows:
            return
        path = video_path(rows[0])
        settings = get_settings()
        raw = dict(load_raw(vid))

        def fail(key, e):  # keep going: one failing model must not hide the others
            job['errors'].append(f'{fusion.PART_KO[key]} 분석 실패: {type(e).__name__}: {str(e)[:160]}')

        # Audio (Whisper) runs in its own thread while flame + smoke share one decoding pass.
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix='audio') as pool:
            audio_job = pool.submit(analyze_video_audio, path, settings['audio']['noise_comp'])
            job['stage'] = 'vision'
            broadcast({'type': 'refresh'})
            try:
                found, errors = analyze_visual(path, fire_detector, smoke_detector)
            except Exception as e:
                found, errors = {}, {'fire': e, 'smoke': e}
            for key in ('fire', 'smoke'):
                if key in found:
                    if key == 'fire':
                        raw['meta'] = found[key].pop('meta')
                    raw[key] = found[key]
                elif key in errors:
                    fail(key, errors[key])
            save_raw(vid, raw)
            if not audio_job.done():
                job['stage'] = 'audio'
                broadcast({'type': 'refresh'})
            try:
                raw['audio'] = audio_job.result()
            except Exception as e:
                fail('audio', e)
            save_raw(vid, raw)
        if not raw.get('meta'):
            raw['meta'] = probe_meta(path)
            save_raw(vid, raw)
        job['stage'] = 'fusion'
        refuse(vid)
    except Exception as e:
        job['errors'].append(f'분석 중 오류: {type(e).__name__}: {str(e)[:160]}')
    finally:
        job['running'] = False
        job['stage'] = 'done'
        broadcast({'type': 'refresh'})


# ------------------------------------------------------------ cameras
def camera_info(row, settings=None):
    settings = settings or get_settings()
    raw = load_raw(row['id'])
    online = video_path(row).is_file()
    job = JOBS.get(row['id'])
    meta = raw.get('meta') or {}
    return {'id': row['id'], 'label': row.get('label') or row['name'], 'name': row['name'],
            'url': f"/api/cameras/{row['id']}/file", 'created_at': row['created_at'],
            'online': online, 'analyzed': any(raw.get(k) for k in ('fire', 'smoke', 'audio')),
            'analyzed_at': raw.get('_updated'),
            'parts': {k: bool(raw.get(k)) for k in ('fire', 'smoke', 'audio')},
            'meta': meta, 'issues': fusion.diagnose(raw, online) if raw.get('fire') or not online else [],
            'job': {'running': bool(job and job['running']), 'stage': job['stage'] if job else None,
                    'errors': job['errors'] if job else []},
            'pos': settings['plan'].get(row['id'])}


@app.get('/api/health')
def health():
    return {'ok': True, 'fire_model': fire_detector.status, 'smoke_model': smoke_detector.status,
            'audio_model': detector.status}


@app.get('/api/system')
def system():
    cpu = mem = temp = None
    try:
        import psutil
        cpu, mem = psutil.cpu_percent(interval=None), psutil.virtual_memory().percent
        temps = getattr(psutil, 'sensors_temperatures', lambda: {})()
        vals = [t.current for group in temps.values() for t in group if t.current]
        temp = max(vals) if vals else None
    except Exception:
        try:
            cpu = min(100.0, os.getloadavg()[0] / (os.cpu_count() or 1) * 100)
            info = dict(line.split(':', 1) for line in open('/proc/meminfo').read().splitlines() if ':' in line)
            total = int(info['MemTotal'].split()[0])
            avail = int(info['MemAvailable'].split()[0])
            mem = (1 - avail / total) * 100
        except Exception:
            pass
    return {'cpu_pct': cpu, 'mem_pct': mem, 'temp_c': temp, 'models': health()}


@app.get('/api/cameras')
def cameras():
    settings = get_settings()
    return [camera_info(r, settings) for r in query('SELECT * FROM videos ORDER BY created_at')]


def next_label():
    """CCTV-NNN after the highest number in use (counting rows would repeat a label after a delete)."""
    found = (re.fullmatch(r'CCTV-(\d+)', r['label'] or '') for r in query('SELECT label FROM videos'))
    return f'CCTV-{max((int(m.group(1)) for m in found if m), default=0) + 1:03d}'


@app.post('/api/cameras', status_code=201)
async def camera_add(file: UploadFile = File(...)):
    ext = {'video/mp4': '.mp4', 'video/webm': '.webm', 'video/ogg': '.ogv'}.get(file.content_type)
    if not ext:
        raise HTTPException(415, 'MP4/WebM/Ogg 영상만 지원합니다')
    ident = str(uuid.uuid4())
    dest = VIDEOS / (ident + ext)
    size = 0
    try:
        with dest.open('wb') as out:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > 200 * 1024 * 1024:
                    raise HTTPException(413, '200MB 제한')
                out.write(chunk)
        if size == 0:
            raise HTTPException(400, '빈 파일')
        execute('INSERT INTO videos(id,name,filename,mime,created_at,label) VALUES(?,?,?,?,?,?)',
                (ident, Path(file.filename or 'video').name[:200], dest.name, file.content_type, now(),
                 next_label()))
    except Exception:
        dest.unlink(missing_ok=True)
        raise
    finally:
        await file.close()
    start_job(ident)
    return camera_info(query('SELECT * FROM videos WHERE id=?', (ident,))[0])


def _row(ident):
    rows = query('SELECT * FROM videos WHERE id=?', (ident,))
    if not rows:
        raise HTTPException(404, '카메라 없음')
    return rows[0]


class CameraPatch(BaseModel):
    label: str = Field(min_length=1, max_length=40)


@app.patch('/api/cameras/{ident}')
def camera_rename(ident: str, body: CameraPatch):
    _row(ident)
    execute('UPDATE videos SET label=? WHERE id=?', (body.label.strip(), ident))
    broadcast({'type': 'refresh'})
    return camera_info(_row(ident))


def _remove_video_file(path):
    """Delete an uploaded video. Windows refuses while a reader still has it open, so retry briefly."""
    for attempt in range(10):
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            time.sleep(0.2)
    raise HTTPException(409, '영상 파일이 사용 중입니다. 잠시 후 다시 삭제해 주세요')


@app.delete('/api/cameras/{ident}', status_code=204)
def camera_delete(ident: str):
    with JOB_LOCK:  # no analysis can start while the camera is being removed
        row = _row(ident)
        if JOBS.get(ident, {}).get('running'):
            raise HTTPException(409, '분석 중인 영상은 분석이 끝난 뒤 삭제할 수 있습니다')
        _remove_video_file(video_path(row))  # first: if this fails nothing else is lost
        with EVENT_LOCK:
            for e in query('SELECT snapshot FROM events WHERE video_id=?', (ident,)):
                if e['snapshot']:
                    (SNAPS / e['snapshot']).unlink(missing_ok=True)
            execute('DELETE FROM events WHERE video_id=?', (ident,))
            execute('DELETE FROM videos WHERE id=?', (ident,))
        execute('DELETE FROM raw_results WHERE video_id=?', (ident,))
        RAW_CACHE.pop(ident, None)
        JOBS.pop(ident, None)
    s = get_settings()
    s['roi'].pop(ident, None)
    s['plan'].pop(ident, None)
    put_settings(s)
    broadcast({'type': 'refresh'})


@app.post('/api/cameras/{ident}/analyze', status_code=202)
def camera_analyze(ident: str):
    _row(ident)
    return {'started': start_job(ident)}


def _ranged(path: Path, mime: str, header: str | None):
    size = path.stat().st_size
    start, end, status = 0, size - 1, 200
    if header and header.startswith('bytes='):
        a, _, b = header[6:].partition('-')
        try:
            if a:
                start = int(a)
                end = int(b) if b else size - 1
            elif b:
                start = max(0, size - int(b))
            status = 206
        except ValueError:
            raise HTTPException(416, '잘못된 Range')
        end = min(end, size - 1)
        if start > end:
            raise HTTPException(416, '잘못된 Range')

    def body():
        # open per chunk: a paused player must not keep the file locked, or it could not be deleted
        pos, left = start, end - start + 1
        while left > 0:
            try:
                with path.open('rb') as f:
                    f.seek(pos)
                    chunk = f.read(min(1024 * 1024, left))
            except FileNotFoundError:
                break
            if not chunk:
                break
            pos += len(chunk)
            left -= len(chunk)
            yield chunk

    headers = {'Accept-Ranges': 'bytes', 'Content-Length': str(end - start + 1)}
    if status == 206:
        headers['Content-Range'] = f'bytes {start}-{end}/{size}'
    return StreamingResponse(body(), status_code=status, media_type=mime, headers=headers)


@app.get('/api/cameras/{ident}/file')
def camera_file(ident: str, request: Request):
    row = _row(ident)
    path = video_path(row)
    if not path.is_file():
        raise HTTPException(404, '영상 파일 없음')
    return _ranged(path, row['mime'], request.headers.get('range'))


@app.get('/api/cameras/{ident}/frame')
def camera_frame(ident: str, t: float = 0.0):
    row = _row(ident)
    try:
        import cv2
        cap = cv2.VideoCapture(str(video_path(row)))
        try:
            cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, t) * 1000)
            ok, frame = cap.read()
        finally:
            cap.release()
        if not ok:
            raise ValueError
        ok, buf = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
        return Response(buf.tobytes(), media_type='image/jpeg')
    except Exception:
        raise HTTPException(404, '프레임을 읽을 수 없습니다')


@app.get('/api/cameras/{ident}/state')
def camera_state(ident: str):
    row = _row(ident)
    raw = load_raw(ident)
    settings = get_settings()
    built = fusion.build_timeline(raw, settings, get_keywords(), ident)
    return {'camera': camera_info(row, settings), 'interval': built['interval'], 'timeline': built['timeline'],
            'audio_chunks': built['audio_chunks'], 'meta': raw.get('meta') or {}}


# ------------------------------------------------------------ live webcam
# The browser grabs webcam frames and posts them one at a time (JPEG). Each frame runs through
# the fire + smoke models; the last LIVE_KEEP samples go through the same fusion rules as uploaded
# videos (consecutive confirmation, night threshold, ROI 'webcam', weights, levels).
LIVE = {}
LIVE_LOCK = threading.Lock()
LIVE_KEEP = 120          # samples kept per session (~60 s at 2 fps)
LIVE_MIN_GAP = 0.2       # seconds; keeps timeline keys (t*10) unique if frames arrive too fast
LIVE_IDLE = 30.0         # seconds without frames before a session is dropped
LIVE_CLOSE_GAP = 2.0     # seconds of 'normal' that end an alarm episode (same as build_episodes)
LIVE_MAX_BYTES = 8 * 1024 * 1024
# Microphone: the browser posts overlapping windows of 16 kHz mono int16 PCM. A window's result is
# known only after it ends, so it is held for LIVE_AUDIO_HOLD seconds to reach the current frame.
LIVE_AUDIO_RATE = 16000
LIVE_AUDIO_MAX_SEC = 15.0
LIVE_AUDIO_HOLD = 4.0
LIVE_AUDIO_KEEP = 40     # windows kept per session
LIVE_AUDIO_LOG = []      # newest last; shown in the audio log panel as '웹캠'
LIVE_AUDIO_LOG_MAX = 200


def _live_close(s):
    """End the open alarm of a session (if any)."""
    if s.get('event'):
        s['event'] = None
        broadcast({'type': 'refresh'})


def _live_sweep():
    cutoff = time.monotonic() - LIVE_IDLE
    with LIVE_LOCK:
        stale = [k for k, s in LIVE.items() if s['touched'] < cutoff]
        for k in stale:
            _live_close(LIVE.pop(k))


def _live_session(key):
    with LIVE_LOCK:
        s = LIVE.get(key)
        if s is None:
            s = LIVE[key] = {'start': time.monotonic(), 'fire': [], 'smoke': [], 'prev': None, 'audio': [],
                             'event': None, 'lock': threading.Lock(), 'alock': threading.Lock(),
                             'touched': time.monotonic()}
        s['touched'] = time.monotonic()
        return s


def _live_event(s, frame, cur):
    """Open / grow / close the event for the current alarm episode."""
    ev = s['event']
    alarm = cur['level'] != 'normal'
    if not alarm:
        if ev and cur['t'] - ev['last'] > LIVE_CLOSE_GAP:
            _live_close(s)
        return
    if ev and cur['t'] - ev['last'] > LIVE_CLOSE_GAP:
        _live_close(s)
        ev = None
    if ev is None:
        snap = draw_snapshot(WEBCAM_ID, frame, cur)
        eid, _ = execute('INSERT INTO events(video_id,kind,level,start_sec,end_sec,peak_sec,peak_risk,snapshot,created_at) '
                         'VALUES(?,?,?,?,?,?,?,?,?)',
                         (WEBCAM_ID, ','.join(cur['parts']), cur['level'], cur['t'], cur['t'], cur['t'],
                          cur['risk'], snap, now()))
        s['event'] = {'id': eid, 'last': cur['t'], 'peak_risk': cur['risk'], 'level': cur['level'],
                      'parts': set(cur['parts']), 'snapshot': snap}
        broadcast({'type': 'refresh'})
        return
    ev['last'] = cur['t']
    changed = False
    if fusion.LEVELS.index(cur['level']) > fusion.LEVELS.index(ev['level']):
        ev['level'], changed = cur['level'], True
    if not set(cur['parts']) <= ev['parts']:
        ev['parts'] |= set(cur['parts'])
        changed = True
    if cur['risk'] > ev['peak_risk']:
        ev['peak_risk'] = cur['risk']
        if ev['snapshot']:  # overwrite the same file so the event keeps one picture of its peak
            draw_snapshot(WEBCAM_ID, frame, cur, ev['snapshot'])
        execute('UPDATE events SET peak_sec=?,peak_risk=? WHERE id=?', (cur['t'], cur['risk'], ev['id']))
    parts = [p for p in fusion.PARTS if p in ev['parts']]
    execute('UPDATE events SET end_sec=?,level=?,kind=? WHERE id=?',
            (cur['t'], ev['level'], ','.join(parts), ev['id']))
    if changed:
        broadcast({'type': 'refresh'})


def live_process(key, data):
    import cv2
    import numpy as np
    frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        raise HTTPException(400, '이미지를 읽을 수 없습니다 (JPEG/PNG)')
    s = _live_session(key)
    with s['lock']:
        t = time.monotonic() - s['start']
        if s['fire']:
            t = max(t, s['fire'][-1]['t'] + LIVE_MIN_GAP)
        t = round(t, 2)
        began = time.perf_counter()
        s['prev'], fire = fire_live.detect_frame(frame, s['prev'])
        smoke = smoke_live.detect_frame(frame)
        ms = round((time.perf_counter() - began) * 1000)
        s['fire'] = (s['fire'] + [{'t': t, **fire}])[-LIVE_KEEP:]
        s['smoke'] = (s['smoke'] + [{'t': t, **smoke}])[-LIVE_KEEP:]
        interval = (s['fire'][-1]['t'] - s['fire'][0]['t']) / (len(s['fire']) - 1) if len(s['fire']) > 1 else 0.5
        raw = {'fire': {'interval': interval, 'frames': s['fire']}, 'smoke': {'interval': interval, 'frames': s['smoke']},
               'audio': {'chunks': list(s['audio'])}}
        built = fusion.build_timeline(raw, get_settings(), get_keywords(), WEBCAM_ID)
        cur = built['timeline'][-1]
        _live_event(s, frame, cur)
        h, w = frame.shape[:2]
        # Only the newest sample keeps its boxes/polygons; older ones feed the gauge history and spark line.
        light = [{**x, 'fire': {**x['fire'], 'boxes': []}, 'smoke': {**x['smoke'], 'regions': []}}
                 for x in built['timeline'][:-1]]
        return {'t': t, 'interval': built['interval'], 'timeline': light + [cur], 'infer_ms': ms,
                'size': {'width': w, 'height': h}, 'event_id': s['event']['id'] if s['event'] else None}


@app.post('/api/live/frame')
async def live_frame(request: Request, session: str = 'default'):
    if not 1 <= len(session) <= 64:
        raise HTTPException(422, 'session 길이는 1~64자')
    data = await request.body()
    if not data:
        raise HTTPException(400, '빈 이미지')
    if len(data) > LIVE_MAX_BYTES:
        raise HTTPException(413, '이미지가 너무 큽니다')
    _live_sweep()
    try:
        return await run_in_threadpool(live_process, session, data)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(503, f'실시간 분석 실패: {type(e).__name__}: {str(e)[:160]}')


def live_audio_process(key, data):
    import numpy as np
    if len(data) % 2:
        raise HTTPException(400, '16비트 PCM이 아닙니다')
    samples = np.frombuffer(data, '<i2').astype(np.float32) / 32768.0
    if len(samples) < LIVE_AUDIO_RATE // 2:
        raise HTTPException(400, '0.5초보다 짧은 소리')
    s = _live_session(key)
    with s['alock']:  # windows of one session are handled in order
        end = time.monotonic() - s['start']
        start = max(0.0, end - len(samples) / LIVE_AUDIO_RATE)
        settings = get_settings()
        began = time.perf_counter()
        if settings['audio']['enabled']:
            item = analyze_chunk(samples, settings['audio']['noise_comp'], LIVE_AUDIO_RATE)
        else:
            item = {'rms': round(float(np.sqrt(np.mean(samples ** 2))), 5), 'transcript': '', 'sound_events': []}
        ms = round((time.perf_counter() - began) * 1000)
        # 'end' is pushed past the moment the result arrived so the next video frames carry it
        chunk = {'start': round(start, 2), 'end': round(time.monotonic() - s['start'] + LIVE_AUDIO_HOLD, 2), **item}
        s['audio'] = (s['audio'] + [chunk])[-LIVE_AUDIO_KEEP:]
        thr = settings['audio']['event_threshold']
        events = [e for e in item['sound_events'] if e.get('score', 0) >= thr]
        matches = fusion.match_keywords(item['transcript'], get_keywords())
        if item['transcript'] or events:
            LIVE_AUDIO_LOG.append({'camera_id': WEBCAM_ID, 'camera': WEBCAM_LABEL, 'live': True, 'at': now(),
                                   'start': round(start, 2), 'end': round(end, 2), 'text': item['transcript'],
                                   'events': events, 'matches': matches})
            del LIVE_AUDIO_LOG[:-LIVE_AUDIO_LOG_MAX]
            broadcast({'type': 'refresh'})
        return {'rms': item['rms'], 'text': item['transcript'], 'events': events, 'matches': matches,
                'infer_ms': ms, 'enabled': settings['audio']['enabled']}


@app.post('/api/live/audio')
async def live_audio(request: Request, session: str = 'default'):
    if not 1 <= len(session) <= 64:
        raise HTTPException(422, 'session 길이는 1~64자')
    data = await request.body()
    if not data:
        raise HTTPException(400, '빈 소리')
    if len(data) > LIVE_AUDIO_MAX_SEC * LIVE_AUDIO_RATE * 2:
        raise HTTPException(413, f'소리 조각은 {LIVE_AUDIO_MAX_SEC:.0f}초 이하로 보내 주세요')
    try:
        return await run_in_threadpool(live_audio_process, session, data)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(503, f'음향 분석 실패: {type(e).__name__}: {str(e)[:160]}')


@app.post('/api/live/stop', status_code=204)
def live_stop(session: str = 'default'):
    with LIVE_LOCK:
        s = LIVE.pop(session, None)
    if s:
        with s['lock']:
            _live_close(s)


# ------------------------------------------------------------ audio log
@app.get('/api/audio-logs')
def audio_logs():
    settings = get_settings()
    keywords = get_keywords()
    thr = settings['audio']['event_threshold']
    out = list(reversed(LIVE_AUDIO_LOG))  # webcam microphone, newest first
    for r in query('SELECT id,label,name FROM videos ORDER BY created_at'):
        for ch in (load_raw(r['id']).get('audio') or {}).get('chunks', []):
            events = [e for e in ch.get('sound_events', []) if e.get('score', 0) >= thr]
            if not ch.get('transcript') and not events:
                continue
            out.append({'camera_id': r['id'], 'camera': r.get('label') or r['name'], 'start': ch['start'],
                        'end': ch['end'], 'text': ch.get('transcript', ''), 'events': events,
                        'matches': fusion.match_keywords(ch.get('transcript', ''), keywords)})
    return out[:500]


# ------------------------------------------------------------ events
def event_row(e):
    live = e['video_id'] == WEBCAM_ID
    cam = [] if live else query('SELECT label,name FROM videos WHERE id=?', (e['video_id'],))
    meta = {} if live else (load_raw(e['video_id']).get('meta') or {})
    duration = meta.get('duration') or e['end_sec'] + CLIP_PAD
    return {'id': e['id'], 'camera_id': e['video_id'], 'live': live,
            'camera': WEBCAM_LABEL if live else (cam[0].get('label') or cam[0]['name']) if cam else '(삭제된 카메라)',
            'parts': [p for p in e['kind'].split(',') if p], 'level': e['level'],
            'start': e['start_sec'], 'end': e['end_sec'], 'peak': e['peak_sec'], 'risk': e['peak_risk'],
            'status': e['status'], 'retrain': bool(e['retrain']), 'created_at': e['created_at'],
            'snapshot_url': f"/api/events/{e['id']}/snapshot" if e['snapshot'] else None,
            'clip': None if live else
            {'start': max(0.0, e['start_sec'] - CLIP_PAD), 'end': min(duration, e['end_sec'] + CLIP_PAD)}}


@app.get('/api/events')
def events(status: str | None = None, limit: int = 200):
    sql, args = 'SELECT * FROM events', []
    if status in ('unconfirmed', 'confirmed', 'false_positive'):
        sql += ' WHERE status=?'
        args.append(status)
    sql += ' ORDER BY created_at DESC, peak_risk DESC LIMIT ?'
    args.append(max(1, min(limit, 500)))
    return [event_row(e) for e in query(sql, args)]


def _event(ident):
    rows = query('SELECT * FROM events WHERE id=?', (ident,))
    if not rows:
        raise HTTPException(404, '이벤트 없음')
    return rows[0]


@app.get('/api/events/{ident}/snapshot')
def event_snapshot(ident: int):
    e = _event(ident)
    path = SNAPS / (e['snapshot'] or '')
    if not e['snapshot'] or not path.is_file():
        raise HTTPException(404, '스냅샷 없음')
    return Response(path.read_bytes(), media_type='image/jpeg')


class EventPatch(BaseModel):
    status: Literal['unconfirmed', 'confirmed', 'false_positive']


@app.patch('/api/events/{ident}')
def event_review(ident: int, body: EventPatch):
    e = _event(ident)
    retrain = e['retrain']
    stem = f'event_{ident}'
    if body.status == 'false_positive' and e['snapshot'] and (SNAPS / e['snapshot']).is_file():
        # a false alarm is a hard negative: the image with an empty label file
        (RETRAIN / 'images' / f'{stem}.jpg').write_bytes((SNAPS / e['snapshot']).read_bytes())
        (RETRAIN / 'labels' / f'{stem}.txt').write_text('')
        retrain = 1
    elif body.status != 'false_positive' and retrain:
        (RETRAIN / 'images' / f'{stem}.jpg').unlink(missing_ok=True)
        (RETRAIN / 'labels' / f'{stem}.txt').unlink(missing_ok=True)
        retrain = 0
    execute('UPDATE events SET status=?,retrain=?,reviewed_at=? WHERE id=?',
            (body.status, retrain, None if body.status == 'unconfirmed' else now(), ident))
    broadcast({'type': 'refresh'})
    return event_row(_event(ident))


# ------------------------------------------------------------ settings API
@app.get('/api/settings')
def settings_get():
    return get_settings()


@app.put('/api/settings')
def settings_put(body: dict):
    clean = fusion.sanitize(fusion.merge(get_settings(), body))
    put_settings(clean)
    refuse_all_async()
    return clean


# ------------------------------------------------------------ keywords API
@app.get('/api/keywords')
def keywords_list():
    return get_keywords()


@app.post('/api/keywords', status_code=201)
def keyword_add(k: Keyword):
    word = k.word.strip()
    if not word:
        raise HTTPException(422, '빈 단어')
    try:
        i, _ = execute('INSERT INTO keywords(word,severity,category,aliases) VALUES(?,?,?,?)',
                       (word, k.severity, k.category, json.dumps(_clean_aliases(k), ensure_ascii=False)))
    except sqlite3.IntegrityError:
        raise HTTPException(409, '이미 등록된 단어입니다')
    refuse_all_async()
    return {'id': i, 'word': word, 'severity': k.severity, 'category': k.category, 'aliases': _clean_aliases(k)}


@app.patch('/api/keywords/{ident}')
def keyword_edit(ident: int, k: Keyword):
    try:
        _, n = execute('UPDATE keywords SET word=?,severity=?,category=?,aliases=? WHERE id=?',
                       (k.word.strip(), k.severity, k.category, json.dumps(_clean_aliases(k), ensure_ascii=False), ident))
    except sqlite3.IntegrityError:
        raise HTTPException(409, '이미 등록된 단어입니다')
    if not n:
        raise HTTPException(404, '단어 없음')
    refuse_all_async()
    return {'id': ident, 'word': k.word.strip(), 'severity': k.severity, 'category': k.category,
            'aliases': _clean_aliases(k)}


@app.delete('/api/keywords/{ident}', status_code=204)
def keyword_delete(ident: int):
    _, n = execute('DELETE FROM keywords WHERE id=?', (ident,))
    if not n:
        raise HTTPException(404, '단어 없음')
    refuse_all_async()


@app.post('/api/keywords/defaults')
def keyword_defaults():
    have = {k['word'] for k in get_keywords()}
    for w, sev, cat, al in DEFAULT_KEYWORDS:
        if w not in have:
            execute('INSERT INTO keywords(word,severity,category,aliases) VALUES(?,?,?,?)',
                    (w, sev, cat, json.dumps(al, ensure_ascii=False)))
    refuse_all_async()
    return get_keywords()


@app.post('/api/keywords/test')
def keyword_test(body: SentenceIn):
    return {'matches': fusion.match_keywords(body.text, get_keywords())}

"""CCTV AI fire-watch API: cameras (uploaded videos), fused detections, events, settings."""
import asyncio
import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, File, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

import fusion
from audio_model import analyze_video_audio, detector
from fire_model import fire_detector
from smoke_model import smoke_detector

ROOT = Path(os.getenv('FIRE_DATA_DIR', Path(__file__).parent / 'data'))
ROOT.mkdir(parents=True, exist_ok=True)
VIDEOS = ROOT / 'videos'
SNAPS = ROOT / 'snapshots'
RETRAIN = ROOT / 'retrain'
for d in (VIDEOS, SNAPS, RETRAIN / 'images', RETRAIN / 'labels'):
    d.mkdir(parents=True, exist_ok=True)
DB = ROOT / 'app.db'
CLIP_PAD = 10.0  # seconds kept before / after an alarm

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
        import numpy as np
        cap = cv2.VideoCapture(str(path))
        try:
            cap.set(cv2.CAP_PROP_POS_MSEC, ep['peak_t'] * 1000)
            ok, frame = cap.read()
        finally:
            cap.release()
        if not ok:
            return None
        h, w = frame.shape[:2]
        peak = ep['peak']
        for r in peak['smoke']['regions']:
            pts = np.array([[p['x'] * w, p['y'] * h] for p in r['polygon']], dtype=np.int32)
            cv2.polylines(frame, [pts], True, (60, 140, 255), max(2, w // 400))
        for b in peak['fire']['boxes']:
            x1, y1 = int(b['x'] * w), int(b['y'] * h)
            x2, y2 = int((b['x'] + b['w']) * w), int((b['y'] + b['h']) * h)
            cv2.rectangle(frame, (x1, y1), (x2, y2), (45, 45, 235), max(2, w // 300))
        if w > 640:
            frame = cv2.resize(frame, (640, int(h * 640 / w)))
        name = f'{vid}_{uuid.uuid4().hex[:8]}.jpg'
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
        steps = [('fire', '불꽃', lambda: fire_detector.analyze(path)),
                 ('smoke', '연기', lambda: smoke_detector.analyze(path)),
                 ('audio', '음향', lambda: analyze_video_audio(path, settings['audio']['noise_comp']))]
        for key, label, fn in steps:
            job['stage'] = key
            broadcast({'type': 'refresh'})
            try:
                res = fn()
                if key == 'fire':
                    raw['meta'] = res.pop('meta')
                raw[key] = res
            except Exception as e:  # keep going: one failing model must not hide the others
                job['errors'].append(f'{label} 분석 실패: {type(e).__name__}: {str(e)[:160]}')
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
        n = query('SELECT COUNT(*) AS n FROM videos')[0]['n'] + 1
        execute('INSERT INTO videos(id,name,filename,mime,created_at,label) VALUES(?,?,?,?,?,?)',
                (ident, Path(file.filename or 'video').name[:200], dest.name, file.content_type, now(),
                 f'CCTV-{n:03d}'))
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


@app.delete('/api/cameras/{ident}', status_code=204)
def camera_delete(ident: str):
    row = _row(ident)
    with EVENT_LOCK:
        for e in query('SELECT snapshot FROM events WHERE video_id=?', (ident,)):
            if e['snapshot']:
                (SNAPS / e['snapshot']).unlink(missing_ok=True)
        execute('DELETE FROM events WHERE video_id=?', (ident,))
    execute('DELETE FROM raw_results WHERE video_id=?', (ident,))
    execute('DELETE FROM videos WHERE id=?', (ident,))
    RAW_CACHE.pop(ident, None)
    video_path(row).unlink(missing_ok=True)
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
        with path.open('rb') as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = f.read(min(1024 * 1024, left))
                if not chunk:
                    break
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


# ------------------------------------------------------------ audio log
@app.get('/api/audio-logs')
def audio_logs():
    settings = get_settings()
    keywords = get_keywords()
    thr = settings['audio']['event_threshold']
    out = []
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
    cam = query('SELECT label,name FROM videos WHERE id=?', (e['video_id'],))
    meta = (load_raw(e['video_id']).get('meta') or {})
    duration = meta.get('duration') or e['end_sec'] + CLIP_PAD
    return {'id': e['id'], 'camera_id': e['video_id'],
            'camera': (cam[0].get('label') or cam[0]['name']) if cam else '(삭제된 카메라)',
            'parts': [p for p in e['kind'].split(',') if p], 'level': e['level'],
            'start': e['start_sec'], 'end': e['end_sec'], 'peak': e['peak_sec'], 'risk': e['peak_risk'],
            'status': e['status'], 'retrain': bool(e['retrain']), 'created_at': e['created_at'],
            'snapshot_url': f"/api/events/{e['id']}/snapshot" if e['snapshot'] else None,
            'clip': {'start': max(0.0, e['start_sec'] - CLIP_PAD), 'end': min(duration, e['end_sec'] + CLIP_PAD)}}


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

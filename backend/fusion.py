"""Pure-Python fusion logic: raw model output + settings -> timeline, risk, episodes.

No heavy dependencies here (no numpy/cv2/fastapi) so it can be unit-tested anywhere.

Raw layout (stored per camera):
  meta   {fps, width, height, duration}
  fire   {interval, frames:[{t, boxes:[{c,x,y,w,h}], luma, sat, diff, std}]}
  smoke  {interval, frames:[{t, regions:[{c, area_pct, polygon:[{x,y}]}]}]}
  audio  {has_audio, rms, chunk_seconds, chunks:[{start,end,rms,transcript,sound_events:[{label,score}]}]}
"""
import copy

LEVELS = ['normal', 'caution', 'warning', 'danger']
LEVEL_KO = {'normal': '정상', 'caution': '주의', 'warning': '경고', 'danger': '위험'}
PART_KO = {'fire': '불꽃', 'smoke': '연기', 'audio': '음향'}
PARTS = ('fire', 'smoke', 'audio')

# Raw detections are stored down to this confidence so settings can be changed
# afterwards without running the models again.
RAW_CONF_FLOOR = 0.10

DEFAULTS = {
    'fire': {'enabled': True, 'conf': 0.30, 'conf_night': 0.22, 'min_box_pct': 0.05,
             'consecutive': 3, 'night': 'auto'},
    'smoke': {'enabled': True, 'conf': 0.25, 'area_pct': 1.0, 'consecutive': 3},
    'audio': {'enabled': True, 'event_threshold': 0.30, 'noise_comp': True},
    'fusion': {'weights': {'fire': 0.90, 'smoke': 0.70, 'audio': 0.60},
               'levels': {'caution': 30, 'warning': 55, 'danger': 75},
               'danger_needs_two': True},
    'roi': {},   # camera_id -> [ [ [x,y], ... ], ... ]   (areas to ignore for smoke)
    'plan': {},  # camera_id -> {x, y}                   (floor-plan position, 0..1)
}

# (min, max) for numeric leaves, tuple of choices for strings
RANGES = {
    ('fire', 'conf'): (RAW_CONF_FLOOR, 0.95),
    ('fire', 'conf_night'): (RAW_CONF_FLOOR, 0.95),
    ('fire', 'min_box_pct'): (0.0, 20.0),
    ('fire', 'consecutive'): (1, 30),
    ('fire', 'night'): ('auto', 'on', 'off'),
    ('smoke', 'conf'): (RAW_CONF_FLOOR, 0.95),
    ('smoke', 'area_pct'): (0.1, 50.0),
    ('smoke', 'consecutive'): (1, 30),
    ('audio', 'event_threshold'): (0.30, 0.99),
    ('fusion', 'weights', 'fire'): (0.0, 1.0),
    ('fusion', 'weights', 'smoke'): (0.0, 1.0),
    ('fusion', 'weights', 'audio'): (0.0, 1.0),
    ('fusion', 'levels', 'caution'): (1, 98),
    ('fusion', 'levels', 'warning'): (2, 99),
    ('fusion', 'levels', 'danger'): (3, 100),
}


def merge(base, over):
    """Recursive dict merge (over wins). Returns a new dict."""
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _clamp_leaf(path, default, value):
    rng = RANGES.get(path)
    if isinstance(default, bool):
        return bool(value)
    if isinstance(default, str):
        return value if (rng and value in rng) else default
    if isinstance(default, int):
        try:
            v = int(round(float(value)))
        except (TypeError, ValueError):
            return default
    else:
        try:
            v = float(value)
        except (TypeError, ValueError):
            return default
    if rng:
        v = max(rng[0], min(rng[1], v))
    return v


def _sanitize_tree(path, default, over):
    out = {}
    for k, d in default.items():
        p = path + (k,)
        if isinstance(d, dict):
            out[k] = _sanitize_tree(p, d, (over or {}).get(k) if isinstance(over, dict) else None)
        else:
            has = isinstance(over, dict) and k in over
            out[k] = _clamp_leaf(p, d, over[k]) if has else d
    return out


def _clean_roi(roi):
    out = {}
    if not isinstance(roi, dict):
        return out
    for cam, polys in roi.items():
        good = []
        for poly in polys if isinstance(polys, list) else []:
            pts = []
            for pt in poly if isinstance(poly, list) else []:
                try:
                    x, y = float(pt[0]), float(pt[1])
                except (TypeError, ValueError, IndexError, KeyError):
                    continue
                pts.append([max(0.0, min(1.0, x)), max(0.0, min(1.0, y))])
            if len(pts) >= 3:
                good.append(pts)
        if good:
            out[str(cam)] = good
    return out


def _clean_plan(plan):
    out = {}
    if not isinstance(plan, dict):
        return out
    for cam, pos in plan.items():
        try:
            x, y = float(pos['x']), float(pos['y'])
        except (TypeError, ValueError, KeyError):
            continue
        out[str(cam)] = {'x': max(0.0, min(1.0, x)), 'y': max(0.0, min(1.0, y))}
    return out


def sanitize(over):
    """Merge user settings onto defaults, clamp every value, keep level thresholds ordered."""
    over = over if isinstance(over, dict) else {}
    clean = _sanitize_tree((), {k: v for k, v in DEFAULTS.items() if k not in ('roi', 'plan')}, over)
    lv = clean['fusion']['levels']
    lv['warning'] = max(lv['warning'], lv['caution'] + 1)
    lv['danger'] = max(lv['danger'], lv['warning'] + 1)
    clean['roi'] = _clean_roi(over.get('roi', {}))
    clean['plan'] = _clean_plan(over.get('plan', {}))
    return clean


# ---------------------------------------------------------------- geometry
def point_in_poly(x, y, poly):
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i][0], poly[i][1]
        xj, yj = poly[j][0], poly[j][1]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi:
            inside = not inside
        j = i
    return inside


def centroid(points):
    n = len(points) or 1
    return sum(p[0] for p in points) / n, sum(p[1] for p in points) / n


def _in_any_roi(x, y, rois):
    return any(point_in_poly(x, y, poly) for poly in rois)


# ---------------------------------------------------------------- helpers
def confirm_runs(hits, n):
    """Mark every sample that belongs to a run of >= n consecutive hits."""
    out = [False] * len(hits)
    i = 0
    while i < len(hits):
        if not hits[i]:
            i += 1
            continue
        j = i
        while j < len(hits) and hits[j]:
            j += 1
        if j - i >= n:
            for k in range(i, j):
                out[k] = True
        i = j
    return out


def is_night(frame, mode):
    if mode == 'on':
        return True
    if mode == 'off':
        return False
    luma, sat = frame.get('luma'), frame.get('sat')
    if luma is None:
        return False
    return luma < 70 or (sat is not None and sat < 14)


def match_keywords(text, keywords):
    """keywords: [{word, severity, category, aliases:[...]}] -> matched entries."""
    if not text:
        return []
    squashed = ''.join(text.split()).casefold()
    found = []
    for kw in keywords:
        terms = [kw['word']] + list(kw.get('aliases') or [])
        for term in terms:
            t = ''.join(str(term).split()).casefold()
            if t and t in squashed:
                found.append({'word': kw['word'], 'severity': kw['severity'],
                              'category': kw.get('category', 'fire'), 'heard': term})
                break
    return found


def _grid(raw):
    """Sample times: prefer the fire pass, then smoke."""
    for part in ('fire', 'smoke'):
        d = raw.get(part)
        if d and d.get('frames'):
            return [f['t'] for f in d['frames']], d.get('interval') or 0.5
    return [], 0.5


def _by_t(frames):
    return {round(f['t'] * 10): f for f in frames or []}


def _level_for(risk, levels):
    if risk >= levels['danger']:
        return 'danger'
    if risk >= levels['warning']:
        return 'warning'
    if risk >= levels['caution']:
        return 'caution'
    return 'normal'


# ---------------------------------------------------------------- timeline
def build_timeline(raw, settings, keywords, camera_id=None):
    cfg = sanitize(settings)
    times, interval = _grid(raw)
    fire_raw = _by_t((raw.get('fire') or {}).get('frames'))
    smoke_raw = _by_t((raw.get('smoke') or {}).get('frames'))
    chunks = (raw.get('audio') or {}).get('chunks') or []
    rois = cfg['roi'].get(str(camera_id), []) if camera_id else []
    fc, sc = cfg['fire'], cfg['smoke']
    w = cfg['fusion']['weights']

    # ---- fire: per-sample hit -> consecutive confirmation
    fire_boxes, fire_hits = [], []
    for t in times:
        f = fire_raw.get(round(t * 10))
        valid = []
        if fc['enabled'] and f:
            thr = fc['conf_night'] if is_night(f, fc['night']) else fc['conf']
            for b in f.get('boxes', []):
                if b['c'] >= thr and b['w'] * b['h'] * 100 >= fc['min_box_pct']:
                    valid.append(b)
        fire_boxes.append(valid)
        fire_hits.append(bool(valid))
    fire_ok = confirm_runs(fire_hits, fc['consecutive'])

    # ---- smoke: ratio from regions above conf and outside ROI
    smoke_ratio, smoke_regions, smoke_hits = [], [], []
    for t in times:
        s = smoke_raw.get(round(t * 10))
        regs, ratio = [], 0.0
        if sc['enabled'] and s:
            for r in s.get('regions', []):
                if r['c'] < sc['conf'] or not r.get('polygon'):
                    continue
                pts = [[p['x'], p['y']] for p in r['polygon']]
                cx, cy = centroid(pts)
                if _in_any_roi(cx, cy, rois):
                    continue
                regs.append(r)
                ratio += r.get('area_pct', 0.0)
        ratio = min(100.0, ratio)
        smoke_ratio.append(ratio)
        smoke_regions.append(regs)
        smoke_hits.append(ratio >= sc['area_pct'])
    smoke_ok = confirm_runs(smoke_hits, sc['consecutive'])

    # ---- audio: chunk -> score on the samples it covers
    audio_by_chunk = []
    ac = cfg['audio']
    for ch in chunks:
        hits = match_keywords(ch.get('transcript', ''), keywords) if ac['enabled'] else []
        events = [e for e in ch.get('sound_events', []) if e.get('score', 0) >= ac['event_threshold']] \
            if ac['enabled'] else []
        score = 0.0
        if hits:
            score = max(1.0 if h['severity'] == 'warning' else 0.6 for h in hits)
        if events:
            score = max(score, 0.9)
        audio_by_chunk.append({'start': ch['start'], 'end': ch['end'], 'score': score,
                               'matches': hits, 'events': events, 'text': ch.get('transcript', '')})

    timeline = []
    for i, t in enumerate(times):
        # fire
        fire_score = max((b['c'] for b in fire_boxes[i]), default=0.0) if fire_ok[i] else 0.0
        fire_item = {'active': fire_ok[i], 'score': round(fire_score, 3),
                     'boxes': [{'c': round(b['c'], 3), 'x': b['x'], 'y': b['y'], 'w': b['w'], 'h': b['h'],
                                'pending': not fire_ok[i]} for b in fire_boxes[i]]}
        # smoke
        ratio = smoke_ratio[i]
        smoke_score = 0.0
        if smoke_ok[i]:
            smoke_score = min(1.0, 0.45 + 0.55 * min(1.0, ratio / (sc['area_pct'] * 6)))
        back = max(0, i - 6)
        delta = ratio - smoke_ratio[back] if i > back else 0.0
        trend = 'up' if delta > 0.5 else 'down' if delta < -0.5 else 'flat'
        smoke_item = {'active': smoke_ok[i], 'score': round(smoke_score, 3), 'ratio': round(ratio, 3),
                      'trend': trend,
                      'regions': [{'c': round(r['c'], 3), 'polygon': r['polygon'], 'pending': not smoke_ok[i]}
                                  for r in smoke_regions[i]]}
        # audio
        a = next((x for x in audio_by_chunk if x['start'] <= t < x['end'] and x['score'] > 0), None)
        audio_item = {'active': bool(a), 'score': a['score'] if a else 0.0,
                      'text': a['text'] if a else '', 'matches': a['matches'] if a else [],
                      'events': a['events'] if a else []}

        survive = 1.0
        active = []
        for name, item in (('fire', fire_item), ('smoke', smoke_item), ('audio', audio_item)):
            if item['score'] > 0:
                survive *= 1.0 - w[name] * item['score']
                active.append(name)
        risk = round(100.0 * (1.0 - survive), 1)
        level = _level_for(risk, cfg['fusion']['levels'])
        if level == 'danger' and cfg['fusion']['danger_needs_two'] and len(active) < 2:
            level = 'warning'
        timeline.append({'t': round(t, 2), 'fire': fire_item, 'smoke': smoke_item, 'audio': audio_item,
                         'risk': risk, 'level': level, 'parts': active})
    return {'interval': interval, 'timeline': timeline, 'audio_chunks': audio_by_chunk, 'settings': cfg}


def build_episodes(timeline, interval, merge_gap=2.0):
    """Group consecutive non-normal samples into alarm episodes."""
    episodes, cur = [], None
    for item in timeline:
        if item['level'] == 'normal':
            if cur and item['t'] - cur['_last'] > merge_gap:
                episodes.append(cur)
                cur = None
            continue
        if cur and item['t'] - cur['_last'] > merge_gap:
            episodes.append(cur)
            cur = None
        if cur is None:
            cur = {'start': item['t'], '_last': item['t'], 'peak_risk': 0.0, 'peak_t': item['t'],
                   'level': 'caution', 'parts': set(), 'peak': item}
        cur['_last'] = item['t']
        if item['risk'] >= cur['peak_risk']:
            cur['peak_risk'], cur['peak_t'], cur['peak'] = item['risk'], item['t'], item
        if LEVELS.index(item['level']) > LEVELS.index(cur['level']):
            cur['level'] = item['level']
        cur['parts'].update(item['parts'])
    if cur:
        episodes.append(cur)
    out = []
    for e in episodes:
        out.append({'start': e['start'], 'end': round(e['_last'] + interval, 2), 'peak_t': e['peak_t'],
                    'peak_risk': e['peak_risk'], 'level': e['level'],
                    'parts': [p for p in PARTS if p in e['parts']], 'peak': e['peak']})
    return out


# ---------------------------------------------------------------- health
def diagnose(raw, online=True):
    """Camera problems the operator should know about."""
    issues = []
    if not online:
        return ['disconnected']
    fire = (raw.get('fire') or {}).get('frames') or []
    n = len(fire)
    if n >= 4:
        frozen = sum(1 for f in fire[1:] if f.get('diff') is not None and f['diff'] < 0.05)
        dark = sum(1 for f in fire if (f.get('luma') is not None and f['luma'] < 12)
                   or (f.get('std') is not None and f['std'] < 4))
        if frozen / (n - 1) > 0.8:
            issues.append('frozen')
        if dark / n > 0.8:
            issues.append('blocked')
    audio = raw.get('audio')
    if audio is not None and (not audio.get('has_audio') or audio.get('rms', 0) < 0.002):
        issues.append('no_audio')
    return issues


def merge_label(parts):
    return '+'.join(PART_KO[p] for p in parts) or '-'

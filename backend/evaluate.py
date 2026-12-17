"""정량 평가: 라벨이 붙은 테스트 영상으로 감지 성능을 숫자로 뽑습니다.

폴더 구조 (기본값: 프로젝트 옆의 test-videos/)
    test-videos/<분류>/pos/*.mp4   화재 장면 (분류: fire, smoke ...)
    test-videos/<분류>/neg/*.mp4   화재가 아닌 장면

사용법 (backend 폴더에서)
    python evaluate.py                       # 기본 설정으로 평가
    python evaluate.py --audio               # 음향(Whisper)까지 포함
    python evaluate.py --settings db         # 앱에 저장된 설정·키워드로 평가
    python evaluate.py --sweep               # 불꽃·연기 신뢰도 임계값별 성능표
    python evaluate.py --benchmark           # 기존 순차 분석 vs 동시 분석 속도 비교

모델 원본 결과는 eval_results/cache/ 에 저장해 두므로, 두 번째 실행부터는 설정만 바꿔
즉시 다시 계산합니다(영상이 바뀌면 자동으로 다시 분석). 결과는 eval_results/ 에
report-<시각>.md 와 videos-<시각>.csv 로 저장됩니다.

판정 기준 (영상 단위)
    융합(주의+)  : 위험 단계가 '주의' 이상인 구간이 한 번이라도 있으면 양성
    융합(경고+)  : '경고' 이상
    불꽃 단독   : 불꽃 파트가 경보(연속 N샘플 확정)된 적이 있으면 양성
    연기 단독   : 연기 파트가 경보된 적이 있으면 양성
pos 영상은 모두 '화재 있음'으로 보고 네 판정 방식을 같은 기준으로 비교합니다.
"""
import argparse
import csv
import hashlib
import json
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

import fusion

HERE = Path(__file__).resolve().parent
DEFAULT_VIDEOS = HERE.parents[1] / 'test-videos'
OUT_DIR = HERE / 'eval_results'
CACHE_DIR = OUT_DIR / 'cache'
VIDEO_EXT = {'.mp4', '.avi', '.mov', '.mkv', '.webm', '.m4v'}
DEFAULT_KEYWORDS = [  # same as main.DEFAULT_KEYWORDS (main is not imported: it creates the app DB)
    ('불이야', 'warning', 'fire', ['부리야', '불이에']), ('불났어', 'warning', 'fire', ['불나써']),
    ('연기', 'caution', 'fire', []), ('타는 냄새', 'warning', 'fire', ['타는냄새']),
    ('소화기', 'caution', 'fire', []), ('119', 'caution', 'fire', ['일일구']),
    ('살려줘', 'warning', 'urgent', ['살려주세요']), ('도와줘', 'caution', 'urgent', ['도와주세요']),
    ('뜨거워', 'warning', 'urgent', []), ('대피해', 'warning', 'urgent', ['대피하세요']),
]
DETECTORS = [('fused_caution', '융합(주의+)'), ('fused_warning', '융합(경고+)'),
             ('fire_only', '불꽃 단독'), ('smoke_only', '연기 단독')]


# ------------------------------------------------------------------ dataset
def find_videos(root):
    items = []
    for p in sorted(root.rglob('*')):
        if p.suffix.lower() not in VIDEO_EXT or not p.is_file():
            continue
        parts = [x.lower() for x in p.relative_to(root).parts[:-1]]
        if 'pos' in parts:
            label = 1
        elif 'neg' in parts:
            label = 0
        else:
            print(f'  [건너뜀] pos/neg 폴더 밖의 영상: {p}', file=sys.stderr)
            continue
        idx = parts.index('pos' if label else 'neg')
        category = parts[idx - 1] if idx > 0 else '-'
        items.append({'path': p, 'name': str(p.relative_to(root)), 'label': label, 'category': category})
    return items


# ------------------------------------------------------------------ raw results (cached)
def _cache_file(path, audio):
    st = path.stat()
    key = f'{path.resolve()}|{st.st_size}|{int(st.st_mtime)}|{audio}'
    return CACHE_DIR / f'{path.stem}_{hashlib.sha1(key.encode()).hexdigest()[:12]}.json'


def analyze(path, with_audio, use_cache=True):
    """-> (raw dict in the app's layout, seconds spent, cached?)."""
    cf = _cache_file(path, with_audio)
    if use_cache and cf.is_file():
        data = json.loads(cf.read_text(encoding='utf-8'))
        return data['raw'], data['seconds'], True

    from fire_model import fire_detector
    from smoke_model import smoke_detector
    from video_analysis import analyze_visual

    t0 = time.perf_counter()
    found, errors = analyze_visual(path, fire_detector, smoke_detector)
    for key, e in errors.items():
        print(f'  [경고] {path.name}: {key} 분석 실패: {e}', file=sys.stderr)
    raw = {}
    if 'fire' in found:
        raw['meta'] = found['fire'].pop('meta')
    raw.update(found)
    if with_audio:
        from audio_model import analyze_video_audio
        raw['audio'] = analyze_video_audio(path)
    seconds = time.perf_counter() - t0
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cf.write_text(json.dumps({'raw': raw, 'seconds': seconds}), encoding='utf-8')
    return raw, seconds, False


# ------------------------------------------------------------------ scoring
def load_settings(mode):
    if mode == 'default':
        kws = [{'word': w, 'severity': s, 'category': c, 'aliases': a} for w, s, c, a in DEFAULT_KEYWORDS]
        return fusion.sanitize({}), kws
    db = HERE / 'data' / 'app.db'
    if not db.is_file():
        sys.exit(f'앱 DB가 없습니다: {db}')
    with sqlite3.connect(db) as c:
        row = c.execute("SELECT value FROM settings WHERE key='main'").fetchone()
        settings = fusion.sanitize(json.loads(row[0]) if row else {})
        kws = [{'word': w, 'severity': s, 'category': cat or 'fire', 'aliases': json.loads(al or '[]')}
               for w, s, cat, al in c.execute('SELECT word,severity,category,aliases FROM keywords ORDER BY id')]
    settings['roi'] = {}  # ROI belongs to the app's cameras, not to these files
    return settings, kws


def score_video(raw, settings, keywords):
    built = fusion.build_timeline(raw, settings, keywords)
    tl = built['timeline']
    interval = built['interval']
    episodes = fusion.build_episodes(tl, interval)

    def first(pred):
        return next((x['t'] for x in tl if pred(x)), None)

    rank = fusion.LEVELS.index
    alarm = {
        'fused_caution': lambda x: rank(x['level']) >= 1,
        'fused_warning': lambda x: rank(x['level']) >= 2,
        'fire_only': lambda x: x['fire']['active'],
        'smoke_only': lambda x: x['smoke']['active'],
    }
    firsts = {k: first(f) for k, f in alarm.items()}
    alarm_sec = sum(interval for x in tl if rank(x['level']) >= 1)
    duration = (raw.get('meta') or {}).get('duration') or (len(tl) * interval)
    return {'first': firsts, 'pred': {k: v is not None for k, v in firsts.items()},
            'runs': {k: _count_runs(tl, f) for k, f in alarm.items()},
            'episodes': len(episodes), 'alarm_sec': round(alarm_sec, 1), 'duration': round(duration, 1),
            'peak_risk': max((x['risk'] for x in tl), default=0.0),
            'max_level': max((x['level'] for x in tl), key=rank, default='normal')}


def _count_runs(timeline, is_alarm, merge_gap=2.0):
    """Alarm episodes: alarm samples closer than merge_gap seconds count as one (as build_episodes)."""
    runs, last = 0, None
    for x in timeline:
        if is_alarm(x):
            if last is None or x['t'] - last > merge_gap:
                runs += 1
            last = x['t']
    return runs


def metrics(rows, key):
    tp = sum(1 for r in rows if r['label'] and r['score']['pred'][key])
    fn = sum(1 for r in rows if r['label'] and not r['score']['pred'][key])
    fp = sum(1 for r in rows if not r['label'] and r['score']['pred'][key])
    tn = sum(1 for r in rows if not r['label'] and not r['score']['pred'][key])

    def div(a, b):
        return a / b if b else None
    prec, rec = div(tp, tp + fp), div(tp, tp + fn)
    f1 = div(2 * prec * rec, prec + rec) if prec is not None and rec is not None else None
    delays = [r['score']['first'][key] for r in rows if r['label'] and r['score']['first'][key] is not None]
    neg_hours = sum(r['score']['duration'] for r in rows if not r['label']) / 3600
    neg_eps = sum(r['score']['runs'][key] for r in rows if not r['label'])
    return {'tp': tp, 'fp': fp, 'tn': tn, 'fn': fn, 'precision': prec, 'recall': rec, 'f1': f1,
            'specificity': div(tn, tn + fp), 'accuracy': div(tp + tn, len(rows)),
            'delay_avg': div(sum(delays), len(delays)), 'false_eps_per_hour': div(neg_eps, neg_hours)}


def pct(v):
    return '-' if v is None else f'{v * 100:.0f}%'


def num(v, unit=''):
    return '-' if v is None else f'{v:.1f}{unit}'


# ------------------------------------------------------------------ report
def metrics_table(rows):
    out = ['| 판정 방식 | TP | FP | TN | FN | 정밀도 | 재현율 | 특이도 | 정확도 | F1 | 평균 감지 시각 | 오경보/시간 |',
           '|---|---|---|---|---|---|---|---|---|---|---|---|']
    for key, ko in DETECTORS:
        m = metrics(rows, key)
        out.append(f"| {ko} | {m['tp']} | {m['fp']} | {m['tn']} | {m['fn']} | {pct(m['precision'])} | "
                   f"{pct(m['recall'])} | {pct(m['specificity'])} | {pct(m['accuracy'])} | {pct(m['f1'])} | "
                   f"{num(m['delay_avg'], '초')} | {num(m['false_eps_per_hour'])} |")
    return out


def video_table(rows):
    out = ['| 영상 | 정답 | 최고 단계 | 최고 위험도 | 주의+ 첫 감지 | 불꽃 첫 감지 | 연기 첫 감지 | 경보 구간 수 | 경보 시간/길이 | 결과 |',
           '|---|---|---|---|---|---|---|---|---|---|']
    for r in rows:
        s = r['score']
        hit = s['pred']['fused_caution']
        verdict = ('정탐' if hit else '미탐') if r['label'] else ('오탐' if hit else '정상')
        out.append(f"| {r['name']} | {'화재' if r['label'] else '비화재'} | {fusion.LEVEL_KO[s['max_level']]} | "
                   f"{s['peak_risk']:.0f} | {num(s['first']['fused_caution'], '초')} | {num(s['first']['fire_only'], '초')} | "
                   f"{num(s['first']['smoke_only'], '초')} | {s['episodes']} | {s['alarm_sec']}/{s['duration']}초 | {verdict} |")
    return out


def sweep_table(rows, settings, keywords):
    """F1 of the fused (caution+) decision for a grid of fire / smoke confidence thresholds."""
    fire_c = [0.15, 0.20, 0.25, 0.30, 0.40, 0.50, 0.60]
    smoke_c = [0.15, 0.25, 0.35, 0.45, 0.55]
    out = ['융합(주의+) 판정의 F1 / 정확도. 행 = 불꽃 신뢰도(야간 임계값도 같은 비율로 조정), 열 = 연기 신뢰도.', '',
           '| 불꽃 \\ 연기 | ' + ' | '.join(f'{c:.2f}' for c in smoke_c) + ' |',
           '|---|' + '---|' * len(smoke_c)]
    best = None
    for fc in fire_c:
        cells = []
        for sc in smoke_c:
            s = fusion.merge(settings, {'fire': {'conf': fc, 'conf_night': max(fusion.RAW_CONF_FLOOR,
                                                                              round(fc * 0.73, 2))},
                                        'smoke': {'conf': sc}})
            scored = [{**r, 'score': score_video(r['raw'], s, keywords)} for r in rows]
            m = metrics(scored, 'fused_caution')
            cells.append(f"{pct(m['f1'])} / {pct(m['accuracy'])}")
            cand = ((m['f1'] or 0), (m['accuracy'] or 0), -abs(fc - 0.30) - abs(sc - 0.25))
            if best is None or cand > best[0]:
                best = (cand, fc, sc)
        out.append(f'| **{fc:.2f}** | ' + ' | '.join(cells) + ' |')
    out += ['', f'가장 좋은 조합: 불꽃 {best[1]:.2f}, 연기 {best[2]:.2f} '
                '(영상 수가 적으면 우연일 수 있으니 영상을 늘린 뒤 판단하세요)']
    return out


# ------------------------------------------------------------------ benchmark
def benchmark(items):
    from fire_model import fire_detector
    from smoke_model import smoke_detector
    from video_analysis import analyze_visual

    import numpy as np

    print('모델 불러오고 예열하는 중...', file=sys.stderr)
    dummy = np.zeros((360, 640, 3), np.uint8)
    for _ in range(3):  # first inferences are slow; keep that out of the timings
        fire_detector.detect_frame(dummy)
        smoke_detector.detect_frame(dummy)
    out = ['| 영상 | 길이 | 기존(불꽃→연기 순차) | 동시 분석 | 속도 향상 | 결과 동일 |', '|---|---|---|---|---|---|']
    total_old = total_new = 0.0
    for i, it in enumerate(items):
        print(f'  벤치마크: {it["name"]}', file=sys.stderr)

        def run_old():
            t0 = time.perf_counter()
            res = fire_detector.analyze(it['path']), smoke_detector.analyze(it['path'])
            return res, time.perf_counter() - t0

        def run_new():
            t0 = time.perf_counter()
            res = analyze_visual(it['path'], fire_detector, smoke_detector)
            return res, time.perf_counter() - t0

        if i % 2:  # alternate the order so neither side always gets the warm file cache
            (found, errors), new = run_new()
            (f_old, s_old), old = run_old()
        else:
            (f_old, s_old), old = run_old()
            (found, errors), new = run_new()
        if errors:
            same = '분석 실패: ' + ', '.join(errors)
        else:
            nf, df = _frame_diff(f_old['frames'], found['fire']['frames'], 'boxes')
            ns, ds = _frame_diff(s_old['frames'], found['smoke']['frames'], 'regions')
            same = '동일' if nf + ns == 0 else f'{nf + ns}개 샘플 차이 (신뢰도 최대 {max(df, ds):.3f})'
        total_old += old
        total_new += new
        out.append(f"| {it['name']} | {f_old['meta']['duration']:.0f}초 | {old:.1f}초 | {new:.1f}초 | "
                   f"{old / new:.2f}배 | {same} |")
    out.append(f'| **합계** | | {total_old:.1f}초 | {total_new:.1f}초 | {total_old / total_new:.2f}배 | |')
    return out


def _frame_diff(old, new, key):
    """(samples that differ, largest confidence difference among matched detections)."""
    n, worst = 0, 0.0
    if len(old) != len(new):
        return max(len(old), len(new)), 1.0
    for a, b in zip(old, new):
        if a == b:
            continue
        n += 1
        if len(a[key]) != len(b[key]):
            worst = max(worst, max((d['c'] for d in a[key] + b[key]), default=0.0))
        for x, y in zip(a[key], b[key]):
            worst = max(worst, abs(x['c'] - y['c']))
    return n, worst


# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser(description='테스트 영상으로 화재 감지 성능을 평가합니다.')
    ap.add_argument('--videos', type=Path, default=DEFAULT_VIDEOS, help=f'영상 폴더 (기본: {DEFAULT_VIDEOS})')
    ap.add_argument('--audio', action='store_true', help='음향(Whisper) 분석도 포함')
    ap.add_argument('--settings', choices=['default', 'db'], default='default',
                    help='default: 기본 설정, db: 앱에 저장된 설정·키워드')
    ap.add_argument('--no-cache', action='store_true', help='저장된 분석 결과를 무시하고 다시 분석')
    ap.add_argument('--sweep', action='store_true', help='임계값 조합별 성능표 추가')
    ap.add_argument('--benchmark', action='store_true', help='순차 분석 vs 동시 분석 속도 비교 추가')
    args = ap.parse_args()

    if not args.videos.is_dir():
        sys.exit(f'영상 폴더가 없습니다: {args.videos}')
    items = find_videos(args.videos)
    if not items:
        sys.exit('pos/neg 폴더에서 영상을 찾지 못했습니다.')
    settings, keywords = load_settings(args.settings)

    rows = []
    for it in items:
        print(f'분석: {it["name"]}', file=sys.stderr, end=' ', flush=True)
        raw, sec, cached = analyze(it['path'], args.audio, not args.no_cache)
        print('(저장된 결과)' if cached else f'({sec:.1f}초)', file=sys.stderr)
        rows.append({**it, 'raw': raw, 'seconds': sec, 'score': score_video(raw, settings, keywords)})

    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    n_pos = sum(r['label'] for r in rows)
    lines = [f'# 화재 감지 정량 평가 ({datetime.now():%Y-%m-%d %H:%M})', '',
             f'- 영상: {len(rows)}개 (화재 {n_pos}, 비화재 {len(rows) - n_pos}) · 폴더 `{args.videos}`',
             f"- 설정: {'앱 저장 설정' if args.settings == 'db' else '기본값'} · 음향 {'포함' if args.audio else '제외'}",
             f"- 불꽃 신뢰도 {settings['fire']['conf']} (야간 {settings['fire']['conf_night']}), 연속 "
             f"{settings['fire']['consecutive']}샘플 · 연기 신뢰도 {settings['smoke']['conf']}, 면적 "
             f"{settings['smoke']['area_pct']}%, 연속 {settings['smoke']['consecutive']}샘플 · 단계 기준 "
             f"{settings['fusion']['levels']}", '']
    if len(rows) < 20:
        lines += [f'> 영상이 {len(rows)}개뿐이라 수치의 신뢰도가 낮습니다. 분류별로 pos/neg 각 10개 이상을 권장합니다.', '']
    lines += ['## 판정 방식별 성능', ''] + metrics_table(rows)
    lines += ['', '평균 감지 시각 = 화재 영상에서 처음 경보가 난 시점(영상 시작 기준). '
              '오경보/시간 = 비화재 영상 1시간당 경보 구간 수.', '']
    for cat in sorted({r['category'] for r in rows}):
        sub = [r for r in rows if r['category'] == cat]
        lines += [f'### 분류: {cat} ({len(sub)}개)', ''] + metrics_table(sub) + ['']
    lines += ['## 영상별 결과', ''] + video_table(rows) + ['']
    if args.sweep:
        lines += ['## 임계값 조합별 성능', ''] + sweep_table(rows, settings, keywords) + ['']
    if args.benchmark:
        lines += ['## 분석 속도: 순차 vs 동시', ''] + benchmark(items) + ['']
    report = '\n'.join(lines)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    md = OUT_DIR / f'report-{stamp}.md'
    md.write_text(report, encoding='utf-8')
    with open(OUT_DIR / f'videos-{stamp}.csv', 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow(['video', 'category', 'label', 'max_level', 'peak_risk', 'episodes', 'alarm_sec', 'duration',
                    'first_caution', 'first_warning', 'first_fire', 'first_smoke', 'analysis_sec'])
        for r in rows:
            s = r['score']
            w.writerow([r['name'], r['category'], r['label'], s['max_level'], s['peak_risk'], s['episodes'],
                        s['alarm_sec'], s['duration'], s['first']['fused_caution'], s['first']['fused_warning'],
                        s['first']['fire_only'], s['first']['smoke_only'], round(r['seconds'], 2)])
    sys.stdout.reconfigure(encoding='utf-8')
    print(report)
    print(f'\n저장: {md}', file=sys.stderr)


if __name__ == '__main__':
    main()

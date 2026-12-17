"""Flame + smoke analysis of an uploaded video in one pass.

The video is decoded once; every sampled frame (about 2 per second) goes to the flame and
smoke models at the same time on two worker threads, and the next frame is decoded while
they run. PyTorch releases the GIL during inference, so the two models really overlap.

The result has exactly the same layout as FireDetector.analyze / SmokeDetector.analyze,
so fusion.py and the stored raw results do not change. If one model cannot load or fails
part-way, the other one still finishes; its error is returned instead of raised.
"""
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from fire_model import frame_stats, video_meta

MAX_SAMPLES = 1800  # ~15 minutes at 2 samples per second (same limit as before)


def _sampled_frames(cap, fps):
    """Yield (t, frame) for about 2 frames per second."""
    stride = max(1, round(fps / 2))
    index = count = 0
    while cap.grab():
        if index % stride:
            index += 1
            continue
        if count >= MAX_SAMPLES:
            raise ValueError('분석 한도 1800개 샘플 초과: 약 15분 이하 영상으로 나눠 주세요')
        ok, frame = cap.retrieve()
        if not ok:
            raise ValueError('영상 프레임을 읽을 수 없습니다')
        yield round(index / fps, 3), frame
        count += 1
        index += 1


def analyze_visual(path, fire, smoke):
    """-> ({'fire': {...}, 'smoke': {...}}, {'fire': Exception, ...}).

    A part missing from the first dict failed; its exception is in the second. Errors that
    affect both models (unreadable file, too long) are raised.
    """
    import cv2

    errors = {}
    with fire.lock, smoke.lock:
        ids = {}
        for key, det in (('fire', fire), ('smoke', smoke)):
            try:
                ids[key] = det._ensure()
            except Exception as e:  # noqa: BLE001 - reported per part
                errors[key] = e
        if not ids:
            return {}, errors
        run = {'fire': lambda fr: fire._boxes(fr, ids['fire']),
               'smoke': lambda fr: smoke._regions(fr, ids['smoke'])}

        cap = cv2.VideoCapture(str(path))
        out = {'fire': [], 'smoke': []}
        try:
            if not cap.isOpened():
                raise ValueError('영상을 열 수 없습니다')
            meta = video_meta(cap)
            fps = meta['fps']
            if not np.isfinite(fps) or fps <= 0:
                raise ValueError('영상 FPS를 읽을 수 없습니다')
            stride = max(1, round(fps / 2))
            prev_gray = None
            pending = None  # (t, stats, {key: future}) of the frame being inferred

            def collect(item):
                t, stats, futs = item
                for key, fut in futs.items():
                    try:
                        res = fut.result()
                    except Exception as e:  # noqa: BLE001 - one model failing keeps the other going
                        errors[key] = e
                        ids.pop(key, None)
                        continue
                    if key == 'fire':
                        out['fire'].append({'t': t, 'boxes': res, **stats})
                    else:
                        out['smoke'].append({'t': t, 'regions': res})

            with ThreadPoolExecutor(max_workers=2, thread_name_prefix='vision') as pool:
                try:
                    for t, frame in _sampled_frames(cap, fps):
                        # submit this frame, then finish the previous one while it runs
                        futs = {key: pool.submit(run[key], frame) for key in list(ids)}
                        prev_gray, stats = frame_stats(frame, prev_gray)
                        if pending:
                            collect(pending)
                        pending = (t, stats, futs)
                        if not ids:
                            break
                    if pending:
                        collect(pending)
                        pending = None
                finally:
                    if pending:  # an exception left futures running: wait so the locks stay valid
                        for fut in pending[2].values():
                            fut.cancel() or fut.exception()
        finally:
            cap.release()

    interval = stride / fps
    result = {}
    for key in ('fire', 'smoke'):
        if key in errors:
            continue
        if not out[key]:
            errors[key] = ValueError('분석할 프레임이 없습니다')
            continue
        result[key] = {'interval': interval, 'frames': out[key]}
    if 'fire' in result:
        result['fire']['meta'] = meta
    return result, errors

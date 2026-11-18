import fusion as fu

KW = [{'word': '불이야', 'severity': 'warning', 'category': 'fire', 'aliases': ['부리야']},
      {'word': '연기', 'severity': 'caution', 'category': 'fire', 'aliases': []}]


def raw_with(fire=None, smoke=None, chunks=None, n=20):
    times = [i * 0.5 for i in range(n)]
    fire = fire or {}
    smoke = smoke or {}
    return {
        'fire': {'interval': 0.5, 'frames': [
            {'t': t, 'boxes': fire.get(i, []), 'luma': 120, 'sat': 80, 'diff': 5, 'std': 40}
            for i, t in enumerate(times)]},
        'smoke': {'interval': 0.5, 'frames': [
            {'t': t, 'regions': smoke.get(i, [])} for i, t in enumerate(times)]},
        'audio': {'has_audio': True, 'rms': 0.05, 'chunks': chunks or []},
    }


def box(c=0.8, w=0.1, h=0.1):
    return {'c': c, 'x': 0.4, 'y': 0.4, 'w': w, 'h': h}


def region(area=5.0, c=0.6, at=(0.5, 0.5)):
    x, y = at
    return {'c': c, 'area_pct': area, 'polygon': [{'x': x - .05, 'y': y - .05}, {'x': x + .05, 'y': y - .05},
                                                   {'x': x + .05, 'y': y + .05}]}


def test_sanitize_clamps_and_orders():
    s = fu.sanitize({'fire': {'conf': 5, 'consecutive': 0, 'night': 'bogus'},
                     'fusion': {'levels': {'caution': 60, 'warning': 10, 'danger': 5}}})
    assert s['fire']['conf'] == 0.95 and s['fire']['consecutive'] == 1 and s['fire']['night'] == 'auto'
    lv = s['fusion']['levels']
    assert lv['caution'] < lv['warning'] < lv['danger']


def test_confirm_runs():
    assert fu.confirm_runs([1, 1, 0, 1, 1, 1], 3) == [False, False, False, True, True, True]


def test_single_frame_fire_is_not_confirmed():
    raw = raw_with(fire={5: [box()]})
    tl = fu.build_timeline(raw, {}, KW)['timeline']
    assert all(x['level'] == 'normal' for x in tl)
    assert tl[5]['fire']['boxes'][0]['pending'] is True


def test_fire_run_raises_level_and_needs_two_parts_for_danger():
    raw = raw_with(fire={i: [box(0.95)] for i in range(4, 10)})
    tl = fu.build_timeline(raw, {}, KW)['timeline']
    assert tl[6]['level'] == 'warning'          # 0.9*0.95 = 85 -> would be danger, capped
    raw['audio']['chunks'] = [{'start': 3, 'end': 8, 'transcript': '불이야 도와줘', 'sound_events': []}]
    tl = fu.build_timeline(raw, {}, KW)['timeline']
    assert tl[6]['level'] == 'danger'
    off = fu.build_timeline(raw, {'fusion': {'danger_needs_two': False}}, KW)['timeline']
    assert off[6]['level'] == 'danger'


def test_min_box_filter_and_night_threshold():
    small = {i: [box(0.9, w=0.01, h=0.01)] for i in range(10)}   # 0.01% of frame
    tl = fu.build_timeline(raw_with(fire=small), {}, KW)['timeline']
    assert all(x['level'] == 'normal' for x in tl)
    dim = {i: [box(0.25)] for i in range(10)}
    r = raw_with(fire=dim)
    assert not any(x['fire']['active'] for x in fu.build_timeline(r, {'fire': {'night': 'off'}}, KW)['timeline'])
    assert any(x['fire']['active'] for x in fu.build_timeline(r, {'fire': {'night': 'on'}}, KW)['timeline'])


def test_smoke_roi_excludes_region():
    smoke = {i: [region(5.0, at=(0.2, 0.2))] for i in range(10)}
    raw = raw_with(smoke=smoke)
    assert fu.build_timeline(raw, {}, KW, 'cam')['timeline'][5]['smoke']['active']
    roi = {'roi': {'cam': [[[0, 0], [0.4, 0], [0.4, 0.4], [0, 0.4]]]}}
    assert not fu.build_timeline(raw, roi, KW, 'cam')['timeline'][5]['smoke']['active']


def test_smoke_trend():
    smoke = {i: [region(1.0 + i * 0.5)] for i in range(12)}
    tl = fu.build_timeline(raw_with(smoke=smoke, n=12), {'smoke': {'consecutive': 1}}, KW)['timeline']
    assert tl[10]['smoke']['trend'] == 'up'


def test_keyword_alias_and_spacing():
    assert fu.match_keywords('저기 부 리야!', KW)[0]['word'] == '불이야'
    assert fu.match_keywords('아무 말 없음', KW) == []


def test_episodes_and_merge_gap():
    raw = raw_with(fire={i: [box(0.9)] for i in list(range(2, 6)) + list(range(7, 10))}, n=30)
    built = fu.build_timeline(raw, {}, KW)
    eps = fu.build_episodes(built['timeline'], built['interval'])
    assert len(eps) == 1 and eps[0]['parts'] == ['fire'] and eps[0]['start'] == 1.0


def test_diagnose():
    raw = raw_with(n=10)
    for f in raw['fire']['frames']:
        f['diff'] = 0.0
    assert 'frozen' in fu.diagnose(raw)
    raw['audio']['has_audio'] = False
    assert 'no_audio' in fu.diagnose(raw)
    assert fu.diagnose(raw, online=False) == ['disconnected']

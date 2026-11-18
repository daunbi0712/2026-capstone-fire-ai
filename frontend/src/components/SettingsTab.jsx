import React, {useEffect, useMemo, useState} from 'react';
import {api, send} from '../api.js';
import {Slider, Toggle} from './ui.jsx';

const f2 = v => v.toFixed(2);
const pctFmt = v => `${Math.round(v * 100)}%`;

function RoiEditor({cameras, roi, onChange}) {
  const [camId, setCamId] = useState(cameras[0] && cameras[0].id);
  const [pts, setPts] = useState([]);
  useEffect(() => { if (!cameras.find(c => c.id === camId)) setCamId(cameras[0] && cameras[0].id); }, [cameras]);
  useEffect(() => setPts([]), [camId]);
  const polys = (roi[camId] || []);
  const set = next => onChange({...roi, [camId]: next});
  const click = e => {
    const r = e.currentTarget.getBoundingClientRect();
    setPts([...pts, [(e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height]]);
  };
  if (!cameras.length) return <p className="mut">카메라를 추가하면 제외 영역을 그릴 수 있습니다.</p>;
  return (
    <div>
      <div className="form-row" style={{marginBottom: 10}}>
        <select className="select" aria-label="카메라" value={camId} onChange={e => setCamId(e.target.value)}>
          {cameras.map(c => <option key={c.id} value={c.id}>{c.label}</option>)}
        </select>
        <button className="btn sm primary" disabled={pts.length < 3} onClick={() => { set([...polys, pts]); setPts([]); }}>영역 완성</button>
        <button className="btn sm" disabled={!pts.length} onClick={() => setPts(pts.slice(0, -1))}>점 되돌리기</button>
        <button className="btn sm" disabled={!polys.length && !pts.length} onClick={() => { setPts([]); set([]); }}>모두 지우기</button>
        <span className="mut">영상 위를 눌러 꼭짓점을 찍고, 3개 이상이면 완성하세요.</span>
      </div>
      <div className="roi-box">
        <img src={`/api/cameras/${camId}/frame?t=0`} alt="제외 영역을 그릴 카메라 화면" />
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" onClick={click}>
          {polys.map((p, i) => <polygon key={i} points={p.map(([x, y]) => `${x * 100},${y * 100}`).join(' ')}
            fill="#ef4b4b" fillOpacity=".28" stroke="#ef4b4b" strokeWidth="2" vectorEffect="non-scaling-stroke" />)}
          {pts.length > 1 && <polyline points={pts.map(([x, y]) => `${x * 100},${y * 100}`).join(' ')} fill="none" stroke="#fff" strokeWidth="2" vectorEffect="non-scaling-stroke" />}
          {pts.map(([x, y], i) => <circle key={i} cx={x * 100} cy={y * 100} r="1" fill="#fff" />)}
        </svg>
      </div>
      <div className="roi-list">
        {polys.map((p, i) => <button key={i} className="btn sm" onClick={() => set(polys.filter((_, j) => j !== i))}>제외 영역 {i + 1} 삭제</button>)}
        {!polys.length && <span className="mut">이 카메라에는 제외 영역이 없습니다.</span>}
      </div>
    </div>
  );
}

export default function SettingsTab({settings, cameras, reload, notify}) {
  const [draft, setDraft] = useState(settings);
  useEffect(() => { if (settings) setDraft(settings); }, [settings]);
  const dirty = useMemo(() => JSON.stringify(draft) !== JSON.stringify(settings), [draft, settings]);
  if (!draft) return <div className="page"><p className="mut">설정을 불러오는 중…</p></div>;

  const upd = (group, key, value) => setDraft({...draft, [group]: {...draft[group], [key]: value}});
  const updDeep = (group, sub, key, value) => setDraft({...draft, [group]: {...draft[group], [sub]: {...draft[group][sub], [key]: value}}});
  const save = async () => {
    try { await api('/settings', send('PUT', draft)); await reload(); notify('설정을 저장했습니다'); } catch (e) { notify(e.message, true); }
  };
  const {fire, smoke, audio, fusion} = draft;

  return (
    <div className="page"><div className="page-in">
      <div>
        <h1>민감도 설정</h1>
        <p className="lead">값을 바꾸고 저장하면 지금까지 분석한 영상의 위험도와 이벤트가 다시 계산됩니다. 영상을 다시 분석할 필요는 없습니다.</p>
      </div>
      <div className="settings-grid">
        <div className="card pt-fire">
          <h3><span className="dot" />불꽃 탐지</h3>
          <Toggle label="불꽃 탐지" checked={fire.enabled} onChange={v => upd('fire', 'enabled', v)} />
          <Slider label="신뢰도 임계값" hint="낮출수록 더 민감합니다" value={fire.conf} min={0.1} max={0.95} step={0.01} onChange={v => upd('fire', 'conf', v)} format={f2} />
          <Slider label="야간(적외선) 임계값" hint="어두운 영상에서만 적용" value={fire.conf_night} min={0.1} max={0.95} step={0.01} onChange={v => upd('fire', 'conf_night', v)} format={f2} />
          <Slider label="최소 박스 크기" hint="화면 대비 %, 작은 반사광·먼지 제외" value={fire.min_box_pct} min={0} max={5} step={0.05} onChange={v => upd('fire', 'min_box_pct', v)} format={v => `${v.toFixed(2)}%`} />
          <Slider label="연속 프레임 수" hint="0.5초 간격 샘플 기준" value={fire.consecutive} min={1} max={10} step={1} onChange={v => upd('fire', 'consecutive', v)} format={v => `${v}개`} />
          <div className="field" style={{gridTemplateColumns: '1fr auto'}}>
            <label htmlFor="night">야간 모드</label>
            <select id="night" className="select" value={fire.night} onChange={e => upd('fire', 'night', e.target.value)}>
              <option value="auto">자동</option><option value="on">항상 켜기</option><option value="off">끄기</option></select>
          </div>
        </div>

        <div className="card pt-smoke">
          <h3><span className="dot" />연기 탐지</h3>
          <Toggle label="연기 탐지" checked={smoke.enabled} onChange={v => upd('smoke', 'enabled', v)} />
          <Slider label="신뢰도 임계값" value={smoke.conf} min={0.1} max={0.95} step={0.01} onChange={v => upd('smoke', 'conf', v)} format={f2} />
          <Slider label="면적 기준" hint="화면 대비 연기 면적이 이 값 이상일 때" value={smoke.area_pct} min={0.1} max={20} step={0.1} onChange={v => upd('smoke', 'area_pct', v)} format={v => `${v.toFixed(1)}%`} />
          <Slider label="연속 프레임 수" value={smoke.consecutive} min={1} max={20} step={1} onChange={v => upd('smoke', 'consecutive', v)} format={v => `${v}개`} />
        </div>

        <div className="card pt-audio">
          <h3><span className="dot" />음향 분석</h3>
          <Toggle label="음향 분석" checked={audio.enabled} onChange={v => upd('audio', 'enabled', v)} />
          <Slider label="이벤트음 임계값" hint="비명·폭발음 분류기를 켠 경우에 적용" value={audio.event_threshold} min={0.3} max={0.95} step={0.01} onChange={v => upd('audio', 'event_threshold', v)} format={f2} />
          <Toggle label="배경 소음 보정" hint="다음 분석부터 적용" checked={audio.noise_comp} onChange={v => upd('audio', 'noise_comp', v)} />
        </div>

        <div className="card">
          <h3>융합 규칙</h3>
          <Slider label="주의 시작" hint="위험도가 이 값 이상이면 주의" value={fusion.levels.caution} min={1} max={98} step={1} onChange={v => updDeep('fusion', 'levels', 'caution', v)} />
          <Slider label="경고 시작" value={fusion.levels.warning} min={2} max={99} step={1} onChange={v => updDeep('fusion', 'levels', 'warning', v)} />
          <Slider label="위험 시작" value={fusion.levels.danger} min={3} max={100} step={1} onChange={v => updDeep('fusion', 'levels', 'danger', v)} />
          <Toggle label="위험 단계는 2개 파트 이상일 때만" hint="한 파트만 감지되면 경고까지만 올라갑니다" checked={fusion.danger_needs_two} onChange={v => upd('fusion', 'danger_needs_two', v)} />
          <Slider label="불꽃 가중치" value={fusion.weights.fire} min={0} max={1} step={0.05} onChange={v => updDeep('fusion', 'weights', 'fire', v)} format={pctFmt} />
          <Slider label="연기 가중치" value={fusion.weights.smoke} min={0} max={1} step={0.05} onChange={v => updDeep('fusion', 'weights', 'smoke', v)} format={pctFmt} />
          <Slider label="음향 가중치" value={fusion.weights.audio} min={0} max={1} step={0.05} onChange={v => updDeep('fusion', 'weights', 'audio', v)} format={pctFmt} />
        </div>
      </div>

      <div className="card pt-smoke">
        <h3><span className="dot" />감시 제외 영역 (연기)</h3>
        <p className="mut" style={{margin: '0 0 12px'}}>주방 환기구처럼 평소에 연기·수증기가 나오는 곳을 그려 두면 그 안의 연기는 위험도에 반영하지 않습니다.</p>
        <RoiEditor cameras={cameras} roi={draft.roi} onChange={roi => setDraft({...draft, roi})} />
      </div>

      <div className="savebar">
        <span className="mut">{dirty ? '저장하지 않은 변경 사항이 있습니다' : '저장된 설정을 사용 중입니다'}</span>
        <span className="sp" style={{display: 'flex', gap: 8}}>
          <button className="btn" disabled={!dirty} onClick={() => setDraft(settings)}>되돌리기</button>
          <button className="btn primary" disabled={!dirty} onClick={save}>저장</button>
        </span>
      </div>
    </div></div>
  );
}

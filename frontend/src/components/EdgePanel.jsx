import React, {useRef, useState} from 'react';
import {ago, ISSUE_KO} from '../lib.js';
import {Empty} from './ui.jsx';

const fmt = v => (v == null ? '—' : `${Math.round(v)}`);

function Meter({label, value, unit}) {
  return (
    <div className="meter">
      <span>{label}</span>
      <b className="num">{value == null ? '—' : `${Math.round(value)}${unit}`}</b>
      {unit === '%' && <div className="bar"><i style={{width: `${Math.min(100, value || 0)}%`}} /></div>}
    </div>
  );
}

export default function EdgePanel({cameras, system, selId, onSelect, onPlace}) {
  const [edit, setEdit] = useState(false);
  const [placing, setPlacing] = useState(null);
  const svg = useRef(null);
  const bad = c => !c.online || c.issues.length > 0;
  const online = cameras.filter(c => c.online).length;
  const faulty = cameras.filter(bad).length;
  const target = placing || selId;

  const click = e => {
    if (!edit || !target) return;
    const r = svg.current.getBoundingClientRect();
    onPlace(target, {x: Math.max(0.03, Math.min(0.97, (e.clientX - r.left) / r.width)),
      y: Math.max(0.06, Math.min(0.94, (e.clientY - r.top) / r.height))});
  };

  return (
    <section className="panel p-edge" aria-label="엣지 상태">
      <header>
        <h2>엣지 상태</h2>
        <span className="sp">
          <span className={`tag ${faulty ? 'bad' : 'ok'}`}>{faulty ? `불량 ${faulty}대` : '모두 정상'}</span>
          <span className="mut num">온라인 {online}/{cameras.length}</span>
        </span>
      </header>
      <div className="body">
        <div className="meters">
          <Meter label="서버 CPU" value={system && system.cpu_pct} unit="%" />
          <Meter label="서버 메모리" value={system && system.mem_pct} unit="%" />
          <Meter label="CPU 온도" value={system && system.temp_c} unit="℃" />
        </div>
        {cameras.length === 0 ? <Empty title="등록된 장비가 없습니다">영상을 추가하면 장비 상태가 표시됩니다.</Empty> : <>
          <table className="dev-table">
            <thead><tr><th>장비</th><th>상태</th><th>마지막 응답</th><th>FPS</th><th>진단</th></tr></thead>
            <tbody>
              {cameras.map(c => (
                <tr key={c.id} className={bad(c) ? 'bad' : ''} onClick={() => onSelect(c.id)} style={{cursor: 'pointer'}}>
                  <td><b style={{fontWeight: 600}}>{c.label}</b>{c.id === selId && <span className="mut"> ·선택</span>}</td>
                  <td><span className={`tag ${c.online ? 'ok' : 'bad'}`}>{c.online ? '온라인' : '오프라인'}</span></td>
                  <td className="mut num">{c.job.running ? '분석 중' : ago(c.analyzed_at)}</td>
                  <td className="num">{c.meta && c.meta.fps ? fmt(c.meta.fps) : '—'}</td>
                  <td><div className="issues">
                    {c.issues.length ? c.issues.map(i => <span key={i} className="tag bad">{ISSUE_KO[i]}</span>)
                      : <span className="mut">{c.analyzed ? '이상 없음' : '진단 전'}</span>}
                  </div></td>
                </tr>
              ))}
            </tbody>
          </table>

          <svg ref={svg} className="plan" viewBox="0 0 320 150" role="img" aria-label="평면도" onClick={click}
            style={{cursor: edit && target ? 'crosshair' : 'default'}}>
            <rect x="6" y="6" width="308" height="138" rx="3" className="wallline" />
            <path className="wallline" d="M110 6V70M110 92V144M110 92H200M200 70V144M200 70H314" strokeDasharray="0" />
            {cameras.map(c => {
              if (!c.pos) return null;
              const x = c.pos.x * 320, y = c.pos.y * 150, b = bad(c);
              return (
                <g key={c.id} className={`cam ${b ? 'bad' : ''} ${c.id === target ? 'sel' : ''}`}
                  onClick={e => { e.stopPropagation(); onSelect(c.id); if (edit) setPlacing(c.id); }}>
                  {b && <circle className="ring" cx={x} cy={y} r="7" />}
                  <circle className="core" cx={x} cy={y} r="6" />
                  <text x={x + 9} y={y + 3}>{c.label}</text>
                </g>
              );
            })}
          </svg>
          <div className="plan-tools">
            <span>평면도 (간이)</span>
            <button className={`btn sm ${edit ? 'on' : ''}`} onClick={() => { setEdit(!edit); setPlacing(null); }}>
              {edit ? '위치 편집 끝내기' : '위치 편집'}
            </button>
            {edit && <span>{target ? `${cameras.find(c => c.id === target)?.label} 위치를 평면도에서 눌러 정하세요` : '위 표에서 카메라를 먼저 고르세요'}</span>}
            {!edit && cameras.some(c => !c.pos) && <span>위치가 없는 카메라가 있습니다</span>}
          </div>
        </>}
      </div>
    </section>
  );
}

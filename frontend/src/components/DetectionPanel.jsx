import React from 'react';
import {LEVEL_KO, PART_KO, sampleAt, durationOf} from '../lib.js';
import {Empty} from './ui.jsx';

const polar = (cx, cy, r, deg) => {
  const a = (Math.PI * (180 - deg)) / 180;
  return [cx + r * Math.cos(a), cy - r * Math.sin(a)];
};
const arc = (cx, cy, r, from, to) => {
  const [x1, y1] = polar(cx, cy, r, from), [x2, y2] = polar(cx, cy, r, to);
  return `M${x1.toFixed(2)} ${y1.toFixed(2)} A${r} ${r} 0 ${to - from > 180 ? 1 : 0} 1 ${x2.toFixed(2)} ${y2.toFixed(2)}`;
};

function Gauge({risk, level, levels}) {
  const cx = 130, cy = 120, r = 98;
  const cuts = [0, levels.caution, levels.warning, levels.danger, 100];
  const colors = ['var(--normal)', 'var(--caution)', 'var(--warning)', 'var(--danger)'];
  return (
    <svg className={`gauge lv-${level}`} viewBox="0 0 260 150" role="img"
      aria-label={`융합 위험도 ${Math.round(risk)}, ${LEVEL_KO[level]} 단계`}>
      {colors.map((c, i) => <path key={i} className="track" stroke={c} d={arc(cx, cy, r, cuts[i] * 1.8, cuts[i + 1] * 1.8)} />)}
      <path className="fill" d={arc(cx, cy, r, 0, 180)} pathLength="100" strokeDasharray={`${risk} 100`} />
      {cuts.slice(1, 4).map((c, i) => {
        const [x, y] = polar(cx, cy, r + 14, c * 1.8);
        return <text key={i} className="tick" x={x} y={y} textAnchor="middle" dominantBaseline="middle">{c}</text>;
      })}
      <text className="big num" x={cx} y={cy - 18} textAnchor="middle">{Math.round(risk)}</text>
      <text className="lab" x={cx} y={cy + 6} textAnchor="middle">{LEVEL_KO[level]}</text>
    </svg>
  );
}

function Spark({state, t, thr}) {
  const W = 300, H = 74, span = 60;
  const lo = Math.max(0, t - span);
  const pts = state.timeline.filter(x => x.t >= lo && x.t <= t + 1e-6);
  const maxV = Math.max(thr * 3, ...pts.map(p => p.smoke.ratio), 1);
  const x = v => ((v - (t - span)) / span) * W;
  const y = v => H - 6 - (v / maxV) * (H - 14);
  const line = pts.map((p, i) => `${i ? 'L' : 'M'}${x(p.t).toFixed(1)} ${y(p.smoke.ratio).toFixed(1)}`).join(' ');
  return (
    <svg className="spark" viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img" aria-label="연기 면적 추이">
      <line x1="0" x2={W} y1={y(thr)} y2={y(thr)} stroke="var(--faint)" strokeDasharray="4 4" vectorEffect="non-scaling-stroke" />
      {pts.length > 1 && <>
        <path d={`${line} L${x(pts[pts.length - 1].t)} ${H - 6} L${x(pts[0].t)} ${H - 6}Z`} fill="var(--smoke)" opacity=".18" />
        <path d={line} fill="none" stroke="var(--smoke)" strokeWidth="2" vectorEffect="non-scaling-stroke" />
      </>}
      <line x1="0" x2={W} y1={H - 6} y2={H - 6} stroke="var(--line2)" vectorEffect="non-scaling-stroke" />
    </svg>
  );
}

const TREND = {up: '증가 ▲', down: '감소 ▼', flat: '유지 ―'};

export default function DetectionPanel({cam, state, t, settings}) {
  const cur = state && sampleAt(state, t);
  const levels = settings ? settings.fusion.levels : {caution: 30, warning: 55, danger: 75};
  const on = settings || {fire: {enabled: true}, smoke: {enabled: true, area_pct: 1}, audio: {enabled: true}};
  return (
    <section className="panel p-detect" aria-label="탐지 현황">
      <header><h2>탐지 현황</h2>{cam && <span className="sp mut num">{cam.label}</span>}</header>
      {!cam ? <Empty title="카메라가 없습니다">실시간 영상 패널에서 영상을 추가하세요.</Empty>
        : !cur ? <Empty title="분석 결과를 기다리는 중">영상 분석이 끝나면 위험도가 표시됩니다.</Empty>
        : <div className="body">
          <Gauge risk={cur.risk} level={cur.level} levels={levels} />
          <div className="parts">
            <PartRow part="fire" off={!on.fire.enabled} active={cur.fire.active}
              status={cur.fire.active ? '경보' : cur.fire.boxes.length ? '확인 중' : '미감지'}
              value={cur.fire.boxes.length ? <>신뢰도 <em>{Math.round(Math.max(...cur.fire.boxes.map(b => b.c)) * 100)}%</em></> : '불꽃 없음'} />
            <PartRow part="smoke" off={!on.smoke.enabled} active={cur.smoke.active}
              status={cur.smoke.active ? '경보' : cur.smoke.ratio >= on.smoke.area_pct ? '확인 중' : '미감지'}
              value={<>화면 대비 면적 <em className="num">{cur.smoke.ratio.toFixed(1)}%</em> · {TREND[cur.smoke.trend]}</>} />
            <PartRow part="audio" off={!on.audio.enabled} active={cur.audio.active}
              status={cur.audio.active ? '경보' : '정상'}
              value={cur.audio.matches.length ? <>키워드 <em>{cur.audio.matches.map(m => m.word).join(', ')}</em></>
                : cur.audio.events.length ? <>이벤트음 <em>{cur.audio.events[0].label}</em></> : '감지된 위험 소리 없음'} />
          </div>
          <div className="spark-title"><span>연기 면적 추이 (최근 60초)</span><span>기준 {on.smoke.area_pct}%</span></div>
          <Spark state={state} t={Math.min(t, durationOf(state))} thr={on.smoke.area_pct} />
        </div>}
    </section>
  );
}

function PartRow({part, off, active, status, value}) {
  return (
    <div className={`part-row pt-${part} ${off ? 'off' : ''}`}>
      <b>{PART_KO[part]}</b>
      <span className={`tag ${active ? 'bad' : status === '확인 중' ? 'warn' : 'ok'}`}>{off ? '꺼짐' : status}</span>
      <span className="val">{off ? '설정에서 켜면 다시 반영됩니다' : value}</span>
    </div>
  );
}

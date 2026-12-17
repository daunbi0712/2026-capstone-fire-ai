import React, {useEffect, useRef, useState} from 'react';
import {clock, sampleAt, durationOf, LEVEL_KO, PART_KO, PARTS, STAGE_KO, levelRank} from '../lib.js';
import {Empty} from './ui.jsx';
import Overlay from './Overlay.jsx';
import WebcamView from './WebcamView.jsx';

/* ---------- one camera tile with detection overlay ---------- */
function Tile({cam, state, t, multi, selected, onSelect, onTime, playing, muted, onPlayState, req}) {
  const box = useRef(null);
  const vid = useRef(null);
  const stopAt = useRef(null);
  const [size, setSize] = useState({w: 0, h: 0});
  const aspect = cam.meta && cam.meta.width && cam.meta.height ? cam.meta.width / cam.meta.height : 16 / 9;

  useEffect(() => {
    const el = box.current;
    const ro = new ResizeObserver(([e]) => {
      const {width: cw, height: ch} = e.contentRect;
      const w = Math.min(cw, ch * aspect);
      setSize({w, h: w / aspect});
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, [aspect]);

  useEffect(() => {
    const v = vid.current;
    if (!v) return;
    if (playing) v.play().catch(() => {}); else v.pause();
  }, [playing, cam.id]);

  useEffect(() => {
    if (!req || req.id !== cam.id) return;
    const v = vid.current;
    const go = () => { v.currentTime = req.start; stopAt.current = req.end; v.play().catch(() => {}); };
    if (v.readyState >= 1) go(); else v.addEventListener('loadedmetadata', go, {once: true});
  }, [req && req.nonce]);

  const cur = state && sampleAt(state, t);
  const level = cur ? cur.level : 'normal';
  const alarm = levelRank(level) >= 2;
  const cls = `tile lv-${level} ${alarm ? 'alarm' : ''} ${multi && selected ? 'sel multi' : ''}`;

  return (
    <div className={cls} ref={box} onClick={() => onSelect(cam.id)}>
      {cam.online ? (
        <div className="frame" style={{width: size.w, height: size.h}}>
          <video ref={vid} src={cam.url} muted={muted} playsInline preload="auto"
            onTimeUpdate={e => {
              const v = e.currentTarget;
              onTime(cam.id, v.currentTime);
              if (stopAt.current != null && v.currentTime >= stopAt.current) { v.pause(); stopAt.current = null; }
            }}
            onSeeked={e => onTime(cam.id, e.currentTarget.currentTime)}
            onPlay={() => onPlayState(cam.id, true)} onPause={() => onPlayState(cam.id, false)}
            onEnded={() => onPlayState(cam.id, false)} />
          <Overlay cur={cur} />
          {alarm && <span className="suspect">화재 의심</span>}
        </div>
      ) : <div className="note">영상 파일에 연결할 수 없습니다.<br />엣지 상태에서 연결을 확인하세요.</div>}
      <span className="cam-label">{cam.label}</span>
      <span className="cam-time num">{clock(t)}</span>
    </div>
  );
}

/* ---------- timeline: fused risk, per-part lanes, alarms, scrubbing ---------- */
function Timeline({state, t, settings, events, onSeek}) {
  const wrap = useRef(null);
  const [w, setW] = useState(600);
  const [hover, setHover] = useState(null);
  const dragging = useRef(false);
  useEffect(() => {
    const ro = new ResizeObserver(([e]) => setW(e.contentRect.width));
    ro.observe(wrap.current);
    return () => ro.disconnect();
  }, []);
  const dur = durationOf(state) || 1;
  const L = 40, R = 6, H = 98, top = 6, chartH = 46;
  const x = v => L + (v / dur) * (w - L - R);
  const yRisk = v => top + chartH - (v / 100) * chartH;
  const levels = settings ? settings.fusion.levels : {caution: 30, warning: 55, danger: 75};
  const tl = state.timeline;
  const col = {normal: 'var(--faint)', caution: 'var(--caution)', warning: 'var(--warning)', danger: 'var(--danger)'};

  const segs = [];
  for (let i = 1; i < tl.length; i++) {
    segs.push(<line key={i} x1={x(tl[i - 1].t)} y1={yRisk(tl[i - 1].risk)} x2={x(tl[i].t)} y2={yRisk(tl[i].risk)}
      stroke={col[tl[i].level]} strokeWidth="2" />);
  }
  const area = tl.length > 1
    ? `M${x(tl[0].t)} ${yRisk(0)} ` + tl.map(p => `L${x(p.t).toFixed(1)} ${yRisk(p.risk).toFixed(1)}`).join(' ') + ` L${x(tl[tl.length - 1].t)} ${yRisk(0)}Z`
    : '';
  const lanes = PARTS.map((p, li) => {
    const out = [];
    let start = null;
    tl.forEach((s, i) => {
      if (s[p].active && start === null) start = s.t;
      if ((!s[p].active || i === tl.length - 1) && start !== null) {
        const end = s[p].active ? s.t + state.interval : s.t;
        out.push(<rect key={start} x={x(start)} y={top + chartH + 8 + li * 13} width={Math.max(2, x(end) - x(start))} height="8" rx="2" fill={`var(--${p})`} />);
        start = null;
      }
    });
    return out;
  });

  const seekFrom = e => {
    const r = wrap.current.getBoundingClientRect();
    const v = ((e.clientX - r.left - L) / (r.width - L - R)) * dur;
    return Math.max(0, Math.min(dur - 0.01, v));
  };
  const hs = hover !== null ? sampleAt(state, hover) : null;

  return (
    <div className="timeline">
      <div className="tl-wrap" ref={wrap}>
        {hs && <div className="tl-tip num" style={{left: Math.max(60, Math.min(w - 60, x(hover)))}}>
          {clock(hover)} · 위험도 {Math.round(hs.risk)} {LEVEL_KO[hs.level]}
        </div>}
        <svg width={w} height={H} role="slider" aria-label="영상 타임라인" aria-valuemin="0" aria-valuemax={Math.round(dur)}
          aria-valuenow={Math.round(t)} tabIndex={0}
          onKeyDown={e => { if (e.key === 'ArrowRight') onSeek(Math.min(dur, t + 5)); if (e.key === 'ArrowLeft') onSeek(Math.max(0, t - 5)); }}
          onPointerDown={e => { dragging.current = true; e.currentTarget.setPointerCapture(e.pointerId); onSeek(seekFrom(e)); }}
          onPointerMove={e => { setHover(seekFrom(e)); if (dragging.current) onSeek(seekFrom(e)); }}
          onPointerUp={() => { dragging.current = false; }} onPointerLeave={() => setHover(null)}>
          {events.map(ev => (
            <rect key={ev.id} x={x(ev.start)} y={top} width={Math.max(3, x(ev.end) - x(ev.start))} height={H - top - 4}
              fill={col[ev.level]} opacity=".14" />
          ))}
          {[['danger', levels.danger], ['warning', levels.warning], ['caution', levels.caution]].map(([k, v]) => (
            <line key={k} x1={L} x2={w - R} y1={yRisk(v)} y2={yRisk(v)} stroke={col[k]} strokeDasharray="3 4" opacity=".45" />
          ))}
          <path d={area} fill="var(--text)" opacity=".05" />
          {segs}
          <text x="0" y={top + 10} className="faint" fontSize="11" fill="var(--faint)">위험도</text>
          {PARTS.map((p, i) => <text key={p} x="0" y={top + chartH + 16 + i * 13} fontSize="11" fill="var(--mut)">{PART_KO[p]}</text>)}
          {PARTS.map((p, i) => <line key={p} x1={L} x2={w - R} y1={top + chartH + 12 + i * 13} y2={top + chartH + 12 + i * 13} stroke="var(--line)" />)}
          {lanes}
          <line x1={x(t)} x2={x(t)} y1="0" y2={H} stroke="var(--text)" strokeWidth="1.5" />
          <circle cx={x(t)} cy="3" r="3.5" fill="var(--text)" />
        </svg>
      </div>
    </div>
  );
}

/* ---------- panel ---------- */
export default function LivePanel({cameras, states, selId, onSelect, layout, setLayout, times, onTime, playing, setPlaying,
  onPlayState, req, settings, events, onUpload, busy, onAnalyze, onDelete, webcam, setWebcam, onLive}) {
  const [muted, setMuted] = useState(true);
  const [confirmId, setConfirmId] = useState(null);  // camera waiting for the delete confirmation
  const [deleting, setDeleting] = useState(false);
  const remove = async cam => {
    setDeleting(true);
    try { await onDelete(cam); } finally { setDeleting(false); setConfirmId(null); }
  };
  const file = useRef(null);
  const sel = cameras.find(c => c.id === selId);
  const shown = layout === '4' ? cameras.slice(0, 4) : sel ? [sel] : [];
  const selState = sel && states[sel.id];
  const doSeek = v => {
    const el = document.querySelector('.stage.one video');
    if (el) el.currentTime = v;
  };

  return (
    <section className="panel p-live" aria-label="실시간 영상">
      <header>
        <h2>실시간 영상</h2>
        <div className="sp">
          {!webcam && <div className="seg" role="group" aria-label="화면 분할">
            <button aria-pressed={layout === '1'} onClick={() => setLayout('1')}>1분할</button>
            <button aria-pressed={layout === '4'} onClick={() => setLayout('4')}>4분할</button>
          </div>}
          <button className={`btn sm ${webcam ? 'on' : ''}`} aria-pressed={webcam} onClick={() => setWebcam(!webcam)}>
            {webcam ? '웹캠 끄기' : '웹캠 켜기'}
          </button>
          <input ref={file} type="file" hidden accept="video/mp4,video/webm,video/ogg"
            onChange={e => { const f = e.target.files[0]; if (f) { setWebcam(false); onUpload(f); } e.target.value = ''; }} />
          <button className="btn sm primary" disabled={busy} onClick={() => file.current.click()}>영상 추가</button>
        </div>
      </header>

      {webcam ? <WebcamView onLive={onLive} /> : <>
      {cameras.length > 0 && (
        <div className="cam-tabs" role="group" aria-label="카메라 선택">
          {cameras.map(c => {
            const cur = states[c.id] && sampleAt(states[c.id], times[c.id] || 0);
            const lv = cur ? cur.level : 'normal';
            const down = !c.online || c.issues.includes('disconnected');
            return (
              <button key={c.id} aria-pressed={selId === c.id}
                className={`cam-btn lv-${lv} ${down ? 'off' : ''} ${levelRank(lv) >= 2 ? 'alarm' : ''}`} onClick={() => onSelect(c.id)}>
                <span className="dot" />{c.label}
                {down ? <span className="tag bad">연결 끊김</span>
                  : c.job.running ? <span className="tag">{STAGE_KO[c.job.stage] || '분석 중'}</span>
                  : levelRank(lv) >= 2 ? <span className="tag lvl">{LEVEL_KO[lv]}</span> : null}
              </button>
            );
          })}
        </div>
      )}

      {cameras.length === 0 ? (
        <Empty title="연결된 카메라가 없습니다">
          <p style={{margin: '4px 0 14px'}}>CCTV 영상(MP4·WebM·Ogg)을 추가하면 불꽃·연기·음향을 자동으로 분석합니다.<br />
            웹캠을 켜면 카메라 화면을 실시간으로 분석합니다.</p>
          <span style={{display: 'inline-flex', gap: 8}}>
            <button className="btn primary" onClick={() => file.current.click()}>영상 추가</button>
            <button className="btn" onClick={() => setWebcam(true)}>웹캠 켜기</button>
          </span>
        </Empty>
      ) : (
        <>
          <div className={`stage ${layout === '4' ? 'four' : 'one'}`}>
            {shown.map(c => (
              <Tile key={c.id} cam={c} state={states[c.id]} t={times[c.id] || 0} multi={layout === '4'}
                selected={selId === c.id} onSelect={onSelect} onTime={onTime} playing={playing} muted={muted}
                onPlayState={onPlayState} req={req} />
            ))}
          </div>
          <div className="controls">
            <button className="btn sm" onClick={() => setPlaying(!playing)}>{playing ? '일시정지' : '재생'}</button>
            <button className="btn sm" aria-pressed={!muted} onClick={() => setMuted(!muted)}>{muted ? '소리 꺼짐' : '소리 켜짐'}</button>
            {sel && sel.job.running && <span className="progress"><i className="spin" />{STAGE_KO[sel.job.stage] || '분석 중'}</span>}
            {sel && !sel.job.running && sel.job.errors.length > 0 && <span className="tag bad" title={sel.job.errors.join('\n')}>분석 오류 {sel.job.errors.length}건</span>}
            <span className="sp">
              {sel && <button className="btn sm" disabled={sel.job.running} onClick={() => onAnalyze(sel.id)}>다시 분석</button>}
              {sel && <button className="btn sm bad" disabled={sel.job.running || confirmId === sel.id}
                title={sel.job.running ? '분석이 끝난 뒤 삭제할 수 있습니다' : `${sel.name} 삭제`}
                onClick={() => setConfirmId(sel.id)}>영상 삭제</button>}
            </span>
          </div>
          {sel && confirmId === sel.id && !sel.job.running && (
            <div className="confirm" role="alertdialog" aria-label="영상 삭제 확인">
              <span><b>{sel.label}</b> ({sel.name}) 영상을 삭제할까요?
                이 영상의 분석 결과와 이벤트 {events.filter(e => e.camera_id === sel.id).length}건도 지워지며 되돌릴 수 없습니다.</span>
              <button className="btn sm bad on" disabled={deleting} onClick={() => remove(sel)}>{deleting ? '삭제 중…' : '삭제'}</button>
              <button className="btn sm" disabled={deleting} onClick={() => setConfirmId(null)}>취소</button>
            </div>
          )}
          {selState && layout === '1'
            ? <Timeline state={selState} t={times[sel.id] || 0} settings={settings}
                events={events.filter(e => e.camera_id === sel.id)} onSeek={doSeek} />
            : <div style={{height: 12}} />}
        </>
      )}
      </>}
    </section>
  );
}

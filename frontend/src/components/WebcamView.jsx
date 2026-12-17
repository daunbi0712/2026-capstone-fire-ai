import React, {useEffect, useRef, useState} from 'react';
import {LEVEL_KO, levelRank} from '../lib.js';
import Overlay from './Overlay.jsx';

const SEND_WIDTH = 640;   // frames are scaled down before upload; the models run at 640 anyway
const MIN_PERIOD = 500;   // ms between frames (≈2 fps, same sampling as uploaded videos)

const AUDIO_RATE = 16000; // what Whisper expects
const AUDIO_WINDOW = 5;   // seconds per window sent to the server
const AUDIO_STEP = 3;     // seconds between windows (2 s overlap so words on an edge are not cut)

const newId = () => (crypto.randomUUID ? crypto.randomUUID() : Math.random().toString(36).slice(2) + Date.now().toString(36));

function cameraError(e) {
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    return '이 주소에서는 카메라를 쓸 수 없습니다. PC에서는 http://localhost:5173 으로, 휴대폰·다른 PC에서는 npm run dev:mobile 로 띄운 https:// 주소로 접속하세요.';
  }
  switch (e && e.name) {
    case 'NotAllowedError': case 'SecurityError':
      return '카메라 권한이 거부되었습니다. 주소창 왼쪽의 사이트 설정에서 카메라를 허용한 뒤 다시 켜 주세요.';
    case 'NotFoundError': case 'OverconstrainedError':
      return '연결된 웹캠을 찾을 수 없습니다.';
    case 'NotReadableError': case 'AbortError':
      return '다른 프로그램이 웹캠을 사용 중입니다. 화상회의·카메라 앱을 닫고 다시 켜 주세요.';
    default:
      return `웹캠을 열 수 없습니다: ${(e && e.message) || e}`;
  }
}

function micError(e) {
  switch (e && e.name) {
    case 'NotAllowedError': case 'SecurityError':
      return '마이크 권한이 거부되었습니다. 사이트 설정에서 마이크를 허용하세요.';
    case 'NotFoundError': case 'OverconstrainedError':
      return '연결된 마이크가 없습니다.';
    case 'NotReadableError': case 'AbortError':
      return '다른 프로그램이 마이크를 사용 중입니다.';
    default:
      return `마이크를 열 수 없습니다: ${(e && e.message) || e}`;
  }
}

const toInt16 = f32 => {
  const out = new Int16Array(f32.length);
  for (let i = 0; i < f32.length; i++) out[i] = Math.max(-1, Math.min(1, f32[i])) * 32767;
  return out;
};

/** Microphone -> 16 kHz windows posted to /api/live/audio. Returns UI state for the controls bar. */
function useMicrophone(on, session) {
  const [level, setLevel] = useState(0);
  const [err, setErr] = useState(null);
  const [heard, setHeard] = useState(null);   // last window with speech or a danger sound
  const [busy, setBusy] = useState(false);    // a window is being analyzed
  const [ready, setReady] = useState(false);  // first answer received (Whisper loaded)

  useEffect(() => {
    setErr(null); setLevel(0);
    if (!on) return;
    let stream, ctx, timer, stop = false, sending = false;
    const ring = new Float32Array(AUDIO_RATE * AUDIO_WINDOW);
    let write = 0, filled = 0, fresh = 0, tick = 0;
    (async () => {
      try {
        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) throw new Error('이 주소에서는 마이크를 쓸 수 없습니다');
        // raw sound: browser noise suppression can remove screams and alarms
        stream = await navigator.mediaDevices.getUserMedia({audio: {echoCancellation: false, noiseSuppression: false, autoGainControl: true}});
        if (stop) { stream.getTracks().forEach(tr => tr.stop()); return; }
        ctx = new (window.AudioContext || window.webkitAudioContext)();
        await ctx.resume().catch(() => {});
        const src = ctx.createMediaStreamSource(stream);
        const proc = ctx.createScriptProcessor(4096, 1, 1);
        const mute = ctx.createGain();
        mute.gain.value = 0;
        src.connect(proc); proc.connect(mute); mute.connect(ctx.destination);
        const ratio = ctx.sampleRate / AUDIO_RATE;
        let phase = 0, sum = 0, cnt = 0;
        proc.onaudioprocess = e => {
          const x = e.inputBuffer.getChannelData(0);
          let sq = 0;
          for (let i = 0; i < x.length; i++) {
            sq += x[i] * x[i];
            sum += x[i]; cnt++; phase += 1;
            if (phase >= ratio) {  // box-filter downsample to 16 kHz
              ring[write] = sum / cnt; write = (write + 1) % ring.length;
              filled = Math.min(ring.length, filled + 1); fresh++;
              sum = 0; cnt = 0; phase -= ratio;
            }
          }
          if (++tick % 3 === 0) setLevel(Math.min(1, Math.sqrt(sq / x.length) * 6));
        };
        stream.getAudioTracks()[0].onended = () => setErr('마이크 연결이 끊겼습니다.');
        timer = setInterval(async () => {
          // skip while Whisper is still busy with the previous window so slow PCs never queue up
          if (sending || fresh < AUDIO_RATE || filled < AUDIO_RATE) return;
          const win = new Float32Array(filled);
          const begin = (write - filled + ring.length) % ring.length;
          for (let i = 0; i < filled; i++) win[i] = ring[(begin + i) % ring.length];
          fresh = 0; sending = true; setBusy(true);
          try {
            const res = await fetch(`/api/live/audio?session=${encodeURIComponent(session)}`,
              {method: 'POST', headers: {'Content-Type': 'application/octet-stream'}, body: toInt16(win).buffer});
            if (!res.ok) {
              let msg = '';
              try { msg = (await res.json()).detail; } catch { /* not json */ }
              throw new Error(msg || `서버 응답 ${res.status}`);
            }
            const data = await res.json();
            if (stop) return;
            setReady(true); setErr(null);
            if (data.text || data.events.length) setHeard({...data, at: Date.now()});
          } catch (e) {
            if (!stop) setErr(e.message === 'Failed to fetch' ? '분석 서버(백엔드)에 연결할 수 없습니다.' : e.message);
          } finally { sending = false; if (!stop) setBusy(false); }
        }, AUDIO_STEP * 1000);
      } catch (e) {
        if (!stop) setErr(micError(e));
      }
    })();
    return () => {
      stop = true;
      clearInterval(timer);
      if (stream) stream.getTracks().forEach(tr => tr.stop());
      if (ctx) ctx.close().catch(() => {});
    };
  }, [on, session]);

  return {level, err, heard, busy, ready};
}

/**
 * Live webcam: shows the camera, posts a JPEG every ~0.5 s to /api/live/frame and draws the
 * returned detections; the microphone goes to /api/live/audio in overlapping 5 s windows.
 * onLive receives a dashboard "state" ({timeline, interval, meta}) after every frame.
 */
export default function WebcamView({onLive}) {
  const box = useRef(null);
  const vid = useRef(null);
  const [session] = useState(newId);  // shared by the frame loop and the microphone
  const [micOn, setMicOn] = useState(true);
  const mic = useMicrophone(micOn, session);
  const onLiveRef = useRef(onLive);
  onLiveRef.current = onLive;
  const [devices, setDevices] = useState([]);
  const [deviceId, setDeviceId] = useState('');   // the user's choice (reopens the camera)
  const [current, setCurrent] = useState('');     // the device actually in use (select value only)
  const [ready, setReady] = useState(false);
  const [camErr, setCamErr] = useState(null);
  const [apiErr, setApiErr] = useState(null);
  const [cur, setCur] = useState(null);
  const [perf, setPerf] = useState(null);
  const [aspect, setAspect] = useState(16 / 9);
  const [size, setSize] = useState({w: 0, h: 0});

  // fit the frame into the tile, keeping the camera's aspect ratio
  useEffect(() => {
    const ro = new ResizeObserver(([e]) => {
      const {width: cw, height: ch} = e.contentRect;
      const w = Math.min(cw, ch * aspect);
      setSize({w, h: w / aspect});
    });
    ro.observe(box.current);
    return () => ro.disconnect();
  }, [aspect]);

  // open the camera (again when another device is picked)
  useEffect(() => {
    let stream, cancelled = false;
    setReady(false); setCamErr(null);
    (async () => {
      try {
        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) throw new Error('no mediaDevices');
        stream = await navigator.mediaDevices.getUserMedia({
          audio: false,
          // phones: start with the rear camera (ignored by PC webcams)
          video: deviceId ? {deviceId: {exact: deviceId}} : {facingMode: {ideal: 'environment'}, width: {ideal: 1280}, height: {ideal: 720}},
        });
        if (cancelled) { stream.getTracks().forEach(tr => tr.stop()); return; }
        const v = vid.current;
        v.srcObject = stream;
        await v.play().catch(() => {});
        const list = (await navigator.mediaDevices.enumerateDevices()).filter(d => d.kind === 'videoinput');
        if (!cancelled) setDevices(list);
        const active = stream.getVideoTracks()[0];
        if (active) {
          active.onended = () => setCamErr('웹캠 연결이 끊겼습니다. 케이블을 확인하고 다시 켜 주세요.');
          if (!cancelled) setCurrent(active.getSettings().deviceId || deviceId);
        }
      } catch (e) {
        if (!cancelled) setCamErr(cameraError(e));
      }
    })();
    return () => { cancelled = true; if (stream) stream.getTracks().forEach(tr => tr.stop()); };
  }, [deviceId]);

  // send frames one at a time (the next one only after the answer, so slow PCs never queue up)
  useEffect(() => {
    if (!ready) return;
    const canvas = document.createElement('canvas');
    let stop = false, timer;
    const step = async () => {
      if (stop) return;
      const began = performance.now();
      let wait = MIN_PERIOD;
      try {
        const v = vid.current;
        if (v.readyState >= 2 && v.videoWidth) {
          const scale = Math.min(1, SEND_WIDTH / v.videoWidth);
          canvas.width = Math.round(v.videoWidth * scale);
          canvas.height = Math.round(v.videoHeight * scale);
          canvas.getContext('2d').drawImage(v, 0, 0, canvas.width, canvas.height);
          const blob = await new Promise(r => canvas.toBlob(r, 'image/jpeg', 0.8));
          const res = await fetch(`/api/live/frame?session=${encodeURIComponent(session)}`,
            {method: 'POST', headers: {'Content-Type': 'image/jpeg'}, body: blob});
          if (!res.ok) {
            let msg = '';
            try { msg = (await res.json()).detail; } catch { /* not json */ }
            throw new Error(msg || `서버 응답 ${res.status}`);
          }
          const data = await res.json();
          if (stop) return;
          const last = data.timeline[data.timeline.length - 1];
          setCur(last);
          setApiErr(null);
          const total = performance.now() - began;
          setPerf({ms: data.infer_ms, fps: 1000 / Math.max(MIN_PERIOD, total)});
          onLiveRef.current({timeline: data.timeline, interval: data.interval, meta: data.size, t: data.t});
          wait = Math.max(0, MIN_PERIOD - total);
        }
      } catch (e) {
        if (stop) return;
        setApiErr(e.message === 'Failed to fetch' ? '분석 서버(백엔드)에 연결할 수 없습니다.' : e.message);
        wait = 2000;
      }
      timer = setTimeout(step, wait);
    };
    step();
    return () => {
      stop = true;
      clearTimeout(timer);
      fetch(`/api/live/stop?session=${encodeURIComponent(session)}`, {method: 'POST', keepalive: true}).catch(() => {});
    };
  }, [ready, session]);

  const level = cur ? cur.level : 'normal';
  const alarm = levelRank(level) >= 2;

  return (
    <>
      <div className="stage one">
        <div className={`tile lv-${level} ${alarm ? 'alarm' : ''}`} ref={box}>
          <div className="frame" style={{width: size.w, height: size.h}}>
            <video ref={vid} muted playsInline aria-label="웹캠 영상"
              onLoadedMetadata={e => {
                const v = e.currentTarget;
                if (v.videoWidth && v.videoHeight) setAspect(v.videoWidth / v.videoHeight);
                setReady(true);
              }} />
            {ready && !camErr && <Overlay cur={cur} />}
            {alarm && <span className="suspect">화재 의심</span>}
          </div>
          {camErr && <div className="note">{camErr}</div>}
          {!camErr && !ready && <div className="note"><span className="progress"><i className="spin" />웹캠을 여는 중… 브라우저에서 카메라 권한을 허용해 주세요.</span></div>}
          <span className="cam-label"><span className="live-dot" />웹캠 실시간</span>
          {cur && <span className="cam-time num">{LEVEL_KO[level]} · 위험도 {Math.round(cur.risk)}</span>}
        </div>
      </div>
      <div className="controls">
        {devices.length > 1 && (
          <select className="select" aria-label="웹캠 선택" value={current} onChange={e => { setCurrent(e.target.value); setDeviceId(e.target.value); }}>
            {devices.map((d, i) => <option key={d.deviceId || i} value={d.deviceId}>{d.label || `카메라 ${i + 1}`}</option>)}
          </select>
        )}
        {apiErr ? <span className="tag bad" title={apiErr}>{apiErr}</span>
          : ready && !camErr ? (cur
            ? <span className="progress num">실시간 분석 중 · 추론 {perf ? perf.ms : '-'}ms · {perf ? perf.fps.toFixed(1) : '-'}fps</span>
            : <span className="progress"><i className="spin" />모델을 불러오는 중 (처음 한 번은 몇 초 걸립니다)</span>)
          : null}
        <span className="sp">
          {micOn && !mic.err && <span className="mic-meter" role="meter" aria-label="마이크 입력 크기"
            aria-valuemin="0" aria-valuemax="100" aria-valuenow={Math.round(mic.level * 100)}><i style={{width: `${mic.level * 100}%`}} /></span>}
          <button className={`btn sm ${micOn ? 'on' : ''}`} aria-pressed={micOn} onClick={() => setMicOn(!micOn)}>
            {micOn ? '마이크 켜짐' : '마이크 꺼짐'}
          </button>
        </span>
      </div>
      <div className="mic-line">
        {!micOn ? <span className="mut">마이크가 꺼져 있어 불꽃·연기만 분석합니다.</span>
          : mic.err ? <span className="tag bad" title={mic.err}>{mic.err}</span>
          : mic.heard ? <>
              <span className="mut">들린 말</span>
              <span className="heard">{mic.heard.text || <span className="mut">(말소리 없음)</span>}</span>
              {mic.heard.matches.map(m => <span key={m.word} className={`tag ${m.severity === 'warning' ? 'bad' : 'warn'}`}>{m.word}</span>)}
              {mic.heard.events.map((e, i) => <span key={i} className="tag bad">♪ {e.label}</span>)}
            </>
          : <span className="progress">{mic.busy && !mic.ready ? <><i className="spin" />음성 인식 모델을 불러오는 중 (처음 한 번은 오래 걸립니다)</> : '음향 분석 중 · 3초마다 최근 5초를 확인합니다'}</span>}
      </div>
    </>
  );
}

import React, {useCallback, useEffect, useMemo, useRef, useState} from 'react';
import {api, send, useLive} from './api.js';
import {maxLevel, sampleAt} from './lib.js';
import TopBar from './components/TopBar.jsx';
import DetectionPanel from './components/DetectionPanel.jsx';
import LivePanel from './components/LivePanel.jsx';
import EdgePanel from './components/EdgePanel.jsx';
import AudioLogPanel from './components/AudioLogPanel.jsx';
import EventLogPanel from './components/EventLogPanel.jsx';
import KeywordsTab from './components/KeywordsTab.jsx';
import SettingsTab from './components/SettingsTab.jsx';

const WEBCAM_CAM = {id: 'webcam', label: '웹캠 실시간'};

export default function App() {
  const [tab, setTab] = useState('wall');
  const [cameras, setCameras] = useState([]);
  const [states, setStates] = useState({});
  const [events, setEvents] = useState([]);
  const [settings, setSettings] = useState(null);
  const [keywords, setKeywords] = useState([]);
  const [logs, setLogs] = useState([]);
  const [system, setSystem] = useState(null);
  const [selId, setSelId] = useState(null);
  const [layout, setLayout] = useState('1');
  const [times, setTimes] = useState({});
  const [playing, setPlaying] = useState(false);
  const [req, setReq] = useState(null);
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState(null);
  const [webcam, setWebcamOn] = useState(false);
  const [live, setLive] = useState(null);  // webcam dashboard state: {timeline, interval, meta, t}
  const setWebcam = useCallback(on => { setWebcamOn(on); if (!on) setLive(null); }, []);
  const nonce = useRef(0);

  const notify = useCallback((msg, err = false) => {
    setToast({msg, err});
    setTimeout(() => setToast(null), err ? 5000 : 2200);
  }, []);

  const loadAll = useCallback(async () => {
    try {
      const [cams, evs, set, kws, lg] = await Promise.all([
        api('/cameras'), api('/events'), api('/settings'), api('/keywords'), api('/audio-logs')]);
      setCameras(cams); setEvents(evs); setSettings(set); setKeywords(kws); setLogs(lg);
      const entries = await Promise.all(cams.filter(c => c.analyzed).map(async c => [c.id, await api(`/cameras/${c.id}/state`)]));
      setStates(Object.fromEntries(entries));
      setSelId(cur => (cams.some(c => c.id === cur) ? cur : cams[0] ? cams[0].id : null));
    } catch (e) { notify(e.message, true); }
  }, [notify]);

  useEffect(() => { loadAll(); }, [loadAll]);
  useLive(msg => { if (msg.type === 'refresh') loadAll(); });
  useEffect(() => {
    const tick = () => api('/system').then(setSystem).catch(() => {});
    tick();
    const t = setInterval(tick, 6000);
    return () => clearInterval(t);
  }, []);
  // fallback while a job runs (e.g. WebSocket blocked by a proxy)
  const anyRunning = cameras.some(c => c.job.running);
  useEffect(() => {
    if (!anyRunning) return;
    const t = setInterval(loadAll, 4000);
    return () => clearInterval(t);
  }, [anyRunning, loadAll]);

  const onTime = useCallback((id, t) => setTimes(p => (Math.abs((p[id] ?? -1) - t) < 0.05 ? p : {...p, [id]: t})), []);
  const onPlayState = useCallback((id, on) => { if (id === selId) setPlaying(on); }, [selId]);
  const select = id => { setSelId(id); };

  const visible = layout === '4' ? cameras.slice(0, 4) : cameras.filter(c => c.id === selId);
  const nowOf = c => (states[c.id] ? sampleAt(states[c.id], times[c.id] || 0) : null);
  const liveNow = live && live.timeline.length ? live.timeline[live.timeline.length - 1] : null;
  const level = webcam ? (liveNow ? liveNow.level : 'normal') : maxLevel(visible.map(c => (nowOf(c) || {level: 'normal'}).level));
  const risk = webcam ? (liveNow ? liveNow.risk : 0) : Math.max(0, ...visible.map(c => (nowOf(c) || {risk: 0}).risk));
  const unconfirmed = events.filter(e => e.status === 'unconfirmed').length;
  const online = cameras.filter(c => c.online).length;
  const sel = cameras.find(c => c.id === selId);

  const upload = async file => {
    setBusy(true);
    try {
      const fd = new FormData();
      fd.append('file', file);
      const cam = await api('/cameras', {method: 'POST', body: fd});
      await loadAll();
      setSelId(cam.id);
      notify('영상을 추가했습니다. 분석을 시작합니다');
    } catch (e) { notify(e.message, true); } finally { setBusy(false); }
  };
  const analyze = async id => {
    try { await api(`/cameras/${id}/analyze`, {method: 'POST'}); await loadAll(); } catch (e) { notify(e.message, true); }
  };
  const remove = async cam => {
    try {
      await api(`/cameras/${cam.id}`, {method: 'DELETE'});
      setPlaying(false);
      setReq(r => (r && r.id === cam.id ? null : r));
      setTimes(p => { const {[cam.id]: _, ...rest} = p; return rest; });
      await loadAll();
      notify(`${cam.label} 영상을 삭제했습니다`);
    } catch (e) { notify(e.message, true); }
  };
  const playRange = (id, start, end) => {
    setWebcam(false);
    setLayout('1'); setSelId(id); setPlaying(true);
    setReq({id, start, end, nonce: ++nonce.current});
  };
  const review = async (ev, status) => {
    try {
      await api(`/events/${ev.id}`, send('PATCH', {status}));
      setEvents(list => list.map(x => (x.id === ev.id ? {...x, status, retrain: status === 'false_positive'} : x)));
      if (status === 'false_positive') notify('오탐으로 표시하고 재학습 데이터로 저장했습니다');
    } catch (e) { notify(e.message, true); }
  };
  const place = async (id, pos) => {
    try { await api('/settings', send('PUT', {plan: {...settings.plan, [id]: pos}})); await loadAll(); } catch (e) { notify(e.message, true); }
  };

  const selTime = sel ? times[sel.id] || 0 : 0;
  const view = useMemo(() => tab, [tab]);

  return (
    <div className="app">
      <TopBar tab={view} setTab={setTab} level={level} risk={risk} unconfirmed={unconfirmed} online={online} total={cameras.length} />
      {tab === 'wall' && (
        <main className="wall">
          {webcam
            ? <DetectionPanel cam={WEBCAM_CAM} state={live} t={live ? live.t : 0} settings={settings} />
            : <DetectionPanel cam={sel} state={sel && states[sel.id]} t={selTime} settings={settings} />}
          <LivePanel cameras={cameras} states={states} selId={selId} onSelect={select} layout={layout} setLayout={setLayout}
            times={times} onTime={onTime} playing={playing} setPlaying={setPlaying} onPlayState={onPlayState} req={req}
            settings={settings} events={events} onUpload={upload} busy={busy} onAnalyze={analyze} onDelete={remove}
            webcam={webcam} setWebcam={setWebcam} onLive={setLive} />
          <EdgePanel cameras={cameras} system={system} selId={selId} onSelect={select} onPlace={place} />
          <AudioLogPanel logs={logs} keywords={keywords} times={times} onListen={(id, s, e) => playRange(id, s, e)} />
          <EventLogPanel events={events} onReview={review} onClip={ev => playRange(ev.camera_id, ev.clip.start, ev.clip.end)} />
        </main>
      )}
      {tab === 'words' && <KeywordsTab keywords={keywords} reload={loadAll} notify={notify} />}
      {tab === 'settings' && <SettingsTab settings={settings} cameras={cameras} reload={loadAll} notify={notify} />}
      {toast && <div className={`toast ${toast.err ? 'err' : ''}`} role="status">{toast.msg}</div>}
    </div>
  );
}

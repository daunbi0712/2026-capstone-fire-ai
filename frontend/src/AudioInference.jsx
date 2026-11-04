import React, {useEffect, useState} from 'react';

// Convert a decoded browser audio buffer into 16 kHz mono PCM16 WAV.
async function toWav(blob) {
  const Ctx = window.AudioContext || window.webkitAudioContext;
  const ctx = new Ctx();
  try {
    const decoded = await ctx.decodeAudioData(await blob.arrayBuffer());
    if (decoded.duration > 30) throw Error('30초 이하 오디오만 분석할 수 있습니다.');
    const length = Math.ceil(decoded.duration * 16000);
    const offline = new OfflineAudioContext(1, length, 16000);
    const source = offline.createBufferSource();
    source.buffer = decoded;
    source.connect(offline.destination);
    source.start();
    const output = await offline.startRendering();
    const samples = output.getChannelData(0);
    const buf = new ArrayBuffer(44 + samples.length * 2);
    const view = new DataView(buf);
    const str = (offset, text) => { for (let i=0;i<text.length;i++) view.setUint8(offset+i,text.charCodeAt(i)); };
    str(0,'RIFF'); view.setUint32(4,36+samples.length*2,true); str(8,'WAVE');
    str(12,'fmt '); view.setUint32(16,16,true); view.setUint16(20,1,true);
    view.setUint16(22,1,true); view.setUint32(24,16000,true);
    view.setUint32(28,32000,true); view.setUint16(32,2,true);
    view.setUint16(34,16,true); str(36,'data'); view.setUint32(40,samples.length*2,true);
    samples.forEach((v,i)=>view.setInt16(44+i*2,Math.max(-1,Math.min(1,v))*32767,true));
    return new Blob([buf],{type:'audio/wav'});
  } finally { await ctx.close(); }
}
export default function AudioInference({onSaved}) {
  const [camera,setCamera] = useState('CCTV-001');
  const [file,setFile] = useState(null);
  const [recording,setRecording] = useState(false);
  const [recorder,setRecorder] = useState(null);
  const [busy,setBusy] = useState(false);
  const [result,setResult] = useState(null);
  const [error,setError] = useState('');
  const [status,setStatus] = useState(null);
  useEffect(()=>{fetch('/api/audio/model-status').then(r=>r.json()).then(setStatus).catch(()=>{});},[]);
  async function analyze(blob) {
    setBusy(true);setError('');setResult(null);
    try {
      const wav = await toWav(blob);
      const fd = new FormData();fd.append('file',wav,'recording.wav');
      const r=await fetch(`/api/audio/analyze?camera_id=${encodeURIComponent(camera)}`,{method:'POST',body:fd});
      const data=await r.json();
      if(!r.ok)throw Error(typeof data.detail==='string'?data.detail:JSON.stringify(data.detail));
      setResult(data);onSaved?.();
      fetch('/api/audio/model-status').then(r=>r.json()).then(setStatus).catch(()=>{});
    }catch(e){setError(e.message)}finally{setBusy(false)}
  }
  async function start() {
    setError('');
    try {
      const stream=await navigator.mediaDevices.getUserMedia({audio:true});
      const rec=new MediaRecorder(stream);
      const chunks=[];
      rec.ondataavailable=e=>{if(e.data.size)chunks.push(e.data)};
      rec.onstop=()=>{setRecording(false);stream.getTracks().forEach(t=>t.stop());analyze(new Blob(chunks,{type:rec.mimeType}));};
      rec.start();setRecorder(rec);setRecording(true);
      // Maximum recording duration 10 seconds.
      setTimeout(()=>{if(rec.state==='recording')rec.stop();},10000);
    }catch(e){setError('마이크 접근 실패: '+e.message)}
  }
  function stop(){if(recorder?.state==='recording')recorder.stop();setRecording(false)}
  return <section>
    <h2>실제 음향 모델 분석</h2>
    <p>Whisper 한국어 음성 인식 → DB 위험 단어 매칭 → 음향 로그·통합 탐지 결과 저장</p>
    <p>모델 상태: {status?.whisper_loaded?'Whisper 로드됨':'첫 분석 시 Whisper 로딩'} / 환경음 분류: {status?.sound_enabled?'활성':'비활성(선택 기능)'}</p>
    <label>카메라 ID <input value={camera} onChange={e=>setCamera(e.target.value)}/></label>
    <p><input type="file" accept="audio/*" onChange={e=>setFile(e.target.files?.[0]||null)}/>
      <button disabled={!file||busy||recording} onClick={()=>analyze(file)}>파일 분석</button></p>
    <p><button disabled={busy||recording} onClick={start}>마이크 녹음 시작 (최대 10초)</button>
      <button disabled={!recording} onClick={stop}>녹음 종료·분석</button></p>
    {recording&&<p>● 녹음 중... 마이크에 말해 보세요.</p>}
    {busy&&<p>분석 중... 첫 실행 시 모델 다운로드로 시간이 걸릴 수 있습니다.</p>}
    {error&&<p className="error">{error}</p>}
    {result&&<div><h3>분석 결과</h3><p>음성 인식: {result.transcript||'(인식된 문장 없음)'}</p>
      <p>위험 여부: {result.detected?'감지':'미감지'}</p>
      <p>매칭 단어: {result.matches.map(m=>`${m.word}(${m.severity})`).join(', ')||'없음'}</p>
      <p>환경음 이벤트: {result.sound_events.map(e=>`${e.label}(${e.score.toFixed(2)})`).join(', ')||'없음'}</p>
      <p>DB 음향 로그 ID: {result.log_id} / 통합 탐지 ID: {result.detection_id}</p></div>}
  </section>;
}

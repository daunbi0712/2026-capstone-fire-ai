import React, {useEffect, useState} from 'react';
import {LEVEL_KO} from '../lib.js';

export default function TopBar({tab, setTab, level, risk, unconfirmed, online, total}) {
  const [now, setNow] = useState(new Date());
  useEffect(() => { const t = setInterval(() => setNow(new Date()), 15000); return () => clearInterval(t); }, []);
  const hh = String(now.getHours()).padStart(2, '0'), mm = String(now.getMinutes()).padStart(2, '0');
  return (
    <div className={`topbar lv-${level}`}>
      <div className="brand">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path fill="#e8632d" d="M12 2c.6 3.2-1.5 4.7-3 6.6C7.5 10.400 6 12.200 6 15a6 6 0 0 0 12 0c0-2.100-.9-3.700-2-5-.2 1.400-.9 2.300-1.800 2.800C14.600 9.700 13.700 4.300 12 2Z"/></svg>
        <span>화재 관제 <small>CCTV AI 화재 감지</small></span>
      </div>
      <nav className="tabs" aria-label="화면">
        {[['wall', '관제'], ['words', '음향 단어 관리'], ['settings', '설정']].map(([k, t]) => (
          <button key={k} className="tab" aria-current={tab === k ? 'page' : undefined} onClick={() => setTab(k)}>{t}</button>
        ))}
      </nav>
      <div className="top-status">
        <div className="level-pill" role="status" aria-live="polite">
          <span className="dot" />
          <b>{LEVEL_KO[level]}</b>
          <span className="num">위험도 {Math.round(risk)}</span>
        </div>
        <div className="stat"><span>미확인 알림</span><b className={`num ${unconfirmed ? 'alert' : ''}`}>{unconfirmed}건</b></div>
        <div className="stat"><span>카메라 온라인</span><b className="num">{online} / {total}</b></div>
        <div className="clock num">{hh}:{mm}</div>
      </div>
    </div>
  );
}

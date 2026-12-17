import React, {useState} from 'react';
import {clock, stamp} from '../lib.js';
import {Empty} from './ui.jsx';

function Highlight({text, matches}) {
  if (!matches.length) return <>{text}</>;
  const terms = matches.flatMap(m => [m.heard || m.word, m.word]).filter(Boolean);
  const re = new RegExp(`(${terms.map(t => [...t].map(ch => ch.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('\\s*')).join('|')})`, 'gi');
  const sev = Object.fromEntries(matches.flatMap(m => [[m.word, m.severity], [m.heard, m.severity]]));
  return <>{text.split(re).map((part, i) => {
    if (i % 2 === 0) return part;
    const key = Object.keys(sev).find(k => part.replace(/\s/g, '').toLowerCase() === String(k).replace(/\s/g, '').toLowerCase());
    return <mark key={i} className={sev[key] === 'caution' ? 'caution' : ''}>{part}</mark>;
  })}</>;
}

export default function AudioLogPanel({logs, keywords, times, onListen}) {
  const [filter, setFilter] = useState('all');
  const words = [...new Set(keywords.map(k => k.word))];
  const rows = logs.filter(l => {
    if (filter === 'all') return true;
    if (filter === 'events') return l.events.length > 0;
    if (filter === 'hit') return l.matches.length > 0;
    return l.matches.some(m => m.word === filter);
  });
  return (
    <section className="panel p-audio" aria-label="음향 로그">
      <header><h2>음향 로그</h2><span className="sp mut num">{logs.length}건</span></header>
      <div className="filters chips" role="group" aria-label="로그 필터">
        <button className="chip" aria-pressed={filter === 'all'} onClick={() => setFilter('all')}>전체</button>
        <button className="chip" aria-pressed={filter === 'hit'} onClick={() => setFilter('hit')}>키워드 감지</button>
        <button className="chip" aria-pressed={filter === 'events'} onClick={() => setFilter('events')}>이벤트음</button>
        {words.slice(0, 8).map(w => <button key={w} className="chip" aria-pressed={filter === w} onClick={() => setFilter(w)}>{w}</button>)}
      </div>
      <div className="body" style={{padding: 0}}>
        {rows.length === 0
          ? <Empty title="음향 기록이 없습니다">영상의 말소리가 인식되면 시간순으로 쌓입니다.</Empty>
          : <div className="log">
            {rows.map((l, i) => {
              const now = (times[l.camera_id] ?? -1) >= l.start && (times[l.camera_id] ?? -1) < l.end;
              return (
                <div key={i} className={`log-row ${now ? 'now' : ''}`}>
                  <span className="t num">{l.live ? stamp(l.at).split(' ')[1] : clock(l.start)}</span>
                  <span className="mut">{l.camera}</span>
                  <span>
                    {l.text ? <Highlight text={l.text} matches={l.matches} /> : <span className="mut">(말소리 없음)</span>}
                    {l.events.map((e, j) => <span key={j} className="ev tag bad" title={`${Math.round(e.score * 100)}%`}>♪ {e.label}</span>)}
                  </span>
                  {l.live ? <span className="mut" style={{fontSize: 12}}>실시간</span>
                    : <button className="btn sm" onClick={() => onListen(l.camera_id, l.start, l.end)}>다시 듣기</button>}
                </div>
              );
            })}
          </div>}
      </div>
    </section>
  );
}

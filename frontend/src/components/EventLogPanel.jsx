import React, {useState} from 'react';
import {LEVEL_KO, PART_KO, STATUS_KO, clock, stamp} from '../lib.js';
import {Empty} from './ui.jsx';

const FILTERS = [['all', '전체'], ['unconfirmed', '미확인'], ['confirmed', '확인됨'], ['false_positive', '오탐']];

export default function EventLogPanel({events, onReview, onClip}) {
  const [filter, setFilter] = useState('all');
  const count = k => (k === 'all' ? events.length : events.filter(e => e.status === k).length);
  const rows = events.filter(e => filter === 'all' || e.status === filter);
  return (
    <section className="panel p-events" aria-label="이벤트 로그">
      <header><h2>이벤트 로그</h2></header>
      <div className="filters chips" role="group" aria-label="이벤트 필터">
        {FILTERS.map(([k, t]) => (
          <button key={k} className="chip" aria-pressed={filter === k} onClick={() => setFilter(k)}>
            {t} <span className="num">{count(k)}</span>
          </button>
        ))}
      </div>
      <div className="body" style={{padding: 0}}>
        {rows.length === 0
          ? <Empty title={events.length ? '조건에 맞는 이벤트가 없습니다' : '경보 기록이 없습니다'}>
              {events.length ? '필터를 바꿔 보세요.' : '위험 단계가 주의 이상으로 올라가면 여기에 기록됩니다.'}
            </Empty>
          : <div className="ev-list">
            {rows.map(e => (
              <article key={e.id} className={`ev lv-${e.level} ${e.status !== 'unconfirmed' ? 'reviewed' : ''}`}>
                {e.snapshot_url ? <img className="thumb" src={e.snapshot_url} alt={`${e.camera} 경보 장면`} loading="lazy" />
                  : <div className="thumb none">스냅샷 없음</div>}
                <div>
                  <div className="h">
                    <span className="tag lvl">{LEVEL_KO[e.level]}</span>
                    <b>{e.parts.map(p => PART_KO[p]).join(' + ')}</b>
                    {e.status !== 'unconfirmed' && <span className={`tag ${e.status === 'confirmed' ? 'ok' : ''}`}>{STATUS_KO[e.status]}</span>}
                  </div>
                  <div className="m num">{e.live ? `${e.camera} · 실시간 ${clock(e.end - e.start)} 지속` : `${e.camera} · 영상 ${clock(e.start)}–${clock(e.end)}`}</div>
                  <div className="m num">위험도 {Math.round(e.risk)} · {stamp(e.created_at)} 기록</div>
                </div>
                <div className="acts">
                  {e.clip && <button className="btn sm" onClick={() => onClip(e)}>클립 재생</button>}
                  <button className={`btn sm good ${e.status === 'confirmed' ? 'on' : ''}`}
                    onClick={() => onReview(e, e.status === 'confirmed' ? 'unconfirmed' : 'confirmed')}>확인</button>
                  <button className={`btn sm bad ${e.status === 'false_positive' ? 'on' : ''}`}
                    onClick={() => onReview(e, e.status === 'false_positive' ? 'unconfirmed' : 'false_positive')}>오탐</button>
                  <span className="sp">{e.retrain ? '재학습 데이터로 저장됨' : e.clip ? `클립 ${clock(e.clip.end - e.clip.start)}` : '웹캠 (클립 없음)'}</span>
                </div>
              </article>
            ))}
          </div>}
      </div>
    </section>
  );
}

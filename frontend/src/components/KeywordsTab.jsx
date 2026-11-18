import React, {useState} from 'react';
import {api, send} from '../api.js';

const CAT = {fire: '화재', urgent: '위급·비명'};
const SEV = {caution: '주의', warning: '경고'};
const blank = {word: '', category: 'fire', severity: 'warning', aliases: ''};
const split = s => s.split(',').map(x => x.trim()).filter(Boolean);

function Row({k, onSave, onDelete}) {
  const [edit, setEdit] = useState(false);
  const [d, setD] = useState({...k, aliases: k.aliases.join(', ')});
  if (!edit) {
    return (
      <tr>
        <td><b>{k.word}</b></td>
        <td>{CAT[k.category]}</td>
        <td><span className={`tag ${k.severity === 'warning' ? 'warn' : ''}`}>{SEV[k.severity]}</span></td>
        <td className="alias">{k.aliases.length ? k.aliases.join(', ') : '—'}</td>
        <td className="act">
          <button className="btn sm" onClick={() => setEdit(true)}>수정</button>{' '}
          <button className="btn sm" onClick={() => onDelete(k)}>삭제</button>
        </td>
      </tr>
    );
  }
  return (
    <tr>
      <td><input className="input" aria-label="단어" value={d.word} onChange={e => setD({...d, word: e.target.value})} style={{width: 120}} /></td>
      <td><select className="select" aria-label="분류" value={d.category} onChange={e => setD({...d, category: e.target.value})}>
        <option value="fire">화재</option><option value="urgent">위급·비명</option></select></td>
      <td><select className="select" aria-label="위험도" value={d.severity} onChange={e => setD({...d, severity: e.target.value})}>
        <option value="caution">주의</option><option value="warning">경고</option></select></td>
      <td><input className="input" aria-label="비슷한 발음" value={d.aliases} onChange={e => setD({...d, aliases: e.target.value})} style={{width: '100%'}} /></td>
      <td className="act">
        <button className="btn sm primary" onClick={async () => { if (await onSave(k, {...d, aliases: split(d.aliases)})) setEdit(false); }}>저장</button>{' '}
        <button className="btn sm" onClick={() => setEdit(false)}>취소</button>
      </td>
    </tr>
  );
}

export default function KeywordsTab({keywords, reload, notify}) {
  const [d, setD] = useState(blank);
  const [text, setText] = useState('저기 부리야! 도와주세요');
  const [found, setFound] = useState(null);

  const act = async fn => { try { await fn(); await reload(); return true; } catch (e) { notify(e.message, true); return false; } };
  const add = () => act(async () => {
    await api('/keywords', send('POST', {...d, aliases: split(d.aliases)}));
    setD(blank);
  });
  const test = async () => {
    try { setFound((await api('/keywords/test', send('POST', {text}))).matches); } catch (e) { notify(e.message, true); }
  };

  const marked = () => {
    if (!found) return null;
    if (!found.length) return <span className="mut">감지된 위험 단어가 없습니다.</span>;
    const heard = found.map(m => m.heard);
    const out = []; let rest = text;
    heard.forEach((h, i) => {
      const idx = rest.indexOf(h);
      if (idx >= 0) { out.push(rest.slice(0, idx)); out.push(<mark key={i}>{h}</mark>); rest = rest.slice(idx + h.length); }
    });
    out.push(rest);
    return <>{out}<div className="mut" style={{marginTop: 6}}>감지: {found.map(m => `${m.word}(${SEV[m.severity]})`).join(', ')}</div></>;
  };

  return (
    <div className="page"><div className="page-in">
      <div>
        <h1>음향 단어 관리</h1>
        <p className="lead">영상 속 말소리에서 이 단어가 들리면 음향 경보로 판단합니다. 바꾼 내용은 바로 위험도 계산에 반영됩니다.</p>
      </div>
      <div className="two">
        <div className="card">
          <h3>감지 단어 <span className="mut num" style={{fontWeight: 400}}>{keywords.length}개</span>
            <span style={{marginLeft: 'auto'}}><button className="btn sm" onClick={() => act(() => api('/keywords/defaults', {method: 'POST'}))}>기본 단어 복원</button></span></h3>
          <div className="form-row" style={{marginBottom: 14}}>
            <input className="input" placeholder="새 단어" aria-label="새 단어" value={d.word} onChange={e => setD({...d, word: e.target.value})}
              onKeyDown={e => e.key === 'Enter' && d.word.trim() && add()} style={{width: 140}} />
            <select className="select" aria-label="분류" value={d.category} onChange={e => setD({...d, category: e.target.value})}>
              <option value="fire">화재</option><option value="urgent">위급·비명</option></select>
            <select className="select" aria-label="위험도" value={d.severity} onChange={e => setD({...d, severity: e.target.value})}>
              <option value="caution">주의</option><option value="warning">경고</option></select>
            <input className="input" placeholder="비슷한 발음 (쉼표로 구분)" aria-label="비슷한 발음" value={d.aliases}
              onChange={e => setD({...d, aliases: e.target.value})} style={{flex: 1, minWidth: 160}} />
            <button className="btn primary" disabled={!d.word.trim()} onClick={add}>추가</button>
          </div>
          <table className="kw-table">
            <thead><tr><th>단어</th><th>분류</th><th>위험도</th><th>비슷한 발음</th><th /></tr></thead>
            <tbody>
              {keywords.map(k => <Row key={k.id + k.word + k.aliases.join()} k={k}
                onSave={(old, v) => act(() => api('/keywords/' + old.id, send('PATCH', v)))}
                onDelete={old => act(() => api('/keywords/' + old.id, {method: 'DELETE'}))} />)}
            </tbody>
          </table>
        </div>
        <div className="card">
          <h3>문장으로 감지 확인</h3>
          <p className="mut" style={{margin: '0 0 10px'}}>문장을 넣으면 위 단어와 비슷한 발음까지 포함해 어떤 단어가 잡히는지 보여 줍니다.</p>
          <textarea className="input" rows="3" style={{width: '100%', resize: 'vertical'}} aria-label="확인할 문장" value={text}
            onChange={e => { setText(e.target.value); setFound(null); }} />
          <div style={{marginTop: 8}}><button className="btn primary" onClick={test}>감지 확인</button></div>
          <div className="testout" aria-live="polite">{marked() || <span className="mut">결과가 여기에 표시됩니다.</span>}</div>
        </div>
      </div>
    </div></div>
  );
}

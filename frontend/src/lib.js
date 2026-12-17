export const LEVELS = ['normal', 'caution', 'warning', 'danger'];
export const LEVEL_KO = {normal: '정상', caution: '주의', warning: '경고', danger: '위험'};
export const PART_KO = {fire: '불꽃', smoke: '연기', audio: '음향'};
export const PARTS = ['fire', 'smoke', 'audio'];
export const ISSUE_KO = {disconnected: '연결 끊김', frozen: '영상 멈춤', blocked: '화면 가림', no_audio: '마이크 무음'};
export const STATUS_KO = {unconfirmed: '미확인', confirmed: '확인됨', false_positive: '오탐'};
export const STAGE_KO = {queued: '대기 중', vision: '불꽃·연기 분석 중', fire: '불꽃 분석 중', smoke: '연기 분석 중', audio: '음향 분석 중', fusion: '위험도 계산 중'};

export const levelRank = l => Math.max(0, LEVELS.indexOf(l));
export const maxLevel = list => list.reduce((a, b) => (levelRank(b) > levelRank(a) ? b : a), 'normal');

export function clock(sec) {
  const s = Math.max(0, Math.floor(sec || 0));
  return `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`;
}

export function ago(iso) {
  if (!iso) return '기록 없음';
  const d = (Date.now() - new Date(iso).getTime()) / 1000;
  if (d < 10) return '방금';
  if (d < 60) return `${Math.floor(d)}초 전`;
  if (d < 3600) return `${Math.floor(d / 60)}분 전`;
  if (d < 86400) return `${Math.floor(d / 3600)}시간 전`;
  return `${Math.floor(d / 86400)}일 전`;
}

export function stamp(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  const p = n => String(n).padStart(2, '0');
  return `${p(d.getMonth() + 1)}.${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

/** Timeline sample covering time t (samples are evenly spaced). */
export function sampleAt(state, t) {
  const tl = state && state.timeline;
  if (!tl || !tl.length) return null;
  let lo = 0, hi = tl.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (tl[mid].t <= t + 1e-6) lo = mid; else hi = mid - 1;
  }
  return tl[lo];
}

export const durationOf = state =>
  (state && state.meta && state.meta.duration) ||
  (state && state.timeline.length ? state.timeline[state.timeline.length - 1].t + state.interval : 0);

export const pct = (v, d = 0) => `${(v * 100).toFixed(d)}%`;

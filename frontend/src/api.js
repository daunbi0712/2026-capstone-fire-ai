import {useEffect, useRef} from 'react';

export async function api(path, options = {}) {
  const res = await fetch('/api' + path, options);
  if (!res.ok) {
    let msg = '';
    try { msg = (await res.json()).detail; } catch { /* not json */ }
    throw new Error(msg || `요청 실패 (${res.status})`);
  }
  return res.status === 204 ? null : res.json();
}

export const send = (method, body) => ({
  method,
  headers: {'Content-Type': 'application/json'},
  body: JSON.stringify(body),
});

/** Server push: calls onMessage for every WebSocket message and reconnects when it drops. */
export function useLive(onMessage) {
  const handler = useRef(onMessage);
  handler.current = onMessage;
  useEffect(() => {
    let ws, timer, closed = false;
    const connect = () => {
      const proto = location.protocol === 'https:' ? 'wss' : 'ws';
      ws = new WebSocket(`${proto}://${location.host}/ws`);
      ws.onmessage = e => { try { handler.current(JSON.parse(e.data)); } catch { /* ignore */ } };
      ws.onclose = () => { if (!closed) timer = setTimeout(connect, 2000); };
    };
    connect();
    return () => { closed = true; clearTimeout(timer); ws && ws.close(); };
  }, []);
}

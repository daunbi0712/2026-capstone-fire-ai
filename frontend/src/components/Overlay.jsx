import React from 'react';

/** Flame boxes + smoke regions of one timeline sample, drawn over a video frame. */
export default function Overlay({cur}) {
  if (!cur) return null;
  return (
    <>
      <svg className="ov" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
        {cur.smoke.regions.map((r, i) => (
          <polygon key={'s' + i} points={r.polygon.map(p => `${p.x * 100},${p.y * 100}`).join(' ')}
            fill="var(--smoke)" fillOpacity={r.pending ? 0.08 : 0.3} stroke="var(--smoke)"
            strokeWidth="2" strokeDasharray={r.pending ? '6 5' : undefined} vectorEffect="non-scaling-stroke" />
        ))}
        {cur.fire.boxes.map((b, i) => (
          <rect key={'f' + i} x={b.x * 100} y={b.y * 100} width={b.w * 100} height={b.h * 100}
            fill="none" stroke="var(--fire)" strokeWidth={b.pending ? 1.5 : 3}
            strokeDasharray={b.pending ? '6 5' : undefined} vectorEffect="non-scaling-stroke" />
        ))}
      </svg>
      {cur.fire.boxes.filter(b => !b.pending).map((b, i) => (
        <span key={i} className="chip-ov num" style={{left: `${b.x * 100}%`, top: `${b.y * 100}%`}}>불꽃 {Math.round(b.c * 100)}%</span>
      ))}
    </>
  );
}

import React from 'react';

export function Switch({checked, onChange, label}) {
  return <button type="button" role="switch" aria-checked={checked} aria-label={label}
    className="switch" onClick={() => onChange(!checked)} />;
}

export function Slider({label, hint, value, min, max, step, onChange, format}) {
  const id = React.useId();
  const show = format ? format(value) : value;
  return (
    <div className="field">
      <label htmlFor={id}>{label}{hint && <small>{hint}</small>}</label>
      <input id={id} type="range" min={min} max={max} step={step} value={value}
        onChange={e => onChange(Number(e.target.value))} />
      <span className="v num">{show}</span>
    </div>
  );
}

export function Toggle({label, hint, checked, onChange}) {
  return (
    <div className="field sw">
      <span>{label}{hint && <small>{hint}</small>}</span>
      <Switch checked={checked} onChange={onChange} label={label} />
    </div>
  );
}

export function Empty({title, children}) {
  return <div className="empty"><div><b>{title}</b>{children}</div></div>;
}

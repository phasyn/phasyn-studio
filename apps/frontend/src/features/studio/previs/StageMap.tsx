import { useId } from "react";
import type { StudioPrevisBlocking as Stage, StudioPrevisBlockingKey as Beat } from "@/api/generated/contracts";
import { t } from "@/i18n";
import { STAGE_COLORS } from "./blocking";

const X = (x: number) => 192 + x * 15;
const Z = (z: number) => 132 + z * 15;
const clamp = (x: number, max: number) => Math.max(-max, Math.min(max, Math.round(x * 10) / 10));

interface Props {
  stage: Stage;
  current: Beat;
  previous?: Beat | undefined;
  active: string;
  enabled: boolean;
  onMove: (x: number, z: number) => void;
}

export function StageMap({ stage, current, previous, active, enabled, onMove }: Props) {
  const gridId = useId();
  const selected = current.marks.find(m => m.id === active);
  function move(x: number, z: number) { onMove(clamp(x, 12), clamp(z, 8)); }
  return (
    <button type="button" disabled={!enabled} aria-label={t("俯視走位圖")}
      className="block w-full cursor-crosshair overflow-hidden rounded-md border border-line bg-sunken focus-visible:ring-2 focus-visible:ring-focus"
      onClick={e => {
        if (e.detail === 0) return;
        const box = e.currentTarget.getBoundingClientRect();
        move(((e.clientX - box.left) * 384 / box.width - 192) / 15, ((e.clientY - box.top) * 264 / box.height - 132) / 15);
      }}
      onKeyDown={e => {
        if (!selected || e.ctrlKey || e.metaKey || e.altKey) return;
        const step = e.shiftKey ? 1 : 0.1;
        const x = e.key === "ArrowLeft" ? -step : e.key === "ArrowRight" ? step : 0;
        const z = e.key === "ArrowUp" ? -step : e.key === "ArrowDown" ? step : 0;
        if (x === 0 && z === 0) return;
        e.preventDefault();
        e.stopPropagation();
        move(selected.x + x, selected.z + z);
      }}>
      <svg viewBox="0 0 384 264" aria-hidden="true" className="block w-full">
        <defs>
          <pattern id={gridId} width="15" height="15" x="12" y="12" patternUnits="userSpaceOnUse">
            <path d="M0 15V0H15" stroke="currentColor" strokeOpacity=".13" fill="none" />
          </pattern>
        </defs>
        <rect width="384" height="264" fill={`url(#${gridId})`} />
        <path d="M0 132H384 M192 0V264" stroke="currentColor" strokeOpacity=".16" />
        <g transform={`translate(192 132) rotate(${String(-current.view_deg)})`}>
          <path d="M0 95L-94 -58H94Z" fill="#7198fc" fillOpacity=".07" />
          <path d="M-94 -58L0 95L94 -58" stroke="#779dff" strokeDasharray="5 4" fill="none" />
          <path d="M-14 100H14V114H-14Z M-7 100L-12 90H12L7 100Z" fill="#98b9ff" />
        </g>
        {stage.actors.map((actor, i) => {
          const mark = current.marks.find(m => m.id === actor.id);
          if (!mark) return null;
          const old = previous?.marks.find(m => m.id === actor.id);
          const points = stage.keys.flatMap(k => k.marks.filter(m => m.id === actor.id).map(m => `${String(X(m.x))},${String(Z(m.z))}`));
          const color = STAGE_COLORS[i];
          const x = X(mark.x), z = Z(mark.z);
          return <g key={actor.id} stroke={color} fill="none">
            {points.length > 1 && <polyline points={points.join(" ")} strokeWidth="2.5" opacity=".72" />}
            {old && <g strokeDasharray="3 3">
              <line x1={X(old.x)} y1={Z(old.z)} x2={x} y2={z} />
              <circle cx={X(old.x)} cy={Z(old.z)} r="11" />
            </g>}
            <g transform={`translate(${String(x)} ${String(z)})`}>
              {actor.id === active && <circle r="14" strokeWidth="1.8" />}
              <path transform={`rotate(${String(mark.facing_deg)})`} d="M14 -4L22 0L14 4Z" fill={color} />
              <circle r="10" fill={color} />
              <text textAnchor="middle" y="4" fontWeight={700} stroke="none" fill="#121829" fontSize="13">{i + 1}</text>
            </g>
          </g>;
        })}
      </svg>
    </button>
  );
}

export interface PinOverlay {
  stage: Stage;
  beat: Beat;
  label: string;
  selected: string;
  record: (x: number, y: number) => void;
  enabled: boolean;
}

export function ScreenPins({ stage, beat, label, selected, enabled, record }: PinOverlay) {
  const percent = (n: number) => Math.max(0, clamp(n, 100));
  return <button type="button" aria-label={label} disabled={!enabled}
    className="absolute inset-0 cursor-crosshair overflow-hidden rounded-md focus-visible:ring-2 focus-visible:ring-focus"
    onKeyDown={e => {
      const at = beat.marks.find(m => m.id === selected)?.screen ?? { x: 50, y: 50 };
      const step = e.shiftKey ? 5 : 0.5;
      const x = e.key === "ArrowLeft" ? -step : e.key === "ArrowRight" ? step : 0;
      const y = e.key === "ArrowUp" ? -step : e.key === "ArrowDown" ? step : 0;
      if (x === 0 && y === 0) return;
      e.preventDefault();
      e.stopPropagation();
      record(percent(at.x + x), percent(at.y + y));
    }}
    onClick={e => {
      if (e.detail === 0) {
        if (!beat.marks.find(m => m.id === selected)?.screen) record(50, 50);
        return;
      }
      const box = e.currentTarget.getBoundingClientRect();
      record(percent((e.clientX - box.left) * 100 / box.width), percent((e.clientY - box.top) * 100 / box.height));
    }}>
    {stage.actors.map((a, i) => {
      const pin = beat.marks.find(m => m.id === a.id)?.screen;
      return !pin ? null : <span key={a.id} className="absolute flex size-6 -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full border-2 border-white font-bold text-black shadow-raised"
        style={{ left: String(pin.x) + "%", top: String(pin.y) + "%", backgroundColor: STAGE_COLORS[i] }}>{i + 1}</span>;
    })}
  </button>;
}

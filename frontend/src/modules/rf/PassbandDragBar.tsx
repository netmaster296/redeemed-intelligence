import React, { useEffect, useRef, useState } from 'react';
import { RotateCcw } from 'lucide-react';
import { DEFAULT_PASSBANDS, type DemodMode } from '../../types/rf';
import type { AudioEngine } from './AudioEngine';

export interface PassbandDragBarProps {
  demodMode: DemodMode;
  passbandLowHz: number;
  passbandHighHz: number;
  audioEngineRef: React.RefObject<AudioEngine | null>;
  isStreaming: boolean;
  onPassbandChange: (lowHz: number, highHz: number, isFinal?: boolean) => void;
}

interface BarTheme {
  desk: string;
  paper: string;
  paperAlt: string;
  headerBg: string;
  rule: string;
  ink: string;
  slate: string;
  muted: string;
  gold: string;
  brass: string;
  forest: string;
  crimson: string;
  isLight: boolean;
}

function readBarTheme(): BarTheme {
  const root = document.documentElement;
  const cs = window.getComputedStyle(root);
  const pick = (name: string, fallback: string) => cs.getPropertyValue(name).trim() || fallback;
  return {
    desk: pick('--desk', '#111317'),
    paper: pick('--paper', '#191c22'),
    paperAlt: pick('--paper-alt', '#21252e'),
    headerBg: pick('--header-bg', '#0c0e12'),
    rule: pick('--rule', '#32353d'),
    ink: pick('--ink', '#edeae1'),
    slate: pick('--slate', '#b5afa3'),
    muted: pick('--muted', '#8f897e'),
    gold: pick('--gold', '#f2be42'),
    brass: pick('--brass', '#e0a82e'),
    forest: pick('--forest', '#5dc98a'),
    crimson: pick('--crimson', '#f06e67'),
    isLight: root.getAttribute('data-theme') === 'light',
  };
}

function hexToRgba(color: string, alpha: number): string {
  const c = color.trim();
  if (c.startsWith('#')) {
    const hex = c.slice(1);
    if (hex.length === 3) {
      return `rgba(${parseInt(hex[0] + hex[0], 16)}, ${parseInt(hex[1] + hex[1], 16)}, ${parseInt(hex[2] + hex[2], 16)}, ${alpha})`;
    }
    if (hex.length === 6) {
      return `rgba(${parseInt(hex.slice(0, 2), 16)}, ${parseInt(hex.slice(2, 4), 16)}, ${parseInt(hex.slice(4, 6), 16)}, ${alpha})`;
    }
  }
  return color;
}

const MIN_PASSBAND_WIDTH_HZ = 100;
const EDGE_HIT_PX = 8;

export function getPassbandAxisBounds(
  mode: DemodMode,
  lowHz: number,
  highHz: number,
): { minHz: number; maxHz: number; clampMin: number; clampMax: number } {
  if (mode === 'usb' || mode === 'cw') {
    const visMax = Math.max(4500, Math.min(6000, Math.ceil(highHz / 500) * 500 + 500));
    return { minHz: 0, maxHz: visMax, clampMin: 0, clampMax: 6000 };
  }
  if (mode === 'lsb') {
    const visMin = Math.min(-4500, Math.max(-6000, Math.floor(lowHz / 500) * 500 - 500));
    return { minHz: visMin, maxHz: 0, clampMin: -6000, clampMax: 0 };
  }
  return { minHz: -6000, maxHz: 6000, clampMin: -6000, clampMax: 6000 };
}

function snapHz(hz: number): number {
  return Math.round(hz / 10) * 10;
}

function formatSignedHz(hz: number): string {
  const rounded = Math.round(hz);
  return `${rounded > 0 ? '+' : ''}${rounded.toLocaleString('en-US')}`;
}

type DragKind = 'none' | 'left' | 'right' | 'body';

export const PassbandDragBar: React.FC<PassbandDragBarProps> = ({
  demodMode,
  passbandLowHz,
  passbandHighHz,
  audioEngineRef,
  isStreaming,
  onPassbandChange,
}) => {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  const [activeDrag, setActiveDrag] = useState<DragKind>('none');
  const propsRef = useRef({
    demodMode,
    passbandLowHz,
    passbandHighHz,
    isStreaming,
    onPassbandChange,
  });
  propsRef.current = {
    demodMode,
    passbandLowHz,
    passbandHighHz,
    isStreaming,
    onPassbandChange,
  };

  const uiRef = useRef({
    cssW: 480,
    cssH: 26,
    dpr: 1,
    theme: readBarTheme(),
    hoverZone: 'none' as DragKind,
    dragKind: 'none' as DragKind,
    dragStartX: 0,
    dragStartLow: passbandLowHz,
    dragStartHigh: passbandHighHz,
    latestLow: passbandLowHz,
    latestHigh: passbandHighHz,
    lastDrawMs: 0,
  });
  uiRef.current.latestLow = passbandLowHz;
  uiRef.current.latestHigh = passbandHighHz;

  useEffect(() => {
    const refreshTheme = () => {
      uiRef.current.theme = readBarTheme();
    };
    refreshTheme();
    const mo = new MutationObserver(refreshTheme);
    mo.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['data-theme', 'class', 'style'],
    });
    return () => mo.disconnect();
  }, []);

  useEffect(() => {
    const container = containerRef.current;
    const canvas = canvasRef.current;
    if (!container || !canvas) return;
    const ctx = canvas.getContext('2d', { alpha: false });
    if (!ctx) return;

    const syncSize = () => {
      const rect = container.getBoundingClientRect();
      const cssW = Math.max(160, Math.floor(rect.width));
      const cssH = Math.max(24, Math.floor(rect.height));
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      const u = uiRef.current;
      if (u.cssW !== cssW || u.cssH !== cssH || u.dpr !== dpr) {
        u.cssW = cssW;
        u.cssH = cssH;
        u.dpr = dpr;
        canvas.width = Math.round(cssW * dpr);
        canvas.height = Math.round(cssH * dpr);
        canvas.style.width = `${cssW}px`;
        canvas.style.height = `${cssH}px`;
      }
    };

    syncSize();
    const ro = new ResizeObserver(syncSize);
    ro.observe(container);

    let rafId = 0;

    const renderFrame = (nowMs: number) => {
      rafId = window.requestAnimationFrame(renderFrame);
      const u = uiRef.current;
      // 30 FPS throttle keeps CPU tiny while keeping STFT & drag silky smooth
      const minInterval = u.dragKind !== 'none' ? 16 : 33;
      if (nowMs - u.lastDrawMs < minInterval) return;
      u.lastDrawMs = nowMs;

      const p = propsRef.current;
      const t = u.theme;
      const { cssW, cssH, dpr } = u;
      const padL = 6;
      const padR = 6;
      const plotW = Math.max(1, cssW - padL - padR);
      const bounds = getPassbandAxisBounds(p.demodMode, p.passbandLowHz, p.passbandHighHz);
      const span = bounds.maxHz - bounds.minHz;
      const hzToX = (hz: number) => padL + ((hz - bounds.minHz) / span) * plotW;

      const lowX = Math.max(padL, Math.min(padL + plotW, hzToX(p.passbandLowHz)));
      const highX = Math.max(padL, Math.min(padL + plotW, hzToX(p.passbandHighHz)));
      const pbLeft = Math.min(lowX, highX);
      const pbRight = Math.max(lowX, highX);
      const pbW = Math.max(4, pbRight - pbLeft);

      ctx.save();
      ctx.scale(dpr, dpr);

      // Background interior
      ctx.fillStyle = t.isLight ? t.paperAlt : t.headerBg;
      ctx.fillRect(0, 0, cssW, cssH);

      // Tick grid every 1 kHz (or 500 Hz for narrow SSB axis)
      const stepHz = span <= 5000 ? 500 : 1000;
      const firstTick = Math.ceil(bounds.minHz / stepHz) * stepHz;
      ctx.font = '8px "JetBrains Mono", ui-monospace, monospace';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'bottom';

      for (let hz = firstTick; hz <= bounds.maxHz; hz += stepHz) {
        const x = Math.round(hzToX(hz)) + 0.5;
        if (x < padL || x > padL + plotW) continue;
        const isZero = hz === 0;
        ctx.strokeStyle = isZero ? hexToRgba(t.crimson, 0.55) : hexToRgba(t.rule, 0.45);
        ctx.lineWidth = isZero ? 1.2 : 1;
        ctx.beginPath();
        ctx.moveTo(x, 0);
        ctx.lineTo(x, cssH);
        ctx.stroke();

        const isMajor = span <= 5000 ? hz % 1000 === 0 : hz % 2000 === 0;
        if (isMajor && x > padL + 16 && x < padL + plotW - 16) {
          ctx.fillStyle = isZero ? t.crimson : hexToRgba(t.muted, 0.85);
          const lbl = hz === 0 ? '0' : `${hz > 0 ? '+' : ''}${hz / 1000}k`;
          ctx.fillText(lbl, x, cssH - 1);
        }
      }

      // Live Web Audio AnalyserNode STFT micro-spectrum behind the draggable filter box
      const spectrum = audioEngineRef.current?.getAudioSpectrum();
      if (spectrum && spectrum.binsDb.length > 4) {
        const { binsDb, sampleRate } = spectrum;
        const nyquist = sampleRate / 2;
        const nBins = binsDb.length;
        const minDb = -98;
        const maxDb = -18;
        const invDb = 1 / (maxDb - minDb);

        const barCount = Math.min(Math.floor(plotW / 2), 180);
        const barW = plotW / barCount;

        for (let b = 0; b < barCount; b++) {
          const bx = padL + b * barW;
          const centerHz = bounds.minHz + ((b + 0.5) / barCount) * span;
          const audioHz = Math.abs(centerHz);
          if (audioHz > nyquist) continue;
          const binIdx = Math.min(nBins - 1, Math.floor((audioHz / nyquist) * nBins));
          const db = binsDb[binIdx];
          if (!Number.isFinite(db)) continue;
          const norm = Math.max(0, Math.min(1, (db - minDb) * invDb));
          if (norm <= 0.02) continue;

          const barH = Math.max(1.5, norm * (cssH - 4));
          const inPassband = centerHz >= p.passbandLowHz && centerHz <= p.passbandHighHz;
          ctx.fillStyle = inPassband
            ? norm > 0.68
              ? hexToRgba(t.gold, 0.88)
              : hexToRgba(t.forest, 0.72)
            : hexToRgba(t.muted, 0.34);
          ctx.fillRect(bx, cssH - barH, Math.max(1, barW - 0.5), barH);
        }
      }

      // Draggable Gold Passband Filter Box
      const bodyHot = u.hoverZone === 'body' || u.dragKind === 'body';
      const leftHot = u.hoverZone === 'left' || u.dragKind === 'left';
      const rightHot = u.hoverZone === 'right' || u.dragKind === 'right';

      ctx.fillStyle = hexToRgba(t.gold, bodyHot ? 0.28 : 0.17);
      ctx.fillRect(pbLeft, 1, pbW, cssH - 2);

      // Top & bottom filter skirt caps
      ctx.strokeStyle = hexToRgba(t.gold, bodyHot || leftHot || rightHot ? 0.95 : 0.68);
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(pbLeft, 1.5);
      ctx.lineTo(pbRight, 1.5);
      ctx.moveTo(pbLeft, cssH - 1.5);
      ctx.lineTo(pbRight, cssH - 1.5);
      ctx.stroke();

      // Left Skirt Drag Handle
      const lx = Math.round(pbLeft) + 0.5;
      ctx.strokeStyle = leftHot ? t.ink : t.gold;
      ctx.lineWidth = leftHot ? 2.2 : 1.5;
      ctx.beginPath();
      ctx.moveTo(lx, 0);
      ctx.lineTo(lx, cssH);
      ctx.stroke();
      ctx.fillStyle = leftHot ? t.ink : t.gold;
      ctx.fillRect(pbLeft - 2.5, Math.floor(cssH / 2) - 5, 5, 10);

      // Right Skirt Drag Handle
      const rx = Math.round(pbRight) + 0.5;
      ctx.strokeStyle = rightHot ? t.ink : t.gold;
      ctx.lineWidth = rightHot ? 2.2 : 1.5;
      ctx.beginPath();
      ctx.moveTo(rx, 0);
      ctx.lineTo(rx, cssH);
      ctx.stroke();
      ctx.fillStyle = rightHot ? t.ink : t.gold;
      ctx.fillRect(pbRight - 2.5, Math.floor(cssH / 2) - 5, 5, 10);

      // Carrier 0 Hz marker needle if inside axis
      if (bounds.minHz < 0 && bounds.maxHz > 0) {
        const zx = Math.round(hzToX(0)) + 0.5;
        ctx.strokeStyle = t.crimson;
        ctx.lineWidth = 1.25;
        ctx.beginPath();
        ctx.moveTo(zx, 0);
        ctx.lineTo(zx, cssH);
        ctx.stroke();
      }

      ctx.restore();
    };

    rafId = window.requestAnimationFrame(renderFrame);
    return () => {
      window.cancelAnimationFrame(rafId);
      ro.disconnect();
    };
  }, [audioEngineRef]);

  const computeHitZone = (localX: number): DragKind => {
    const p = propsRef.current;
    const u = uiRef.current;
    const padL = 6;
    const plotW = Math.max(1, u.cssW - 12);
    const bounds = getPassbandAxisBounds(p.demodMode, p.passbandLowHz, p.passbandHighHz);
    const span = bounds.maxHz - bounds.minHz;
    const lowX = padL + ((p.passbandLowHz - bounds.minHz) / span) * plotW;
    const highX = padL + ((p.passbandHighHz - bounds.minHz) / span) * plotW;
    const dLow = Math.abs(localX - lowX);
    const dHigh = Math.abs(localX - highX);
    const tol = Math.min(EDGE_HIT_PX, Math.max(5, Math.abs(highX - lowX) * 0.35));

    if (dLow <= tol && dLow <= dHigh) return 'left';
    if (dHigh <= tol) return 'right';
    if (localX >= Math.min(lowX, highX) && localX <= Math.max(lowX, highX)) return 'body';
    return 'none';
  };

  const applyCursorForZone = (zone: DragKind, dragging: boolean) => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    if (zone === 'left' || zone === 'right') {
      canvas.style.cursor = 'ew-resize';
    } else if (zone === 'body') {
      canvas.style.cursor = dragging ? 'grabbing' : 'grab';
    } else {
      canvas.style.cursor = 'ew-resize';
    }
  };

  const handlePointerDown = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (e.button !== 0) return;
    const canvas = canvasRef.current;
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    const lx = e.clientX - rect.left;
    const p = propsRef.current;
    const u = uiRef.current;

    let kind = computeHitZone(lx);
    if (kind === 'none') {
      // Clicking outside jumps the nearest skirt edge straight to the pointer and drags it
      const padL = 6;
      const plotW = Math.max(1, u.cssW - 12);
      const bounds = getPassbandAxisBounds(p.demodMode, p.passbandLowHz, p.passbandHighHz);
      const clickedHz = bounds.minHz + ((lx - padL) / plotW) * (bounds.maxHz - bounds.minHz);
      kind =
        Math.abs(clickedHz - p.passbandLowHz) <= Math.abs(clickedHz - p.passbandHighHz)
          ? 'left'
          : 'right';
      if (kind === 'left') {
        const nextLow = snapHz(
          Math.max(
            bounds.clampMin,
            Math.min(p.passbandHighHz - MIN_PASSBAND_WIDTH_HZ, clickedHz),
          ),
        );
        u.latestLow = nextLow;
        u.latestHigh = p.passbandHighHz;
        p.onPassbandChange(nextLow, p.passbandHighHz, false);
      } else {
        const nextHigh = snapHz(
          Math.min(
            bounds.clampMax,
            Math.max(p.passbandLowHz + MIN_PASSBAND_WIDTH_HZ, clickedHz),
          ),
        );
        u.latestLow = p.passbandLowHz;
        u.latestHigh = nextHigh;
        p.onPassbandChange(p.passbandLowHz, nextHigh, false);
      }
    }

    u.dragKind = kind;
    u.dragStartX = lx;
    u.dragStartLow = u.latestLow;
    u.dragStartHigh = u.latestHigh;
    setActiveDrag(kind);
    applyCursorForZone(kind, true);
    canvas.setPointerCapture(e.pointerId);
  };

  const handlePointerMove = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    const lx = e.clientX - rect.left;
    const p = propsRef.current;
    const u = uiRef.current;

    if (u.dragKind === 'none') {
      const zone = computeHitZone(lx);
      u.hoverZone = zone;
      applyCursorForZone(zone, false);
      return;
    }

    const padL = 6;
    const plotW = Math.max(1, u.cssW - 12);
    const bounds = getPassbandAxisBounds(p.demodMode, u.dragStartLow, u.dragStartHigh);
    const span = bounds.maxHz - bounds.minHz;
    const deltaHz = ((lx - u.dragStartX) / plotW) * span;

    let nextLow = u.dragStartLow;
    let nextHigh = u.dragStartHigh;

    if (u.dragKind === 'left') {
      nextLow = snapHz(
        Math.max(
          bounds.clampMin,
          Math.min(u.dragStartHigh - MIN_PASSBAND_WIDTH_HZ, u.dragStartLow + deltaHz),
        ),
      );
    } else if (u.dragKind === 'right') {
      nextHigh = snapHz(
        Math.min(
          bounds.clampMax,
          Math.max(u.dragStartLow + MIN_PASSBAND_WIDTH_HZ, u.dragStartHigh + deltaHz),
        ),
      );
    } else if (u.dragKind === 'body') {
      const width = u.dragStartHigh - u.dragStartLow;
      let shiftedLow = snapHz(u.dragStartLow + deltaHz);
      if (shiftedLow < bounds.clampMin) shiftedLow = bounds.clampMin;
      if (shiftedLow + width > bounds.clampMax) shiftedLow = bounds.clampMax - width;
      nextLow = shiftedLow;
      nextHigh = shiftedLow + width;
    }

    u.latestLow = nextLow;
    u.latestHigh = nextHigh;
    p.onPassbandChange(nextLow, nextHigh, false);
  };

  const handlePointerUp = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const canvas = canvasRef.current;
    const u = uiRef.current;
    if (u.dragKind === 'none') return;
    u.dragKind = 'none';
    setActiveDrag('none');
    applyCursorForZone(u.hoverZone, false);
    if (canvas && canvas.hasPointerCapture(e.pointerId)) {
      canvas.releasePointerCapture(e.pointerId);
    }
    propsRef.current.onPassbandChange(u.latestLow, u.latestHigh, true);
  };

  const handlePointerLeave = () => {
    if (uiRef.current.dragKind === 'none') {
      uiRef.current.hoverZone = 'none';
    }
  };

  const handleReset = () => {
    const def = DEFAULT_PASSBANDS[demodMode];
    onPassbandChange(def.low, def.high, true);
  };

  const bwHz = Math.abs(passbandHighHz - passbandLowHz);
  const bwLabel = bwHz >= 1000 ? `${(bwHz / 1000).toFixed(2)} kHz` : `${bwHz} Hz`;

  return (
    <div
      data-testid="passband-drag-bar"
      className="flex items-center gap-2 px-2 py-0.5 border-b border-rule bg-paper-alt/80 text-[10px] font-mono-num shrink-0 select-none"
    >
      <div className="flex items-center gap-1.5 shrink-0">
        <span
          className={`w-1.5 h-1.5 rounded-full ${
            activeDrag !== 'none'
              ? 'bg-gold animate-ping'
              : isStreaming
                ? 'bg-forest'
                : 'bg-muted/60'
          }`}
        />
        <span className="text-[9px] uppercase tracking-wider text-muted font-semibold">
          Passband
        </span>
      </div>

      {/* Interactive Audio STFT + Draggable Filter Skirts Canvas */}
      <div
        ref={containerRef}
        className="relative flex-1 min-w-[180px] h-[26px] rounded border border-rule overflow-hidden bg-desk"
        title="Drag left/right gold filter skirts to widen/narrow bandwidth, drag center box to shift passband, double-click to reset"
      >
        <canvas
          ref={canvasRef}
          aria-label="Interactive audio passband filter drag bar"
          onPointerDown={handlePointerDown}
          onPointerMove={handlePointerMove}
          onPointerUp={handlePointerUp}
          onPointerCancel={handlePointerUp}
          onPointerLeave={handlePointerLeave}
          onDoubleClick={handleReset}
          className="block w-full h-full touch-none"
        />
      </div>

      {/* Live Passband Skirts & Bandwidth Readout */}
      <div
        data-testid="passband-readout"
        className={`flex items-center gap-1.5 shrink-0 px-1.5 py-0.5 rounded border transition-colors ${
          activeDrag !== 'none'
            ? 'border-gold bg-desk text-gold font-semibold'
            : 'border-rule bg-desk text-ink-2'
        }`}
      >
        <span className="text-muted">LO</span>
        <span>{formatSignedHz(passbandLowHz)}</span>
        <span className="text-rule">|</span>
        <span className="text-muted">HI</span>
        <span>{formatSignedHz(passbandHighHz)}</span>
        <span className="text-rule">|</span>
        <span className="text-gold font-semibold">BW {bwLabel}</span>
      </div>

      <button
        type="button"
        onClick={handleReset}
        className="p-0.5 rounded border border-rule bg-desk text-muted hover:border-gold hover:text-gold shrink-0"
        title={`Reset ${demodMode.toUpperCase()} passband to default (${DEFAULT_PASSBANDS[demodMode].low}..${DEFAULT_PASSBANDS[demodMode].high} Hz)`}
      >
        <RotateCcw className="w-3 h-3" />
      </button>
    </div>
  );
};

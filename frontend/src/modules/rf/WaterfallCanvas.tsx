import React, {
  forwardRef,
  useEffect,
  useImperativeHandle,
  useRef,
} from 'react';
import type { DemodMode } from '../../types/rf';
import { type ColormapName, getColormapLut } from './colormaps';

export interface WaterfallFrameData {
  bins: Float32Array;
  startHz: number;
  spanHz: number;
  zoom: number;
  wfCal?: number;
}

export interface WaterfallMarker {
  id: string;
  freqHz: number;
  label: string;
  sublabel?: string;
  color?: string;
  onAir?: boolean;
}

export interface WaterfallCanvasProps {
  tunedFreqHz: number;
  demodMode: DemodMode;
  passbandLowHz: number;
  passbandHighHz: number;
  minDb: number;
  maxDb: number;
  colormap: ColormapName;
  showPeakHold: boolean;
  markers?: WaterfallMarker[];
  streamState: 'disconnected' | 'connecting' | 'connected' | 'error';
  isSimulated?: boolean;
  onTune: (freqHz: number, isFinal?: boolean) => void;
  onPassbandChange: (lowHz: number, highHz: number, isFinal?: boolean) => void;
  onBandSelect?: (freqHz: number, lowHz: number, highHz: number, isFinal?: boolean) => void;
  onZoomDelta: (delta: 1 | -1) => void;
  className?: string;
}

export interface WaterfallCanvasHandle {
  pushFrame: (frame: WaterfallFrameData) => void;
  resetPeakHold: () => void;
  autoLevel: () => { minDb: number; maxDb: number } | null;
  findPeakNear: (centerHz: number, halfWindowHz?: number) => { freqHz: number; dbm: number } | null;
  findStrongestPeakInView: (minHz?: number, maxHz?: number) => { freqHz: number; dbm: number } | null;
  clearWaterfall: () => void;
  exportSnapshotPng: (filename?: string) => string | null;
}

interface ThemePalette {
  desk: string;
  paper: string;
  paperAlt: string;
  headerBg: string;
  rule: string;
  ink: string;
  ink2: string;
  slate: string;
  muted: string;
  gold: string;
  brass: string;
  forest: string;
  crimson: string;
  isLight: boolean;
}

function readThemePalette(): ThemePalette {
  const root = document.documentElement;
  const cs = window.getComputedStyle(root);
  const pick = (name: string, fallback: string) => cs.getPropertyValue(name).trim() || fallback;
  const attrTheme = root.getAttribute('data-theme');
  return {
    desk: pick('--desk', '#111317'),
    paper: pick('--paper', '#191c22'),
    paperAlt: pick('--paper-alt', '#21252e'),
    headerBg: pick('--header-bg', '#0c0e12'),
    rule: pick('--rule', '#32353d'),
    ink: pick('--ink', '#edeae1'),
    ink2: pick('--ink-2', '#d6d0c4'),
    slate: pick('--slate', '#b5afa3'),
    muted: pick('--muted', '#8f897e'),
    gold: pick('--gold', '#f2be42'),
    brass: pick('--brass', '#e0a82e'),
    forest: pick('--forest', '#5dc98a'),
    crimson: pick('--crimson', '#f06e67'),
    isLight: attrTheme === 'light',
  };
}

function hexToRgba(color: string, alpha: number): string {
  const c = color.trim();
  if (c.startsWith('#')) {
    const hex = c.slice(1);
    if (hex.length === 3) {
      const r = parseInt(hex[0] + hex[0], 16);
      const g = parseInt(hex[1] + hex[1], 16);
      const b = parseInt(hex[2] + hex[2], 16);
      return `rgba(${r}, ${g}, ${b}, ${alpha})`;
    }
    if (hex.length === 6) {
      const r = parseInt(hex.slice(0, 2), 16);
      const g = parseInt(hex.slice(2, 4), 16);
      const b = parseInt(hex.slice(4, 6), 16);
      return `rgba(${r}, ${g}, ${b}, ${alpha})`;
    }
  }
  return color;
}

const LEFT_AXIS_W = 46;
const RIGHT_BAR_W = 16;
const TOP_PAD = 16;
const RULER_H = 22;
const SPEC_RATIO = 0.36;
const MAX_HISTORY_ROWS = 480;
const DRAG_THRESHOLD_PX = 3;
const MARQUEE_THRESHOLD_PX = 6;
const MIN_PASSBAND_HZ = 100;

type PassbandHitZone = 'none' | 'left-edge' | 'right-edge' | 'body';
type CanvasDragMode =
  | 'none'
  | 'left-edge'
  | 'right-edge'
  | 'body'
  | 'shift-bw'
  | 'marquee';

function getModePassbandLimits(mode: DemodMode): { minLimit: number; maxLimit: number } {
  if (mode === 'usb' || mode === 'cw') return { minLimit: 0, maxLimit: 6000 };
  if (mode === 'lsb') return { minLimit: -6000, maxLimit: 0 };
  return { minLimit: -6000, maxLimit: 6000 };
}

function snapPassbandHz(hz: number): number {
  return Math.round(hz / 10) * 10;
}

function formatSignedHz(hz: number): string {
  const r = Math.round(hz);
  return `${r > 0 ? '+' : ''}${r.toLocaleString('en-US')}`;
}

function formatFreqShort(hz: number, spanHz: number): string {
  if (hz >= 1e9) {
    const decimals = spanHz < 1e6 ? 4 : spanHz < 50e6 ? 3 : 2;
    return `${(hz / 1e9).toFixed(decimals)} GHz`;
  }
  if (hz >= 1e6) {
    const decimals = spanHz < 50e3 ? 4 : spanHz < 500e3 ? 3 : spanHz < 5e6 ? 2 : 1;
    return `${(hz / 1e6).toFixed(decimals)} MHz`;
  }
  if (hz >= 1e3) {
    const decimals = spanHz < 10e3 ? 2 : spanHz < 100e3 ? 1 : 0;
    return `${(hz / 1e3).toFixed(decimals)} kHz`;
  }
  return `${hz.toFixed(0)} Hz`;
}

function formatFreqExact(hz: number): string {
  if (hz >= 1e9) return `${(hz / 1e9).toFixed(6)} GHz`;
  if (hz >= 1e6) return `${(hz / 1e6).toFixed(5)} MHz (${(hz / 1e3).toFixed(2)} kHz)`;
  if (hz >= 1e3) return `${(hz / 1e3).toFixed(2)} kHz`;
  return `${hz.toFixed(1)} Hz`;
}

function pickNiceStep(rawStep: number): number {
  if (rawStep <= 0 || !Number.isFinite(rawStep)) return 1000;
  const pow = Math.pow(10, Math.floor(Math.log10(rawStep)));
  const norm = rawStep / pow;
  if (norm <= 1) return 1 * pow;
  if (norm <= 2) return 2 * pow;
  if (norm <= 2.5) return 2.5 * pow;
  if (norm <= 5) return 5 * pow;
  return 10 * pow;
}

/**
 * Sample `bins` onto `outLen` horizontal display pixels:
 * - Downsampling (nBins > outLen): peak-preserving max per pixel bucket so narrow carriers never vanish.
 * - Upsampling (outLen >= nBins): linear interpolation for smooth curves & waterfall lines.
 */
function resampleBinsToPixels(bins: Float32Array, out: Float32Array, outLen: number): void {
  const n = bins.length;
  if (n === 0 || outLen <= 0) return;

  if (n > outLen) {
    const ratio = n / outLen;
    for (let px = 0; px < outLen; px++) {
      const i0 = Math.floor(px * ratio);
      const i1 = Math.min(n, Math.max(i0 + 1, Math.ceil((px + 1) * ratio)));
      let peak = -Infinity;
      for (let i = i0; i < i1; i++) {
        const v = bins[i];
        if (v > peak) peak = v;
      }
      out[px] = peak;
    }
  } else {
    const scale = (n - 1) / Math.max(1, outLen - 1);
    for (let px = 0; px < outLen; px++) {
      const pos = px * scale;
      const i0 = Math.floor(pos);
      const i1 = Math.min(n - 1, i0 + 1);
      const f = pos - i0;
      out[px] = bins[i0] + (bins[i1] - bins[i0]) * f;
    }
  }
}

export const WaterfallCanvas = forwardRef<WaterfallCanvasHandle, WaterfallCanvasProps>(
  function WaterfallCanvas(props, ref) {
    const containerRef = useRef<HTMLDivElement | null>(null);
    const canvasRef = useRef<HTMLCanvasElement | null>(null);

    const propsRef = useRef(props);
    propsRef.current = props;

    const stateRef = useRef({
      cssW: 800,
      cssH: 320,
      dpr: 1,
      dirty: true,
      hasData: false,
      theme: readThemePalette(),
      startHz: 0,
      spanHz: 30_000_000,
      zoom: 0,
      nBins: 0,
      liveBins: new Float32Array(0),
      peakBins: new Float32Array(0),
      floorBins: new Float32Array(0),
      pxLive: new Float32Array(0),
      pxPeak: new Float32Array(0),
      pxFloor: new Float32Array(0),
      wfCanvas: null as HTMLCanvasElement | null,
      wfCtx: null as CanvasRenderingContext2D | null,
      wfRowImg: null as ImageData | null,
      wfWidth: 0,
      wfHeight: 0,
      wfWriteRow: 0,
      historyRows: [] as (Float32Array | null)[],
      historyHead: 0,
      historyCount: 0,
      hoverX: -1,
      hoverY: -1,
      isHovering: false,
      hoverZone: 'none' as PassbandHitZone,
      dragMode: 'none' as CanvasDragMode,
      dragMoved: false,
      marqueeActive: false,
      marqueeCurrentX: 0,
      marqueeFreqLeft: 0,
      marqueeFreqRight: 0,
      marqueeClippedMaxHz: 0,
      dragStartX: 0,
      dragStartY: 0,
      dragStartFreqHz: props.tunedFreqHz,
      dragStartLowHz: props.passbandLowHz,
      dragStartHighHz: props.passbandHighHz,
      dragStartClickHz: props.tunedFreqHz,
      dragLatestFreqHz: props.tunedFreqHz,
      dragLatestLowHz: props.passbandLowHz,
      dragLatestHighHz: props.passbandHighHz,
      renderedMarkers: [] as { marker: WaterfallMarker; x: number; y: number; w: number; h: number }[],
      lastMinDb: props.minDb,
      lastMaxDb: props.maxDb,
      lastColormap: props.colormap,
      frameCount: 0,
    });

    const writeScanlineToOffscreen = (
      bins: Float32Array,
      rowIndex: number,
      minDb: number,
      maxDb: number,
      lut: Uint8ClampedArray,
    ) => {
      const s = stateRef.current;
      if (!s.wfCtx || !s.wfRowImg || s.wfWidth <= 0) return;

      if (s.pxLive.length !== s.wfWidth) {
        s.pxLive = new Float32Array(s.wfWidth);
      }
      resampleBinsToPixels(bins, s.pxLive, s.wfWidth);

      const data = s.wfRowImg.data;
      const invRange = 255 / Math.max(1, maxDb - minDb);
      const pxBuf = s.pxLive;
      const w = s.wfWidth;

      for (let x = 0; x < w; x++) {
        let idx = Math.round((pxBuf[x] - minDb) * invRange);
        if (idx < 0) idx = 0;
        else if (idx > 255) idx = 255;
        const lutOff = idx * 4;
        const pxOff = x * 4;
        data[pxOff] = lut[lutOff];
        data[pxOff + 1] = lut[lutOff + 1];
        data[pxOff + 2] = lut[lutOff + 2];
        data[pxOff + 3] = 255;
      }

      s.wfCtx.putImageData(s.wfRowImg, 0, rowIndex);
    };

    const recolorAllWaterfallHistory = () => {
      const s = stateRef.current;
      if (!s.wfCtx || !s.wfRowImg || s.wfWidth <= 0 || s.wfHeight <= 0) return;

      const { minDb, maxDb, colormap } = propsRef.current;
      const lut = getColormapLut(colormap);

      s.wfCtx.fillStyle = s.theme.headerBg;
      s.wfCtx.fillRect(0, 0, s.wfWidth, s.wfHeight);

      const count = Math.min(s.historyCount, s.wfHeight, s.historyRows.length);
      for (let age = 0; age < count; age++) {
        const histIdx =
          (s.historyHead - 1 - age + s.historyRows.length) % s.historyRows.length;
        const rowBins = s.historyRows[histIdx];
        if (!rowBins) continue;
        const targetRow = (s.wfWriteRow + age) % s.wfHeight;
        writeScanlineToOffscreen(rowBins, targetRow, minDb, maxDb, lut);
      }
      s.dirty = true;
    };

    const clearOffscreenWaterfall = () => {
      const s = stateRef.current;
      if (s.wfCtx && s.wfWidth > 0 && s.wfHeight > 0) {
        s.wfCtx.fillStyle = s.theme.headerBg;
        s.wfCtx.fillRect(0, 0, s.wfWidth, s.wfHeight);
      }
      s.wfWriteRow = 0;
      s.historyHead = 0;
      s.historyCount = 0;
      s.historyRows.fill(null);
      s.dirty = true;
    };

    const ensureOffscreenDimensions = (plotW: number, wfH: number) => {
      const s = stateRef.current;
      const targetW = Math.max(1, Math.floor(plotW));
      const targetH = Math.max(1, Math.floor(wfH));

      if (s.wfCanvas && s.wfWidth === targetW && s.wfHeight === targetH) {
        return;
      }

      if (!s.wfCanvas) {
        s.wfCanvas = document.createElement('canvas');
      }
      s.wfCanvas.width = targetW;
      s.wfCanvas.height = targetH;
      s.wfCtx = s.wfCanvas.getContext('2d', { alpha: false });
      s.wfWidth = targetW;
      s.wfHeight = targetH;
      s.wfRowImg = s.wfCtx ? s.wfCtx.createImageData(targetW, 1) : null;
      s.pxLive = new Float32Array(targetW);
      s.pxPeak = new Float32Array(targetW);
      s.pxFloor = new Float32Array(targetW);
      s.wfWriteRow = 0;

      if (s.historyRows.length === 0) {
        s.historyRows = new Array(MAX_HISTORY_ROWS).fill(null);
      }

      if (s.historyCount > 0) {
        recolorAllWaterfallHistory();
      } else if (s.wfCtx) {
        s.wfCtx.fillStyle = s.theme.headerBg;
        s.wfCtx.fillRect(0, 0, targetW, targetH);
      }
    };

    useImperativeHandle(ref, () => ({
      pushFrame(frame: WaterfallFrameData) {
        const s = stateRef.current;
        const n = frame.bins.length;
        if (n === 0 || frame.spanHz <= 0) return;

        const windowChanged =
          !s.hasData ||
          s.nBins !== n ||
          Math.abs(frame.startHz - s.startHz) > frame.spanHz * 0.005 ||
          Math.abs(frame.spanHz - s.spanHz) > Math.max(1, s.spanHz) * 0.005;

        s.startHz = frame.startHz;
        s.spanHz = frame.spanHz;
        s.zoom = frame.zoom;

        if (s.nBins !== n) {
          s.nBins = n;
          s.liveBins = new Float32Array(n);
          s.peakBins = new Float32Array(n);
          s.floorBins = new Float32Array(n);
          s.liveBins.set(frame.bins);
          s.peakBins.set(frame.bins);
          s.floorBins.set(frame.bins);
        } else {
          s.liveBins.set(frame.bins);
          if (windowChanged) {
            s.peakBins.set(frame.bins);
            s.floorBins.set(frame.bins);
          } else {
            for (let i = 0; i < n; i++) {
              const v = frame.bins[i];
              if (v > s.peakBins[i]) {
                s.peakBins[i] = v;
              }
              const prevFloor = s.floorBins[i];
              const alpha = v < prevFloor ? 0.14 : 0.025;
              s.floorBins[i] = prevFloor + (v - prevFloor) * alpha;
            }
          }
        }

        if (windowChanged && s.hasData) {
          clearOffscreenWaterfall();
        }

        s.hasData = true;
        s.frameCount += 1;

        const plotW = Math.max(1, s.cssW - LEFT_AXIS_W - RIGHT_BAR_W);
        const usableH = Math.max(40, s.cssH - TOP_PAD - RULER_H);
        const specH = Math.max(48, Math.floor(usableH * SPEC_RATIO));
        const wfH = Math.max(32, usableH - specH);
        ensureOffscreenDimensions(plotW, wfH);

        if (s.historyRows.length === 0) {
          s.historyRows = new Array(MAX_HISTORY_ROWS).fill(null);
        }
        let slot = s.historyRows[s.historyHead];
        if (!slot || slot.length !== n) {
          slot = new Float32Array(n);
          s.historyRows[s.historyHead] = slot;
        }
        slot.set(frame.bins);
        s.historyHead = (s.historyHead + 1) % s.historyRows.length;
        if (s.historyCount < s.historyRows.length) {
          s.historyCount += 1;
        }

        if (s.wfHeight > 0) {
          s.wfWriteRow = (s.wfWriteRow - 1 + s.wfHeight) % s.wfHeight;
          const { minDb, maxDb, colormap } = propsRef.current;
          const lut = getColormapLut(colormap);
          writeScanlineToOffscreen(s.liveBins, s.wfWriteRow, minDb, maxDb, lut);
        }

        s.dirty = true;
      },

      resetPeakHold() {
        const s = stateRef.current;
        if (s.hasData && s.liveBins.length > 0) {
          s.peakBins.set(s.liveBins);
          s.dirty = true;
        }
      },

      autoLevel() {
        const s = stateRef.current;
        if (!s.hasData || s.liveBins.length < 16) return null;
        const sorted = Float32Array.from(s.liveBins).sort();
        const p10 = sorted[Math.floor(sorted.length * 0.1)];
        const p98 = sorted[Math.floor(sorted.length * 0.98)];
        const minDb = Math.max(-145, Math.min(-25, Math.floor(p10 - 6)));
        const maxDb = Math.max(minDb + 20, Math.min(10, Math.ceil(p98 + 14)));
        return { minDb, maxDb };
      },

      findPeakNear(centerHz: number, halfWindowHz = 4000) {
        const s = stateRef.current;
        if (!s.hasData || s.liveBins.length < 8 || s.spanHz <= 0) return null;
        const n = s.liveBins.length;
        const minHz = Math.max(s.startHz, centerHz - halfWindowHz);
        const maxHz = Math.min(s.startHz + s.spanHz, centerHz + halfWindowHz);
        if (maxHz <= minHz) return null;

        const iMin = Math.max(0, Math.floor(((minHz - s.startHz) / s.spanHz) * n));
        const iMax = Math.min(n - 1, Math.ceil(((maxHz - s.startHz) / s.spanHz) * n));
        if (iMax < iMin) return null;

        let bestIdx = iMin;
        let bestVal = -Infinity;
        for (let i = iMin; i <= iMax; i++) {
          const v = s.liveBins[i];
          if (Number.isFinite(v) && v > bestVal) {
            bestVal = v;
            bestIdx = i;
          }
        }
        if (!Number.isFinite(bestVal)) return null;

        // Parabolic sub-bin interpolation for crisp carrier centering
        let offset = 0;
        if (bestIdx > 0 && bestIdx < n - 1) {
          const a = s.liveBins[bestIdx - 1];
          const b = s.liveBins[bestIdx];
          const c = s.liveBins[bestIdx + 1];
          const denom = a - 2 * b + c;
          if (Math.abs(denom) > 1e-6) {
            offset = Math.max(-0.5, Math.min(0.5, (0.5 * (a - c)) / denom));
          }
        }
        const rawFreq = s.startHz + ((bestIdx + 0.5 + offset) / n) * s.spanHz;
        const snapped = Math.max(3, Math.round(rawFreq / 10) * 10);
        return { freqHz: snapped, dbm: bestVal };
      },

      findStrongestPeakInView(minHz?: number, maxHz?: number) {
        const s = stateRef.current;
        if (!s.hasData || s.liveBins.length < 16 || s.spanHz <= 0) return null;
        const n = s.liveBins.length;
        const viewEnd = s.startHz + s.spanHz;
        // Skip extreme DC / rolloff edges and avoid <500 kHz VLF noise slope on full 0-30 MHz view
        const defaultMin = s.startHz < 500_000 && s.spanHz > 10_000_000
          ? 500_000
          : s.startHz + s.spanHz * 0.03;
        const defaultMax = viewEnd - s.spanHz * 0.03;
        const lo = Math.max(s.startHz, minHz ?? defaultMin);
        const hi = Math.min(viewEnd, maxHz ?? defaultMax);
        if (hi <= lo) return null;

        const iMin = Math.max(1, Math.floor(((lo - s.startHz) / s.spanHz) * n));
        const iMax = Math.min(n - 2, Math.ceil(((hi - s.startHz) / s.spanHz) * n));
        if (iMax <= iMin) return null;

        let bestIdx = iMin;
        let bestScore = -Infinity;
        let bestDb = -Infinity;
        for (let i = iMin; i <= iMax; i++) {
          const v = s.liveBins[i];
          if (!Number.isFinite(v)) continue;
          // Local neighborhood baseline prevents locking onto broad low-freq noise slopes
          const leftFloor = s.liveBins[Math.max(0, i - 6)];
          const rightFloor = s.liveBins[Math.min(n - 1, i + 6)];
          const localFloor = 0.5 * (leftFloor + rightFloor);
          const prominence = v - localFloor;
          const score = prominence * 1.4 + v * 0.35;
          if (score > bestScore) {
            bestScore = score;
            bestIdx = i;
            bestDb = v;
          }
        }
        if (!Number.isFinite(bestDb)) return null;
        const rawFreq = s.startHz + ((bestIdx + 0.5) / n) * s.spanHz;
        const snapped = Math.max(3, Math.round(rawFreq / 100) * 100);
        return { freqHz: snapped, dbm: bestDb };
      },

      clearWaterfall() {
        const s = stateRef.current;
        s.hasData = false;
        clearOffscreenWaterfall();
      },

      exportSnapshotPng(filename?: string) {
        const canvas = canvasRef.current;
        if (!canvas) return null;
        const dataUrl = canvas.toDataURL('image/png');
        if (filename) {
          const a = document.createElement('a');
          a.href = dataUrl;
          a.download = filename;
          document.body.appendChild(a);
          a.click();
          document.body.removeChild(a);
        }
        return dataUrl;
      },
    }));

    // Track theme switching dynamically via MutationObserver on :root
    useEffect(() => {
      const refreshTheme = () => {
        const s = stateRef.current;
        s.theme = readThemePalette();
        if (s.historyCount > 0) {
          recolorAllWaterfallHistory();
        } else if (s.wfCtx && s.wfWidth > 0 && s.wfHeight > 0) {
          s.wfCtx.fillStyle = s.theme.headerBg;
          s.wfCtx.fillRect(0, 0, s.wfWidth, s.wfHeight);
        }
        s.dirty = true;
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
      const s = stateRef.current;
      const needRecolor =
        s.lastMinDb !== props.minDb ||
        s.lastMaxDb !== props.maxDb ||
        s.lastColormap !== props.colormap;
      s.lastMinDb = props.minDb;
      s.lastMaxDb = props.maxDb;
      s.lastColormap = props.colormap;
      if (needRecolor && s.historyCount > 0) {
        recolorAllWaterfallHistory();
      } else {
        s.dirty = true;
      }
    }, [
      props.tunedFreqHz,
      props.passbandLowHz,
      props.passbandHighHz,
      props.minDb,
      props.maxDb,
      props.colormap,
      props.showPeakHold,
      props.markers,
      props.streamState,
      props.isSimulated,
    ]);

    useEffect(() => {
      const container = containerRef.current;
      const canvas = canvasRef.current;
      if (!container || !canvas) return;

      const ctx = canvas.getContext('2d', { alpha: false });
      if (!ctx) return;

      const syncCanvasSize = () => {
        const rect = container.getBoundingClientRect();
        const cssW = Math.max(240, Math.floor(rect.width));
        const cssH = Math.max(110, Math.floor(rect.height));
        const dpr = Math.min(2, window.devicePixelRatio || 1);
        const s = stateRef.current;

        if (s.cssW !== cssW || s.cssH !== cssH || s.dpr !== dpr) {
          s.cssW = cssW;
          s.cssH = cssH;
          s.dpr = dpr;
          canvas.width = Math.round(cssW * dpr);
          canvas.height = Math.round(cssH * dpr);
          canvas.style.width = `${cssW}px`;
          canvas.style.height = `${cssH}px`;

          const plotW = Math.max(1, cssW - LEFT_AXIS_W - RIGHT_BAR_W);
          const usableH = Math.max(40, cssH - TOP_PAD - RULER_H);
          const specH = Math.max(48, Math.floor(usableH * SPEC_RATIO));
          const wfH = Math.max(32, usableH - specH);
          ensureOffscreenDimensions(plotW, wfH);
          s.dirty = true;
        }
      };

      syncCanvasSize();
      const ro = new ResizeObserver(syncCanvasSize);
      ro.observe(container);

      let rafId = 0;

      const draw = () => {
        rafId = window.requestAnimationFrame(draw);
        const s = stateRef.current;
        if (!s.dirty) return;
        s.dirty = false;

        const p = propsRef.current;
        const t = s.theme;
        const { cssW, cssH, dpr } = s;

        const plotLeft = LEFT_AXIS_W;
        const plotW = Math.max(1, cssW - LEFT_AXIS_W - RIGHT_BAR_W);
        const usableH = Math.max(40, cssH - TOP_PAD - RULER_H);
        const specTop = TOP_PAD;
        const specH = Math.max(48, Math.floor(usableH * SPEC_RATIO));
        const rulerTop = specTop + specH;
        const wfTop = rulerTop + RULER_H;
        const wfH = Math.max(32, cssH - wfTop);

        ctx.save();
        ctx.scale(dpr, dpr);

        // Background using GuerrillaCite theme tokens
        ctx.fillStyle = t.desk;
        ctx.fillRect(0, 0, cssW, cssH);

        // Spectrum chart interior (adapts cleanly for light & dark themes)
        ctx.fillStyle = t.isLight ? t.paperAlt : t.headerBg;
        ctx.fillRect(plotLeft, specTop, plotW, specH);

        const fallbackSpanHz =
          p.tunedFreqHz > 60_000_000
            ? 20_000_000
            : p.tunedFreqHz > 30_000_000
              ? 62_000_000
              : 30_000_000;
        const fallbackStartHz =
          p.tunedFreqHz <= fallbackSpanHz
            ? 0
            : Math.max(0, p.tunedFreqHz - fallbackSpanHz / 2);
        const startHz = s.hasData ? s.startHz : fallbackStartHz;
        const spanHz = s.hasData ? s.spanHz : fallbackSpanHz;
        const endHz = startHz + spanHz;
        const minDb = p.minDb;
        const maxDb = Math.max(minDb + 5, p.maxDb);
        const dbSpan = maxDb - minDb;

        const freqToX = (hz: number) => plotLeft + ((hz - startHz) / spanHz) * plotW;
        const dbToY = (db: number) => {
          const norm = Math.max(0, Math.min(1, (db - minDb) / dbSpan));
          return specTop + specH - norm * specH;
        };

        // 1. Horizontal dBm grid lines + left Y-axis labels
        const dbStep = dbSpan <= 40 ? 5 : dbSpan <= 80 ? 10 : 20;
        const firstDb = Math.ceil(minDb / dbStep) * dbStep;
        ctx.font = '10px "JetBrains Mono", ui-monospace, SFMono-Regular, monospace';
        ctx.textAlign = 'right';
        ctx.textBaseline = 'middle';

        for (let db = firstDb; db <= maxDb; db += dbStep) {
          const y = Math.round(dbToY(db)) + 0.5;
          if (y < specTop + 4 || y > specTop + specH - 3) continue;
          ctx.strokeStyle = hexToRgba(t.rule, 0.55);
          ctx.lineWidth = 1;
          ctx.beginPath();
          ctx.moveTo(plotLeft, y);
          ctx.lineTo(plotLeft + plotW, y);
          ctx.stroke();

          ctx.fillStyle = t.muted;
          ctx.fillText(`${db}`, plotLeft - 6, y);
        }

        ctx.fillStyle = t.muted;
        ctx.font = '9px "JetBrains Mono", ui-monospace, monospace';
        ctx.textAlign = 'right';
        ctx.textBaseline = 'top';
        ctx.fillText('dBm', plotLeft - 6, 3);

        // 2. Vertical frequency grid lines + center frequency ruler
        const approxTicks = Math.max(3, Math.floor(plotW / 110));
        const freqStep = pickNiceStep(spanHz / approxTicks);
        const firstTick = Math.ceil(startHz / freqStep) * freqStep;

        ctx.fillStyle = t.paper;
        ctx.fillRect(0, rulerTop, cssW, RULER_H);
        ctx.strokeStyle = t.rule;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(0, rulerTop + 0.5);
        ctx.lineTo(cssW, rulerTop + 0.5);
        ctx.moveTo(0, wfTop - 0.5);
        ctx.lineTo(cssW, wfTop - 0.5);
        ctx.stroke();

        ctx.font = '10px "JetBrains Mono", ui-monospace, monospace';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';

        const minorStep = freqStep / 5;
        if (minorStep > 0) {
          const firstMinor = Math.ceil(startHz / minorStep) * minorStep;
          ctx.strokeStyle = hexToRgba(t.rule, 0.85);
          ctx.beginPath();
          for (let f = firstMinor; f <= endHz; f += minorStep) {
            const x = Math.round(freqToX(f)) + 0.5;
            if (x < plotLeft || x > plotLeft + plotW) continue;
            ctx.moveTo(x, rulerTop);
            ctx.lineTo(x, rulerTop + 4);
          }
          ctx.stroke();
        }

        for (let f = firstTick; f <= endHz; f += freqStep) {
          const x = Math.round(freqToX(f)) + 0.5;
          if (x < plotLeft + 2 || x > plotLeft + plotW - 2) continue;

          ctx.strokeStyle = hexToRgba(t.rule, 0.45);
          ctx.lineWidth = 1;
          ctx.beginPath();
          ctx.moveTo(x, specTop);
          ctx.lineTo(x, specTop + specH);
          ctx.stroke();

          ctx.strokeStyle = t.muted;
          ctx.beginPath();
          ctx.moveTo(x, rulerTop);
          ctx.lineTo(x, rulerTop + 7);
          ctx.stroke();

          if (x > plotLeft + 34 && x < plotLeft + plotW - 34) {
            ctx.fillStyle = t.slate;
            ctx.fillText(formatFreqShort(f, spanHz), x, rulerTop + 13);
          }
        }

        // 3. Waterfall blit (ring-buffered offscreen canvas)
        if (s.wfCanvas && s.wfWidth > 0 && s.wfHeight > 0) {
          const topRows = s.wfHeight - s.wfWriteRow;
          ctx.imageSmoothingEnabled = false;
          if (topRows > 0) {
            ctx.drawImage(
              s.wfCanvas,
              0,
              s.wfWriteRow,
              s.wfWidth,
              topRows,
              plotLeft,
              wfTop,
              plotW,
              (topRows / s.wfHeight) * wfH,
            );
          }
          if (s.wfWriteRow > 0) {
            ctx.drawImage(
              s.wfCanvas,
              0,
              0,
              s.wfWidth,
              s.wfWriteRow,
              plotLeft,
              wfTop + (topRows / s.wfHeight) * wfH,
              plotW,
              (s.wfWriteRow / s.wfHeight) * wfH,
            );
          }
        }

        // 4. Right-edge colorbar legend aligned to waterfall height
        const barX = plotLeft + plotW + 3;
        const barW = Math.max(6, RIGHT_BAR_W - 6);
        const lut = getColormapLut(p.colormap);
        const barGrad = ctx.createLinearGradient(0, wfTop + wfH, 0, wfTop);
        for (let k = 0; k <= 10; k++) {
          const idx = Math.round((k / 10) * 255) * 4;
          barGrad.addColorStop(k / 10, `rgb(${lut[idx]},${lut[idx + 1]},${lut[idx + 2]})`);
        }
        ctx.fillStyle = barGrad;
        ctx.fillRect(barX, wfTop + 2, barW, Math.max(10, wfH - 4));
        ctx.strokeStyle = t.rule;
        ctx.lineWidth = 1;
        ctx.strokeRect(barX + 0.5, wfTop + 2.5, barW - 1, Math.max(8, wfH - 5));

        // 5. Spectrum Traces (Noise Floor EMA, Peak Hold, Live Gold/Ivory Trace)
        if (s.hasData && s.liveBins.length > 0 && plotW > 4) {
          const sampleLen = Math.floor(plotW);
          if (s.pxLive.length !== sampleLen) {
            s.pxLive = new Float32Array(sampleLen);
            s.pxPeak = new Float32Array(sampleLen);
            s.pxFloor = new Float32Array(sampleLen);
          }

          ctx.save();
          ctx.beginPath();
          ctx.rect(plotLeft, specTop, plotW, specH);
          ctx.clip();

          // 5a. Faint noise floor EMA curve
          resampleBinsToPixels(s.floorBins, s.pxFloor, sampleLen);
          ctx.beginPath();
          for (let x = 0; x < sampleLen; x++) {
            const py = dbToY(s.pxFloor[x]);
            if (x === 0) ctx.moveTo(plotLeft + x, py);
            else ctx.lineTo(plotLeft + x, py);
          }
          ctx.strokeStyle = hexToRgba(t.muted, 0.48);
          ctx.lineWidth = 1;
          ctx.setLineDash([3, 3]);
          ctx.stroke();
          ctx.setLineDash([]);

          // 5b. Optional Peak Hold trace (burnished amber/crimson)
          if (p.showPeakHold) {
            resampleBinsToPixels(s.peakBins, s.pxPeak, sampleLen);
            ctx.beginPath();
            for (let x = 0; x < sampleLen; x++) {
              const py = dbToY(s.pxPeak[x]);
              if (x === 0) ctx.moveTo(plotLeft + x, py);
              else ctx.lineTo(plotLeft + x, py);
            }
            ctx.strokeStyle = hexToRgba(t.crimson, 0.85);
            ctx.lineWidth = 1.1;
            ctx.stroke();
          }

          // 5c. Live warm-gold trace + gradient area fill
          resampleBinsToPixels(s.liveBins, s.pxLive, sampleLen);
          const liveColor = t.gold;
          const fillGrad = ctx.createLinearGradient(0, specTop, 0, specTop + specH);
          fillGrad.addColorStop(0, hexToRgba(liveColor, 0.34));
          fillGrad.addColorStop(0.65, hexToRgba(liveColor, 0.1));
          fillGrad.addColorStop(1, hexToRgba(liveColor, 0.01));

          ctx.beginPath();
          ctx.moveTo(plotLeft, specTop + specH);
          for (let x = 0; x < sampleLen; x++) {
            ctx.lineTo(plotLeft + x, dbToY(s.pxLive[x]));
          }
          ctx.lineTo(plotLeft + sampleLen - 1, specTop + specH);
          ctx.closePath();
          ctx.fillStyle = fillGrad;
          ctx.fill();

          ctx.beginPath();
          for (let x = 0; x < sampleLen; x++) {
            const py = dbToY(s.pxLive[x]);
            if (x === 0) ctx.moveTo(plotLeft + x, py);
            else ctx.lineTo(plotLeft + x, py);
          }
          ctx.strokeStyle = liveColor;
          ctx.lineWidth = 1.35;
          ctx.stroke();

          ctx.restore();
        }

        // 6. Known EiBi / station flag markers pinned at their exact frequencies in view
        s.renderedMarkers = [];
        if (p.markers && p.markers.length > 0 && spanHz > 0) {
          const visible = p.markers
            .filter((m) => m.freqHz >= startHz && m.freqHz <= endHz)
            .sort((a, b) => a.freqHz - b.freqHz)
            .slice(0, 60);

          ctx.font = '9px "JetBrains Mono", ui-monospace, monospace';
          const rowRightEdge = [plotLeft, plotLeft];
          const laneY = [2, 16];

          for (const m of visible) {
            const mx = freqToX(m.freqHz);
            const tag = m.label.length > 14 ? `${m.label.slice(0, 13)}…` : m.label;
            const textW = ctx.measureText(tag).width;
            const pillW = Math.ceil(textW) + 10;
            const pillH = 13;
            const pillX = Math.max(
              plotLeft + 2,
              Math.min(plotLeft + plotW - pillW - 2, mx - pillW / 2),
            );

            let chosenLane = -1;
            for (let lane = 0; lane < rowRightEdge.length; lane++) {
              if (pillX >= rowRightEdge[lane] + 4) {
                chosenLane = lane;
                break;
              }
            }

            const accent = m.color ?? (m.onAir ? t.forest : t.brass);

            ctx.strokeStyle = hexToRgba(accent, 0.24);
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.moveTo(Math.round(mx) + 0.5, specTop);
            ctx.lineTo(Math.round(mx) + 0.5, specTop + specH);
            ctx.stroke();

            if (chosenLane === -1) continue;
            rowRightEdge[chosenLane] = pillX + pillW;
            const py = laneY[chosenLane];

            ctx.strokeStyle = accent;
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.moveTo(Math.round(mx) + 0.5, py + pillH);
            ctx.lineTo(Math.round(mx) + 0.5, specTop + 14);
            ctx.stroke();

            ctx.fillStyle = hexToRgba(t.paper, 0.94);
            ctx.fillRect(pillX, py, pillW, pillH);
            ctx.strokeStyle = accent;
            ctx.lineWidth = 0.85;
            ctx.strokeRect(pillX + 0.5, py + 0.5, pillW - 1, pillH - 1);

            ctx.fillStyle = accent;
            ctx.textAlign = 'left';
            ctx.textBaseline = 'middle';
            ctx.fillText(tag, pillX + 5, py + pillH / 2 + 0.5);

            s.renderedMarkers.push({ marker: m, x: pillX, y: py, w: pillW, h: pillH });
          }
        }

        // 7. VFO Passband Filter Overlay (warm gold skirt + interactive drag handles + crimson carrier)
        if (p.tunedFreqHz >= startHz - spanHz * 0.05 && p.tunedFreqHz <= endHz + spanHz * 0.05) {
          const cx = freqToX(p.tunedFreqHz);
          const lowX = freqToX(p.tunedFreqHz + p.passbandLowHz);
          const highX = freqToX(p.tunedFreqHz + p.passbandHighHz);
          const rawLeft = Math.min(lowX, highX);
          const rawRight = Math.max(lowX, highX);
          const rawPbW = rawRight - rawLeft;
          const pbLeft = Math.max(plotLeft, rawLeft);
          const pbRight = Math.min(plotLeft + plotW, rawRight);
          const pbW = Math.max(2, pbRight - pbLeft);

          const leftHot = s.hoverZone === 'left-edge' || s.dragMode === 'left-edge';
          const rightHot = s.hoverZone === 'right-edge' || s.dragMode === 'right-edge';
          const bodyHot =
            s.hoverZone === 'body' ||
            s.dragMode === 'body' ||
            s.dragMode === 'shift-bw';

          // Shaded filter passband interior
          ctx.fillStyle = hexToRgba(t.gold, bodyHot ? 0.25 : 0.16);
          ctx.fillRect(pbLeft, specTop, pbW, specH);
          ctx.fillStyle = hexToRgba(t.gold, bodyHot ? 0.18 : 0.11);
          ctx.fillRect(pbLeft, wfTop, pbW, Math.min(20, wfH));

          // Crisp horizontal cap connecting skirts at top of spectrum
          if (pbW >= 4) {
            ctx.strokeStyle = hexToRgba(t.gold, bodyHot || leftHot || rightHot ? 0.95 : 0.65);
            ctx.lineWidth = 1.25;
            ctx.beginPath();
            ctx.moveTo(pbLeft, specTop + 1);
            ctx.lineTo(pbRight, specTop + 1);
            ctx.stroke();
          }

          // Left skirt line + drag handle
          if (lowX >= plotLeft && lowX <= plotLeft + plotW) {
            const lx = Math.round(lowX) + 0.5;
            ctx.strokeStyle = leftHot ? t.ink : hexToRgba(t.gold, 0.85);
            ctx.lineWidth = leftHot ? 2.2 : 1.25;
            ctx.beginPath();
            ctx.moveTo(lx, specTop);
            ctx.lineTo(lx, specTop + specH);
            ctx.stroke();

            // Subtle continuation on top of waterfall
            ctx.strokeStyle = hexToRgba(t.gold, leftHot ? 0.85 : 0.35);
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.moveTo(lx, wfTop);
            ctx.lineTo(lx, wfTop + Math.min(24, wfH));
            ctx.stroke();

            if (rawPbW >= 20) {
              const handleH = Math.min(18, Math.max(12, Math.floor(specH * 0.22)));
              const handleY = Math.round(specTop + specH * 0.5 - handleH / 2);
              ctx.fillStyle = leftHot ? t.ink : t.gold;
              ctx.fillRect(lowX - 3, handleY, 6, handleH);
              ctx.fillStyle = t.desk;
              ctx.fillRect(lowX - 0.5, handleY + 3, 1, handleH - 6);

              // Ruler grip notch
              ctx.fillStyle = leftHot ? t.ink : t.gold;
              ctx.beginPath();
              ctx.moveTo(lowX, rulerTop);
              ctx.lineTo(lowX - 4, rulerTop - 5);
              ctx.lineTo(lowX, rulerTop - 5);
              ctx.closePath();
              ctx.fill();
            }
          }

          // Right skirt line + drag handle
          if (highX >= plotLeft && highX <= plotLeft + plotW) {
            const rx = Math.round(highX) + 0.5;
            ctx.strokeStyle = rightHot ? t.ink : hexToRgba(t.gold, 0.85);
            ctx.lineWidth = rightHot ? 2.2 : 1.25;
            ctx.beginPath();
            ctx.moveTo(rx, specTop);
            ctx.lineTo(rx, specTop + specH);
            ctx.stroke();

            ctx.strokeStyle = hexToRgba(t.gold, rightHot ? 0.85 : 0.35);
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.moveTo(rx, wfTop);
            ctx.lineTo(rx, wfTop + Math.min(24, wfH));
            ctx.stroke();

            if (rawPbW >= 20) {
              const handleH = Math.min(18, Math.max(12, Math.floor(specH * 0.22)));
              const handleY = Math.round(specTop + specH * 0.5 - handleH / 2);
              ctx.fillStyle = rightHot ? t.ink : t.gold;
              ctx.fillRect(highX - 3, handleY, 6, handleH);
              ctx.fillStyle = t.desk;
              ctx.fillRect(highX - 0.5, handleY + 3, 1, handleH - 6);

              // Ruler grip notch
              ctx.fillStyle = rightHot ? t.ink : t.gold;
              ctx.beginPath();
              ctx.moveTo(highX, rulerTop);
              ctx.lineTo(highX + 4, rulerTop - 5);
              ctx.lineTo(highX, rulerTop - 5);
              ctx.closePath();
              ctx.fill();
            }
          }

          if (cx >= plotLeft && cx <= plotLeft + plotW) {
            const snappedCx = Math.round(cx) + 0.5;
            ctx.strokeStyle = t.crimson;
            ctx.lineWidth = bodyHot ? 1.8 : 1.4;
            ctx.beginPath();
            ctx.moveTo(snappedCx, specTop);
            ctx.lineTo(snappedCx, rulerTop);
            ctx.stroke();

            ctx.strokeStyle = hexToRgba(t.crimson, 0.55);
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.moveTo(snappedCx, wfTop);
            ctx.lineTo(snappedCx, wfTop + wfH);
            ctx.stroke();

            ctx.fillStyle = t.crimson;
            ctx.beginPath();
            ctx.moveTo(cx, rulerTop + 1);
            ctx.lineTo(cx - 5, rulerTop - 6);
            ctx.lineTo(cx + 5, rulerTop - 6);
            ctx.closePath();
            ctx.fill();
          }

          // Floating Live Drag HUD Pill while dragging passband edge, Shift+BW, or VFO body
          if (
            s.dragMoved &&
            (s.dragMode === 'left-edge' ||
              s.dragMode === 'right-edge' ||
              s.dragMode === 'shift-bw' ||
              s.dragMode === 'body')
          ) {
            const bwHz = Math.abs(p.passbandHighHz - p.passbandLowHz);
            const bwText = bwHz >= 1000 ? `${(bwHz / 1000).toFixed(2)} kHz` : `${bwHz} Hz`;
            const hudText =
              s.dragMode === 'body'
                ? `VFO ${formatFreqExact(p.tunedFreqHz)}  |  BW ${bwText}`
                : `LOW ${formatSignedHz(p.passbandLowHz)} Hz  |  HIGH ${formatSignedHz(p.passbandHighHz)} Hz  |  BW ${bwText}`;

            ctx.font = 'bold 10px "JetBrains Mono", ui-monospace, monospace';
            const hudW = Math.ceil(ctx.measureText(hudText).width) + 18;
            const hudH = 22;
            const anchorX =
              s.dragMode === 'left-edge'
                ? lowX
                : s.dragMode === 'right-edge'
                  ? highX
                  : cx;
            const hudX = Math.max(
              plotLeft + 6,
              Math.min(plotLeft + plotW - hudW - 6, anchorX - hudW / 2),
            );
            const hudY = Math.max(specTop + 4, Math.min(rulerTop - hudH - 6, specTop + 8));

            ctx.fillStyle = hexToRgba(t.paper, 0.96);
            ctx.fillRect(hudX, hudY, hudW, hudH);
            ctx.strokeStyle = t.gold;
            ctx.lineWidth = 1.25;
            ctx.strokeRect(hudX + 0.5, hudY + 0.5, hudW - 1, hudH - 1);

            ctx.fillStyle = t.gold;
            ctx.textAlign = 'left';
            ctx.textBaseline = 'middle';
            ctx.fillText(hudText, hudX + 9, hudY + hudH / 2 + 0.5);
          }
        }

        // 7b. Direct Click-and-Drag Band-Select Marquee Overlay (across FFT + Waterfall)
        if (s.dragMode === 'marquee' && s.marqueeActive) {
          const mxLeft = Math.max(plotLeft, Math.min(s.dragStartX, s.marqueeCurrentX));
          const mxRight = Math.min(
            plotLeft + plotW,
            Math.max(s.dragStartX, s.marqueeCurrentX),
          );
          const mxW = Math.max(2, mxRight - mxLeft);

          // Glowing gold selection marquee spanning BOTH spectrum and waterfall
          ctx.fillStyle = hexToRgba(t.gold, 0.24);
          ctx.fillRect(mxLeft, specTop, mxW, specH);
          ctx.fillStyle = hexToRgba(t.gold, 0.16);
          ctx.fillRect(mxLeft, wfTop, mxW, wfH);

          // Ruler highlight bar
          ctx.fillStyle = hexToRgba(t.gold, 0.35);
          ctx.fillRect(mxLeft, rulerTop, mxW, RULER_H);

          // Crisp solid gold marquee rails
          const ml = Math.round(mxLeft) + 0.5;
          const mr = Math.round(mxRight) + 0.5;
          ctx.strokeStyle = t.gold;
          ctx.lineWidth = 1.6;
          ctx.beginPath();
          ctx.moveTo(ml, specTop);
          ctx.lineTo(ml, cssH);
          ctx.moveTo(mr, specTop);
          ctx.lineTo(mr, cssH);
          ctx.moveTo(mxLeft, specTop + 1);
          ctx.lineTo(mxRight, specTop + 1);
          ctx.stroke();

          // Live Marquee HUD Pill: [freqLeft – freqRight] · BW X.XX kHz (+ ceiling note if wider)
          const rawSpanHz = Math.max(0, s.marqueeFreqRight - s.marqueeFreqLeft);
          const appliedBwHz = Math.abs(p.passbandHighHz - p.passbandLowHz);
          const bwDisp =
            s.marqueeClippedMaxHz > 0
              ? `${(appliedBwHz / 1000).toFixed(2)} kHz (max ${s.marqueeClippedMaxHz / 1000} kHz demod)`
              : rawSpanHz >= 1000
                ? `${(rawSpanHz / 1000).toFixed(2)} kHz`
                : `${Math.round(rawSpanHz)} Hz`;
          const hudText = `[${formatFreqShort(s.marqueeFreqLeft, rawSpanHz || spanHz)} – ${formatFreqShort(s.marqueeFreqRight, rawSpanHz || spanHz)}] · BW ${bwDisp}`;

          ctx.font = 'bold 10px "JetBrains Mono", ui-monospace, monospace';
          const hudW = Math.ceil(ctx.measureText(hudText).width) + 18;
          const hudH = 22;
          const centerX = (mxLeft + mxRight) / 2;
          const hudX = Math.max(
            plotLeft + 6,
            Math.min(plotLeft + plotW - hudW - 6, centerX - hudW / 2),
          );
          const hudY = Math.max(specTop + 4, Math.min(rulerTop - hudH - 6, specTop + 8));

          ctx.fillStyle = hexToRgba(t.paper, 0.96);
          ctx.fillRect(hudX, hudY, hudW, hudH);
          ctx.strokeStyle = t.gold;
          ctx.lineWidth = 1.4;
          ctx.strokeRect(hudX + 0.5, hudY + 0.5, hudW - 1, hudH - 1);

          ctx.fillStyle = t.gold;
          ctx.textAlign = 'left';
          ctx.textBaseline = 'middle';
          ctx.fillText(hudText, hudX + 9, hudY + hudH / 2 + 0.5);
        }

        // 8. Hover Crosshair + HUD Readout (hidden during active passband/body/marquee drag)
        const suppressCrosshair =
          (s.dragMoved &&
            (s.dragMode === 'left-edge' ||
              s.dragMode === 'right-edge' ||
              s.dragMode === 'shift-bw' ||
              s.dragMode === 'body')) ||
          (s.dragMode === 'marquee' && s.marqueeActive);
        if (
          !suppressCrosshair &&
          s.isHovering &&
          s.hoverX >= plotLeft &&
          s.hoverX <= plotLeft + plotW &&
          s.hoverY >= specTop &&
          s.hoverY <= cssH
        ) {
          const hx = Math.round(s.hoverX) + 0.5;
          const hy = Math.round(s.hoverY) + 0.5;
          const hoverFreqHz = startHz + ((s.hoverX - plotLeft) / plotW) * spanHz;

          ctx.strokeStyle = hexToRgba(t.ink, 0.36);
          ctx.lineWidth = 1;
          ctx.setLineDash([4, 4]);
          ctx.beginPath();
          ctx.moveTo(hx, specTop);
          ctx.lineTo(hx, cssH);
          ctx.moveTo(plotLeft, hy);
          ctx.lineTo(plotLeft + plotW, hy);
          ctx.stroke();
          ctx.setLineDash([]);

          let liveBinDb: number | null = null;
          if (s.hasData && s.liveBins.length > 0) {
            const binIdx = Math.max(
              0,
              Math.min(
                s.liveBins.length - 1,
                Math.floor(((hoverFreqHz - startHz) / spanHz) * s.liveBins.length),
              ),
            );
            liveBinDb = s.liveBins[binIdx];
          }
          const cursorDb =
            s.hoverY >= specTop && s.hoverY <= specTop + specH
              ? maxDb - ((s.hoverY - specTop) / specH) * dbSpan
              : null;

          let nearMarker: WaterfallMarker | null = null;
          for (const rm of s.renderedMarkers) {
            if (Math.abs(s.hoverX - (rm.x + rm.w / 2)) < Math.max(18, rm.w / 2)) {
              nearMarker = rm.marker;
              break;
            }
          }

          const line1 = formatFreqExact(hoverFreqHz);
          const line2Parts: string[] = [];
          if (liveBinDb !== null) line2Parts.push(`PWR ${liveBinDb.toFixed(1)} dBm`);
          if (cursorDb !== null) line2Parts.push(`CUR ${cursorDb.toFixed(1)} dBm`);
          const line2 = line2Parts.join('  ·  ');
          const line3 = nearMarker
            ? `${nearMarker.label}${nearMarker.sublabel ? ` (${nearMarker.sublabel})` : ''}`
            : '';

          ctx.font = '10px "JetBrains Mono", ui-monospace, monospace';
          const boxW =
            Math.max(
              ctx.measureText(line1).width,
              ctx.measureText(line2).width,
              line3 ? ctx.measureText(line3).width : 0,
            ) + 16;
          const boxH = line3 ? 48 : line2 ? 34 : 22;

          let bx = s.hoverX + 12;
          if (bx + boxW > plotLeft + plotW - 4) bx = s.hoverX - boxW - 12;
          bx = Math.max(plotLeft + 4, bx);
          let by = s.hoverY - boxH - 10;
          if (by < specTop + 4) by = s.hoverY + 14;
          by = Math.min(cssH - boxH - 4, by);

          ctx.fillStyle = hexToRgba(t.paper, 0.95);
          ctx.fillRect(bx, by, boxW, boxH);
          ctx.strokeStyle = t.gold;
          ctx.lineWidth = 1;
          ctx.strokeRect(bx + 0.5, by + 0.5, boxW - 1, boxH - 1);

          ctx.textAlign = 'left';
          ctx.textBaseline = 'top';
          ctx.fillStyle = t.gold;
          ctx.fillText(line1, bx + 8, by + 5);
          if (line2) {
            ctx.fillStyle = t.ink2;
            ctx.fillText(line2, bx + 8, by + 19);
          }
          if (line3) {
            ctx.fillStyle = t.forest;
            ctx.fillText(line3, bx + 8, by + 33);
          }
        }

        // 9. Connecting / Error status overlay when no frames received yet
        // (When disconnected, SpectrumAnalyzer renders the sleek 1-click Standby Mission Cards overlay)
        if (!s.hasData && p.streamState !== 'disconnected') {
          const msg =
            p.streamState === 'connecting'
              ? 'NEGOTIATING LIVE RF STREAM HANDSHAKE...'
              : 'RF STREAM CONNECTION FAILED — SELECT ANOTHER NODE OR RETRY';

          ctx.fillStyle = hexToRgba(t.isLight ? t.paperAlt : t.headerBg, 0.78);
          ctx.fillRect(plotLeft, wfTop, plotW, wfH);

          ctx.font = '11px "JetBrains Mono", ui-monospace, monospace';
          ctx.textAlign = 'center';
          ctx.textBaseline = 'middle';
          ctx.fillStyle = p.streamState === 'error' ? t.crimson : t.gold;
          ctx.fillText(msg, plotLeft + plotW / 2, wfTop + wfH / 2);
        }

        // Crisp left/right plot borders
        ctx.strokeStyle = t.rule;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(plotLeft + 0.5, specTop);
        ctx.lineTo(plotLeft + 0.5, cssH);
        ctx.moveTo(plotLeft + plotW + 0.5, specTop);
        ctx.lineTo(plotLeft + plotW + 0.5, cssH);
        ctx.stroke();

        ctx.restore();
      };

      rafId = window.requestAnimationFrame(draw);

      return () => {
        window.cancelAnimationFrame(rafId);
        ro.disconnect();
      };
    }, []);

    useEffect(() => {
      const canvas = canvasRef.current;
      if (!canvas) return;

      const handleWheel = (e: WheelEvent) => {
        e.preventDefault();
        if (Math.abs(e.deltaY) < 1) return;
        const delta: 1 | -1 = e.deltaY < 0 ? 1 : -1;
        propsRef.current.onZoomDelta(delta);
      };

      canvas.addEventListener('wheel', handleWheel, { passive: false });
      return () => {
        canvas.removeEventListener('wheel', handleWheel);
      };
    }, []);

    const getPlotWindow = () => {
      const s = stateRef.current;
      const plotW = Math.max(1, s.cssW - LEFT_AXIS_W - RIGHT_BAR_W);
      const tuned = propsRef.current.tunedFreqHz;
      const fallbackSpanHz =
        tuned > 60_000_000 ? 20_000_000 : tuned > 30_000_000 ? 62_000_000 : 30_000_000;
      const fallbackStartHz =
        tuned <= fallbackSpanHz ? 0 : Math.max(0, tuned - fallbackSpanHz / 2);
      const startHz = s.hasData ? s.startHz : fallbackStartHz;
      const spanHz = s.hasData ? s.spanHz : fallbackSpanHz;
      return { plotLeft: LEFT_AXIS_W, plotW, startHz, spanHz };
    };

    const snapFreqHz = (rawHz: number, spanHz: number): number => {
      const snap = spanHz > 5_000_000 ? 1000 : spanHz > 200_000 ? 100 : 10;
      return Math.max(3, Math.round(rawHz / snap) * snap);
    };

    const localXToRawFreq = (localX: number): number | null => {
      const { plotLeft, plotW, startHz, spanHz } = getPlotWindow();
      if (localX < plotLeft || localX > plotLeft + plotW) return null;
      return startHz + ((localX - plotLeft) / plotW) * spanHz;
    };

    const hitTestPassband = (localX: number, localY: number): PassbandHitZone => {
      const s = stateRef.current;
      const p = propsRef.current;
      const { plotLeft, plotW, startHz, spanHz } = getPlotWindow();
      if (
        localX < plotLeft ||
        localX > plotLeft + plotW ||
        localY < TOP_PAD ||
        localY > s.cssH
      ) {
        return 'none';
      }
      const freqToX = (hz: number) => plotLeft + ((hz - startHz) / spanHz) * plotW;
      const cx = freqToX(p.tunedFreqHz);
      const lowX = freqToX(p.tunedFreqHz + p.passbandLowHz);
      const highX = freqToX(p.tunedFreqHz + p.passbandHighHz);
      const pbLeft = Math.min(lowX, highX);
      const pbRight = Math.max(lowX, highX);
      const pbPxW = pbRight - pbLeft;

      // At wide zoom (<20px passband width), clicking/dragging within ±10px drags VFO cleanly
      if (pbPxW < 20) {
        if (Math.abs(localX - cx) <= 10 || (localX >= pbLeft - 10 && localX <= pbRight + 10)) {
          return 'body';
        }
        return 'none';
      }

      const edgeTol = Math.min(8, Math.max(5, pbPxW * 0.24));
      const dLow = Math.abs(localX - lowX);
      const dHigh = Math.abs(localX - highX);
      if (dLow <= edgeTol && dLow <= dHigh) return 'left-edge';
      if (dHigh <= edgeTol) return 'right-edge';
      if (localX >= pbLeft && localX <= pbRight) return 'body';
      return 'none';
    };

    const syncCanvasCursor = () => {
      const canvas = canvasRef.current;
      if (!canvas) return;
      const s = stateRef.current;
      if (
        s.dragMode === 'left-edge' ||
        s.dragMode === 'right-edge' ||
        s.dragMode === 'shift-bw'
      ) {
        canvas.style.cursor = 'ew-resize';
      } else if (s.dragMode === 'marquee' && s.marqueeActive) {
        canvas.style.cursor = 'col-resize';
      } else if (s.dragMode === 'body') {
        canvas.style.cursor = 'grabbing';
      } else if (s.hoverZone === 'left-edge' || s.hoverZone === 'right-edge') {
        canvas.style.cursor = 'ew-resize';
      } else if (s.hoverZone === 'body') {
        canvas.style.cursor = 'grab';
      } else {
        canvas.style.cursor = 'crosshair';
      }
    };

    const handlePointerDown = (e: React.PointerEvent<HTMLCanvasElement>) => {
      if (e.button !== 0) return;
      const canvas = canvasRef.current;
      if (!canvas) return;
      const rect = canvas.getBoundingClientRect();
      const lx = e.clientX - rect.left;
      const ly = e.clientY - rect.top;
      const s = stateRef.current;
      const p = propsRef.current;

      // Direct click on a station marker tag tunes immediately
      for (const rm of s.renderedMarkers) {
        if (lx >= rm.x && lx <= rm.x + rm.w && ly >= rm.y && ly <= rm.y + rm.h) {
          p.onTune(rm.marker.freqHz, true);
          return;
        }
      }

      const rawClickHz = localXToRawFreq(lx);
      if (rawClickHz === null) return;
      const { spanHz } = getPlotWindow();

      const hit = hitTestPassband(lx, ly);
      s.dragStartX = lx;
      s.dragStartY = ly;
      s.dragMoved = false;
      s.marqueeActive = false;
      s.marqueeCurrentX = lx;
      s.marqueeFreqLeft = rawClickHz;
      s.marqueeFreqRight = rawClickHz;
      s.marqueeClippedMaxHz = 0;
      s.dragStartFreqHz = p.tunedFreqHz;
      s.dragStartLowHz = p.passbandLowHz;
      s.dragStartHighHz = p.passbandHighHz;
      s.dragStartClickHz = snapFreqHz(rawClickHz, spanHz);
      s.dragLatestFreqHz = p.tunedFreqHz;
      s.dragLatestLowHz = p.passbandLowHz;
      s.dragLatestHighHz = p.passbandHighHz;

      if (e.shiftKey) {
        s.dragMode = 'shift-bw';
      } else if (hit === 'left-edge') {
        s.dragMode = 'left-edge';
      } else if (hit === 'right-edge') {
        s.dragMode = 'right-edge';
      } else if (hit === 'body') {
        s.dragMode = 'body';
      } else {
        s.dragMode = 'marquee';
      }

      canvas.setPointerCapture(e.pointerId);
      syncCanvasCursor();
      s.dirty = true;
    };

    const handlePointerMove = (e: React.PointerEvent<HTMLCanvasElement>) => {
      const canvas = canvasRef.current;
      if (!canvas) return;
      const rect = canvas.getBoundingClientRect();
      const lx = e.clientX - rect.left;
      const ly = e.clientY - rect.top;
      const s = stateRef.current;
      const p = propsRef.current;

      s.hoverX = lx;
      s.hoverY = ly;
      s.isHovering = true;

      if (s.dragMode === 'none') {
        s.hoverZone = hitTestPassband(lx, ly);
        syncCanvasCursor();
        s.dirty = true;
        return;
      }

      if (s.dragMode === 'marquee') {
        if (!s.marqueeActive && Math.abs(lx - s.dragStartX) >= MARQUEE_THRESHOLD_PX) {
          s.marqueeActive = true;
          s.dragMoved = true;
        }
        if (!s.marqueeActive) {
          s.dirty = true;
          return;
        }
      } else if (
        !s.dragMoved &&
        Math.hypot(lx - s.dragStartX, ly - s.dragStartY) >= DRAG_THRESHOLD_PX
      ) {
        s.dragMoved = true;
      }

      if (!s.dragMoved) {
        s.dirty = true;
        return;
      }

      const { plotLeft, plotW, startHz, spanHz } = getPlotWindow();
      const clampedX = Math.max(plotLeft, Math.min(plotLeft + plotW, lx));
      const pointerFreqHz = startHz + ((clampedX - plotLeft) / plotW) * spanHz;
      const limits = getModePassbandLimits(p.demodMode);

      if (s.dragMode === 'left-edge') {
        const rawLow = pointerFreqHz - s.dragStartFreqHz;
        const nextLow = snapPassbandHz(
          Math.max(limits.minLimit, Math.min(s.dragStartHighHz - MIN_PASSBAND_HZ, rawLow)),
        );
        if (nextLow !== s.dragLatestLowHz) {
          s.dragLatestLowHz = nextLow;
          s.dragLatestHighHz = s.dragStartHighHz;
          p.onPassbandChange(nextLow, s.dragStartHighHz, false);
        }
      } else if (s.dragMode === 'right-edge') {
        const rawHigh = pointerFreqHz - s.dragStartFreqHz;
        const nextHigh = snapPassbandHz(
          Math.min(limits.maxLimit, Math.max(s.dragStartLowHz + MIN_PASSBAND_HZ, rawHigh)),
        );
        if (nextHigh !== s.dragLatestHighHz) {
          s.dragLatestLowHz = s.dragStartLowHz;
          s.dragLatestHighHz = nextHigh;
          p.onPassbandChange(s.dragStartLowHz, nextHigh, false);
        }
      } else if (s.dragMode === 'shift-bw') {
        // Ergonomic horizontal Shift+Drag symmetric bandwidth sweep at any zoom level
        const dxPx = Math.abs(lx - s.dragStartX);
        const halfBw = snapPassbandHz(
          Math.max(100, Math.min(6000, (dxPx / Math.max(100, plotW * 0.25)) * 6000)),
        );
        let nextLow = -halfBw;
        let nextHigh = halfBw;
        if (p.demodMode === 'usb' || p.demodMode === 'cw') {
          nextLow = 200;
          nextHigh = Math.min(6000, Math.max(300, 200 + halfBw * 2));
        } else if (p.demodMode === 'lsb') {
          nextHigh = -200;
          nextLow = Math.max(-6000, Math.min(-300, -(200 + halfBw * 2)));
        }
        if (nextLow !== s.dragLatestLowHz || nextHigh !== s.dragLatestHighHz) {
          s.dragLatestLowHz = nextLow;
          s.dragLatestHighHz = nextHigh;
          p.onPassbandChange(nextLow, nextHigh, false);
        }
      } else if (s.dragMode === 'body') {
        const deltaHz = ((lx - s.dragStartX) / plotW) * spanHz;
        const nextFreq = snapFreqHz(s.dragStartFreqHz + deltaHz, spanHz);
        if (nextFreq !== s.dragLatestFreqHz) {
          s.dragLatestFreqHz = nextFreq;
          p.onTune(nextFreq, false);
        }
      } else if (s.dragMode === 'marquee') {
        s.marqueeCurrentX = clampedX;
        const startClampedX = Math.max(plotLeft, Math.min(plotLeft + plotW, s.dragStartX));
        const fA = startHz + ((startClampedX - plotLeft) / plotW) * spanHz;
        const fB = pointerFreqHz;
        const freqLeft = Math.max(3, Math.min(fA, fB));
        const freqRight = Math.max(freqLeft + 100, Math.max(fA, fB));
        const rawSpan = freqRight - freqLeft;

        s.marqueeFreqLeft = freqLeft;
        s.marqueeFreqRight = freqRight;

        let nextFreq: number;
        let nextLow: number;
        let nextHigh: number;

        if (p.demodMode === 'usb' || p.demodMode === 'cw') {
          nextFreq = Math.max(3, Math.round(freqLeft / 10) * 10);
          nextLow = p.demodMode === 'cw' ? 0 : 100;
          nextHigh = snapPassbandHz(Math.max(nextLow + 100, Math.min(6000, rawSpan)));
          s.marqueeClippedMaxHz = rawSpan > 6000 ? 6000 : 0;
        } else if (p.demodMode === 'lsb') {
          nextFreq = Math.max(3, Math.round(freqRight / 10) * 10);
          nextHigh = -100;
          nextLow = -snapPassbandHz(Math.max(200, Math.min(6000, rawSpan)));
          s.marqueeClippedMaxHz = rawSpan > 6000 ? 6000 : 0;
        } else {
          // AM / NBFM / IQ: center carrier at marquee midpoint, symmetric ±half passband
          nextFreq = Math.max(3, Math.round(((freqLeft + freqRight) / 2) / 10) * 10);
          const half = snapPassbandHz(Math.max(50, Math.min(6000, rawSpan / 2)));
          nextLow = -half;
          nextHigh = half;
          s.marqueeClippedMaxHz = rawSpan > 12000 ? 12000 : 0;
        }

        if (
          nextFreq !== s.dragLatestFreqHz ||
          nextLow !== s.dragLatestLowHz ||
          nextHigh !== s.dragLatestHighHz
        ) {
          s.dragLatestFreqHz = nextFreq;
          s.dragLatestLowHz = nextLow;
          s.dragLatestHighHz = nextHigh;
          if (p.onBandSelect) {
            p.onBandSelect(nextFreq, nextLow, nextHigh, false);
          } else {
            p.onTune(nextFreq, false);
            p.onPassbandChange(nextLow, nextHigh, false);
          }
        }
      }

      syncCanvasCursor();
      s.dirty = true;
    };

    const handlePointerUp = (e: React.PointerEvent<HTMLCanvasElement>) => {
      const s = stateRef.current;
      const p = propsRef.current;
      const canvas = canvasRef.current;
      const prevMode = s.dragMode;
      const moved = s.dragMoved;
      const wasMarquee = s.marqueeActive;

      if (prevMode === 'none') return;

      s.dragMode = 'none';
      s.dragMoved = false;
      s.marqueeActive = false;

      if (canvas && canvas.hasPointerCapture(e.pointerId)) {
        canvas.releasePointerCapture(e.pointerId);
      }

      if (prevMode === 'marquee' && !wasMarquee) {
        // Horizontal drag < 6px -> instant single-click tune preserving current bandwidth
        p.onTune(s.dragStartClickHz, true);
      } else if (prevMode === 'marquee' && wasMarquee) {
        // Final marquee band-selection commit -> guaranteed WS flush
        if (p.onBandSelect) {
          p.onBandSelect(s.dragLatestFreqHz, s.dragLatestLowHz, s.dragLatestHighHz, true);
        } else {
          p.onTune(s.dragLatestFreqHz, true);
          p.onPassbandChange(s.dragLatestLowHz, s.dragLatestHighHz, true);
        }
      } else if (moved) {
        // Guarantee final WS sync on pointerup
        if (
          prevMode === 'left-edge' ||
          prevMode === 'right-edge' ||
          prevMode === 'shift-bw'
        ) {
          p.onPassbandChange(s.dragLatestLowHz, s.dragLatestHighHz, true);
        } else if (prevMode === 'body') {
          p.onTune(s.dragLatestFreqHz, true);
        }
      }

      if (canvas) {
        const rect = canvas.getBoundingClientRect();
        s.hoverZone = hitTestPassband(e.clientX - rect.left, e.clientY - rect.top);
      }
      syncCanvasCursor();
      s.dirty = true;
    };

    const handlePointerLeave = () => {
      const s = stateRef.current;
      s.isHovering = false;
      if (s.dragMode === 'none') {
        s.hoverZone = 'none';
        syncCanvasCursor();
      }
      s.dirty = true;
    };

    return (
      <div
        ref={containerRef}
        className={`relative w-full h-full min-h-[110px] select-none overflow-hidden bg-[var(--desk,#111317)] ${
          props.className ?? ''
        }`}
      >
        <canvas
          ref={canvasRef}
          data-testid="waterfall-canvas"
          onPointerDown={handlePointerDown}
          onPointerMove={handlePointerMove}
          onPointerUp={handlePointerUp}
          onPointerCancel={handlePointerUp}
          onPointerLeave={handlePointerLeave}
          className="block w-full h-full cursor-crosshair touch-none"
        />
      </div>
    );
  },
);

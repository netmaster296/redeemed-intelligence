import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  BookmarkPlus,
  Camera,
  Check,
  ChevronDown,
  ChevronsUpDown,
  Circle,
  Copy,
  Crosshair,
  Download,
  Globe,
  Image as ImageIcon,
  Languages,
  ListFilter,
  Minimize2,
  Radio,
  RotateCcw,
  Satellite,
  Shield,
  SlidersHorizontal,
  Sparkles,
  Square,
  Terminal,
  Trash2,
  Volume2,
  VolumeX,
  WifiOff,
  X,
  Zap,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import { getRfStreamWsUrl } from '../../api/client';
import {
  isLongLivedOpenSdr,
  rankStreamableCandidates,
  useIntelStore,
} from '../../store/useIntelStore';
import {
  DEFAULT_PASSBANDS,
  formatFrequency,
  parseFrequencyInput,
  type DemodMode,
  type EibiEntry,
  type Passband,
  type SdrReceiver,
  type StreamReceiverInfo,
  type StreamState,
} from '../../types/rf';
import { AudioEngine, liveAudioTap, type AudioEngineStats } from './AudioEngine';
import {
  COLORMAP_LIST,
  getColormapGradientCss,
  type ColormapName,
} from './colormaps';
import {
  WaterfallCanvas,
  type WaterfallCanvasHandle,
  type WaterfallMarker,
} from './WaterfallCanvas';
import { PassbandDragBar } from './PassbandDragBar';

interface QuickPreset {
  id: string;
  label: string;
  freqHz: number;
  mode: DemodMode;
  passband: Passband;
  desc: string;
  badge?: string;
  decodeMode?: QuickDecodeMode;
}

interface PresetCategory {
  id: string;
  title: string;
  fullWidth?: boolean;
  note?: string;
  items: readonly QuickPreset[];
}

const PRESET_CATEGORIES: readonly PresetCategory[] = [
  {
    id: 'military',
    title: 'Military',
    items: [
      {
        id: 'trenton-mil',
        label: 'Trenton Mil',
        freqHz: 6_754_000,
        mode: 'usb',
        passband: { low: 200, high: 2900 },
        desc: 'Canadian Forces Military Volmet / Weather',
      },
      {
        id: 'raf-volmet',
        label: 'RAF Volmet',
        freqHz: 5_450_000,
        mode: 'usb',
        passband: { low: 200, high: 2900 },
        desc: 'Royal Air Force UK Military Aviation Weather',
      },
      {
        id: 'hfgcs-8992',
        label: 'USAF HFGCS 8992',
        freqHz: 8_992_000,
        mode: 'usb',
        passband: { low: 200, high: 2900 },
        desc: 'USAF High Frequency Global Comms (Primary)',
      },
      {
        id: 'hfgcs-11175',
        label: 'USAF HFGCS 11175',
        freqHz: 11_175_000,
        mode: 'usb',
        passband: { low: 200, high: 2900 },
        desc: 'USAF High Frequency Global Comms (Daytime)',
      },
      {
        id: 'uvb-76',
        label: 'UVB-76 Buzzer',
        freqHz: 4_625_000,
        mode: 'usb',
        passband: { low: 200, high: 2900 },
        desc: 'Russian Western Military Marker (MDZhB)',
      },
      {
        id: 'israeli-navy',
        label: 'Israeli Navy 4331',
        freqHz: 4_331_000,
        mode: 'cw',
        passband: { low: 300, high: 800 },
        desc: '4XZ Haifa Naval CW Morse Marker',
      },
    ],
  },
  {
    id: 'news-time',
    title: 'News & Time',
    items: [
      {
        id: 'wwv-10000',
        label: 'WWV 10000',
        freqHz: 10_000_000,
        mode: 'am',
        passband: { low: -4500, high: 4500 },
        desc: 'NIST Atomic Time & Frequency Standard',
      },
      {
        id: 'chu-7850',
        label: 'CHU 7850',
        freqHz: 7_850_000,
        mode: 'am',
        passband: { low: -3500, high: 3500 },
        desc: 'NRC Canada Time Signal & Bilingual Voice',
      },
      {
        id: 'cnr1-9630',
        label: 'CNR 1 9630',
        freqHz: 9_630_000,
        mode: 'am',
        passband: { low: -4500, high: 4500 },
        desc: 'China National Radio 1 Shortwave Broadcast',
      },
      {
        id: 'wrmi-9455',
        label: 'WRMI 9455',
        freqHz: 9_455_000,
        mode: 'am',
        passband: { low: -4500, high: 4500 },
        desc: 'WRMI Radio Miami International Shortwave',
      },
    ],
  },
  {
    id: 'sat-sstv',
    title: 'Satellite Imagery / SSTV',
    items: [
      {
        id: 'iss-145m',
        label: 'ISS ARISS SSTV',
        freqHz: 145_800_000,
        mode: 'nbfm',
        passband: { low: -6000, high: 6000 },
        desc: 'ISS ARISS Orbital SSTV Downlink (PD120 · VIS 95)',
        badge: 'PD120',
        decodeMode: 'sstv',
      },
      {
        id: 'hf-sstv-14230',
        label: 'HF Global SSTV',
        freqHz: 14_230_000,
        mode: 'usb',
        passband: { low: 200, high: 2900 },
        desc: '20m Worldwide Amateur SSTV Calling (Martin M1 / Scottie S1)',
        badge: 'SSTV',
        decodeMode: 'sstv',
      },
      {
        id: 'noaa-15-apt',
        label: 'NOAA-15 APT',
        freqHz: 137_620_000,
        mode: 'nbfm',
        passband: { low: -6000, high: 6000 },
        desc: 'NOAA-15 Polar Weather Satellite APT Downlink (137.620 MHz FM)',
        badge: 'APT',
        decodeMode: 'noaa_apt',
      },
      {
        id: 'noaa-18-apt',
        label: 'NOAA-18 APT',
        freqHz: 137_912_500,
        mode: 'nbfm',
        passband: { low: -6000, high: 6000 },
        desc: 'NOAA-18 Polar Weather Satellite APT Downlink (137.9125 MHz FM)',
        badge: 'APT',
        decodeMode: 'noaa_apt',
      },
      {
        id: 'noaa-19-apt',
        label: 'NOAA-19 APT',
        freqHz: 137_100_000,
        mode: 'nbfm',
        passband: { low: -6000, high: 6000 },
        desc: 'NOAA-19 Polar Weather Satellite APT Downlink (137.100 MHz FM)',
        badge: 'APT',
        decodeMode: 'noaa_apt',
      },
    ],
  },
  {
    id: 'space-wideband',
    title: 'Space & Wideband',
    items: [
      {
        id: 'jupiter-20m',
        label: 'Jupiter 20.1M',
        freqHz: 20_100_000,
        mode: 'am',
        passband: { low: -4500, high: 4500 },
        desc: 'Radio JOVE Jupiter Decametric Storms (Io-A/B/C)',
      },
      {
        id: 'jupiter-40m',
        label: 'Jupiter 40M',
        freqHz: 40_000_000,
        mode: 'am',
        passband: { low: -4500, high: 4500 },
        desc: 'Jupiter Cyclotron Cutoff (0–61 MHz Web-888)',
        badge: 'Web-888',
      },
      {
        id: '6m-50m',
        label: '6m 50.1M',
        freqHz: 50_110_000,
        mode: 'usb',
        passband: { low: 200, high: 2900 },
        desc: '6-Meter VHF-Low Amateur DX / Sporadic-E',
        badge: 'Web-888',
      },
      {
        id: 'ft8-14074',
        label: '20m FT8 14074',
        freqHz: 14_074_000,
        mode: 'usb',
        passband: { low: 200, high: 3000 },
        desc: '20-Meter Weak-Signal FT8 Digital Sub-Band',
      },
      {
        id: '40m-ssb-7150',
        label: '40m SSB 7150',
        freqHz: 7_150_000,
        mode: 'lsb',
        passband: { low: -2700, high: -300 },
        desc: '40-Meter Amateur Regional Voice Band',
      },
      {
        id: 'tokyo-wefax',
        label: 'Tokyo WEFAX 7795',
        freqHz: 7_795_000,
        mode: 'usb',
        passband: { low: 1200, high: 2600 },
        desc: 'JMH Tokyo Maritime Weather Fax Charts',
      },
      {
        id: 'navtex-518',
        label: 'NAVTEX 518',
        freqHz: 518_000,
        mode: 'usb',
        passband: { low: 200, high: 2600 },
        desc: 'International Maritime Safety SITOR-B',
      },
    ],
  },
  {
    id: 'counter-uas',
    title: 'Counter-UAS / Drones',
    fullWidth: true,
    note: 'UHF/SHF drone RF links require wide-range local SDR hardware — open Decode → Drone for live Mic / SDR / WAV acoustic rotor detection right now.',
    items: [
      {
        id: 'uas-433',
        label: 'ELRS / MAVLink 433',
        freqHz: 433_920_000,
        mode: 'nbfm',
        passband: { low: -6000, high: 6000 },
        desc: '433 MHz ISM Drone Control & Telemetry (ExpressLRS 433, SiK, LoRa RC — requires UHF SDR)',
        badge: 'UHF',
      },
      {
        id: 'uas-915',
        label: 'Crossfire / ELRS 915',
        freqHz: 915_000_000,
        mode: 'nbfm',
        passband: { low: -6000, high: 6000 },
        desc: '915 MHz Drone Control & Telemetry (TBS Crossfire, ELRS 900, MAVLink — requires UHF SDR)',
        badge: 'UHF',
      },
      {
        id: 'uas-2400',
        label: 'DJI OcuSync / Remote ID',
        freqHz: 2_440_000_000,
        mode: 'iq',
        passband: { low: -5000, high: 5000 },
        desc: '2.44 GHz Drone C2 / DJI OcuSync / ASTM F3411 Remote ID — requires wideband SDR hardware',
        badge: '2.4G',
      },
      {
        id: 'uas-5800',
        label: 'FPV Video VTX 5.8G',
        freqHz: 5_800_000_000,
        mode: 'iq',
        passband: { low: -5000, high: 5000 },
        desc: '5.80 GHz FPV Video & C2 (Analog Raceband, DJI O3/O4, HDZero — requires 5.8 GHz SDR hardware)',
        badge: '5.8G',
      },
    ],
  },
];

function isUtilityEibiEntry(entry: EibiEntry): boolean {
  const label = `${entry.station} ${entry.remarks ?? ''} ${entry.language ?? ''}`.toLowerCase();
  return (
    label.includes('volmet') ||
    label.includes('hfdl') ||
    label.includes('meteo') ||
    label.includes('stanag') ||
    label.includes('utility') ||
    label.includes('buzzer') ||
    label.includes('ale') ||
    label.includes('rtty') ||
    label.includes('navtex') ||
    label.includes('wefax') ||
    label.includes('fax') ||
    label.includes('beacon') ||
    label.includes('-cw') ||
    /\bcw\b/.test(label) ||
    label.includes('morse') ||
    label.includes('time signal')
  );
}

function pickBestLiveBroadcast(entries: EibiEntry[]): EibiEntry | null {
  const onAirSpeech = entries.filter(
    (e) =>
      e.on_air_now &&
      e.freq_hz >= 5_800_000 &&
      e.freq_hz <= 18_000_000 &&
      !isUtilityEibiEntry(e) &&
      Boolean(e.language && e.language.trim() && e.language.trim() !== '-'),
  );
  if (onAirSpeech.length === 0) return null;
  // Prefer major high-power global broadcasters that decode clearly on 49m-19m bands
  const preferredPattern = /(china|cnr|cri|bbc|voa|rfi|dw|nhk|wrmi|dabanga|radio exterior|radio france|al jazeera|voice of|deutschland|radioropa|rfa)/i;
  const preferred = onAirSpeech.find((e) => preferredPattern.test(e.station));
  if (preferred) return preferred;
  const sweetSpot = onAirSpeech.find(
    (e) => e.freq_hz >= 7_200_000 && e.freq_hz <= 15_800_000,
  );
  return sweetSpot ?? onAirSpeech[0];
}

const QUICK_SOURCE_LANGS: readonly { code: string; label: string }[] = [
  { code: 'auto', label: 'Auto' },
  { code: 'es', label: 'ES' },
  { code: 'en', label: 'EN' },
  { code: 'ru', label: 'RU' },
  { code: 'ar', label: 'AR' },
  { code: 'zh', label: 'ZH' },
  { code: 'fr', label: 'FR' },
  { code: 'de', label: 'DE' },
  { code: 'pt', label: 'PT' },
  { code: 'it', label: 'IT' },
  { code: 'ja', label: 'JA' },
  { code: 'ko', label: 'KO' },
  { code: 'fa', label: 'FA' },
  { code: 'uk', label: 'UK' },
  { code: 'tr', label: 'TR' },
];

const DEMOD_MODES: readonly DemodMode[] = ['am', 'usb', 'lsb', 'cw', 'nbfm', 'iq'];

const STEP_BUTTONS: readonly { label: string; deltaHz: number }[] = [
  { label: '-5k', deltaHz: -5_000 },
  { label: '-1k', deltaHz: -1_000 },
  { label: '-100', deltaHz: -100 },
  { label: '+100', deltaHz: 100 },
  { label: '+1k', deltaHz: 1_000 },
  { label: '+5k', deltaHz: 5_000 },
];

const BANDWIDTH_PRESETS_HZ = [400, 1200, 2400, 3000, 6000, 8000, 12000] as const;

type QuickDecodeMode =
  | 'cw'
  | 'auto'
  | 'voice_stt'
  | 'ale'
  | 'rtty'
  | 'time_signal'
  | 'wefax'
  | 'sstv'
  | 'noaa_apt'
  | 'wspr_ft8';

const QUICK_DECODE_MODES: readonly { id: QuickDecodeMode; label: string }[] = [
  { id: 'auto', label: 'AUTO' },
  { id: 'voice_stt', label: 'VOICE' },
  { id: 'cw', label: 'CW' },
  { id: 'ale', label: 'ALE' },
  { id: 'rtty', label: 'RTTY' },
  { id: 'time_signal', label: 'TIME' },
  { id: 'wefax', label: 'WEFAX' },
  { id: 'sstv', label: 'SSTV' },
  { id: 'noaa_apt', label: 'APT' },
  { id: 'wspr_ft8', label: 'FT8' },
];

function getQuickDecodersWsUrl(): string {
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${protocol}//${window.location.host}/ws/decoders/live`;
}

function buildPassbandForBandwidth(mode: DemodMode, bwHz: number): { low: number; high: number } {
  const w = Math.max(200, Math.min(20_000, Math.round(bwHz)));
  if (mode === 'usb') return { low: 200, high: 200 + w };
  if (mode === 'lsb') return { low: -(200 + w), high: -200 };
  if (mode === 'cw') return { low: Math.max(100, 500 - Math.round(w / 2)), high: 500 + Math.round(w / 2) };
  const half = Math.round(w / 2);
  return { low: -half, high: half };
}

function formatSUnits(dbm: number | null): { label: string; segments: number } {
  if (dbm === null || !Number.isFinite(dbm)) {
    return { label: 'S0', segments: 0 };
  }
  // Standard HF IARU R1: S1 = -121 dBm, S9 = -73 dBm (6 dB/S-unit), +10/+20/+30/+40 dB above S9
  if (dbm <= -73) {
    const sVal = Math.max(0, Math.min(9, Math.round((dbm + 127) / 6)));
    return { label: `S${sVal}`, segments: sVal };
  }
  const over = Math.round(dbm + 73);
  const extraSegs = Math.min(6, Math.ceil(over / 8));
  return { label: `S9+${over}`, segments: 9 + extraSegs };
}

function formatTimer(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  const mm = String(Math.floor(s / 60)).padStart(2, '0');
  const ss = String(s % 60).padStart(2, '0');
  return `${mm}:${ss}`;
}

function formatVfoPrimary(hz: number): { primary: string; secondary: string } {
  if (hz >= 1e9) {
    return {
      primary: `${(hz / 1e9).toFixed(6)} GHz`,
      secondary: `${(hz / 1e6).toLocaleString('en-US', { minimumFractionDigits: 3, maximumFractionDigits: 3 })} MHz`,
    };
  }
  if (hz >= 30e6) {
    return {
      primary: `${(hz / 1e6).toFixed(5)} MHz`,
      secondary: `${(hz / 1e3).toLocaleString('en-US', { minimumFractionDigits: 1, maximumFractionDigits: 1 })} kHz`,
    };
  }
  return {
    primary: `${(hz / 1e3).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })} kHz`,
    secondary: `${(hz / 1e6).toFixed(6)} MHz`,
  };
}

const HOST_IS_LITTLE_ENDIAN = (() => {
  const buf = new ArrayBuffer(2);
  new DataView(buf).setUint16(0, 0x0102, true);
  return new Uint8Array(buf)[0] === 0x02;
})();

export const SpectrumAnalyzer: React.FC = () => {
  const receivers = useIntelStore((s) => s.receivers);
  const activeStreamReceiver = useIntelStore((s) => s.activeStreamReceiver);
  const streamDriver = useIntelStore((s) => s.streamDriver);
  const streamCommandSeq = useIntelStore((s) => s.streamCommandSeq);
  const tunedFreqHz = useIntelStore((s) => s.tunedFreqHz);
  const demodMode = useIntelStore((s) => s.demodMode);
  const passband = useIntelStore((s) => s.passband);
  const smeterDbm = useIntelStore((s) => s.smeterDbm);
  const streamState = useIntelStore((s) => s.streamState);
  const streamError = useIntelStore((s) => s.streamError);
  const isSimulated = useIntelStore((s) => s.isSimulated);
  const streamReceiverInfo = useIntelStore((s) => s.streamReceiverInfo);
  const targetPin = useIntelStore((s) => s.targetPin);
  const mapCenter = useIntelStore((s) => s.mapCenter);
  const matchedReceivers = useIntelStore((s) => s.matchedReceivers);
  const autoConnectProgress = useIntelStore((s) => s.autoConnectProgress);
  const eibiEntries = useIntelStore((s) => s.eibiEntries);
  const repeaters = useIntelStore((s) => s.repeaters);
  const bookmarks = useIntelStore((s) => s.bookmarks);

  const startAutoConnect = useIntelStore((s) => s.startAutoConnect);
  const advanceAutoConnect = useIntelStore((s) => s.advanceAutoConnect);
  const clearAutoConnect = useIntelStore((s) => s.clearAutoConnect);
  const startSimulatedStream = useIntelStore((s) => s.startSimulatedStream);
  const disconnectStream = useIntelStore((s) => s.disconnectStream);
  const setTunedFreq = useIntelStore((s) => s.setTunedFreq);
  const smartTuneOrAutoHop = useIntelStore((s) => s.smartTuneOrAutoHop);
  const applyMapPreset = useIntelStore((s) => s.applyMapPreset);
  const requestQuickDecode = useIntelStore((s) => s.requestQuickDecode);
  const quickDecodeRequestedSeq = useIntelStore((s) => s.quickDecodeRequestedSeq);
  const quickDecodeRequestedMode = useIntelStore((s) => s.quickDecodeRequestedMode);
  const quickDecodeRequestedTranslate = useIntelStore((s) => s.quickDecodeRequestedTranslate);
  const setDemodMode = useIntelStore((s) => s.setDemodMode);
  const setPassband = useIntelStore((s) => s.setPassband);
  const setSmeterDbm = useIntelStore((s) => s.setSmeterDbm);
  const setStreamStatus = useIntelStore((s) => s.setStreamStatus);
  const refreshReceivers = useIntelStore((s) => s.refreshReceivers);
  const addBookmark = useIntelStore((s) => s.addBookmark);

  // Clean popovers & Mission Card state
  const [presetsOpen, setPresetsOpen] = useState<boolean>(false);
  const [dspToolsOpen, setDspToolsOpen] = useState<boolean>(false);
  const [widebandMissionFreqHz, setWidebandMissionFreqHz] = useState<number>(20_100_000);
  const presetsBtnRef = useRef<HTMLButtonElement | null>(null);
  const presetsPopRef = useRef<HTMLDivElement | null>(null);
  const dspBtnRef = useRef<HTMLButtonElement | null>(null);
  const dspPopRef = useRef<HTMLDivElement | null>(null);
  const pendingStrongestPeakFramesRef = useRef<number>(0);

  // Local RF instrumentation display & DSP controls
  const [zoom, setZoom] = useState<number>(2);
  const [colormap, setColormap] = useState<ColormapName>('inferno');
  const [minDb, setMinDb] = useState<number>(-125);
  const [maxDb, setMaxDb] = useState<number>(-45);
  const [showPeakHold, setShowPeakHold] = useState<boolean>(true);
  const [agcEnabled, setAgcEnabled] = useState<boolean>(true);
  const [manGain, setManGain] = useState<number>(50);
  const [volume, setVolume] = useState<number>(0.75);
  const [muted, setMuted] = useState<boolean>(false);
  const [squelchEnabled, setSquelchEnabled] = useState<boolean>(false);
  const [squelchDbm, setSquelchDbm] = useState<number>(-105);
  const [audioStats, setAudioStats] = useState<AudioEngineStats>(() => ({
    isRunning: false,
    isSuspended: true,
    sampleRate: 12000,
    bufferMs: 0,
    underruns: 0,
    resyncs: 0,
    squelchEnabled: false,
    squelchOpen: true,
    squelchDbm: -105,
    isRecording: false,
    recordedSeconds: 0,
    volume: 0.75,
    muted: false,
  }));

  // Direct VFO edit state
  const [editingFreq, setEditingFreq] = useState<boolean>(false);
  const [freqDraft, setFreqDraft] = useState<string>('');
  const [autoConnecting, setAutoConnecting] = useState<boolean>(false);
  const [autoHopEnabled, setAutoHopEnabled] = useState<boolean>(true);
  const [autoConnectNotice, setAutoConnectNotice] = useState<string | null>(null);
  const [wfSpanHz, setWfSpanHz] = useState<number>(30_000_000);
  const [wfFps, setWfFps] = useState<number>(0);

  // Bookmark quick-save popover
  const [bookmarkOpen, setBookmarkOpen] = useState<boolean>(false);
  const [bmTitle, setBmTitle] = useState<string>('');
  const [bmTags, setBmTags] = useState<string>('');
  const [bmNotes, setBmNotes] = useState<string>('');
  const [bmSavedFlash, setBmSavedFlash] = useState<boolean>(false);
  const [bmSaving, setBmSaving] = useState<boolean>(false);

  // 1-Click Live Decode Quick Strip right on SpectrumAnalyzer (defaults to AUTO + EN translate)
  const [quickDecodeOpen, setQuickDecodeOpen] = useState<boolean>(false);
  const [quickDecodeExpanded, setQuickDecodeExpanded] = useState<boolean>(false);
  const [quickDecodeMode, setQuickDecodeMode] = useState<QuickDecodeMode>('auto');
  const [quickDecodeSourceLang, setQuickDecodeSourceLang] = useState<string>('auto');
  const [quickDecodeTranslate, setQuickDecodeTranslate] = useState<boolean>(true);
  const [quickDecodeStatus, setQuickDecodeStatus] = useState<'idle' | 'connecting' | 'live' | 'error'>('idle');
  const [quickDecodeError, setQuickDecodeError] = useState<string | null>(null);
  const [quickDecodeNote, setQuickDecodeNote] = useState<string | null>(null);
  const [quickReconnectSeq, setQuickReconnectSeq] = useState<number>(0);
  const [quickTranscript, setQuickTranscript] = useState<string>('');
  const [quickTranslated, setQuickTranslated] = useState<string>('');
  const [quickCaptionHistory, setQuickCaptionHistory] = useState<
    { id: string; ts: string; lang?: string; station?: string; original: string; translated?: string }[]
  >([]);
  const [quickHud, setQuickHud] = useState<{
    toneHz?: number;
    wpm?: number;
    snrDb?: number;
    family?: string;
    eibiStation?: string;
    detectedLang?: string;
    langProb?: number;
    sttModel?: string;
    autoTuneNote?: string;
    likelyEncrypted?: boolean;
    rttySummary?: string;
  }>({});
  const [quickImage, setQuickImage] = useState<{
    b64: string;
    mime: string;
    mode: string;
    w?: number;
    h?: number;
  } | null>(null);
  const [quickImagePreviewOpen, setQuickImagePreviewOpen] = useState<boolean>(false);
  const [quickCopied, setQuickCopied] = useState<boolean>(false);
  const quickDecodeWsRef = useRef<WebSocket | null>(null);
  const quickLastWinRef = useRef<string>('');
  const quickSampleRateRef = useRef<number>(12000);
  const quickLastConfigFreqRef = useRef<number>(tunedFreqHz);
  const quickReconnectCountRef = useRef<number>(0);
  const quickConfigRef = useRef({
    mode: quickDecodeMode,
    sourceLang: quickDecodeSourceLang,
    translate: quickDecodeTranslate,
  });
  quickConfigRef.current = {
    mode: quickDecodeMode,
    sourceLang: quickDecodeSourceLang,
    translate: quickDecodeTranslate,
  };

  // Imperative refs (zero-jank binary stream & audio pipeline)
  const waterfallRef = useRef<WaterfallCanvasHandle | null>(null);
  const audioRef = useRef<AudioEngine | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const wfWindowRef = useRef<{ startHz: number; spanHz: number; zoom: number }>({
    startHz: 0,
    spanHz: 30_000_000,
    zoom: 0,
  });
  const smeterLastUpdateMsRef = useRef<number>(0);
  const fpsCounterRef = useRef<{ count: number; lastTs: number }>({ count: 0, lastTs: performance.now() });
  const failedReceiverIdsRef = useRef<Set<string>>(new Set());
  const failedReceiverUrlsRef = useRef<Set<string>>(new Set());
  const staleBandByIdRef = useRef<Map<string, { minHz: number; maxHz: number }>>(new Map());
  const autoHopEnabledRef = useRef<boolean>(autoHopEnabled);
  autoHopEnabledRef.current = autoHopEnabled;
  const autoHopCountRef = useRef<number>(0);
  const streamStateRef = useRef<StreamState>(streamState);
  streamStateRef.current = streamState;
  const tuneThrottleRef = useRef<{
    lastSentMs: number;
    timerId: number | null;
    lastKey: string;
  }>({ lastSentMs: 0, timerId: null, lastKey: '' });

  // Latest values accessible inside WS callbacks without tearing down sockets
  const latestRef = useRef({
    tunedFreqHz,
    demodMode,
    passband,
    zoom,
    agcEnabled,
    manGain,
    activeStreamReceiver,
    streamDriver,
    streamState,
  });
  latestRef.current = {
    tunedFreqHz,
    demodMode,
    passband,
    zoom,
    agcEnabled,
    manGain,
    activeStreamReceiver,
    streamDriver,
    streamState,
  };

  // Initialize AudioEngine once & auto-unlock Web Audio on first user gesture anywhere in Redeemed Intelligence
  useEffect(() => {
    const engine = new AudioEngine();
    audioRef.current = engine;
    const unsub = engine.subscribe(() => {
      setAudioStats(engine.getStats());
    });

    const unlockOnGesture = () => {
      engine.ensureStarted().then((running) => {
        if (running) {
          window.removeEventListener('pointerdown', unlockOnGesture, true);
          window.removeEventListener('keydown', unlockOnGesture, true);
        }
      });
    };
    window.addEventListener('pointerdown', unlockOnGesture, true);
    window.addEventListener('keydown', unlockOnGesture, true);

    return () => {
      window.removeEventListener('pointerdown', unlockOnGesture, true);
      window.removeEventListener('keydown', unlockOnGesture, true);
      unsub();
      engine.dispose();
      audioRef.current = null;
    };
  }, []);

  // Sync audio controls to AudioEngine
  useEffect(() => {
    audioRef.current?.setVolume(volume);
  }, [volume]);

  useEffect(() => {
    audioRef.current?.setMuted(muted);
  }, [muted]);

  useEffect(() => {
    audioRef.current?.setSquelch(squelchEnabled, squelchDbm);
  }, [squelchEnabled, squelchDbm]);

  const cancelPendingTune = useCallback(() => {
    const t = tuneThrottleRef.current;
    if (t.timerId !== null) {
      window.clearTimeout(t.timerId);
      t.timerId = null;
    }
    t.lastKey = '';
  }, []);

  // Strictly guarded JSON control sender — tune/waterfall/agc ONLY fire when WS is OPEN & streamState === 'connected'
  const sendWsJson = useCallback((payload: Record<string, unknown>) => {
    const ws = wsRef.current;
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    const cmdType = String(payload.type ?? '');
    if (
      (cmdType === 'tune' || cmdType === 'waterfall' || cmdType === 'agc') &&
      streamStateRef.current !== 'connected'
    ) {
      return;
    }
    ws.send(JSON.stringify(payload));
  }, []);

  // Main WebSocket Stream Lifecycle — reconnects ONLY when streamCommandSeq changes
  useEffect(() => {
    cancelPendingTune();
    // Tear down any previous socket cleanly first
    const prev = wsRef.current;
    if (prev) {
      prev.onopen = null;
      prev.onmessage = null;
      prev.onerror = null;
      prev.onclose = null;
      if (prev.readyState === WebSocket.OPEN) {
        try {
          prev.send(JSON.stringify({ type: 'disconnect' }));
        } catch {
          // ignore
        }
      }
      try {
        prev.close();
      } catch {
        // ignore
      }
      wsRef.current = null;
    }

    audioRef.current?.reset();

    if (streamCommandSeq === 0) return;

    const { streamDriver: drv, activeStreamReceiver: rx, streamState: st } = latestRef.current;
    if (st === 'disconnected') {
      streamStateRef.current = 'disconnected';
      return;
    }
    if (drv === 'kiwi' && !rx) {
      streamStateRef.current = 'disconnected';
      setStreamStatus('disconnected', { error: null, isSimulated: false });
      return;
    }

    let cancelled = false;
    streamStateRef.current = 'connecting';
    waterfallRef.current?.clearWaterfall();
    setStreamStatus('connecting', {
      error: null,
      isSimulated: drv === 'simulated',
      receiverInfo: null,
    });

    const ws = new WebSocket(getRfStreamWsUrl());
    ws.binaryType = 'arraybuffer';
    wsRef.current = ws;

    let gotTerminalStatus = false;
    let connected = false;
    let watchdogId: number | null = null;
    let stableHopTimerId: number | null = null;

    const clearWatchdog = () => {
      if (watchdogId !== null) {
        window.clearTimeout(watchdogId);
        watchdogId = null;
      }
    };

    const clearStableTimer = () => {
      if (stableHopTimerId !== null) {
        window.clearTimeout(stableHopTimerId);
        stableHopTimerId = null;
      }
    };

    // 15-second lightweight client->server keepalive ping so Vite/dev proxy never drops idle WS
    const pingTimerId = window.setInterval(() => {
      if (!cancelled && wsRef.current === ws && ws.readyState === WebSocket.OPEN) {
        try {
          ws.send(JSON.stringify({ type: 'ping' }));
        } catch {
          // ignore
        }
      }
    }, 15_000);

    const markReceiverFailed = (failedRx: SdrReceiver | null) => {
      if (!failedRx) return;
      failedReceiverIdsRef.current.add(failedRx.id);
      if (failedRx.url) {
        failedReceiverUrlsRef.current.add(failedRx.url.trim().toLowerCase());
      }
    };

    const tryMidSessionAutoHop = (droppedRx: SdrReceiver | null): boolean => {
      if (
        drv !== 'kiwi' ||
        !connected ||
        !autoHopEnabledRef.current ||
        autoHopCountRef.current >= 3
      ) {
        return false;
      }
      markReceiverFailed(droppedRx);
      const stNow = useIntelStore.getState();
      const targetFreq = stNow.tunedFreqHz;
      const isNotFailed = (cand: SdrReceiver) =>
        !failedReceiverIdsRef.current.has(cand.id) &&
        (!cand.url || !failedReceiverUrlsRef.current.has(cand.url.trim().toLowerCase()));
      const freshPool = stNow.receivers.filter(isNotFailed);
      const freshMatches = stNow.matchedReceivers.filter((m) => isNotFailed(m.receiver));
      const anchor = stNow.targetPin ?? stNow.mapCenter;
      const candidates = rankStreamableCandidates(
        freshPool,
        freshMatches,
        targetFreq,
        8,
        anchor,
      );
      if (candidates.length === 0) {
        return false;
      }
      autoHopCountRef.current += 1;
      const hopNum = autoHopCountRef.current;
      const droppedName = droppedRx?.name ?? 'Remote SDR';
      setAutoConnectNotice(
        `Auto-Hop ${hopNum}/3 · ${droppedName} dropped — switching to ${candidates[0].name} at ${formatFrequency(targetFreq, 2)}`,
      );
      window.setTimeout(() => setAutoConnectNotice(null), 7000);
      // Omit mode arg so both demodMode AND custom dragged passband stay intact!
      return startAutoConnect(candidates, targetFreq);
    };

    const tryAutoFailover = (failedRx: SdrReceiver | null, reason: string): boolean => {
      clearWatchdog();
      clearStableTimer();
      cancelPendingTune();
      streamStateRef.current = 'error';
      markReceiverFailed(failedRx);
      if (drv === 'kiwi' && useIntelStore.getState().autoConnectQueue.length > 0) {
        const advanced = advanceAutoConnect(reason);
        if (advanced) {
          return true;
        }
      }
      if (tryMidSessionAutoHop(failedRx)) {
        return true;
      }
      clearAutoConnect();
      setAutoConnecting(false);
      setStreamStatus('error', { error: reason, isSimulated: false });
      return false;
    };

    // 6-second connection watchdog during multi-candidate auto-connect failover
    if (drv === 'kiwi' && useIntelStore.getState().autoConnectQueue.length > 0) {
      watchdogId = window.setTimeout(() => {
        if (cancelled || connected || gotTerminalStatus || wsRef.current !== ws) return;
        gotTerminalStatus = true;
        ws.onopen = null;
        ws.onmessage = null;
        ws.onerror = null;
        ws.onclose = null;
        try {
          ws.close();
        } catch {
          // ignore
        }
        if (wsRef.current === ws) {
          wsRef.current = null;
        }
        audioRef.current?.reset();
        tryAutoFailover(rx, 'Connection timed out (6s)');
      }, 6000);
    }

    ws.onopen = () => {
      if (cancelled || wsRef.current !== ws) return;
      const cur = latestRef.current;
      const connectFreqHz =
        drv === 'kiwi' && rx
          ? Math.max(rx.freq_min_hz, Math.min(rx.freq_max_hz, cur.tunedFreqHz))
          : cur.tunedFreqHz;
      ws.send(
        JSON.stringify({
          type: 'connect',
          driver: drv,
          url: drv === 'kiwi' && rx ? rx.url : 'simulated://redeemed-synth',
          freq_khz: connectFreqHz / 1000,
          mode: cur.demodMode,
          low_cut: cur.passband.low,
          high_cut: cur.passband.high,
          zoom: cur.zoom,
          start_bin: 0,
        }),
      );
    };

    ws.onmessage = (event: MessageEvent) => {
      if (cancelled || wsRef.current !== ws) return;

      if (typeof event.data === 'string') {
        try {
          const msg = JSON.parse(event.data) as {
            type?: string;
            state?: string;
            driver?: string;
            is_simulated?: boolean;
            message?: string;
            receiver_info?: StreamReceiverInfo | null;
          };
          if (msg.type === 'pong') {
            return;
          }
          if (msg.type === 'status') {
            if (msg.state === 'connected') {
              const cur = latestRef.current;
              const liveInfo = (msg.receiver_info ?? null) as
                | (StreamReceiverInfo & {
                    freq_min_hz?: number;
                    freq_max_hz?: number;
                    freq_offset_hz?: number;
                  })
                | null;
              const liveMinHz =
                liveInfo?.freq_min_hz ??
                (liveInfo?.freq_offset_hz != null
                  ? liveInfo.freq_offset_hz
                  : rx?.freq_min_hz ?? 0);
              const liveMaxHz =
                liveInfo?.freq_max_hz ??
                (liveInfo?.bandwidth_hz != null && liveInfo.bandwidth_hz > 0
                  ? (liveInfo.freq_offset_hz ?? 0) + liveInfo.bandwidth_hz
                  : rx?.freq_max_hz ?? 30_000_000);
              const targetFreq = cur.tunedFreqHz;
              const liveOutOfBand =
                drv === 'kiwi' &&
                !msg.is_simulated &&
                liveInfo !== null &&
                (targetFreq < liveMinHz || targetFreq > liveMaxHz);

              if (liveOutOfBand && rx) {
                staleBandByIdRef.current.set(rx.id, {
                  minHz: liveMinHz,
                  maxHz: liveMaxHz,
                });
              }

              const stBeforeClear = useIntelStore.getState();
              const wasAutoSwitch =
                stBeforeClear.autoConnectProgress !== null ||
                stBeforeClear.autoConnectQueue.length > 0;

              // Reject stale-directory SDRs whose live handshake band does not cover tunedFreqHz
              if (liveOutOfBand && stBeforeClear.autoConnectQueue.length > 0) {
                gotTerminalStatus = true;
                clearWatchdog();
                clearStableTimer();
                cancelPendingTune();
                streamStateRef.current = 'connecting';
                ws.onopen = null;
                ws.onmessage = null;
                ws.onerror = null;
                ws.onclose = null;
                if (ws.readyState === WebSocket.OPEN) {
                  try {
                    ws.send(JSON.stringify({ type: 'disconnect' }));
                  } catch {
                    // ignore
                  }
                }
                try {
                  ws.close();
                } catch {
                  // ignore
                }
                if (wsRef.current === ws) {
                  wsRef.current = null;
                }
                audioRef.current?.reset();
                const bandStr = `${formatFrequency(liveMinHz, 0)}–${formatFrequency(liveMaxHz, 0)}`;
                const advanced = advanceAutoConnect(
                  `Live band ${bandStr} excludes ${formatFrequency(targetFreq, 2)}`,
                );
                if (advanced) {
                  flashNoticeRef.current(
                    `Skipped ${rx?.name ?? 'SDR'} (live band ${bandStr}) — switching to next wideband SDR…`,
                    5500,
                  );
                  return;
                }
              }

              connected = true;
              clearWatchdog();
              clearAutoConnect();
              streamStateRef.current = 'connected';
              setAutoConnecting(false);
              // Reset consecutive hop counter once session proves stable for 20s
              clearStableTimer();
              stableHopTimerId = window.setTimeout(() => {
                autoHopCountRef.current = 0;
              }, 20_000);
              setStreamStatus('connected', {
                error: null,
                isSimulated: Boolean(msg.is_simulated),
                receiverInfo: msg.receiver_info ?? null,
              });
              if (liveOutOfBand) {
                // Never leave a contradictory "Auto-switched to ..." toast beside Out of RX range
                setAutoConnectNotice(null);
              } else if (wasAutoSwitch && rx && !msg.is_simulated) {
                flashNoticeRef.current(
                  `Connected ${rx.name} (${formatFrequency(liveMinHz, 0)}–${formatFrequency(liveMaxHz, 0)}) at ${formatFrequency(targetFreq, 2)}`,
                  5500,
                );
              }
              // Push initial AGC & waterfall zoom centering once handshake succeeds
              sendWsJson({
                type: 'agc',
                enabled: cur.agcEnabled,
                hang: 0,
                thresh: -100,
                man_gain: cur.manGain,
              });
              if (cur.zoom > 0) {
                sendWsJson({
                  type: 'waterfall',
                  zoom: cur.zoom,
                  center_khz: cur.tunedFreqHz / 1000,
                  speed: 2,
                });
              }
            } else if (msg.state === 'connecting') {
              streamStateRef.current = 'connecting';
              setStreamStatus('connecting', {
                error: null,
                isSimulated: Boolean(msg.is_simulated),
              });
            } else if (msg.state === 'error') {
              gotTerminalStatus = true;
              clearWatchdog();
              clearStableTimer();
              cancelPendingTune();
              streamStateRef.current = 'error';
              audioRef.current?.reset();
              const errMsg = msg.message || 'SDR receiver connection failed';
              markReceiverFailed(rx);
              if (
                drv === 'kiwi' &&
                (useIntelStore.getState().autoConnectQueue.length > 0 || connected)
              ) {
                tryAutoFailover(rx, errMsg);
              } else {
                clearAutoConnect();
                setAutoConnecting(false);
                setStreamStatus('error', {
                  error: errMsg,
                  isSimulated: Boolean(msg.is_simulated),
                });
              }
            } else if (msg.state === 'disconnected') {
              gotTerminalStatus = true;
              clearWatchdog();
              clearStableTimer();
              cancelPendingTune();
              streamStateRef.current = 'disconnected';
              clearAutoConnect();
              audioRef.current?.reset();
              setAutoConnecting(false);
              setStreamStatus('disconnected', {
                error: msg.message || null,
                isSimulated: false,
              });
            }
          }
        } catch {
          // Ignore malformed JSON control frames
        }
        return;
      }

      if (event.data instanceof ArrayBuffer) {
        const buf = event.data;
        if (buf.byteLength < 12) return;
        const view = new DataView(buf);
        const frameType = view.getUint8(0);

        if (frameType === 1) {
          // Waterfall Binary Frame (24-byte LE header + n_bins float32 LE dBm)
          if (buf.byteLength < 24) return;
          const wfZoom = view.getUint16(2, true);
          const startHz = view.getFloat64(4, true);
          const spanHz = view.getFloat64(12, true);
          const wfCal = view.getInt16(20, true) / 10;
          const nBins = view.getUint16(22, true);
          if (nBins === 0 || nBins > 16384 || buf.byteLength < 24 + nBins * 4) return;

          let bins: Float32Array;
          if (HOST_IS_LITTLE_ENDIAN) {
            bins = new Float32Array(buf, 24, nBins);
          } else {
            bins = new Float32Array(nBins);
            for (let i = 0; i < nBins; i++) {
              bins[i] = view.getFloat32(24 + i * 4, true);
            }
          }

          wfWindowRef.current = { startHz, spanHz, zoom: wfZoom };
          waterfallRef.current?.pushFrame({
            bins,
            startHz,
            spanHz,
            zoom: wfZoom,
            wfCal,
          });

          // Auto-Tune Nearest Live Radio Mission: once 3 frames settle, snap to strongest live RF peak
          if (pendingStrongestPeakFramesRef.current > 0) {
            pendingStrongestPeakFramesRef.current -= 1;
            if (pendingStrongestPeakFramesRef.current === 0) {
              const peak = waterfallRef.current?.findStrongestPeakInView();
              if (peak) {
                const mode: DemodMode =
                  peak.freqHz >= 30_000_000
                    ? 'nbfm'
                    : peak.freqHz >= 3_500_000 && peak.freqHz <= 7_300_000
                      ? 'lsb'
                      : 'am';
                setTunedFreq(peak.freqHz);
                setDemodMode(mode);
                setAutoConnectNotice(
                  `Locked strongest live peak: ${formatFrequency(peak.freqHz, 2)} (${peak.dbm.toFixed(0)} dBm)`,
                );
              }
            }
          }

          // Update FPS & span telemetry every 600 ms
          const now = performance.now();
          fpsCounterRef.current.count += 1;
          const elapsed = now - fpsCounterRef.current.lastTs;
          if (elapsed >= 600) {
            setWfFps(Math.round((fpsCounterRef.current.count * 1000) / elapsed));
            setWfSpanHz(spanHz);
            fpsCounterRef.current.count = 0;
            fpsCounterRef.current.lastTs = now;
          }
        } else if (frameType === 2) {
          // Audio Binary Frame (12-byte LE header + int16 LE mono PCM)
          const sampleRate = view.getUint16(2, true);
          const dbm = view.getFloat32(4, true);
          if (buf.byteLength > 12) {
            audioRef.current?.pushPcm(buf, 12, buf.byteLength - 12, sampleRate, dbm);
          }
          const now = performance.now();
          if (Number.isFinite(dbm) && now - smeterLastUpdateMsRef.current >= 85) {
            smeterLastUpdateMsRef.current = now;
            setSmeterDbm(dbm);
          }
        }
      }
    };

    ws.onerror = () => {
      if (cancelled || wsRef.current !== ws) return;
      // onclose fires right after onerror with code/reason
    };

    ws.onclose = (ev) => {
      if (cancelled || wsRef.current !== ws) return;
      clearWatchdog();
      clearStableTimer();
      window.clearInterval(pingTimerId);
      cancelPendingTune();
      wsRef.current = null;
      audioRef.current?.reset();
      if (!gotTerminalStatus) {
        streamStateRef.current = 'error';
        markReceiverFailed(rx);
        const reason = ev.reason || `RF stream closed (code ${ev.code})`;
        if (
          drv === 'kiwi' &&
          (useIntelStore.getState().autoConnectQueue.length > 0 || connected)
        ) {
          tryAutoFailover(rx, reason);
        } else {
          clearAutoConnect();
          setAutoConnecting(false);
          setStreamStatus('error', { error: reason, isSimulated: false });
        }
      }
    };

    return () => {
      cancelled = true;
      clearWatchdog();
      clearStableTimer();
      window.clearInterval(pingTimerId);
      cancelPendingTune();
      ws.onopen = null;
      ws.onmessage = null;
      ws.onerror = null;
      ws.onclose = null;
      if (ws.readyState === WebSocket.OPEN) {
        try {
          ws.send(JSON.stringify({ type: 'disconnect' }));
        } catch {
          // ignore
        }
      }
      try {
        ws.close();
      } catch {
        // ignore
      }
      if (wsRef.current === ws) {
        wsRef.current = null;
      }
    };
  }, [
    streamCommandSeq,
    setStreamStatus,
    setSmeterDbm,
    sendWsJson,
    startAutoConnect,
    advanceAutoConnect,
    clearAutoConnect,
    cancelPendingTune,
  ]);

  // Throttled live WS tune dispatch (~75 ms during continuous drag + guaranteed trailing/final flush)
  const dispatchTuneWs = useCallback(
    (
      freqHz: number,
      mode: DemodMode,
      lowCut: number,
      highCut: number,
      forceImmediate = false,
    ) => {
      if (
        streamStateRef.current !== 'connected' ||
        wsRef.current?.readyState !== WebSocket.OPEN
      ) {
        return;
      }
      const t = tuneThrottleRef.current;
      const key = `${Math.round(freqHz)}|${mode}|${Math.round(lowCut)}|${Math.round(highCut)}`;
      if (key === t.lastKey) return;

      const sendNow = () => {
        if (t.timerId !== null) {
          window.clearTimeout(t.timerId);
          t.timerId = null;
        }
        if (
          streamStateRef.current !== 'connected' ||
          wsRef.current?.readyState !== WebSocket.OPEN
        ) {
          return;
        }
        const cur = latestRef.current;
        const activeKey = `${Math.round(cur.tunedFreqHz)}|${cur.demodMode}|${Math.round(cur.passband.low)}|${Math.round(cur.passband.high)}`;
        t.lastSentMs = performance.now();
        t.lastKey = activeKey;
        sendWsJson({
          type: 'tune',
          freq_khz: cur.tunedFreqHz / 1000,
          mode: cur.demodMode,
          low_cut: cur.passband.low,
          high_cut: cur.passband.high,
        });

        const w = wfWindowRef.current;
        if (
          w.spanHz > 0 &&
          (cur.tunedFreqHz < w.startHz + w.spanHz * 0.04 ||
            cur.tunedFreqHz > w.startHz + w.spanHz * 0.96)
        ) {
          sendWsJson({
            type: 'waterfall',
            zoom: cur.zoom,
            center_khz: cur.tunedFreqHz / 1000,
            speed: 2,
          });
        }
      };

      const elapsed = performance.now() - t.lastSentMs;
      if (forceImmediate || elapsed >= 75) {
        sendNow();
      } else if (t.timerId === null) {
        t.timerId = window.setTimeout(sendNow, Math.max(10, 75 - elapsed));
      }
    },
    [sendWsJson],
  );

  // Cleanup any pending tune throttle timer on unmount or disconnect
  useEffect(() => {
    if (streamState !== 'connected') {
      const t = tuneThrottleRef.current;
      if (t.timerId !== null) {
        window.clearTimeout(t.timerId);
        t.timerId = null;
      }
      t.lastKey = '';
      return;
    }
    dispatchTuneWs(tunedFreqHz, demodMode, passband.low, passband.high, false);
  }, [tunedFreqHz, demodMode, passband.low, passband.high, streamState, dispatchTuneWs]);

  useEffect(() => {
    return () => {
      const t = tuneThrottleRef.current;
      if (t.timerId !== null) {
        window.clearTimeout(t.timerId);
        t.timerId = null;
      }
    };
  }, []);

  // Dynamic AGC command (no reconnect!)
  useEffect(() => {
    if (streamState !== 'connected') return;
    sendWsJson({
      type: 'agc',
      enabled: agcEnabled,
      hang: 0,
      thresh: -100,
      man_gain: manGain,
    });
  }, [agcEnabled, manGain, streamState, sendWsJson]);

  // 1-Click Live Decode Quick Strip WebSocket lifecycle (/ws/decoders/live fed via liveAudioTap)
  // Includes 15s keepalive ping + automatic clean reconnect (up to 3 retries after 1.5s) on 1006/unexpected close
  useEffect(() => {
    if (!quickDecodeOpen) {
      quickReconnectCountRef.current = 0;
      setQuickDecodeStatus('idle');
      return;
    }

    let cancelled = false;
    let reconnectTimer: number | null = null;
    setQuickDecodeStatus('connecting');
    setQuickDecodeError(null);
    setQuickTranscript('');
    setQuickTranslated('');
    setQuickCaptionHistory([]);
    setQuickHud({});
    quickLastWinRef.current = '';

    const ws = new WebSocket(getQuickDecodersWsUrl());
    quickDecodeWsRef.current = ws;

    const pcmQueue: Int16Array[] = [];
    let queuedSamples = 0;

    // 15-second keepalive ping so Vite WS proxy never closes an idle decoder socket (1006)
    const pingTimer = window.setInterval(() => {
      if (!cancelled && quickDecodeWsRef.current === ws && ws.readyState === WebSocket.OPEN) {
        try {
          ws.send(JSON.stringify({ type: 'ping' }));
        } catch {
          // ignore
        }
      }
    }, 15_000);

    ws.onopen = () => {
      if (cancelled || quickDecodeWsRef.current !== ws) return;
      quickReconnectCountRef.current = 0;
      setQuickDecodeStatus('live');
      setQuickDecodeError(null);
      setQuickDecodeNote(null);
      const cfg = quickConfigRef.current;
      const curFreq = latestRef.current.tunedFreqHz;
      quickLastConfigFreqRef.current = curFreq;
      const buildQuickParams = (m: QuickDecodeMode, lang: string): Record<string, unknown> => {
        if (m === 'auto') return { language: lang, auto_tune: true };
        if (m === 'voice_stt') return { language: lang };
        if (m === 'rtty') return { auto_tune: true };
        if (m === 'sstv') return { sstv_mode: 'auto' };
        if (m === 'noaa_apt') return { false_color: false };
        return {};
      };
      ws.send(
        JSON.stringify({
          type: 'config',
          mode: cfg.mode,
          sample_rate: quickSampleRateRef.current || 12000,
          freq_hz: curFreq,
          params: buildQuickParams(cfg.mode, cfg.sourceLang),
          auto_translate: cfg.translate,
          target_lang: 'en',
          source_lang: cfg.sourceLang,
          translate_provider: 'auto',
          binary_format: 'pcm16',
          emit_interval_seconds: 0.75,
        }),
      );
    };

    ws.onmessage = (ev: MessageEvent) => {
      if (cancelled || quickDecodeWsRef.current !== ws || typeof ev.data !== 'string') return;
      try {
        const msg = JSON.parse(ev.data) as Record<string, unknown>;
        if (msg.type === 'pong') return;
        if (msg.type === 'status') {
          if (msg.state === 'transcribing') {
            setQuickDecodeNote(
              typeof msg.message === 'string' && msg.message.trim()
                ? msg.message.trim()
                : 'Transcribing live voice...',
            );
          }
          return;
        }
        if (msg.type === 'error' || msg.error) {
          setQuickDecodeError(String(msg.error ?? msg.message ?? 'Live decode error'));
          return;
        }
        const meta = (msg.metadata as Record<string, unknown> | undefined) ?? undefined;
        const cls = (msg.classification as Record<string, unknown> | undefined) ?? undefined;
        const eibiStation =
          typeof meta?.eibi_station === 'string' && meta.eibi_station.trim()
            ? meta.eibi_station.trim()
            : undefined;
        const eibiLang =
          typeof meta?.eibi_lang_hint === 'string' && meta.eibi_lang_hint.trim()
            ? meta.eibi_lang_hint.trim()
            : undefined;
        const detLang =
          typeof msg.detected_lang === 'string' && msg.detected_lang.trim()
            ? msg.detected_lang.trim()
            : typeof meta?.detected_language === 'string' && meta.detected_language.trim()
              ? meta.detected_language.trim()
              : typeof meta?.language === 'string' && meta.language.trim()
                ? meta.language.trim()
                : eibiLang;

        const rec =
          meta?.recommended_params && typeof meta.recommended_params === 'object'
            ? (meta.recommended_params as Record<string, unknown>)
            : undefined;
        const rttyBaudVal =
          typeof rec?.baud === 'number'
            ? rec.baud
            : typeof meta?.baud === 'number'
              ? meta.baud
              : undefined;
        const rttyShiftVal =
          typeof rec?.shift_hz === 'number'
            ? rec.shift_hz
            : typeof meta?.shift_hz === 'number'
              ? meta.shift_hz
              : undefined;
        const rttyInvVal =
          typeof rec?.inverted === 'boolean'
            ? rec.inverted
            : typeof meta?.inverted === 'boolean'
              ? meta.inverted
              : undefined;
        const isEncVal =
          typeof meta?.likely_encrypted_or_sync === 'boolean'
            ? meta.likely_encrypted_or_sync
            : undefined;
        const autoNoteVal =
          typeof meta?.auto_tune_note === 'string' && meta.auto_tune_note.trim()
            ? meta.auto_tune_note.trim()
            : undefined;
        const rttySummaryNext =
          rttyBaudVal !== undefined && rttyShiftVal !== undefined
            ? `${rttyBaudVal}bd/${Math.round(rttyShiftVal)}Hz${
                rttyInvVal && !isEncVal ? ' INV' : ''
              }`
            : undefined;

        setQuickHud((prev) => ({
          toneHz:
            typeof meta?.tone_hz === 'number'
              ? meta.tone_hz
              : typeof cls?.peak_freq_hz === 'number'
                ? cls.peak_freq_hz
                : prev.toneHz,
          wpm: typeof meta?.wpm === 'number' ? meta.wpm : prev.wpm,
          snrDb:
            typeof meta?.snr_db === 'number'
              ? meta.snr_db
              : typeof cls?.snr_db === 'number'
                ? cls.snr_db
                : prev.snrDb,
          family:
            typeof cls?.family === 'string'
              ? cls.family
              : typeof cls?.classification === 'string'
                ? cls.classification
                : prev.family,
          eibiStation: eibiStation ?? prev.eibiStation,
          detectedLang: detLang ?? prev.detectedLang,
          langProb:
            typeof meta?.language_probability === 'number'
              ? meta.language_probability
              : prev.langProb,
          sttModel:
            typeof meta?.model === 'string' && meta.model.trim()
              ? meta.model.trim()
              : prev.sttModel,
          autoTuneNote: autoNoteVal ?? prev.autoTuneNote,
          likelyEncrypted: isEncVal ?? prev.likelyEncrypted,
          rttySummary: rttySummaryNext ?? prev.rttySummary,
        }));

        const activeMode = quickConfigRef.current.mode;
        if (typeof msg.image_b64 === 'string' && msg.image_b64.length > 0) {
          setQuickImage({
            b64: msg.image_b64,
            mime: typeof msg.image_mime === 'string' ? msg.image_mime : 'image/png',
            mode: String(msg.mode ?? activeMode),
            w: typeof msg.image_width === 'number' ? msg.image_width : undefined,
            h: typeof msg.image_height === 'number' ? msg.image_height : undefined,
          });
        }

        const delta = typeof msg.delta_text === 'string' ? msg.delta_text.trim() : '';
        const winTxt = typeof msg.window_text === 'string' ? msg.window_text.trim() : '';
        const respMode = String(msg.mode ?? activeMode).toLowerCase();
        const clsFamily =
          typeof cls?.family === 'string'
            ? cls.family.trim()
            : typeof cls?.classification === 'string'
              ? cls.classification.trim()
              : '';
        const clsReason = typeof cls?.reason === 'string' ? cls.reason.trim() : '';

        const metaNote =
          typeof meta?.note === 'string' && meta.note.trim()
            ? meta.note.trim()
            : typeof msg.note === 'string' && msg.note.trim()
              ? msg.note.trim()
              : null;

        // Never render raw classifier descriptions (e.g. "Voice-band modulated spectrum...") as transcripts!
        const isClassifyOnlyFrame =
          respMode === 'classify' ||
          (delta.length > 0 &&
            (delta === clsReason ||
              /^voice-band modulated spectrum/i.test(delta) ||
              (clsReason.length > 10 && delta.includes(clsReason))));

        if (isClassifyOnlyFrame) {
          if (metaNote) {
            setQuickDecodeNote(metaNote);
          } else if (/voice/i.test(clsFamily)) {
            setQuickDecodeNote('Voice detected — transcribing (5.5s window)…');
          } else if (clsFamily) {
            setQuickDecodeNote(`${clsFamily} detected — decoding…`);
          }
          return;
        }

        const useWin =
          !delta &&
          winTxt.length > 0 &&
          (respMode === 'time_signal' ||
            respMode === 'wspr_ft8' ||
            respMode === 'ctcss') &&
          winTxt !== quickLastWinRef.current;
        if (useWin) quickLastWinRef.current = winTxt;

        const piece = delta || (useWin ? winTxt : '');

        const translatedText =
          typeof msg.translated_text === 'string' && msg.translated_text.trim()
            ? msg.translated_text.trim()
            : '';

        if (piece) {
          setQuickDecodeNote(null);
          setQuickTranscript((prev) => `${prev ? `${prev} ` : ''}${piece}`.slice(-320));
          const ts = new Date().toISOString().slice(11, 19) + 'Z';
          setQuickCaptionHistory((prev) => [
            {
              id: `${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
              ts,
              lang: detLang,
              station: eibiStation,
              original: piece,
              translated: translatedText || undefined,
            },
            ...prev,
          ].slice(0, 6));
        } else if (metaNote) {
          setQuickDecodeNote(metaNote);
        } else if (
          (respMode === 'voice_stt' || activeMode === 'auto') &&
          /voice/i.test(clsFamily)
        ) {
          setQuickDecodeNote('Voice detected — transcribing (5.5s window)…');
        }
        if (translatedText) {
          setQuickTranslated(translatedText);
        }
      } catch {
        // Ignore malformed frame
      }
    };

    ws.onerror = () => {
      if (cancelled || quickDecodeWsRef.current !== ws) return;
      // onclose handles clean auto-reconnect or terminal error
    };

    ws.onclose = (ev) => {
      if (cancelled || quickDecodeWsRef.current !== ws) return;
      window.clearInterval(pingTimer);
      quickDecodeWsRef.current = null;

      if (ev.code !== 1000 && quickReconnectCountRef.current < 3) {
        quickReconnectCountRef.current += 1;
        const attempt = quickReconnectCountRef.current;
        setQuickDecodeStatus('connecting');
        setQuickDecodeError(null);
        setQuickTranscript('');
        setQuickTranslated('');
        setQuickCaptionHistory([]);
        setQuickHud({});
        setQuickDecodeNote(`Decoder reconnecting (${attempt}/3)...`);
        reconnectTimer = window.setTimeout(() => {
          if (!cancelled) {
            setQuickReconnectSeq((s) => s + 1);
          }
        }, 1500);
        return;
      }

      if (ev.code !== 1000) {
        setQuickDecodeStatus('error');
        setQuickDecodeError(ev.reason || `Decoder disconnected (${ev.code})`);
      } else {
        setQuickDecodeStatus('idle');
      }
    };

    const unsub = liveAudioTap.subscribe((pkt) => {
      quickSampleRateRef.current = pkt.sampleRate;
      pcmQueue.push(pkt.samples);
      queuedSamples += pkt.samples.length;
    });

    const flush = window.setInterval(() => {
      if (ws.readyState !== WebSocket.OPEN || queuedSamples === 0) return;
      const merged = new Int16Array(queuedSamples);
      let off = 0;
      for (const c of pcmQueue) {
        merged.set(c, off);
        off += c.length;
      }
      pcmQueue.length = 0;
      queuedSamples = 0;
      ws.send(merged.buffer);
    }, 250);

    return () => {
      cancelled = true;
      window.clearInterval(pingTimer);
      window.clearInterval(flush);
      if (reconnectTimer !== null) {
        window.clearTimeout(reconnectTimer);
      }
      unsub();
      ws.onopen = null;
      ws.onmessage = null;
      ws.onerror = null;
      ws.onclose = null;
      if (ws.readyState === WebSocket.OPEN) {
        try {
          ws.close(1000, 'quick strip stop');
        } catch {
          // ignore
        }
      }
      if (quickDecodeWsRef.current === ws) {
        quickDecodeWsRef.current = null;
      }
    };
  }, [quickDecodeOpen, quickReconnectSeq]);

  // Dynamic live mode/language/translate reconfigure on Quick Strip without reconnecting WS
  useEffect(() => {
    const ws = quickDecodeWsRef.current;
    if (!quickDecodeOpen || !ws || ws.readyState !== WebSocket.OPEN) return;
    quickLastWinRef.current = '';
    const curFreq = latestRef.current.tunedFreqHz;
    quickLastConfigFreqRef.current = curFreq;
    ws.send(
      JSON.stringify({
        type: 'config',
        mode: quickDecodeMode,
        sample_rate: quickSampleRateRef.current || 12000,
        freq_hz: curFreq,
        params:
          quickDecodeMode === 'auto'
            ? { language: quickDecodeSourceLang, auto_tune: true }
            : quickDecodeMode === 'voice_stt'
              ? { language: quickDecodeSourceLang }
              : quickDecodeMode === 'rtty'
                ? { auto_tune: true }
                : quickDecodeMode === 'sstv'
                  ? { sstv_mode: 'auto' }
                  : quickDecodeMode === 'noaa_apt'
                    ? { false_color: false }
                    : {},
        auto_translate: quickDecodeTranslate,
        target_lang: 'en',
        source_lang: quickDecodeSourceLang,
        translate_provider: 'auto',
        binary_format: 'pcm16',
        emit_interval_seconds: 0.75,
      }),
    );
    ws.send(JSON.stringify({ type: 'reset', cmd: 'reset' }));
  }, [quickDecodeOpen, quickDecodeMode, quickDecodeSourceLang, quickDecodeTranslate]);

  // Re-sync freq_hz + reset live decoder when user tunes >= 2 kHz to a new station (EiBi lang hint + sticky lock)
  useEffect(() => {
    const ws = quickDecodeWsRef.current;
    if (!quickDecodeOpen || !ws || ws.readyState !== WebSocket.OPEN) return;
    if (Math.abs(tunedFreqHz - quickLastConfigFreqRef.current) < 2000) return;

    quickLastConfigFreqRef.current = tunedFreqHz;
    quickLastWinRef.current = '';
    setQuickTranscript('');
    setQuickTranslated('');
    setQuickCaptionHistory([]);
    setQuickDecodeNote(null);
    setQuickHud({});

    const cfg = quickConfigRef.current;
    ws.send(
      JSON.stringify({
        type: 'config',
        mode: cfg.mode,
        sample_rate: quickSampleRateRef.current || 12000,
        freq_hz: tunedFreqHz,
        params:
          cfg.mode === 'auto'
            ? { language: cfg.sourceLang, auto_tune: true }
            : cfg.mode === 'voice_stt'
              ? { language: cfg.sourceLang }
              : cfg.mode === 'rtty'
                ? { auto_tune: true }
                : cfg.mode === 'sstv'
                  ? { sstv_mode: 'auto' }
                  : cfg.mode === 'noaa_apt'
                    ? { false_color: false }
                    : {},
        auto_translate: cfg.translate,
        target_lang: 'en',
        source_lang: cfg.sourceLang,
        translate_provider: 'auto',
        binary_format: 'pcm16',
        emit_interval_seconds: 0.75,
      }),
    );
    ws.send(JSON.stringify({ type: 'reset' }));
  }, [quickDecodeOpen, tunedFreqHz]);

  const applyZoom = useCallback(
    (nextZoomRaw: number) => {
      const maxZoom = streamReceiverInfo?.zoom_max ?? 14;
      const nextZoom = Math.max(0, Math.min(maxZoom, Math.round(nextZoomRaw)));
      setZoom(nextZoom);
      if (
        streamStateRef.current === 'connected' &&
        wsRef.current?.readyState === WebSocket.OPEN
      ) {
        sendWsJson({
          type: 'waterfall',
          zoom: nextZoom,
          center_khz: latestRef.current.tunedFreqHz / 1000,
          speed: 2,
        });
      }
    },
    [sendWsJson, streamReceiverInfo?.zoom_max],
  );

  const handleZoomDelta = useCallback(
    (delta: 1 | -1) => {
      applyZoom(latestRef.current.zoom + delta);
    },
    [applyZoom],
  );

  const handleCanvasTune = useCallback(
    (freqHz: number, isFinal = false) => {
      audioRef.current?.ensureStarted();
      setTunedFreq(freqHz);
      if (isFinal) {
        latestRef.current.tunedFreqHz = freqHz;
        dispatchTuneWs(
          freqHz,
          latestRef.current.demodMode,
          latestRef.current.passband.low,
          latestRef.current.passband.high,
          true,
        );
      }
    },
    [setTunedFreq, dispatchTuneWs],
  );

  const handlePassbandChange = useCallback(
    (lowHz: number, highHz: number, isFinal = false) => {
      audioRef.current?.ensureStarted();
      setPassband(lowHz, highHz);
      if (isFinal) {
        latestRef.current.passband = { low: Math.round(lowHz), high: Math.round(highHz) };
        dispatchTuneWs(
          latestRef.current.tunedFreqHz,
          latestRef.current.demodMode,
          lowHz,
          highHz,
          true,
        );
      }
    },
    [setPassband, dispatchTuneWs],
  );

  const handleBandSelect = useCallback(
    (freqHz: number, lowHz: number, highHz: number, isFinal = false) => {
      audioRef.current?.ensureStarted();
      setTunedFreq(freqHz);
      setPassband(lowHz, highHz);
      latestRef.current.tunedFreqHz = Math.round(freqHz);
      latestRef.current.passband = { low: Math.round(lowHz), high: Math.round(highHz) };
      dispatchTuneWs(freqHz, latestRef.current.demodMode, lowHz, highHz, isFinal);
    },
    [setTunedFreq, setPassband, dispatchTuneWs],
  );

  // Rank up to 8 live streamable candidates (KiwiSDR + Web-888) covering tunedFreqHz & launch store-driven failover
  const handleAutoConnectBest = useCallback(async () => {
    audioRef.current?.ensureStarted();
    autoHopCountRef.current = 0;
    setAutoConnecting(true);
    setAutoConnectNotice(null);

    let pool = useIntelStore.getState().receivers;
    if (pool.length === 0) {
      await refreshReceivers(false);
      pool = useIntelStore.getState().receivers;
    }

    const st = useIntelStore.getState();
    const currentFreq = st.tunedFreqHz;
    const anchor = st.targetPin ?? st.mapCenter;
    const isNotFailed = (rx: SdrReceiver) => {
      if (failedReceiverIdsRef.current.has(rx.id)) return false;
      if (rx.url && failedReceiverUrlsRef.current.has(rx.url.trim().toLowerCase())) {
        return false;
      }
      const verifiedBand = staleBandByIdRef.current.get(rx.id);
      if (
        verifiedBand &&
        (currentFreq < verifiedBand.minHz || currentFreq > verifiedBand.maxHz)
      ) {
        return false;
      }
      return true;
    };
    const freshPool = pool.filter(isNotFailed);
    const freshMatches = matchedReceivers.filter((m) => isNotFailed(m.receiver));

    // 1. Geo-proximity ranked live streamable nodes near targetPin ?? mapCenter covering exact tunedFreqHz
    let candidates = rankStreamableCandidates(
      freshPool,
      freshMatches,
      currentFreq,
      8,
      anchor,
    );
    if (candidates.length === 0) {
      const retryCandidates = rankStreamableCandidates(
        pool,
        matchedReceivers,
        currentFreq,
        8,
        anchor,
      );
      if (retryCandidates.length > 0) {
        failedReceiverIdsRef.current.clear();
        failedReceiverUrlsRef.current.clear();
        candidates = retryCandidates;
      }
    }

    if (candidates.length > 0) {
      const started = startAutoConnect(candidates, currentFreq);
      if (!started) {
        setAutoConnecting(false);
      }
      return;
    }

    // 2. Zero live streamable SDRs cover this frequency (e.g. >300 MHz UHF/SHF) -> clear notice + HF fallback
    let fallbackCandidates = rankStreamableCandidates(
      freshPool,
      freshMatches,
      10_000_000,
      8,
      anchor,
    );
    if (fallbackCandidates.length === 0) {
      failedReceiverIdsRef.current.clear();
      failedReceiverUrlsRef.current.clear();
      fallbackCandidates = rankStreamableCandidates(
        pool,
        matchedReceivers,
        10_000_000,
        8,
        anchor,
      );
    }

    if (fallbackCandidates.length === 0) {
      setAutoConnecting(false);
      setStreamStatus('error', {
        error: 'No online streamable SDR nodes available in catalog right now.',
        isSimulated: false,
      });
      return;
    }

    setAutoConnectNotice(
      `No live streamable SDR covers ${formatFrequency(currentFreq, 2)} — connecting best HF SDR at 10.0 MHz (use Synth Test for UHF/SHF)`,
    );
    window.setTimeout(() => setAutoConnectNotice(null), 7000);
    startAutoConnect(fallbackCandidates, 10_000_000, 'am');
  }, [matchedReceivers, refreshReceivers, setStreamStatus, startAutoConnect]);

  const noticeTimerRef = useRef<number | null>(null);
  const flashNotice = useCallback((msg: string, ms = 6500) => {
    if (noticeTimerRef.current !== null) {
      window.clearTimeout(noticeTimerRef.current);
      noticeTimerRef.current = null;
    }
    setAutoConnectNotice(msg);
    noticeTimerRef.current = window.setTimeout(() => {
      setAutoConnectNotice(null);
      noticeTimerRef.current = null;
    }, ms);
  }, []);
  const flashNoticeRef = useRef(flashNotice);
  flashNoticeRef.current = flashNotice;

  useEffect(() => {
    return () => {
      if (noticeTimerRef.current !== null) {
        window.clearTimeout(noticeTimerRef.current);
      }
    };
  }, []);

  // Honor store-level requestQuickDecode(...) from Mission Cards or external callers
  useEffect(() => {
    if (quickDecodeRequestedSeq === 0) return;
    setQuickDecodeOpen(true);
    if (
      quickDecodeRequestedMode &&
      QUICK_DECODE_MODES.some((m) => m.id === quickDecodeRequestedMode)
    ) {
      setQuickDecodeMode(quickDecodeRequestedMode as QuickDecodeMode);
    }
    if (quickDecodeRequestedTranslate !== null) {
      setQuickDecodeTranslate(quickDecodeRequestedTranslate);
    }
  }, [
    quickDecodeRequestedSeq,
    quickDecodeRequestedMode,
    quickDecodeRequestedTranslate,
  ]);

  // Dismiss Presets / DSP popovers when clicking outside
  useEffect(() => {
    if (!presetsOpen && !dspToolsOpen) return;
    const onPointerDown = (e: PointerEvent) => {
      const target = e.target as Node | null;
      if (!target) return;
      if (
        presetsOpen &&
        !presetsPopRef.current?.contains(target) &&
        !presetsBtnRef.current?.contains(target)
      ) {
        setPresetsOpen(false);
      }
      if (
        dspToolsOpen &&
        !dspPopRef.current?.contains(target) &&
        !dspBtnRef.current?.contains(target)
      ) {
        setDspToolsOpen(false);
      }
    };
    window.addEventListener('pointerdown', onPointerDown, true);
    return () => window.removeEventListener('pointerdown', onPointerDown, true);
  }, [presetsOpen, dspToolsOpen]);

  const handleStartSynth = useCallback(() => {
    cancelPendingTune();
    pendingStrongestPeakFramesRef.current = 0;
    autoHopCountRef.current = 0;
    clearAutoConnect();
    setAutoConnecting(false);
    setDspToolsOpen(false);
    audioRef.current?.ensureStarted();
    startSimulatedStream(latestRef.current.tunedFreqHz, latestRef.current.demodMode);
  }, [cancelPendingTune, clearAutoConnect, startSimulatedStream]);

  const handleDisconnect = useCallback(() => {
    cancelPendingTune();
    pendingStrongestPeakFramesRef.current = 0;
    autoHopCountRef.current = 0;
    streamStateRef.current = 'disconnected';
    clearAutoConnect();
    setAutoConnecting(false);
    disconnectStream();
  }, [cancelPendingTune, clearAutoConnect, disconnectStream]);

  const handlePresetClick = useCallback(
    (preset: QuickPreset) => {
      audioRef.current?.ensureStarted();
      setPresetsOpen(false);
      const res = smartTuneOrAutoHop(preset.freqHz, preset.mode, undefined, {
        passband: preset.passband,
        reason: preset.label,
      });
      if (preset.decodeMode) {
        requestQuickDecode(preset.decodeMode, { autoTranslate: false });
      }
      if (res.switched) {
        flashNotice(
          `Switching SDR for ${preset.label} (${formatFrequency(preset.freqHz, 2)})…`,
          7000,
        );
      } else if (res.noCoverage) {
        flashNotice(
          `No live public SDR covers ${formatFrequency(preset.freqHz, 2)} — click Synth Test to preview`,
          7000,
        );
      }
    },
    [smartTuneOrAutoHop, flashNotice],
  );

  const handlePeakSnap = useCallback(() => {
    audioRef.current?.ensureStarted();
    const curFreq = latestRef.current.tunedFreqHz;
    const peak = waterfallRef.current?.findPeakNear(curFreq, 4000);
    if (!peak) {
      flashNotice('Peak Snap needs live waterfall bins — connect an SDR first', 3500);
      return;
    }
    handleCanvasTune(peak.freqHz, true);
    flashNotice(
      `Peak Snap (AFC) → ${formatFrequency(peak.freqHz, 2)} (${peak.dbm.toFixed(1)} dBm)`,
      3500,
    );
  }, [handleCanvasTune, flashNotice]);

  // Helper to ensure receivers catalog is populated before launching a Mission Card
  const ensureReceiversPool = useCallback(async () => {
    let pool = useIntelStore.getState().receivers;
    if (pool.length === 0) {
      await refreshReceivers(false);
      pool = useIntelStore.getState().receivers;
    }
    return pool;
  }, [refreshReceivers]);

  // Mission Card 1: Auto-Tune Nearest Live Radio -> nearest drop-free SDR + auto-lock strongest peak
  const handleMissionNearest = useCallback(async () => {
    audioRef.current?.ensureStarted();
    autoHopCountRef.current = 0;
    setAutoConnecting(true);
    const pool = await ensureReceiversPool();
    const st = useIntelStore.getState();
    const anchor = st.targetPin ?? st.mapCenter;
    const startFreq =
      st.tunedFreqHz >= 100_000 && st.tunedFreqHz <= 30_000_000
        ? st.tunedFreqHz
        : 10_000_000;
    const candidates = rankStreamableCandidates(
      pool,
      st.matchedReceivers,
      startFreq,
      8,
      anchor,
    );
    if (candidates.length === 0) {
      setAutoConnecting(false);
      flashNotice('No online streamable SDRs available — try Synth Test');
      return;
    }
    pendingStrongestPeakFramesRef.current = 3;
    setZoom(0);
    startAutoConnect(candidates, startFreq, 'am');
  }, [ensureReceiversPool, startAutoConnect, flashNotice]);

  // Mission Card 2: Military Air & HFGCS Watch -> Military Ops map + regional mil USB + LIVE DECODE
  const handleMissionMilitary = useCallback(async () => {
    audioRef.current?.ensureStarted();
    autoHopCountRef.current = 0;
    pendingStrongestPeakFramesRef.current = 0;
    applyMapPreset('military');
    setAutoConnecting(true);

    const pool = await ensureReceiversPool();
    const st = useIntelStore.getState();
    const anchor = st.targetPin ?? st.mapCenter;
    let milFreq = 8_992_000;
    let milLabel = 'USAF HFGCS 8,992 kHz USB';
    if (anchor.lon < -40) {
      milFreq = 6_754_000;
      milLabel = 'Trenton Military 6,754 kHz USB';
    } else if (anchor.lon >= -15 && anchor.lon <= 35 && anchor.lat >= 35) {
      milFreq = 5_450_000;
      milLabel = 'RAF Volmet 5,450 kHz USB';
    }

    const candidates = rankStreamableCandidates(
      pool,
      st.matchedReceivers,
      milFreq,
      8,
      anchor,
    );
    requestQuickDecode('auto', { autoTranslate: true });
    if (candidates.length === 0) {
      setAutoConnecting(false);
      setTunedFreq(milFreq);
      setDemodMode('usb');
      flashNotice('No online streamable SDRs found for Military HF — try Synth Test');
      return;
    }
    flashNotice(`Launching ${milLabel} + Military Ops Map + Live Decode`, 5500);
    startAutoConnect(candidates, milFreq, 'usb');
  }, [
    applyMapPreset,
    ensureReceiversPool,
    requestQuickDecode,
    startAutoConnect,
    setTunedFreq,
    setDemodMode,
    flashNotice,
  ]);

  // Best currently ON AIR shortwave broadcast (memoized for Mission Card #3 subtitle & action)
  const bestLiveBroadcast = useMemo(
    () => pickBestLiveBroadcast(eibiEntries),
    [eibiEntries],
  );

  // Mission Card 3: Live World Shortwave -> English -> strong live ON AIR EiBi broadcast + LIVE DECODE (AUTO + EN)
  const handleMissionShortwave = useCallback(async () => {
    audioRef.current?.ensureStarted();
    autoHopCountRef.current = 0;
    pendingStrongestPeakFramesRef.current = 0;
    setAutoConnecting(true);

    const pool = await ensureReceiversPool();
    const st = useIntelStore.getState();
    const anchor = st.targetPin ?? st.mapCenter;
    const pick = pickBestLiveBroadcast(st.eibiEntries);
    const freqHz = pick?.freq_hz ?? 9_630_000;
    const stationLabel = pick
      ? `${pick.station} (${(pick.freq_hz / 1000).toFixed(0)} kHz${pick.language ? ` · ${pick.language}` : ''})`
      : 'CNR 1 Shortwave (9,630 kHz)';

    const candidates = rankStreamableCandidates(
      pool,
      st.matchedReceivers,
      freqHz,
      8,
      anchor,
    );
    requestQuickDecode('auto', { autoTranslate: true });
    if (candidates.length === 0) {
      setAutoConnecting(false);
      setTunedFreq(freqHz);
      setDemodMode('am');
      flashNotice('No online streamable SDRs found — try Synth Test');
      return;
    }
    flashNotice(`Tuning ${stationLabel} → Live English Captions`, 6000);
    startAutoConnect(candidates, freqHz, 'am');
  }, [
    ensureReceiversPool,
    requestQuickDecode,
    startAutoConnect,
    setTunedFreq,
    setDemodMode,
    flashNotice,
  ]);

  // Mission Card 4: Jupiter & 40-60 MHz Wideband -> nearest 0-61 MHz Web-888 at 20.1M or 40.0M
  const handleMissionWideband = useCallback(
    async (overrideFreqHz?: number) => {
      audioRef.current?.ensureStarted();
      autoHopCountRef.current = 0;
      pendingStrongestPeakFramesRef.current = 0;
      setAutoConnecting(true);

      const targetFreq = overrideFreqHz ?? widebandMissionFreqHz;
      const pool = await ensureReceiversPool();
      const st = useIntelStore.getState();
      const anchor = st.targetPin ?? st.mapCenter;

      // Always prefer a true wideband 0-61 MHz Web-888 (skipping any stale-directory nodes proven <40 MHz)
      const widebandPool = pool.filter((rx) => {
        if (rx.freq_max_hz < 40_000_000) return false;
        if (!rx.streamable && !isLongLivedOpenSdr(rx)) return false;
        const verifiedBand = staleBandByIdRef.current.get(rx.id);
        if (verifiedBand && verifiedBand.maxHz < Math.max(40_000_000, targetFreq)) {
          return false;
        }
        return true;
      });
      let candidates = rankStreamableCandidates(
        widebandPool,
        st.matchedReceivers,
        Math.max(40_000_000, targetFreq),
        8,
        anchor,
      );
      if (candidates.length === 0) {
        candidates = rankStreamableCandidates(
          pool,
          st.matchedReceivers,
          targetFreq,
          8,
          anchor,
        );
      }
      if (candidates.length === 0) {
        setAutoConnecting(false);
        setTunedFreq(targetFreq);
        setDemodMode('am');
        flashNotice(
          `No live 0–61 MHz Web-888 currently online — click Synth Test for ${formatFrequency(targetFreq, 1)}`,
          6500,
        );
        return;
      }
      flashNotice(
        `Connecting wideband ${candidates[0].name} at ${formatFrequency(targetFreq, 2)}`,
        5500,
      );
      startAutoConnect(candidates, targetFreq, 'am');
    },
    [
      widebandMissionFreqHz,
      ensureReceiversPool,
      startAutoConnect,
      setTunedFreq,
      setDemodMode,
      flashNotice,
    ],
  );

  // Global RF Keyboard Shortcuts (strictly ignored inside inputs, textareas, selects, contentEditable)
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      const target = e.target as HTMLElement | null;
      const tag = target?.tagName?.toUpperCase() ?? '';
      if (
        tag === 'INPUT' ||
        tag === 'TEXTAREA' ||
        tag === 'SELECT' ||
        target?.isContentEditable
      ) {
        return;
      }

      if (e.key === 'Escape') {
        if (presetsOpen || dspToolsOpen || bookmarkOpen) {
          setPresetsOpen(false);
          setDspToolsOpen(false);
          setBookmarkOpen(false);
        }
        return;
      }

      const lower = e.key.toLowerCase();
      if (lower === 'm') {
        e.preventDefault();
        audioRef.current?.ensureStarted();
        setMuted((v) => !v);
      } else if (e.key === '[' || e.key === 'ArrowLeft') {
        e.preventDefault();
        const step = e.shiftKey ? -5_000 : -1_000;
        handleCanvasTune(latestRef.current.tunedFreqHz + step, true);
      } else if (e.key === ']' || e.key === 'ArrowRight') {
        e.preventDefault();
        const step = e.shiftKey ? 5_000 : 1_000;
        handleCanvasTune(latestRef.current.tunedFreqHz + step, true);
      } else if (e.key === '+' || e.key === '=') {
        e.preventDefault();
        handleZoomDelta(1);
      } else if (e.key === '-' || e.key === '_') {
        e.preventDefault();
        handleZoomDelta(-1);
      } else if (lower === 's') {
        e.preventDefault();
        const snapped = Math.max(
          5000,
          Math.round(latestRef.current.tunedFreqHz / 5000) * 5000,
        );
        handleCanvasTune(snapped, true);
      } else if (lower === 'l') {
        e.preventDefault();
        audioRef.current?.ensureStarted();
        setQuickDecodeOpen((v) => !v);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [presetsOpen, dspToolsOpen, bookmarkOpen, handleCanvasTune, handleZoomDelta]);

  const handleAutoLevel = () => {
    const level = waterfallRef.current?.autoLevel();
    if (level) {
      setMinDb(level.minDb);
      setMaxDb(level.maxDb);
    }
  };

  const handleToggleRecord = () => {
    const engine = audioRef.current;
    if (!engine) return;
    if (audioStats.isRecording) {
      const result = engine.stopRecording();
      if (result) {
        AudioEngine.downloadWav(result);
      }
    } else {
      engine.ensureStarted();
      engine.startRecording({
        freqHz: tunedFreqHz,
        mode: demodMode,
        receiverName: activeStreamReceiver?.name ?? (isSimulated ? 'synth' : 'redeemed-intel'),
      });
    }
  };

  const handleSnapshot = () => {
    const ts = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19) + 'Z';
    const freqPart = `${(tunedFreqHz / 1000).toFixed(1)}kHz`;
    waterfallRef.current?.exportSnapshotPng(`redeemed-intel-spectrum-${freqPart}-${ts}.png`);
  };

  const handleOpenBookmark = () => {
    const defaultTitle = `${formatFrequency(tunedFreqHz, 2)} ${demodMode.toUpperCase()}${
      activeStreamReceiver ? ` via ${activeStreamReceiver.name}` : ''
    }`;
    setBmTitle(defaultTitle);
    setBmTags(`${demodMode},rf-intercept`);
    setBmNotes('');
    setBookmarkOpen((v) => !v);
  };

  const handleSaveBookmark = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!bmTitle.trim() || bmSaving) return;
    setBmSaving(true);
    try {
      await addBookmark({
        title: bmTitle.trim(),
        freq_hz: tunedFreqHz,
        mode: demodMode,
        receiver_id: activeStreamReceiver?.id ?? null,
        receiver_name:
          activeStreamReceiver?.name ?? (isSimulated ? 'Simulated Signal Synth' : null),
        lat: targetPin?.lat ?? activeStreamReceiver?.lat ?? null,
        lon: targetPin?.lon ?? activeStreamReceiver?.lon ?? null,
        smeter_dbm: smeterDbm,
        tags: bmTags
          .split(',')
          .map((t) => t.trim())
          .filter(Boolean),
        notes: bmNotes.trim() || null,
      });
      setBookmarkOpen(false);
      setBmSavedFlash(true);
      window.setTimeout(() => setBmSavedFlash(false), 2200);
    } finally {
      setBmSaving(false);
    }
  };

  // Build station markers in view for WaterfallCanvas (EiBi + Repeaters + Bookmarks)
  const canvasMarkers = useMemo<WaterfallMarker[]>(() => {
    const list: WaterfallMarker[] = [];
    const seenFreqs = new Set<number>();

    for (const bm of bookmarks) {
      const k = Math.round(bm.freq_hz / 500);
      seenFreqs.add(k);
      list.push({
        id: `bm-${bm.id}`,
        freqHz: bm.freq_hz,
        label: bm.title,
        sublabel: 'Intercept',
        color: '#f2be42',
        onAir: true,
      });
    }

    for (const rep of repeaters) {
      const k = Math.round(rep.freq_hz / 500);
      if (seenFreqs.has(k)) continue;
      seenFreqs.add(k);
      list.push({
        id: `rep-${rep.id}`,
        freqHz: rep.freq_hz,
        label: rep.callsign || rep.name,
        sublabel: rep.location ?? rep.band ?? undefined,
        color: '#e0a82e',
      });
    }

    // Prioritize ON AIR EiBi broadcasts
    for (const entry of eibiEntries) {
      if (!entry.on_air_now) continue;
      const k = Math.round(entry.freq_hz / 500);
      if (seenFreqs.has(k)) continue;
      seenFreqs.add(k);
      list.push({
        id: `eibi-${entry.freq_khz}-${entry.station}-${entry.time_utc}`,
        freqHz: entry.freq_hz,
        label: entry.station,
        sublabel: [entry.itu, entry.language].filter(Boolean).join(' · '),
        onAir: true,
      });
    }
    return list;
  }, [eibiEntries, repeaters, bookmarks]);

  // Live Station Identity Pill: closest ON AIR EiBi broadcast within ±2.5 kHz
  const activeEibiMatch = useMemo<EibiEntry | null>(() => {
    if (tunedFreqHz > 35_000_000) return null;
    let best: EibiEntry | null = null;
    let bestDiff = 2501;
    for (const entry of eibiEntries) {
      if (!entry.on_air_now) continue;
      const diff = Math.abs(entry.freq_hz - tunedFreqHz);
      if (diff <= 2500 && diff < bestDiff) {
        bestDiff = diff;
        best = entry;
      }
    }
    return best;
  }, [eibiEntries, tunedFreqHz]);

  // Does ANY online streamable public SDR cover the currently tuned frequency?
  const hasPublicSdrCoverage = useMemo(() => {
    if (receivers.length === 0) return true;
    return receivers.some(
      (rx) =>
        rx.online &&
        !rx.offline &&
        (rx.streamable || rx.type === 'kiwisdr' || rx.type === 'web888') &&
        rx.freq_min_hz <= tunedFreqHz &&
        tunedFreqHz <= rx.freq_max_hz,
    );
  }, [receivers, tunedFreqHz]);

  const showHfFmTrapHint = demodMode === 'nbfm' && tunedFreqHz < 28_000_000;
  const showBroadcastAmHint =
    !showHfFmTrapHint &&
    activeEibiMatch !== null &&
    !isUtilityEibiEntry(activeEibiMatch) &&
    demodMode !== 'am';
  const showNoCoverageHint = !isSimulated && !hasPublicSdrCoverage;

  // Regional Military Watch freq label for Mission Card #2 subtitle
  const milAnchor = targetPin ?? mapCenter;
  const milMissionLabel =
    milAnchor.lon < -40
      ? '6,754 kHz USB · Trenton Mil'
      : milAnchor.lon >= -15 && milAnchor.lon <= 35 && milAnchor.lat >= 35
        ? '5,450 kHz USB · RAF Volmet'
        : '8,992 kHz USB · USAF HFGCS';

  const rxInfoExtended = streamReceiverInfo as
    | (StreamReceiverInfo & {
        freq_min_hz?: number;
        freq_max_hz?: number;
        freq_offset_hz?: number;
      })
    | null;
  const effectiveRxMinHz =
    rxInfoExtended?.freq_min_hz ??
    (rxInfoExtended?.freq_offset_hz != null
      ? rxInfoExtended.freq_offset_hz
      : activeStreamReceiver?.freq_min_hz ?? 0);
  const effectiveRxMaxHz =
    rxInfoExtended?.freq_max_hz ??
    (rxInfoExtended?.bandwidth_hz != null
      ? (rxInfoExtended.freq_offset_hz ?? 0) + rxInfoExtended.bandwidth_hz
      : activeStreamReceiver?.freq_max_hz ?? 30_000_000);

  const outOfReceiverRange =
    streamDriver === 'kiwi' &&
    activeStreamReceiver !== null &&
    (tunedFreqHz < effectiveRxMinHz || tunedFreqHz > effectiveRxMaxHz);

  const hasFloatingHud =
    Boolean(activeEibiMatch) ||
    showHfFmTrapHint ||
    showBroadcastAmHint ||
    showNoCoverageHint ||
    outOfReceiverRange ||
    Boolean(autoConnectNotice);

  // Direct VFO input submit
  const commitFreqEdit = () => {
    const parsed = parseFrequencyInput(freqDraft);
    if (parsed !== null) {
      const res = smartTuneOrAutoHop(parsed);
      if (res.switched) {
        flashNotice(`Switching SDR for ${formatFrequency(parsed, 2)}…`, 6500);
      } else if (res.noCoverage) {
        flashNotice(
          `No live public SDR covers ${formatFrequency(parsed, 2)} — click Synth Test`,
          6500,
        );
      }
    }
    setEditingFreq(false);
  };

  const vfo = formatVfoPrimary(tunedFreqHz);
  const sMeter = formatSUnits(smeterDbm);
  const currentBwHz = Math.abs(passband.high - passband.low);

  return (
    <div className="relative flex flex-col h-full w-full min-h-0 bg-desk text-ink select-none overflow-hidden">
      {/* ===================================================================
          ROW 1: PRIMARY MISSION BAR (Status + Auto-Connect + Volume + Presets + Live Decode + DSP & Tools)
         =================================================================== */}
      <div
        data-testid="rf-mission-row"
        className="flex items-center justify-between gap-1 2xl:gap-1.5 px-1.5 2xl:px-2 py-1 border-b border-rule bg-paper overflow-x-auto shrink-0"
      >
        {/* Left: Honest Live/Sim/Error Status Badge + Primary Auto-Connect CTA + Stop */}
        <div className="flex items-center gap-1 2xl:gap-1.5 min-w-0 shrink-0">
          {streamState === 'connected' && !isSimulated && (
            <div
              className="inline-flex items-center gap-1 px-1.5 2xl:px-2 py-0.5 rounded border border-forest bg-forest-bg text-forest text-[10px] 2xl:text-[11px] font-mono-num font-semibold max-w-[115px] 2xl:max-w-[260px]"
              title={`LIVE RF · ${activeStreamReceiver?.name ?? 'KiwiSDR'}`}
            >
              <span className="w-2 h-2 rounded-full bg-forest animate-pulse shrink-0" />
              <span className="truncate">
                LIVE RF · {activeStreamReceiver?.name ?? 'KiwiSDR'}
              </span>
              {activeStreamReceiver?.snr_hf != null && (
                <span className="hidden 2xl:inline text-[10px] opacity-80 shrink-0">
                  {activeStreamReceiver.snr_hf}dB
                </span>
              )}
            </div>
          )}

          {isSimulated && (streamState === 'connected' || streamState === 'connecting') && (
            <div
              className="inline-flex items-center gap-1 px-1.5 2xl:px-2 py-0.5 rounded border border-gold bg-paper-alt text-gold text-[10px] 2xl:text-[11px] font-mono-num font-bold tracking-tight"
              title="SIMULATED TEST SIGNAL (OFFLINE/FULL-SPECTRUM SYNTH)"
            >
              <Sparkles className="w-3 h-3 shrink-0" />
              <span className="hidden 2xl:inline">
                SIMULATED TEST SIGNAL (OFFLINE/FULL-SPECTRUM SYNTH)
              </span>
              <span className="2xl:hidden">SYNTH TEST</span>
            </div>
          )}

          {streamState === 'connecting' && !isSimulated && (
            <div
              data-testid="autoconnect-progress"
              className="inline-flex items-center gap-1 px-1.5 2xl:px-2 py-0.5 rounded border border-brass bg-paper-alt text-gold text-[10px] 2xl:text-[11px] font-mono-num max-w-[140px] 2xl:max-w-[300px]"
            >
              <span className="w-2 h-2 rounded-full bg-gold animate-ping shrink-0" />
              <span className="truncate">
                {autoConnectProgress
                  ? `Auto ${autoConnectProgress.attempt}/${autoConnectProgress.total} · ${autoConnectProgress.currentName}`
                  : `CONNECTING · ${activeStreamReceiver?.name ?? 'SDR'}...`}
              </span>
            </div>
          )}

          {streamState === 'error' && (
            <div className="inline-flex items-center gap-1 px-1.5 2xl:px-2 py-0.5 rounded border border-crimson bg-crimson-bg text-crimson text-[10px] 2xl:text-[11px] font-mono-num max-w-[165px] 2xl:max-w-[340px]">
              <WifiOff className="w-3 h-3 shrink-0" />
              <span className="truncate" title={streamError ?? 'Stream failed'}>
                {streamError ?? 'Stream failed'}
              </span>
              <button
                type="button"
                data-testid="next-live-sdr-btn"
                onClick={handleAutoConnectBest}
                disabled={autoConnecting || Boolean(autoConnectProgress)}
                className="shrink-0 ml-0.5 px-1 py-0.5 rounded bg-gold text-[var(--gold-fg)] text-[9.5px] font-semibold hover:brightness-110 disabled:opacity-60 transition"
                title="Skip the failed SDR URL and connect to the next best live receiver"
              >
                Next SDR
              </button>
            </div>
          )}

          {streamState === 'disconnected' && (
            <div className="inline-flex items-center gap-1 px-1.5 2xl:px-2 py-0.5 rounded border border-rule bg-desk text-muted text-[10px] 2xl:text-[11px] font-mono-num">
              <span className="w-2 h-2 rounded-full bg-muted/60 shrink-0" />
              <span>STANDBY</span>
            </div>
          )}

          {/* Primary Gold CTA: 1-Click Geo-Proximity Auto-Connect */}
          <button
            type="button"
            data-testid="autoconnect-btn"
            onClick={handleAutoConnectBest}
            disabled={autoConnecting || Boolean(autoConnectProgress)}
            className="inline-flex items-center gap-1 px-1.5 2xl:px-2 py-0.5 rounded text-[10px] 2xl:text-[11px] font-semibold bg-gold text-[var(--gold-fg)] hover:brightness-110 disabled:opacity-60 transition shrink-0"
            title={
              targetPin
                ? `Connects nearest drop-free SDR covering tuned freq around map pin (${targetPin.lat.toFixed(1)}, ${targetPin.lon.toFixed(1)})`
                : `Connects nearest drop-free SDR covering tuned freq around map center (${mapCenter.lat.toFixed(1)}, ${mapCenter.lon.toFixed(1)})`
            }
          >
            <Zap className="w-3 h-3 shrink-0" />
            {autoConnectProgress ? (
              <span>
                Failover {autoConnectProgress.attempt}/{autoConnectProgress.total}...
              </span>
            ) : autoConnecting ? (
              <span>Hunting...</span>
            ) : streamState === 'error' ? (
              <span>Next SDR</span>
            ) : (
              <>
                <span className="hidden 2xl:inline">
                  {targetPin ? 'Auto-Connect Near Target' : 'Auto-Connect Near Map'}
                </span>
                <span className="2xl:hidden">Auto-Connect</span>
              </>
            )}
          </button>

          {streamState !== 'disconnected' && (
            <button
              type="button"
              onClick={handleDisconnect}
              className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded border border-crimson/60 bg-crimson-bg/70 text-crimson text-[10px] font-mono-num hover:bg-crimson-bg transition shrink-0"
              title="Disconnect active RF stream"
            >
              <Square className="w-2.5 h-2.5 fill-current" />
              Stop
            </button>
          )}
        </div>

        {/* Right: Prominent Audio Volume Capsule + Categorized Presets + LIVE DECODE + DSP & Tools */}
        <div className="flex items-center gap-1 2xl:gap-1.5 shrink-0">
          {/* AudioContext unlock button (only when browser suspends audio while connected & unmuted) */}
          {streamState === 'connected' && audioStats.isSuspended && !muted && (
            <button
              type="button"
              onClick={() => audioRef.current?.resume()}
              className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded border border-gold bg-gold text-[var(--gold-fg)] text-[9.5px] font-mono-num font-semibold animate-pulse shrink-0"
              title="Click to resume Web Audio playback"
            >
              <Volume2 className="w-3 h-3" />
              Audio
            </button>
          )}

          {/* Prominent Bordered Volume Control Capsule (Speaker/Mute + 80px Gold Slider + Live VOL % / MUTE) */}
          <div
            data-testid="volume-control-pill"
            className={`inline-flex items-center gap-1 2xl:gap-1.5 px-1.5 py-0.5 rounded border shrink-0 ${
              muted
                ? 'border-crimson/70 bg-crimson-bg/40'
                : 'border-rule bg-paper-alt'
            }`}
            title={`Demodulated Audio Volume: ${muted ? 'MUTED' : `${Math.round(volume * 100)}%`} (Shortcut: M)`}
          >
            <button
              type="button"
              data-testid="mute-btn"
              onClick={() => {
                audioRef.current?.ensureStarted();
                setMuted((m) => !m);
              }}
              className={`p-0.5 rounded border transition-colors ${
                muted
                  ? 'border-crimson bg-crimson-bg text-crimson'
                  : 'border-rule bg-desk text-gold hover:border-gold'
              }`}
              title={muted ? 'Unmute Audio (Shortcut: M)' : 'Mute Audio (Shortcut: M)'}
            >
              {muted ? <VolumeX className="w-3 h-3 2xl:w-3.5 2xl:h-3.5" /> : <Volume2 className="w-3 h-3 2xl:w-3.5 2xl:h-3.5" />}
            </button>
            <input
              type="range"
              data-testid="volume-slider"
              aria-label="Audio volume"
              min={0}
              max={100}
              value={Math.round(volume * 100)}
              onChange={(e) => {
                audioRef.current?.ensureStarted();
                const next = Number(e.target.value) / 100;
                setVolume(next);
                if (muted && next > 0) setMuted(false);
              }}
              className={`ri-slider w-20 ${muted ? 'opacity-50' : ''}`}
              title={`Audio Volume ${Math.round(volume * 100)}%`}
            />
            <span
              data-testid="volume-pct"
              className={`text-[9.5px] 2xl:text-[10px] font-mono-num font-semibold min-w-[42px] text-right ${
                muted ? 'text-crimson' : 'text-gold'
              }`}
            >
              {muted ? 'MUTE' : `VOL ${Math.round(volume * 100)}%`}
            </span>
          </div>

          <button
            ref={presetsBtnRef}
            type="button"
            data-testid="presets-menu-btn"
            onClick={() => {
              setDspToolsOpen(false);
              setBookmarkOpen(false);
              setPresetsOpen((v) => !v);
            }}
            className={`inline-flex items-center gap-0.5 2xl:gap-1 px-1.5 2xl:px-2 py-0.5 rounded border text-[9.5px] 2xl:text-[10px] font-mono-num font-semibold transition ${
              presetsOpen
                ? 'border-gold bg-gold text-[var(--gold-fg)]'
                : 'border-rule bg-desk text-ink-2 hover:border-gold hover:text-gold'
            }`}
            title="Categorized RF Presets (Military, News & Time, Space & Wideband, Digital & Weather — auto-switches SDR band!)"
          >
            <ListFilter className="w-3 h-3 shrink-0" />
            Presets
            <ChevronDown className="w-3 h-3 shrink-0" />
          </button>

          {/* 1-Click Live Decode Quick Strip Toggle */}
          <button
            type="button"
            data-testid="live-decode-btn"
            onClick={() => {
              audioRef.current?.ensureStarted();
              setQuickDecodeOpen((v) => !v);
            }}
            className={`inline-flex items-center gap-1 px-1.5 2xl:px-2 py-0.5 rounded border text-[9.5px] 2xl:text-[10px] font-mono-num font-semibold transition ${
              quickDecodeOpen
                ? 'border-gold bg-gold text-[var(--gold-fg)]'
                : 'border-gold/70 bg-desk text-gold hover:bg-gold hover:text-[var(--gold-fg)]'
            }`}
            title="Toggle Live CW / Voice / ALE / WEFAX / SSTV Decoder & Live Translation Strip (Shortcut: L)"
          >
            <Terminal className="w-3 h-3 shrink-0" />
            {quickDecodeOpen
              ? `DECODE: ${quickDecodeMode === 'voice_stt' ? 'VOICE' : quickDecodeMode.toUpperCase()}`
              : 'LIVE DECODE'}
          </button>

          {/* DSP & Tools Popover Button */}
          <button
            ref={dspBtnRef}
            type="button"
            data-testid="dsp-tools-btn"
            onClick={() => {
              setPresetsOpen(false);
              setBookmarkOpen(false);
              setDspToolsOpen((v) => !v);
            }}
            className={`inline-flex items-center gap-0.5 2xl:gap-1 px-1.5 2xl:px-2 py-0.5 rounded border text-[9.5px] 2xl:text-[10px] font-mono-num font-semibold transition ${
              dspToolsOpen
                ? 'border-gold bg-gold text-[var(--gold-fg)]'
                : audioStats.isRecording
                  ? 'border-crimson bg-crimson-bg text-crimson'
                  : 'border-rule bg-desk text-ink-2 hover:border-gold hover:text-gold'
            }`}
            title="Colormap, Min/Max dB, Peak Hold, AGC, Squelch, Auto-Hop, Record WAV, Snapshot PNG, Log Intercept & Synth Test"
          >
            {audioStats.isRecording ? (
              <span className="w-2 h-2 rounded-full bg-crimson animate-pulse shrink-0" />
            ) : (
              <SlidersHorizontal className="w-3 h-3 shrink-0" />
            )}
            {audioStats.isRecording
              ? `REC ${formatTimer(audioStats.recordedSeconds)}`
              : 'DSP & Tools'}
            <ChevronDown className="w-3 h-3 shrink-0" />
          </button>
        </div>
      </div>

      {/* ===================================================================
          ROW 2: TUNER & SIGNAL BAR (fits cleanly inside <=830px at 1280x800 with zero right-edge clipping)
         =================================================================== */}
      <div
        data-testid="rf-tuner-row"
        className="flex items-center justify-between gap-1 px-1.5 2xl:px-2 py-1 border-b border-rule bg-paper-alt/60 overflow-x-auto shrink-0"
      >
        {/* Editable Gold VFO + Compact Steps + Snap 5k + Peak Snap (AFC) */}
        <div className="flex items-center gap-1 shrink-0">
          <div className="flex items-center gap-1 px-1.5 py-0.5 rounded border border-rule bg-desk">
            <Radio className="w-3 h-3 text-gold shrink-0" />
            {editingFreq ? (
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  commitFreqEdit();
                }}
                className="flex items-center"
              >
                <input
                  type="text"
                  autoFocus
                  value={freqDraft}
                  onChange={(e) => setFreqDraft(e.target.value)}
                  onBlur={commitFreqEdit}
                  onKeyDown={(e) => {
                    if (e.key === 'Escape') setEditingFreq(false);
                  }}
                  placeholder="10000k / 40M"
                  className="w-24 bg-paper px-1 py-0.5 text-[11px] font-mono-num text-gold border border-gold rounded outline-none"
                />
              </form>
            ) : (
              <button
                type="button"
                onClick={() => {
                  setFreqDraft(
                    tunedFreqHz >= 30e6
                      ? `${(tunedFreqHz / 1e6).toFixed(4)}M`
                      : `${(tunedFreqHz / 1e3).toFixed(2)}k`,
                  );
                  setEditingFreq(true);
                }}
                title="Click to type exact frequency (supports Hz, k, M, G)"
                className="flex items-baseline gap-1.5 text-left group"
              >
                <span className="text-xs 2xl:text-[13px] font-bold font-mono-num text-gold group-hover:underline">
                  {vfo.primary}
                </span>
                <span className="hidden 2xl:inline text-[10px] font-mono-num text-muted">
                  {vfo.secondary}
                </span>
              </button>
            )}
          </div>

          {/* Compact Step Strip + Snap 5k + Peak Snap (AFC) */}
          <div className="inline-flex items-center rounded border border-rule overflow-hidden bg-desk">
            {STEP_BUTTONS.map((step) => (
              <button
                key={step.label}
                type="button"
                onClick={() => {
                  audioRef.current?.ensureStarted();
                  handleCanvasTune(tunedFreqHz + step.deltaHz, true);
                }}
                className="px-1 py-0.5 text-[9px] 2xl:text-[10px] font-mono-num text-ink-2 hover:bg-paper-alt hover:text-gold border-r border-rule transition-colors"
                title={`Step ${step.deltaHz > 0 ? '+' : ''}${step.deltaHz} Hz (Shortcuts: [ / ])`}
              >
                {step.label}
              </button>
            ))}
            <button
              type="button"
              data-testid="snap-5k-btn"
              onClick={() => {
                audioRef.current?.ensureStarted();
                const snapped = Math.max(5000, Math.round(tunedFreqHz / 5000) * 5000);
                handleCanvasTune(snapped, true);
              }}
              className="px-1 2xl:px-1.5 py-0.5 text-[9px] 2xl:text-[10px] font-mono-num font-semibold text-gold bg-paper-alt/80 hover:bg-gold hover:text-[var(--gold-fg)] border-r border-rule transition-colors"
              title="Snap tuned frequency to nearest 5.0 kHz broadcast carrier (Shortcut: S)"
            >
              Snap 5k
            </button>
            <button
              type="button"
              data-testid="peak-snap-btn"
              onClick={handlePeakSnap}
              className="inline-flex items-center gap-0.5 px-1 2xl:px-1.5 py-0.5 text-[9px] 2xl:text-[10px] font-mono-num font-semibold text-forest bg-forest-bg/50 hover:bg-forest hover:text-[var(--gold-fg)] transition-colors"
              title="Peak Snap (AFC): lock VFO onto strongest live RF signal peak within ±4 kHz"
            >
              <Crosshair className="w-2.5 h-2.5 shrink-0" />
              Peak
            </button>
          </div>
        </div>

        {/* Demodulator Modes + Manual BW Selector */}
        <div className="flex items-center gap-1 shrink-0">
          <div className="inline-flex items-center rounded border border-rule overflow-hidden bg-desk">
            {DEMOD_MODES.map((m) => {
              const active = demodMode === m;
              return (
                <button
                  key={m}
                  type="button"
                  data-testid={`mode-btn-${m}`}
                  onClick={() => {
                    audioRef.current?.ensureStarted();
                    setDemodMode(m);
                  }}
                  title={`Demodulate ${m.toUpperCase()} (${DEFAULT_PASSBANDS[m].low}..${DEFAULT_PASSBANDS[m].high} Hz)`}
                  className={`px-1 2xl:px-1.5 py-0.5 text-[9px] 2xl:text-[10px] font-mono-num font-semibold uppercase border-r last:border-r-0 border-rule transition-colors ${
                    active
                      ? 'bg-gold text-[var(--gold-fg)]'
                      : 'text-gc-slate hover:bg-paper-alt hover:text-ink'
                  }`}
                >
                  {m}
                </button>
              );
            })}
          </div>

          <select
            data-testid="bw-select"
            value={
              BANDWIDTH_PRESETS_HZ.some((bw) => Math.abs(bw - currentBwHz) <= 5)
                ? String(
                    BANDWIDTH_PRESETS_HZ.find((bw) => Math.abs(bw - currentBwHz) <= 5)!,
                  )
                : '__custom__'
            }
            onChange={(e) => {
              if (e.target.value === '__custom__') return;
              const bw = Number(e.target.value);
              const pb = buildPassbandForBandwidth(demodMode, bw);
              handlePassbandChange(pb.low, pb.high, true);
            }}
            className="bg-desk border border-rule rounded px-0.5 2xl:px-1 py-0.5 text-[9px] 2xl:text-[10px] font-mono-num text-ink outline-none focus:border-gold w-[46px] 2xl:w-auto"
            title={`Audio filter passband: ${passband.low} Hz to ${passband.high} Hz`}
          >
            {!BANDWIDTH_PRESETS_HZ.some((bw) => Math.abs(bw - currentBwHz) <= 5) && (
              <option value="__custom__">
                {currentBwHz >= 1000
                  ? `${(currentBwHz / 1000).toFixed(2)}k`
                  : `${currentBwHz}Hz`}
              </option>
            )}
            {BANDWIDTH_PRESETS_HZ.map((bw) => (
              <option key={bw} value={String(bw)}>
                {bw >= 1000 ? `${(bw / 1000).toFixed(1)}k` : `${bw}Hz`}
              </option>
            ))}
          </select>
        </div>

        {/* Compact S-Meter + Zoom -/+ + Auto-Lvl + Audio Mute/Volume */}
        <div className="flex items-center gap-1 shrink-0">
          {/* Compact Segmented S-Meter (full 15-bar LED at 2xl >=1536px; crisp numeric badge at 1280px) */}
          <div className="flex items-center gap-1 px-1 2xl:px-1.5 py-0.5 rounded border border-rule bg-desk">
            <div className="hidden 2xl:flex flex-col">
              <div className="flex items-center gap-px">
                {Array.from({ length: 15 }, (_, idx) => {
                  const segNum = idx + 1;
                  const lit = segNum <= sMeter.segments;
                  const isOver = segNum > 9;
                  const isHigh = segNum >= 13;
                  const bg = !lit
                    ? 'bg-rule/45'
                    : isHigh
                      ? 'bg-crimson'
                      : isOver
                        ? 'bg-gold'
                        : 'bg-forest';
                  return (
                    <span
                      key={segNum}
                      className={`w-1 h-2.5 rounded-[1px] transition-colors duration-75 ${bg}`}
                    />
                  );
                })}
              </div>
              <div className="flex justify-between text-[7px] font-mono-num text-muted leading-none mt-0.5">
                <span>S1</span>
                <span>S9</span>
                <span className="text-crimson">+40</span>
              </div>
            </div>
            <div className="text-right font-mono-num leading-none min-w-[40px] 2xl:min-w-[54px]">
              <div className="text-[9px] 2xl:text-[10px] font-bold text-ink">
                {smeterDbm !== null ? `${smeterDbm.toFixed(0)}dBm` : '---'}
              </div>
              <div className="text-[8px] text-gold mt-0.5">{sMeter.label}</div>
            </div>
          </div>

          {/* Zoom -/+ & Auto-Level */}
          <div className="inline-flex items-center gap-0.5 font-mono-num text-[9px] 2xl:text-[10px]">
            <button
              type="button"
              data-testid="zoom-out-btn"
              onClick={() => applyZoom(zoom - 1)}
              disabled={zoom <= 0}
              className="p-0.5 rounded border border-rule bg-desk text-ink-2 hover:border-gold disabled:opacity-40"
              title="Zoom Out (Shortcut: -)"
            >
              <ZoomOut className="w-3 h-3" />
            </button>
            <span className="text-gold text-[9px] 2xl:text-[10px] w-4 2xl:w-5 text-center">
              Z{zoom}
            </span>
            <button
              type="button"
              data-testid="zoom-in-btn"
              onClick={() => applyZoom(zoom + 1)}
              disabled={zoom >= (streamReceiverInfo?.zoom_max ?? 14)}
              className="p-0.5 rounded border border-rule bg-desk text-ink-2 hover:border-gold disabled:opacity-40"
              title="Zoom In (Shortcut: +)"
            >
              <ZoomIn className="w-3 h-3" />
            </button>
            <button
              type="button"
              data-testid="auto-lvl-btn"
              onClick={handleAutoLevel}
              className="px-1 2xl:px-1.5 py-0.5 rounded border border-rule bg-desk text-[9px] 2xl:text-[10px] text-ink-2 hover:border-gold hover:text-gold"
              title="Auto-Level waterfall dynamic range from live P10/P98 bins"
            >
              Auto-Lvl
            </button>
          </div>
        </div>
      </div>

      {/* ===================================================================
          POPOVER 1: CATEGORIZED RF PRESETS (Military / News & Time / Space & Wideband / Digital & Weather)
         =================================================================== */}
      {presetsOpen && (
        <div
          ref={presetsPopRef}
          data-testid="presets-menu-popover"
          className="absolute right-2 top-[34px] z-40 w-[520px] max-w-[calc(100%-16px)] max-h-[calc(100%-40px)] overflow-y-auto rounded border border-gold bg-paper p-2 shadow-panel space-y-1.5"
        >
          <div className="flex items-center justify-between border-b border-rule pb-1">
            <span className="text-[10px] font-bold uppercase tracking-wider text-gold font-mono-num">
              Categorized RF Presets · Auto-Band SDR Hop
            </span>
            <button
              type="button"
              onClick={() => setPresetsOpen(false)}
              className="p-0.5 text-muted hover:text-ink"
              title="Close Presets (Esc)"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5">
            {PRESET_CATEGORIES.map((cat) => (
              <div
                key={cat.id}
                className={`rounded border border-rule bg-desk p-1 space-y-0.5 ${
                  cat.fullWidth ? 'sm:col-span-2' : ''
                }`}
              >
                <div className="text-[9px] font-bold uppercase tracking-wider text-gold font-mono-num px-1">
                  {cat.title}
                </div>
                <div
                  className={
                    cat.fullWidth
                      ? 'grid grid-cols-1 sm:grid-cols-2 gap-x-2 gap-y-0.5'
                      : 'space-y-0.5'
                  }
                >
                  {cat.items.map((p) => {
                    const active = Math.abs(tunedFreqHz - p.freqHz) < 500;
                    return (
                      <button
                        key={p.id}
                        type="button"
                        data-testid={`preset-item-${p.id}`}
                        onClick={() => handlePresetClick(p)}
                        title={p.desc}
                        className={`w-full text-left flex items-center justify-between gap-1.5 px-1.5 py-0.5 rounded text-[10px] font-mono-num transition-colors ${
                          active
                            ? 'bg-gold text-[var(--gold-fg)] font-semibold'
                            : 'hover:bg-paper-alt text-ink-2 hover:text-gold'
                        }`}
                      >
                        <span className="truncate font-medium">{p.label}</span>
                        <span className="shrink-0 flex items-center gap-1 text-[9px] opacity-85">
                          {p.badge && (
                            <span
                              className={`px-1 rounded border text-[8px] ${
                                active
                                  ? 'border-[var(--gold-fg)]/40'
                                  : 'border-gold/50 text-gold'
                              }`}
                            >
                              {p.badge}
                            </span>
                          )}
                          <span>{formatFrequency(p.freqHz, p.freqHz >= 1e6 ? 2 : 0)}</span>
                          <span className="uppercase opacity-75">{p.mode}</span>
                        </span>
                      </button>
                    );
                  })}
                </div>
                {cat.note && (
                  <div className="px-1 pt-0.5 text-[9px] font-sans text-muted leading-snug">
                    {cat.note}
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {/* ===================================================================
          POPOVER 2: DSP & TOOLS (Colormap, Min/Max dB, Peak Hold, AGC, Squelch, Auto-Hop, WAV, PNG, Log, Synth)
         =================================================================== */}
      {dspToolsOpen && (
        <div
          ref={dspPopRef}
          data-testid="dsp-tools-popover"
          className="absolute right-2 top-[34px] z-40 w-[330px] max-w-[calc(100%-16px)] max-h-[calc(100%-40px)] overflow-y-auto rounded border border-gold bg-paper p-2 shadow-panel space-y-1.5 text-[10px] font-mono-num"
        >
          <div className="flex items-center justify-between border-b border-rule pb-1">
            <span className="font-bold uppercase tracking-wider text-gold">
              DSP, Display & Capture Tools
            </span>
            <button
              type="button"
              onClick={() => setDspToolsOpen(false)}
              className="p-0.5 text-muted hover:text-ink"
              title="Close DSP & Tools (Esc)"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          </div>

          {/* Section A: Waterfall & Spectrum Display */}
          <div className="rounded border border-rule bg-desk p-2 space-y-2">
            <div className="text-[9px] uppercase tracking-wider text-muted font-bold">
              Spectrum & Waterfall Display
            </div>

            <div className="flex items-center justify-between gap-2">
              <span className="text-gc-slate">Colormap</span>
              <div className="inline-flex items-center gap-1.5">
                <span
                  className="w-8 h-3 rounded-sm border border-rule shrink-0"
                  style={{ background: getColormapGradientCss(colormap, 'to right') }}
                />
                <select
                  value={colormap}
                  onChange={(e) => setColormap(e.target.value as ColormapName)}
                  className="bg-paper border border-rule rounded px-1.5 py-0.5 text-[10px] text-ink outline-none focus:border-gold"
                >
                  {COLORMAP_LIST.map((cm) => (
                    <option key={cm.id} value={cm.id}>
                      {cm.label}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <div className="flex items-center justify-between gap-2">
              <span className="text-gc-slate w-16">Min {minDb}</span>
              <input
                type="range"
                min={-145}
                max={Math.min(-20, maxDb - 15)}
                value={minDb}
                onChange={(e) => setMinDb(Number(e.target.value))}
                className="ri-slider flex-1"
              />
            </div>

            <div className="flex items-center justify-between gap-2">
              <span className="text-gc-slate w-16">Max {maxDb}</span>
              <input
                type="range"
                min={Math.max(-120, minDb + 15)}
                max={10}
                value={maxDb}
                onChange={(e) => setMaxDb(Number(e.target.value))}
                className="ri-slider flex-1"
              />
            </div>

            <div className="flex items-center justify-between gap-1.5 pt-0.5">
              <div className="inline-flex items-center">
                <button
                  type="button"
                  onClick={() => setShowPeakHold((v) => !v)}
                  className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-l border ${
                    showPeakHold
                      ? 'border-crimson/80 bg-crimson-bg text-crimson'
                      : 'border-rule bg-paper text-muted hover:text-ink'
                  }`}
                >
                  <Activity className="w-3 h-3" />
                  Peak Hold {showPeakHold ? 'ON' : 'OFF'}
                </button>
                <button
                  type="button"
                  onClick={() => waterfallRef.current?.resetPeakHold()}
                  className="px-1.5 py-0.5 rounded-r border border-l-0 border-rule bg-paper text-muted hover:text-gold"
                  title="Reset Peak-Hold Trace"
                >
                  <RotateCcw className="w-3 h-3" />
                </button>
              </div>
              <button
                type="button"
                onClick={handleAutoLevel}
                className="px-2 py-0.5 rounded border border-rule bg-paper text-gold hover:border-gold"
              >
                Auto-Level
              </button>
            </div>
          </div>

          {/* Section B: Receiver DSP & Session Resilience */}
          <div className="rounded border border-rule bg-desk p-2 space-y-2">
            <div className="text-[9px] uppercase tracking-wider text-muted font-bold">
              Receiver DSP & Resilience
            </div>

            <div className="flex items-center justify-between gap-2">
              <button
                type="button"
                onClick={() => setAgcEnabled((v) => !v)}
                className={`px-2 py-0.5 rounded border ${
                  agcEnabled
                    ? 'border-forest/70 bg-forest-bg text-forest font-semibold'
                    : 'border-gold bg-paper-alt text-gold'
                }`}
              >
                {agcEnabled ? 'AGC ON' : `MAN GAIN ${manGain}dB`}
              </button>
              {!agcEnabled && (
                <input
                  type="range"
                  min={0}
                  max={120}
                  value={manGain}
                  onChange={(e) => setManGain(Number(e.target.value))}
                  className="ri-slider flex-1"
                />
              )}
              <button
                type="button"
                data-testid="auto-hop-toggle"
                onClick={() => setAutoHopEnabled((v) => !v)}
                className={`px-2 py-0.5 rounded border ${
                  autoHopEnabled
                    ? 'border-forest/70 bg-forest-bg text-forest font-semibold'
                    : 'border-rule bg-paper text-muted hover:text-ink'
                }`}
                title="Automatically switch to next live SDR (up to 3 hops) if remote server drops mid-listen"
              >
                Auto-Hop {autoHopEnabled ? 'ON' : 'OFF'}
              </button>
            </div>

            <div className="flex items-center justify-between gap-2">
              <button
                type="button"
                onClick={() => setSquelchEnabled((v) => !v)}
                className={`px-2 py-0.5 rounded border shrink-0 ${
                  squelchEnabled
                    ? audioStats.squelchOpen
                      ? 'border-forest bg-forest-bg text-forest'
                      : 'border-gold bg-paper-alt text-gold'
                    : 'border-rule bg-paper text-muted hover:text-ink'
                }`}
              >
                Squelch {squelchEnabled ? `${squelchDbm} dBm` : 'OFF'}
              </button>
              {squelchEnabled && (
                <input
                  type="range"
                  min={-130}
                  max={-40}
                  value={squelchDbm}
                  onChange={(e) => setSquelchDbm(Number(e.target.value))}
                  className="ri-slider flex-1"
                />
              )}
            </div>
          </div>

          {/* Section C: Capture, Logging & Synth Test */}
          <div className="grid grid-cols-2 gap-1.5">
            <button
              type="button"
              onClick={handleToggleRecord}
              className={`inline-flex items-center justify-center gap-1.5 px-2 py-1.5 rounded border transition ${
                audioStats.isRecording
                  ? 'border-crimson bg-crimson-bg text-crimson font-semibold animate-pulse'
                  : 'border-rule bg-desk text-ink-2 hover:border-crimson hover:text-crimson'
              }`}
            >
              <Circle
                className={`w-2.5 h-2.5 ${audioStats.isRecording ? 'fill-current' : ''}`}
              />
              {audioStats.isRecording
                ? `Stop WAV (${formatTimer(audioStats.recordedSeconds)})`
                : 'Record WAV'}
            </button>

            <button
              type="button"
              onClick={() => {
                handleSnapshot();
                setDspToolsOpen(false);
              }}
              className="inline-flex items-center justify-center gap-1.5 px-2 py-1.5 rounded border border-rule bg-desk text-ink-2 hover:border-gold hover:text-gold"
            >
              <Camera className="w-3 h-3" />
              Snapshot PNG
            </button>

            <button
              type="button"
              onClick={() => {
                setDspToolsOpen(false);
                handleOpenBookmark();
              }}
              className={`inline-flex items-center justify-center gap-1.5 px-2 py-1.5 rounded border transition ${
                bmSavedFlash
                  ? 'border-forest bg-forest-bg text-forest'
                  : 'border-rule bg-desk text-gold hover:border-gold'
              }`}
            >
              {bmSavedFlash ? <Check className="w-3 h-3" /> : <BookmarkPlus className="w-3 h-3" />}
              {bmSavedFlash ? 'Saved!' : 'Log Intercept'}
            </button>

            <button
              type="button"
              onClick={handleStartSynth}
              className="inline-flex items-center justify-center gap-1.5 px-2 py-1.5 rounded border border-gold/60 bg-desk text-gold hover:bg-paper-alt"
              title="Launch explicit simulated full-spectrum test generator (3 Hz – 300 GHz)"
            >
              <Sparkles className="w-3 h-3" />
              Synth Test
            </button>
          </div>

          {streamState === 'connected' && (
            <div className="flex items-center justify-between pt-1 border-t border-rule/70 text-[9px] text-muted">
              <span>Span {formatFrequency(wfSpanHz, 1)}</span>
              <span>
                {wfFps} FPS · Audio {audioStats.bufferMs}ms
              </span>
            </div>
          )}
        </div>
      )}

      {/* Inline Bookmark Intercept Quick-Save Popover */}
      {bookmarkOpen && (
        <form
          onSubmit={handleSaveBookmark}
          className="absolute right-2 top-[34px] z-40 w-80 max-w-[calc(100%-16px)] rounded border border-gold bg-paper p-3 shadow-panel space-y-2 text-xs"
        >
          <div className="flex items-center justify-between border-b border-rule pb-1.5">
            <span className="font-semibold text-gold font-mono-num uppercase tracking-wider text-[11px]">
              Log RF Intercept
            </span>
            <span className="font-mono-num text-[10px] text-muted">
              {formatFrequency(tunedFreqHz, 2)} · {demodMode.toUpperCase()}
            </span>
          </div>
          <div>
            <label className="block text-[10px] text-muted mb-0.5">Title</label>
            <input
              type="text"
              required
              value={bmTitle}
              onChange={(e) => setBmTitle(e.target.value)}
              className="w-full rounded border border-rule bg-desk px-2 py-1 text-xs text-ink outline-none focus:border-gold"
            />
          </div>
          <div>
            <label className="block text-[10px] text-muted mb-0.5">
              Tags (comma separated)
            </label>
            <input
              type="text"
              value={bmTags}
              onChange={(e) => setBmTags(e.target.value)}
              className="w-full rounded border border-rule bg-desk px-2 py-1 text-xs font-mono-num text-ink outline-none focus:border-gold"
            />
          </div>
          <div>
            <label className="block text-[10px] text-muted mb-0.5">Notes</label>
            <textarea
              rows={2}
              value={bmNotes}
              onChange={(e) => setBmNotes(e.target.value)}
              placeholder="Signal modulation, callsign, voice language, or propagation notes..."
              className="w-full rounded border border-rule bg-desk px-2 py-1 text-xs text-ink outline-none focus:border-gold resize-none"
            />
          </div>
          <div className="flex items-center justify-end gap-1.5 pt-1">
            <button
              type="button"
              onClick={() => setBookmarkOpen(false)}
              className="px-2 py-1 rounded border border-rule bg-desk text-gc-slate hover:text-ink text-[11px]"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={bmSaving}
              className="px-2.5 py-1 rounded bg-gold text-[var(--gold-fg)] font-semibold text-[11px] hover:brightness-110 disabled:opacity-60"
            >
              {bmSaving ? 'Saving...' : 'Save Intercept'}
            </button>
          </div>
        </form>
      )}

      {/* 1-Click Live Streaming Decode Ticker Strip (CW / AUTO / VOICE / ALE / WEFAX / SSTV) */}
      {quickDecodeOpen && (
        <div className="relative border-b border-gold/60 bg-paper-alt/95 shrink-0">
          <div className="flex items-center justify-between gap-2 px-2 py-1 text-[10px] font-mono-num overflow-x-auto">
            <div className="flex items-center gap-1.5 shrink-0">
              <span
                className={`w-2 h-2 rounded-full shrink-0 ${
                  quickDecodeStatus === 'live'
                    ? 'bg-forest animate-pulse'
                    : quickDecodeStatus === 'error'
                      ? 'bg-crimson'
                      : 'bg-gold animate-ping'
                }`}
              />
              <div className="inline-flex rounded border border-rule overflow-hidden bg-desk">
                {QUICK_DECODE_MODES.map((m) => (
                  <button
                    key={m.id}
                    type="button"
                    onClick={() => {
                      setQuickDecodeMode(m.id);
                      setQuickTranscript('');
                      setQuickTranslated('');
                      setQuickCaptionHistory([]);
                      setQuickDecodeNote(null);
                      setQuickHud({});
                      setQuickDecodeError(null);
                      quickLastWinRef.current = '';
                    }}
                    className={`px-1.5 py-0.5 text-[9px] border-r last:border-r-0 border-rule transition-colors ${
                      quickDecodeMode === m.id
                        ? 'bg-gold text-[var(--gold-fg)] font-bold'
                        : 'text-gc-slate hover:text-gold'
                    }`}
                  >
                    {m.label}
                  </button>
                ))}
              </div>

              {/* Live EiBi Station / Voice Language+Confidence / Adaptive RTTY Auto-Lock / CW Tone+WPM HUD Pill */}
              {(quickHud.toneHz !== undefined ||
                quickHud.wpm !== undefined ||
                quickHud.family !== undefined ||
                quickHud.detectedLang !== undefined ||
                quickHud.eibiStation !== undefined ||
                quickHud.autoTuneNote !== undefined ||
                quickHud.likelyEncrypted) && (
                <div className="inline-flex items-center gap-1.5 px-1.5 py-0.5 rounded border border-gold/50 bg-desk text-[9px] text-gold">
                  {(quickHud.likelyEncrypted || quickHud.autoTuneNote) && (
                    <span
                      data-testid="quick-hud-autotune"
                      className={`px-1 rounded border font-bold uppercase max-w-[200px] truncate ${
                        quickHud.likelyEncrypted
                          ? 'bg-paper-alt border-gold text-gold'
                          : 'bg-forest-bg border-forest/60 text-forest'
                      }`}
                      title={quickHud.autoTuneNote ?? 'Adaptive decoder lock'}
                    >
                      {quickHud.likelyEncrypted
                        ? `SYNC/ENCRYPTED${quickHud.rttySummary ? ` · ${quickHud.rttySummary}` : ''}`
                        : `AUTO ${quickHud.rttySummary ?? quickHud.autoTuneNote}`}
                    </span>
                  )}
                  {(quickHud.eibiStation || quickHud.detectedLang) && (
                    <span
                      className="px-1 rounded bg-forest-bg border border-forest/60 text-forest font-bold uppercase max-w-[180px] truncate"
                      title={quickHud.eibiStation ?? quickHud.detectedLang}
                    >
                      {quickHud.eibiStation
                        ? `${quickHud.eibiStation.slice(0, 16)}${quickHud.eibiStation.length > 16 ? '…' : ''}${
                            quickHud.detectedLang ? ` · ${quickHud.detectedLang}` : ''
                          }`
                        : quickHud.detectedLang}
                      {quickHud.langProb !== undefined
                        ? ` ${Math.round(quickHud.langProb * 100)}%`
                        : ''}
                    </span>
                  )}
                  {quickHud.sttModel && (
                    <span className="text-gc-slate">{quickHud.sttModel}</span>
                  )}
                  {quickHud.family && <span className="font-bold">{quickHud.family}</span>}
                  {quickHud.toneHz !== undefined && (
                    <span>{Math.round(quickHud.toneHz)} Hz</span>
                  )}
                  {quickHud.wpm !== undefined && (
                    <span className="text-forest font-semibold">
                      {quickHud.wpm.toFixed(1)} WPM
                    </span>
                  )}
                  {quickHud.snrDb !== undefined && (
                    <span className="text-gc-slate">SNR {quickHud.snrDb.toFixed(1)}dB</span>
                  )}
                </div>
              )}
            </div>

            {/* Compact Single-Line Ticker (hidden when expanded 4-line caption box is open) */}
            {!quickDecodeExpanded ? (
              <div
                data-testid="quick-decode-ticker"
                className="flex-1 min-w-[200px] truncate px-2 py-0.5 rounded border border-rule bg-desk"
              >
                {quickDecodeError ? (
                  <span className="text-crimson text-[11px]">{quickDecodeError}</span>
                ) : quickTranscript ? (
                  <span className="inline-flex items-baseline gap-2">
                    {quickHud.detectedLang && (
                      <span className="text-[10px] font-bold uppercase text-forest">
                        [{quickHud.detectedLang}]
                      </span>
                    )}
                    <span className="text-[12px] font-sans text-ink-2">{quickTranscript}</span>
                    {quickTranslated && (
                      <span className="px-1.5 py-px rounded bg-paper-alt border border-gold/70 text-gold text-[13px] font-sans font-bold">
                        EN: {quickTranslated}
                      </span>
                    )}
                  </span>
                ) : quickDecodeNote ? (
                  <span className="text-gold/90 italic text-[11px]">{quickDecodeNote}</span>
                ) : (
                  <span className="text-muted text-[11px]">
                    {streamState === 'connected'
                      ? `Listening to live ${quickDecodeMode === 'voice_stt' ? `VOICE (${quickDecodeSourceLang.toUpperCase()})` : quickDecodeMode.toUpperCase()} audio stream...`
                      : 'Connect a live SDR (or Synth Test) to feed audio into the live decoder...'}
                  </span>
                )}
              </div>
            ) : (
              <div className="flex-1 text-right text-[10px] text-muted pr-1">
                Live Captions ({quickCaptionHistory.length}/6)
              </div>
            )}

            {/* Right Quick Strip Actions */}
            <div className="flex items-center gap-1 shrink-0">
              {quickImage && (
                <button
                  type="button"
                  onClick={() => setQuickImagePreviewOpen((v) => !v)}
                  className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded border border-forest bg-forest-bg text-forest text-[9px] font-semibold"
                  title="View or download decoded radio image"
                >
                  <ImageIcon className="w-2.5 h-2.5" />
                  IMG{quickImage.w && quickImage.h ? ` ${quickImage.w}×${quickImage.h}` : ''}
                </button>
              )}
              {/* Source Language Lock Selector (Auto / ES / EN / RU / AR / ZH / ...) */}
              <select
                data-testid="quick-decode-source-lang"
                value={quickDecodeSourceLang}
                onChange={(e) => {
                  setQuickDecodeSourceLang(e.target.value);
                  setQuickTranscript('');
                  setQuickTranslated('');
                  setQuickCaptionHistory([]);
                  setQuickDecodeNote(null);
                  setQuickHud({});
                  setQuickDecodeError(null);
                  quickLastWinRef.current = '';
                }}
                className="bg-desk border border-rule rounded px-1 py-0.5 text-[9px] text-gold font-semibold outline-none focus:border-gold"
                title="Lock Voice STT source radio language (prevents HF static auto-detect flips)"
              >
                {QUICK_SOURCE_LANGS.map((l) => (
                  <option key={l.code} value={l.code}>
                    {l.label}
                  </option>
                ))}
              </select>
              <button
                type="button"
                onClick={() => setQuickDecodeTranslate((v) => !v)}
                className={`inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded border text-[9px] ${
                  quickDecodeTranslate
                    ? 'border-forest bg-forest-bg text-forest font-semibold'
                    : 'border-rule bg-desk text-muted hover:text-ink'
                }`}
                title="Auto-translate live decoded output to English"
              >
                <Languages className="w-2.5 h-2.5" />
                EN
              </button>
              <button
                type="button"
                data-testid="quick-decode-expand-btn"
                onClick={() => setQuickDecodeExpanded((v) => !v)}
                className={`inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded border text-[9px] transition-colors ${
                  quickDecodeExpanded
                    ? 'border-gold bg-gold text-[var(--gold-fg)] font-bold'
                    : 'border-rule bg-desk text-gold hover:border-gold'
                }`}
                title={
                  quickDecodeExpanded
                    ? 'Collapse to single-line ticker'
                    : 'Expand to 4-line scrollable live captions box (last 6 utterances)'
                }
              >
                {quickDecodeExpanded ? (
                  <Minimize2 className="w-2.5 h-2.5" />
                ) : (
                  <ChevronsUpDown className="w-2.5 h-2.5" />
                )}
                {quickDecodeExpanded ? 'Compact' : '↕'}
              </button>
              <button
                type="button"
                onClick={() => {
                  const textToCopy =
                    quickCaptionHistory.length > 0
                      ? quickCaptionHistory
                          .map(
                            (c) =>
                              `[${c.ts}] ${c.original}${c.translated ? ` -> EN: ${c.translated}` : ''}`,
                          )
                          .join('\n')
                      : quickTranscript;
                  navigator.clipboard?.writeText(textToCopy).catch(() => {});
                  setQuickCopied(true);
                  window.setTimeout(() => setQuickCopied(false), 1200);
                }}
                disabled={!quickTranscript && quickCaptionHistory.length === 0}
                className="p-0.5 rounded border border-rule bg-desk text-muted hover:text-gold disabled:opacity-40"
                title="Copy decoded captions"
              >
                {quickCopied ? <Check className="w-3 h-3 text-forest" /> : <Copy className="w-3 h-3" />}
              </button>
              <button
                type="button"
                onClick={() => {
                  setQuickTranscript('');
                  setQuickTranslated('');
                  setQuickCaptionHistory([]);
                  setQuickDecodeNote(null);
                  setQuickHud({});
                  quickLastWinRef.current = '';
                  if (
                    quickDecodeWsRef.current &&
                    quickDecodeWsRef.current.readyState === WebSocket.OPEN
                  ) {
                    quickDecodeWsRef.current.send(JSON.stringify({ type: 'reset' }));
                  }
                }}
                className="p-0.5 rounded border border-rule bg-desk text-muted hover:text-crimson"
                title="Clear ticker & reset decoder buffer"
              >
                <Trash2 className="w-3 h-3" />
              </button>
              <button
                type="button"
                onClick={() => setQuickDecodeOpen(false)}
                className="p-0.5 rounded border border-rule bg-desk text-muted hover:text-ink"
                title="Close live decode strip"
              >
                <X className="w-3 h-3" />
              </button>
            </div>
          </div>

          {/* Expanded 4-Line Scrollable Live Captions Drawer (last 6 utterances) */}
          {quickDecodeExpanded && (
            <div
              data-testid="quick-decode-expanded-box"
              className="max-h-[120px] overflow-y-auto px-2.5 py-1.5 border-t border-rule/80 bg-desk space-y-1.5"
            >
              {quickDecodeError && (
                <div className="text-[11px] font-mono-num text-crimson">{quickDecodeError}</div>
              )}
              {quickDecodeNote && (
                <div className="text-[11px] font-mono-num text-gold/90 italic">
                  {quickDecodeNote}
                </div>
              )}
              {quickCaptionHistory.length === 0 ? (
                <div className="text-[12px] text-muted py-1">
                  {streamState === 'connected'
                    ? `Listening to live ${quickDecodeMode === 'voice_stt' ? `VOICE (${quickDecodeSourceLang.toUpperCase()})` : quickDecodeMode.toUpperCase()} audio — live captions will appear here…`
                    : 'Connect a live SDR (or Synth Test) to stream live captions here…'}
                </div>
              ) : (
                quickCaptionHistory.map((cap) => (
                  <div
                    key={cap.id}
                    className="border-b last:border-b-0 border-rule/60 pb-1 last:pb-0 space-y-0.5"
                  >
                    <div className="flex items-baseline gap-2 flex-wrap">
                      <span className="text-[10px] font-mono-num text-muted">[{cap.ts}]</span>
                      {cap.lang && (
                        <span className="px-1 rounded bg-forest-bg border border-forest/60 text-forest text-[9px] font-mono-num font-bold uppercase">
                          {cap.lang}
                        </span>
                      )}
                      {cap.station && (
                        <span className="text-[10px] font-mono-num text-gc-slate">
                          {cap.station}
                        </span>
                      )}
                      <span className="text-[12px] text-ink-2 break-words">{cap.original}</span>
                    </div>
                    {cap.translated && (
                      <div className="text-[13px] font-bold text-gold leading-snug pl-2 border-l-2 border-gold break-words">
                        EN: {cap.translated}
                      </div>
                    )}
                  </div>
                ))
              )}
            </div>
          )}
        </div>
      )}

      {/* Quick Strip Popover Image Preview (for WEFAX / SSTV decoded from Live Strip) */}
      {quickDecodeOpen && quickImage && quickImagePreviewOpen && (
        <div className="absolute right-2 top-[128px] z-30 w-72 rounded border border-gold bg-paper p-2 shadow-panel space-y-1.5">
          <div className="flex items-center justify-between text-[10px] font-mono-num">
            <span className="font-bold text-gold uppercase">
              {quickImage.mode} Live Image
            </span>
            <div className="flex items-center gap-1">
              <a
                href={`data:${quickImage.mime};base64,${quickImage.b64}`}
                download={`redeemed-intel-${quickImage.mode}-live.png`}
                className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-gold text-[var(--gold-fg)] text-[9px] font-semibold"
              >
                <Download className="w-2.5 h-2.5" />
                PNG
              </a>
              <button
                type="button"
                onClick={() => setQuickImagePreviewOpen(false)}
                className="p-0.5 text-muted hover:text-ink"
              >
                <X className="w-3 h-3" />
              </button>
            </div>
          </div>
          <img
            src={`data:${quickImage.mime};base64,${quickImage.b64}`}
            alt="Decoded radio image"
            className="w-full h-auto max-h-48 object-contain rounded border border-rule bg-header-bg"
          />
        </div>
      )}

      {/* Interactive Audio Passband Drag Bar with live Web Audio AnalyserNode STFT */}
      <PassbandDragBar
        demodMode={demodMode}
        passbandLowHz={passband.low}
        passbandHighHz={passband.high}
        audioEngineRef={audioRef}
        isStreaming={streamState === 'connected'}
        onPassbandChange={handlePassbandChange}
      />

      {/* Dual-Zone 60 FPS FFT Spectrum + Scrolling Waterfall Canvas */}
      <div className="relative flex-1 min-h-[110px] w-full overflow-hidden">
        <WaterfallCanvas
          ref={waterfallRef}
          tunedFreqHz={tunedFreqHz}
          demodMode={demodMode}
          passbandLowHz={passband.low}
          passbandHighHz={passband.high}
          minDb={minDb}
          maxDb={maxDb}
          colormap={colormap}
          showPeakHold={showPeakHold}
          markers={canvasMarkers}
          streamState={streamState}
          isSimulated={isSimulated}
          onTune={handleCanvasTune}
          onPassbandChange={handlePassbandChange}
          onBandSelect={handleBandSelect}
          onZoomDelta={handleZoomDelta}
        />

        {/* Floating Live Station Identity Pill + Smart Mode Hints + Auto-Switch Notice */}
        {hasFloatingHud && (
          <div className="pointer-events-none absolute top-1.5 left-[52px] right-5 z-20 flex flex-wrap items-center gap-1.5">
            {/* Live ON AIR EiBi Station Pill */}
            {activeEibiMatch && (
              <div
                data-testid="live-station-pill"
                className="pointer-events-auto inline-flex items-center gap-1.5 px-2 py-0.5 rounded border border-forest/80 bg-forest-bg/95 text-forest text-[10px] font-mono-num shadow-sm backdrop-blur-sm"
                title={`EiBi schedule: ${activeEibiMatch.station} · ${activeEibiMatch.freq_khz.toFixed(1)} kHz · ${activeEibiMatch.time_utc} UTC`}
              >
                <span className="w-1.5 h-1.5 rounded-full bg-forest animate-pulse shrink-0" />
                <span className="font-bold">ON AIR</span>
                <span className="text-ink font-semibold truncate max-w-[200px]">
                  {activeEibiMatch.station}
                </span>
                {activeEibiMatch.language && (
                  <span className="px-1 rounded bg-desk/80 border border-forest/50 text-[9px] uppercase">
                    {activeEibiMatch.language}
                  </span>
                )}
              </div>
            )}

            {/* Smart Mode Hint A: HF NBFM Trap */}
            {showHfFmTrapHint && (
              <div
                data-testid="smart-mode-hint"
                className="pointer-events-auto inline-flex items-center gap-1.5 px-2 py-0.5 rounded border border-gold bg-paper/95 text-gold text-[10px] font-mono-num shadow-sm backdrop-blur-sm"
              >
                <span>HF is AM/SSB, not FM →</span>
                <button
                  type="button"
                  data-testid="hint-switch-am"
                  onClick={() => {
                    audioRef.current?.ensureStarted();
                    setDemodMode('am');
                  }}
                  className="px-1.5 py-px rounded bg-gold text-[var(--gold-fg)] font-bold hover:brightness-110"
                >
                  Switch AM
                </button>
                <button
                  type="button"
                  data-testid="hint-switch-usb"
                  onClick={() => {
                    audioRef.current?.ensureStarted();
                    setDemodMode('usb');
                  }}
                  className="px-1.5 py-px rounded border border-gold/80 bg-desk text-gold font-semibold hover:bg-paper-alt"
                >
                  Switch USB
                </button>
              </div>
            )}

            {/* Smart Mode Hint B: Active AM Broadcast Carrier in non-AM Mode */}
            {showBroadcastAmHint && activeEibiMatch && (
              <div
                data-testid="smart-mode-hint"
                className="pointer-events-auto inline-flex items-center gap-1.5 px-2 py-0.5 rounded border border-gold/80 bg-paper/95 text-gold text-[10px] font-mono-num shadow-sm backdrop-blur-sm"
              >
                <span>Broadcast carrier →</span>
                <button
                  type="button"
                  data-testid="hint-switch-am-snap"
                  onClick={() => {
                    audioRef.current?.ensureStarted();
                    setDemodMode('am');
                    handleCanvasTune(activeEibiMatch.freq_hz, true);
                  }}
                  className="px-1.5 py-px rounded bg-gold text-[var(--gold-fg)] font-bold hover:brightness-110"
                >
                  AM + Snap
                </button>
              </div>
            )}

            {/* Smart Coverage Notice: No Public Live SDR covers tuned band (e.g. 1090 MHz) */}
            {showNoCoverageHint && (
              <div
                data-testid="no-coverage-hint"
                className="pointer-events-auto inline-flex items-center gap-1.5 px-2 py-0.5 rounded border border-crimson/80 bg-paper/95 text-crimson text-[10px] font-mono-num shadow-sm backdrop-blur-sm"
              >
                <span>No live public SDR covers {formatFrequency(tunedFreqHz, 2)} —</span>
                <button
                  type="button"
                  onClick={handleStartSynth}
                  className="px-1.5 py-px rounded bg-gold text-[var(--gold-fg)] font-bold hover:brightness-110"
                >
                  Preview Synth Test
                </button>
              </div>
            )}

            {/* Connected SDR Out-Of-Range quick auto-switch */}
            {!showNoCoverageHint && outOfReceiverRange && (
              <div className="pointer-events-auto inline-flex items-center gap-1.5 px-2 py-0.5 rounded border border-crimson/80 bg-crimson-bg/95 text-crimson text-[10px] font-mono-num shadow-sm">
                <span>
                  Out of RX range ({formatFrequency(effectiveRxMinHz, 0)}–
                  {formatFrequency(effectiveRxMaxHz, 0)})
                </span>
                <button
                  type="button"
                  onClick={handleAutoConnectBest}
                  className="px-1.5 py-px rounded bg-gold text-[var(--gold-fg)] font-bold hover:brightness-110"
                >
                  Auto-Switch SDR
                </button>
              </div>
            )}

            {/* Auto-Switch / Peak-Snap Toast Notice */}
            {autoConnectNotice && (
              <div
                data-testid="rf-toast-notice"
                className="pointer-events-auto inline-flex items-center gap-1.5 px-2 py-0.5 rounded border border-gold/80 bg-paper/95 text-gold text-[10px] font-mono-num shadow-sm backdrop-blur-sm"
              >
                <span>{autoConnectNotice}</span>
                <button
                  type="button"
                  onClick={() => setAutoConnectNotice(null)}
                  className="text-muted hover:text-ink"
                  title="Dismiss"
                >
                  <X className="w-3 h-3" />
                </button>
              </div>
            )}
          </div>
        )}

        {/* 1-Click Standby Mission Cards Overlay (visible ONLY when disconnected) */}
        {streamState === 'disconnected' && (
          <div
            data-testid="mission-cards"
            className={`absolute inset-0 z-10 flex flex-col items-center justify-center px-3 pb-2.5 overflow-y-auto bg-desk/75 backdrop-blur-[1px] ${
              hasFloatingHud ? 'pt-9' : 'pt-2.5'
            }`}
          >
            <div className="w-full max-w-[920px] space-y-2">
              <div className="flex items-center justify-between px-0.5">
                <span className="text-[10px] font-bold uppercase tracking-widest text-gold font-mono-num">
                  Launch Live RF Mission
                </span>
                <button
                  type="button"
                  onClick={handleStartSynth}
                  className="inline-flex items-center gap-1 text-[10px] font-mono-num text-gc-slate hover:text-gold transition-colors"
                >
                  <Sparkles className="w-3 h-3" />
                  Offline Synth Test
                </button>
              </div>

              <div className="grid grid-cols-2 lg:grid-cols-4 gap-2">
                {/* Mission 1: Auto-Tune Nearest Live Radio */}
                <button
                  type="button"
                  data-testid="mission-card-nearest"
                  onClick={handleMissionNearest}
                  className="group text-left rounded border border-rule bg-paper/95 hover:border-gold hover:bg-paper-alt p-2.5 transition-all flex flex-col justify-between gap-1.5 shadow-sm"
                >
                  <div className="flex items-center justify-between gap-1">
                    <span className="inline-flex items-center justify-center w-6 h-6 rounded bg-forest-bg border border-forest/60 text-forest shrink-0">
                      <Radio className="w-3.5 h-3.5" />
                    </span>
                    <span className="text-[9px] font-mono-num text-forest uppercase font-semibold">
                      Auto-Peak
                    </span>
                  </div>
                  <div>
                    <div className="text-[11px] font-bold text-ink group-hover:text-gold leading-snug">
                      Auto-Tune Nearest Live Radio
                    </div>
                    <div className="text-[10px] text-gc-slate leading-tight mt-0.5">
                      Connects nearest drop-free SDR &amp; locks strongest live signal
                    </div>
                  </div>
                </button>

                {/* Mission 2: Military Air & HFGCS Watch */}
                <button
                  type="button"
                  data-testid="mission-card-military"
                  onClick={handleMissionMilitary}
                  className="group text-left rounded border border-rule bg-paper/95 hover:border-gold hover:bg-paper-alt p-2.5 transition-all flex flex-col justify-between gap-1.5 shadow-sm"
                >
                  <div className="flex items-center justify-between gap-1">
                    <span className="inline-flex items-center justify-center w-6 h-6 rounded bg-crimson-bg border border-crimson/60 text-crimson shrink-0">
                      <Shield className="w-3.5 h-3.5" />
                    </span>
                    <span className="text-[9px] font-mono-num text-crimson uppercase font-semibold">
                      Mil Ops + Decode
                    </span>
                  </div>
                  <div>
                    <div className="text-[11px] font-bold text-ink group-hover:text-gold leading-snug">
                      Military Air &amp; HFGCS Watch
                    </div>
                    <div className="text-[10px] text-gc-slate leading-tight mt-0.5">
                      {milMissionLabel} + Military Map + Live Decode
                    </div>
                  </div>
                </button>

                {/* Mission 3: Live World Shortwave -> English */}
                <button
                  type="button"
                  data-testid="mission-card-shortwave"
                  onClick={handleMissionShortwave}
                  className="group text-left rounded border border-rule bg-paper/95 hover:border-gold hover:bg-paper-alt p-2.5 transition-all flex flex-col justify-between gap-1.5 shadow-sm"
                >
                  <div className="flex items-center justify-between gap-1">
                    <span className="inline-flex items-center justify-center w-6 h-6 rounded bg-paper-alt border border-gold/60 text-gold shrink-0">
                      <Globe className="w-3.5 h-3.5" />
                    </span>
                    <span className="text-[9px] font-mono-num text-gold uppercase font-semibold">
                      ON AIR → EN
                    </span>
                  </div>
                  <div>
                    <div className="text-[11px] font-bold text-ink group-hover:text-gold leading-snug">
                      Live World Shortwave → English
                    </div>
                    <div className="text-[10px] text-gc-slate leading-tight mt-0.5 truncate">
                      {bestLiveBroadcast
                        ? `${bestLiveBroadcast.station} · ${bestLiveBroadcast.freq_khz.toFixed(0)} kHz`
                        : 'Live ON AIR broadcast + Auto EN Captions'}
                    </div>
                  </div>
                </button>

                {/* Mission 4: Jupiter & 40–60 MHz Wideband */}
                <div
                  role="button"
                  tabIndex={0}
                  data-testid="mission-card-wideband"
                  onClick={() => handleMissionWideband()}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' || e.key === ' ') {
                      e.preventDefault();
                      handleMissionWideband();
                    }
                  }}
                  className="group cursor-pointer text-left rounded border border-rule bg-paper/95 hover:border-gold hover:bg-paper-alt p-2.5 transition-all flex flex-col justify-between gap-1.5 shadow-sm"
                >
                  <div className="flex items-center justify-between gap-1">
                    <span className="inline-flex items-center justify-center w-6 h-6 rounded bg-paper-alt border border-gold/60 text-gold shrink-0">
                      <Satellite className="w-3.5 h-3.5" />
                    </span>
                    <div
                      className="inline-flex rounded border border-rule overflow-hidden bg-desk text-[9px] font-mono-num"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <button
                        type="button"
                        onClick={() => setWidebandMissionFreqHz(20_100_000)}
                        className={`px-1.5 py-px transition-colors ${
                          widebandMissionFreqHz === 20_100_000
                            ? 'bg-gold text-[var(--gold-fg)] font-bold'
                            : 'text-muted hover:text-ink'
                        }`}
                      >
                        20.1M
                      </button>
                      <button
                        type="button"
                        onClick={() => setWidebandMissionFreqHz(40_000_000)}
                        className={`px-1.5 py-px transition-colors ${
                          widebandMissionFreqHz === 40_000_000
                            ? 'bg-gold text-[var(--gold-fg)] font-bold'
                            : 'text-muted hover:text-ink'
                        }`}
                      >
                        40M
                      </button>
                    </div>
                  </div>
                  <div>
                    <div className="text-[11px] font-bold text-ink group-hover:text-gold leading-snug">
                      Jupiter &amp; 40–60 MHz Wideband
                    </div>
                    <div className="text-[10px] text-gc-slate leading-tight mt-0.5">
                      Nearest 0–61 MHz Web-888 · {formatFrequency(widebandMissionFreqHz, 1)} AM
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
};

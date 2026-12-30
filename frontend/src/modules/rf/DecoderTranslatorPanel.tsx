import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  Download,
  FlaskConical,
  Image as ImageIcon,
  Languages,
  Maximize2,
  Minimize2,
  Play,
  Radio,
  RotateCcw,
  Satellite,
  ShieldAlert,
  Square,
  Trash2,
  Upload,
  Volume2,
  Wand2,
  X,
  ZoomIn,
  Mic,
  MicOff,
} from 'lucide-react';
import { useIntelStore } from '../../store/useIntelStore';
import {
  int16ToBase64Le,
  liveAudioTap,
  playPcmBase64Preview,
} from './AudioEngine';

type DecoderModeId =
  | 'auto'
  | 'cw'
  | 'voice_stt'
  | 'ale'
  | 'rtty'
  | 'navtex'
  | 'psk31'
  | 'afsk1200'
  | 'wefax'
  | 'sstv'
  | 'noaa_apt'
  | 'time_signal'
  | 'wspr_ft8'
  | 'dtmf'
  | 'ctcss'
  | 'drone_acoustic';

type TranslateProvider = 'auto' | 'ollama';
type TimeStandard = 'auto' | 'chu' | 'dcf77' | 'wwv';
type WeakSignalSubmode = 'auto' | 'ft8' | 'js8' | 'wspr';
type DroneProfileId = 'consumer_quad' | 'fpv_racer' | 'heavy_hex' | 'micro_quad';

const DRONE_PROFILE_OPTIONS: readonly { id: DroneProfileId; label: string }[] = [
  { id: 'consumer_quad', label: 'Consumer Quad (DJI)' },
  { id: 'fpv_racer', label: 'FPV Racing Quad' },
  { id: 'heavy_hex', label: 'Heavy Hexacopter' },
  { id: 'micro_quad', label: 'Micro Quad' },
];

interface DroneTelemetryState {
  detected: boolean;
  alertLevel: 'NONE' | 'POSSIBLE' | 'DETECTED';
  confidencePct: number;
  bpfHz: number | null;
  rpm2Blade: number | null;
  rpm3Blade: number | null;
  droneClass: string;
  harmonicsHz: number[];
  harmonicsSnrDb: number[];
  harmonicsCount: number;
  motorSpreadHz: number;
  mainsHumRejected: boolean;
  snrDb: number | null;
  rmsDbfs: number | null;
  analysisNote: string;
  ts: string;
}

function downsampleFloatToInt16Pcm(
  input: Float32Array,
  inputRate: number,
  targetRate = 12000,
): Int16Array {
  if (input.length === 0) return new Int16Array(0);
  if (inputRate <= targetRate || Math.abs(inputRate - targetRate) < 50) {
    const out = new Int16Array(input.length);
    for (let i = 0; i < input.length; i++) {
      const clamped = Math.max(-1, Math.min(1, input[i]));
      out[i] = Math.round(clamped * 32767);
    }
    return out;
  }
  const ratio = inputRate / targetRate;
  const outLen = Math.max(1, Math.floor(input.length / ratio));
  const out = new Int16Array(outLen);
  for (let i = 0; i < outLen; i++) {
    const start = Math.floor(i * ratio);
    const end = Math.min(input.length, Math.max(start + 1, Math.floor((i + 1) * ratio)));
    let sum = 0;
    for (let j = start; j < end; j++) {
      sum += input[j];
    }
    const avg = Math.max(-1, Math.min(1, sum / (end - start)));
    out[i] = Math.round(avg * 32767);
  }
  return out;
}
type SstvModeId =
  | 'auto'
  | 'pd120'
  | 'pd180'
  | 'pd240'
  | 'pd90'
  | 'robot36'
  | 'martin_m1'
  | 'scottie_s1';

const SSTV_MODE_OPTIONS: readonly { id: SstvModeId; label: string }[] = [
  { id: 'auto', label: 'Auto VIS (Recommended)' },
  { id: 'pd120', label: 'PD120 (ISS ARISS · 640×496)' },
  { id: 'pd180', label: 'PD180 (ISS High-Res · 640×496)' },
  { id: 'pd240', label: 'PD240 (640×496)' },
  { id: 'pd90', label: 'PD90 (320×256)' },
  { id: 'robot36', label: 'Robot 36 (ISS / HF)' },
  { id: 'martin_m1', label: 'Martin M1 (HF)' },
  { id: 'scottie_s1', label: 'Scottie S1 (HF)' },
];

interface DecoderModeDef {
  id: DecoderModeId;
  group: 'primary' | 'digital' | 'image_sync' | 'signaling';
  label: string;
  shortLabel: string;
  testable: boolean;
  outputsImage?: boolean;
  defaultTestText: string;
  hint: string;
}

const DECODER_MODES: readonly DecoderModeDef[] = [
  // Primary / Auto / Voice
  {
    id: 'auto',
    group: 'primary',
    label: 'Auto-Classify',
    shortLabel: 'Auto',
    testable: false,
    defaultTestText: 'CQ DE RINTEL K',
    hint: 'FFT PSD modulation classifier + automatic DSP dispatch',
  },
  {
    id: 'cw',
    group: 'primary',
    label: 'CW / Morse',
    shortLabel: 'CW / Morse',
    testable: true,
    defaultTestText: 'CQ DE RINTEL K',
    hint: 'QSB AGC + QRN spike blanker + adaptive tone/WPM ITU Morse + prosigns',
  },
  {
    id: 'voice_stt',
    group: 'primary',
    label: 'Voice STT (Whisper)',
    shortLabel: 'Voice STT',
    testable: false,
    defaultTestText: '',
    hint: 'Offline faster-whisper (tiny int8) AM/SSB/FM voice transcription + translation',
  },

  // Digital Text & Military HF
  {
    id: 'ale',
    group: 'digital',
    label: '2G ALE (Mil HF)',
    shortLabel: '2G ALE',
    testable: true,
    defaultTestText: 'TO:RINTEL TIS:W1AW AMD:CHECK IN OK',
    hint: 'MIL-STD-188-141A 8-FSK 125 bd Golay(24,12) military HF callsigns & AMD text',
  },
  {
    id: 'rtty',
    group: 'digital',
    label: 'RTTY (Baudot)',
    shortLabel: 'RTTY',
    testable: true,
    defaultTestText: 'RYRY REDEEMED TEST',
    hint: 'ITA2 5-bit FSK Baudot (45.45/50/75 bd, 170/425/850 Hz shift)',
  },
  {
    id: 'navtex',
    group: 'digital',
    label: 'NAVTEX / SITOR-B',
    shortLabel: 'NAVTEX',
    testable: true,
    defaultTestText: 'ZCZC RINTEL',
    hint: '100 bd 170 Hz shift CCIR-476 constant-weight FEC maritime bulletins',
  },
  {
    id: 'psk31',
    group: 'digital',
    label: 'BPSK31',
    shortLabel: 'PSK31',
    testable: true,
    defaultTestText: 'HELLO',
    hint: '31.25 bd differential phase + G3PLX Varicode text',
  },
  {
    id: 'afsk1200',
    group: 'digital',
    label: 'AFSK1200 / APRS',
    shortLabel: 'APRS',
    testable: true,
    defaultTestText: 'N0CALL>APRS:REDEEMED TEST',
    hint: 'Bell 202 1200/2200 Hz NRZI HDLC AX.25 packet + CRC-16 check',
  },

  // Radio Images, Atomic Time & Weak-Signal Sync
  {
    id: 'wefax',
    group: 'image_sync',
    label: 'WEFAX (Fax Img)',
    shortLabel: 'WEFAX Img',
    testable: true,
    outputsImage: true,
    defaultTestText: 'REDEEMED WEFAX',
    hint: '120 LPM HF Weather Radiofax (1500–2300 Hz FM) -> live grayscale PNG',
  },
  {
    id: 'sstv',
    group: 'image_sync',
    label: 'SSTV (Sat / HF Img)',
    shortLabel: 'SSTV Img',
    testable: true,
    outputsImage: true,
    defaultTestText: 'ISS ARISS PD120',
    hint: 'ISS PD120/PD180/PD240/PD90 · Robot 36 · Martin M1 · Scottie S1 VIS -> progressive color PNG',
  },
  {
    id: 'noaa_apt',
    group: 'image_sync',
    label: 'NOAA APT (Sat Img)',
    shortLabel: 'NOAA APT',
    testable: true,
    outputsImage: true,
    defaultTestText: 'NOAA-19 APT',
    hint: 'NOAA 15/18/19 2400 Hz AM subcarrier weather satellite Earth imagery -> PNG',
  },
  {
    id: 'time_signal',
    group: 'image_sync',
    label: 'Time Signal (CHU/WWV/DCF77)',
    shortLabel: 'Time Sig',
    testable: true,
    defaultTestText: '2026-12-30T02:30:00Z',
    hint: 'CHU 300 bd FSK / DCF77 AM BCD / WWV 100 Hz atomic clock UTC decoder',
  },
  {
    id: 'wspr_ft8',
    group: 'image_sync',
    label: 'WSPR / FT8',
    shortLabel: 'WSPR / FT8',
    testable: true,
    defaultTestText: 'FT8',
    hint: 'FT8/JS8Call 8-FSK Costas [3,1,4,0,6,5,2] sync & WSPR 4-FSK burst detector',
  },

  // Signaling & Tones
  {
    id: 'dtmf',
    group: 'signaling',
    label: 'DTMF Tones',
    shortLabel: 'DTMF',
    testable: true,
    defaultTestText: '5551234*',
    hint: 'Dual-tone Q.23 Goertzel bank (0-9, A-D, *, #)',
  },
  {
    id: 'ctcss',
    group: 'signaling',
    label: 'CTCSS / PL',
    shortLabel: 'CTCSS / PL',
    testable: true,
    defaultTestText: '100.0',
    hint: '50-tone EIA repeater sub-audible squelch tone detector (67–254.1 Hz)',
  },
  {
    id: 'drone_acoustic',
    group: 'signaling',
    label: 'Drone Motor (Acoustic)',
    shortLabel: 'Drone',
    testable: true,
    defaultTestText: 'consumer_quad',
    hint: 'Counter-UAS acoustic blade-pass harmonic comb & RPM detector (Live Mic / SDR Audio / WAV)',
  },
];

interface LanguageOption {
  code: string;
  name: string;
}

const DEFAULT_LANGUAGES: readonly LanguageOption[] = [
  { code: 'en', name: 'English' },
  { code: 'es', name: 'Spanish' },
  { code: 'fr', name: 'French' },
  { code: 'de', name: 'German' },
  { code: 'ru', name: 'Russian' },
  { code: 'uk', name: 'Ukrainian' },
  { code: 'zh-CN', name: 'Chinese (Simplified)' },
  { code: 'zh-TW', name: 'Chinese (Traditional)' },
  { code: 'ar', name: 'Arabic' },
  { code: 'fa', name: 'Persian / Farsi' },
  { code: 'he', name: 'Hebrew' },
  { code: 'ja', name: 'Japanese' },
  { code: 'ko', name: 'Korean' },
  { code: 'tr', name: 'Turkish' },
  { code: 'pl', name: 'Polish' },
  { code: 'pt', name: 'Portuguese' },
  { code: 'it', name: 'Italian' },
  { code: 'nl', name: 'Dutch' },
  { code: 'sv', name: 'Swedish' },
  { code: 'hi', name: 'Hindi' },
  { code: 'ur', name: 'Urdu' },
];

interface ProtocolMatrixEntry {
  id: string;
  name: string;
  category: string;
  tier: 'builtin' | 'voice' | 'iq_external' | 'encrypted';
  bandwidth?: string;
  notes?: string;
}

const FALLBACK_PROTOCOL_MATRIX: readonly ProtocolMatrixEntry[] = [
  { id: 'cw', name: 'CW / Morse (QSB-Hardened)', category: 'Built-In DSP', tier: 'builtin', bandwidth: '100–500 Hz', notes: 'AGC + QRN blanker + adaptive WPM/tone + prosigns' },
  { id: 'ale', name: 'MIL-STD-188-141A 2G ALE', category: 'Built-In DSP', tier: 'builtin', bandwidth: '2.4 kHz', notes: '8-FSK Golay(24,12) military HF callsigns & AMD' },
  { id: 'rtty', name: 'RTTY (ITA2 Baudot)', category: 'Built-In DSP', tier: 'builtin', bandwidth: '170–850 Hz', notes: '45.45 / 50 / 75 baud FSK' },
  { id: 'navtex', name: 'NAVTEX / SITOR-B', category: 'Built-In DSP', tier: 'builtin', bandwidth: '170 Hz', notes: '100 bd CCIR-476 maritime bulletins (518/490 kHz)' },
  { id: 'psk31', name: 'BPSK31', category: 'Built-In DSP', tier: 'builtin', bandwidth: '31.25 Hz', notes: 'Differential PSK Varicode' },
  { id: 'afsk1200', name: 'AFSK1200 / APRS / AX.25', category: 'Built-In DSP', tier: 'builtin', bandwidth: '2.5 kHz', notes: 'Bell 202 HDLC + CRC-16 check' },
  { id: 'wefax', name: 'WEFAX / HF Radiofax', category: 'Built-In DSP', tier: 'builtin', bandwidth: '1.9 kHz', notes: '120 LPM FM subcarrier -> live PNG weather charts' },
  { id: 'sstv', name: 'SSTV (ISS PD120/180/240/90, Martin, Scottie, Robot)', category: 'Built-In DSP', tier: 'builtin', bandwidth: '2.4–5 kHz', notes: 'VIS auto-detect + progressive RGB/YCbCr scanlines -> live color PNG' },
  { id: 'noaa_apt', name: 'NOAA APT Weather Satellite (137 MHz)', category: 'Built-In DSP', tier: 'builtin', bandwidth: '34–40 kHz FM', notes: 'Live 2400 Hz AM subcarrier Sync-A/B Earth imagery decoder; supports wide-FM streams & uploaded WAV passes' },
  { id: 'time_signal', name: 'CHU / DCF77 / WWV Time', category: 'Built-In DSP', tier: 'builtin', bandwidth: '100–300 Hz', notes: 'Atomic clock UTC BCD/FSK decoder' },
  { id: 'wspr_ft8', name: 'FT8 / JS8Call / WSPR Sync', category: 'Built-In DSP', tier: 'builtin', bandwidth: '6–50 Hz', notes: 'Costas sync & 4/8-FSK weak-signal burst analyzer' },
  { id: 'dtmf', name: 'DTMF & CTCSS/PL', category: 'Built-In DSP', tier: 'builtin', bandwidth: 'Audio', notes: 'Goertzel keypad + 50 EIA PL tones' },
  { id: 'drone_acoustic', name: 'Drone Motor (Acoustic Counter-UAS)', category: 'Counter-UAS Acoustic', tier: 'builtin', bandwidth: '80–2500 Hz', notes: 'Blade-pass frequency (BPF) harmonic comb, RPM estimation & 50/60 Hz mains hum rejection (Live Mic / SDR / WAV)' },
  { id: 'voice_stt', name: 'Voice STT (faster-whisper)', category: 'Voice AI', tier: 'voice', bandwidth: '2.4–6 kHz', notes: 'Offline local Whisper small/tiny voice transcription' },
  { id: 'adsb', name: 'ADS-B / Mode-S (1090 MHz)', category: 'IQ / Wideband', tier: 'iq_external', bandwidth: '2 MHz', notes: 'Requires wideband VHF/UHF IQ feed (live aircraft map integrated via ADS-B feeds)' },
  { id: 'stanag', name: 'STANAG 4285 / DMR / P25 / TETRA', category: 'Encrypted / Prop', tier: 'encrypted', bandwidth: '2.4–25 kHz', notes: 'Modulation & traffic metadata classified; encrypted payloads require authorized keys' },
];

interface DecodeLogEntry {
  id: string;
  ts: string;
  mode: string;
  decodedText: string;
  translatedText?: string | null;
  detectedLang?: string | null;
  classification?: Record<string, unknown> | null;
  metadata?: Record<string, unknown> | null;
  imageB64?: string | null;
  imageMime?: string | null;
}

interface DecodedImageState {
  id: string;
  b64: string;
  mime: string;
  mode: string;
  width?: number | null;
  height?: number | null;
  ts: string;
  caption?: string;
  metadata?: Record<string, unknown> | null;
  isProgressive?: boolean;
  visCode?: number | null;
  sstvModeName?: string | null;
  linesDecoded?: number | null;
  expectedLines?: number | null;
  progressPct?: number | null;
}

interface TestSignalResult {
  mode: string;
  encodedText: string;
  decodedText: string;
  exactMatch: boolean;
  sampleRate: number;
  durationS?: number;
  audioB64?: string;
  imageB64?: string | null;
  imageMime?: string | null;
  imageWidth?: number | null;
  imageHeight?: number | null;
  metadata?: Record<string, unknown>;
}

interface TranslateResult {
  translatedText: string;
  detectedLang: string;
  targetLang: string;
  provider: string;
  cached: boolean;
}

function getDecodersLiveWsUrl(): string {
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${protocol}//${window.location.host}/ws/decoders/live`;
}

async function fetchJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    ...init,
    headers: {
      'Content-Type': 'application/json',
      ...(init?.headers ?? {}),
    },
  });
  if (!res.ok) {
    let detail = `HTTP ${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (typeof body?.detail === 'string') detail = body.detail;
      else if (typeof body?.message === 'string') detail = body.message;
    } catch {
      // ignore non-json
    }
    throw new Error(detail);
  }
  return (await res.json()) as T;
}

function downloadBase64Image(b64: string, mime: string, mode: string): void {
  const ts = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19) + 'Z';
  const ext = mime.includes('jpeg') || mime.includes('jpg') ? 'jpg' : 'png';
  const a = document.createElement('a');
  a.href = `data:${mime};base64,${b64}`;
  a.download = `redeemed-intel-${mode}-${ts}.${ext}`;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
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

function formatMetaChips(
  meta?: Record<string, unknown> | null,
  opts?: { omitFamily?: boolean },
): string[] {
  if (!meta) return [];
  const chips: string[] = [];
  if (typeof meta.wpm === 'number') chips.push(`${meta.wpm.toFixed(1)} WPM`);
  if (typeof meta.tone_hz === 'number') chips.push(`${Math.round(meta.tone_hz)} Hz`);
  if (typeof meta.peak_freq_hz === 'number') chips.push(`${Math.round(meta.peak_freq_hz)} Hz`);
  if (typeof meta.base_freq_hz === 'number') chips.push(`${Math.round(meta.base_freq_hz)} Hz`);
  if (typeof meta.baud === 'number') chips.push(`${meta.baud} bd`);
  if (typeof meta.shift_hz === 'number') chips.push(`Δ${Math.round(meta.shift_hz)} Hz`);
  if (typeof meta.ctcss_hz === 'number') chips.push(`PL ${meta.ctcss_hz.toFixed(1)} Hz`);
  if (typeof meta.frequency_hz === 'number') chips.push(`${meta.frequency_hz.toFixed(1)} Hz`);
  if (typeof meta.snr_db === 'number') chips.push(`SNR ${meta.snr_db.toFixed(1)} dB`);
  if (typeof meta.language_probability === 'number' && meta.language_probability > 0) {
    chips.push(`${Math.round(meta.language_probability * 100)}% conf`);
  }
  if (typeof meta.model === 'string' && meta.model.trim()) {
    chips.push(`whisper:${meta.model.trim()}`);
  }
  if (typeof meta.crc_ok === 'boolean') chips.push(meta.crc_ok ? 'CRC OK' : 'CRC FAIL');
  if (typeof meta.lpm === 'number') chips.push(`${meta.lpm} LPM`);
  if (typeof meta.vis_code === 'number') chips.push(`VIS ${meta.vis_code}`);
  if (typeof meta.sstv_mode === 'string' && meta.sstv_mode.trim()) {
    chips.push(meta.sstv_mode.trim());
  }
  if (typeof meta.standard === 'string' && meta.standard.trim()) {
    chips.push(meta.standard.trim().toUpperCase());
  }
  if (typeof meta.correlation === 'number') {
    chips.push(`r=${meta.correlation.toFixed(2)}`);
  }
  if (typeof meta.bandwidth_hz === 'number') chips.push(`BW ${Math.round(meta.bandwidth_hz)} Hz`);
  else if (typeof meta.bw_6db_hz === 'number') chips.push(`BW ${Math.round(meta.bw_6db_hz)} Hz`);
  if (!opts?.omitFamily) {
    if (typeof meta.family === 'string' && meta.family.trim()) chips.push(meta.family.trim());
    else if (typeof meta.classification === 'string' && meta.classification.trim()) {
      chips.push(meta.classification.trim());
    }
  }
  return Array.from(new Set(chips));
}

export const DecoderTranslatorPanel: React.FC = () => {
  const streamState = useIntelStore((s) => s.streamState);
  const tunedFreqHz = useIntelStore((s) => s.tunedFreqHz);
  const smartTuneOrAutoHop = useIntelStore((s) => s.smartTuneOrAutoHop);

  // Decoder Controls (default to AUTO so 1-click Start Live Decode handles voice, CW, RTTY automatically)
  const [mode, setMode] = useState<DecoderModeId>('auto');
  const [rttyAutoTune, setRttyAutoTune] = useState<boolean>(true);
  const [rttyBaud, setRttyBaud] = useState<number>(45.45);
  const [rttyShift, setRttyShift] = useState<number>(170);
  const [rttyInvert, setRttyInvert] = useState<boolean>(false);
  const [sstvMode, setSstvMode] = useState<SstvModeId>('auto');
  const [sstvSlantPpm, setSstvSlantPpm] = useState<number>(0);
  const [noaaFalseColor, setNoaaFalseColor] = useState<boolean>(false);
  const [timeStandard, setTimeStandard] = useState<TimeStandard>('auto');
  const [weakSubmode, setWeakSubmode] = useState<WeakSignalSubmode>('auto');
  const [detectedTimeStandard, setDetectedTimeStandard] = useState<string | null>(null);
  const [detectedWeakSubmode, setDetectedWeakSubmode] = useState<string | null>(null);
  const [detectedVisInfo, setDetectedVisInfo] = useState<{
    visCode?: number;
    sstvMode?: string;
    parityOk?: boolean;
  } | null>(null);
  const [autoLockBanner, setAutoLockBanner] = useState<{
    note: string;
    encrypted: boolean;
    summary?: string;
  } | null>(null);
  // Incremented ONLY by explicit user fine-tune control actions (prevents auto-sync WS config/reset loops!)
  const [userParamRev, setUserParamRev] = useState<number>(0);
  // Incremented by live imagery tweaks (slant_ppm / false_color) so WS updates config WITHOUT resetting in-flight scanlines
  const [softParamRev, setSoftParamRev] = useState<number>(0);

  // Satellite WAV Upload & Image Gallery / Lightbox
  const [uploadingWav, setUploadingWav] = useState<boolean>(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [satTuneNotice, setSatTuneNotice] = useState<string | null>(null);
  const [imageGallery, setImageGallery] = useState<DecodedImageState[]>([]);
  const [lightboxOpen, setLightboxOpen] = useState<boolean>(false);
  const wavInputRef = useRef<HTMLInputElement | null>(null);

  // Counter-UAS Drone Motor Acoustic Detector & Live Browser Mic State
  const [droneSource, setDroneSource] = useState<'sdr' | 'mic'>('sdr');
  const [droneProfile, setDroneProfile] = useState<DroneProfileId>('consumer_quad');
  const [droneTelemetry, setDroneTelemetry] = useState<DroneTelemetryState | null>(null);
  const [micActive, setMicActive] = useState<boolean>(false);
  const [micError, setMicError] = useState<string | null>(null);
  const [micLevelPct, setMicLevelPct] = useState<number>(0);
  const droneSourceRef = useRef<'sdr' | 'mic'>('sdr');
  droneSourceRef.current = droneSource;
  const micStreamRef = useRef<MediaStream | null>(null);
  const micAudioCtxRef = useRef<AudioContext | null>(null);
  const micProcessorRef = useRef<ScriptProcessorNode | null>(null);
  const micSourceNodeRef = useRef<MediaStreamAudioSourceNode | null>(null);
  const micZeroGainRef = useRef<GainNode | null>(null);
  const micLastLevelUpdateRef = useRef<number>(0);

  // Live stream vs 4s window capture state
  const [liveActive, setLiveActive] = useState<boolean>(false);
  const [liveStatus, setLiveStatus] = useState<'idle' | 'connecting' | 'streaming' | 'error'>('idle');
  const [liveError, setLiveError] = useState<string | null>(null);
  const [liveNote, setLiveNote] = useState<string | null>(null);
  const [liveReconnectSeq, setLiveReconnectSeq] = useState<number>(0);
  const [capturing, setCapturing] = useState<boolean>(false);
  const [tapStatus, setTapStatus] = useState(() => liveAudioTap.getStatus());

  // Decoded output log, transcript expand toggle, classification summary, and WEFAX/SSTV live image viewer
  const [logs, setLogs] = useState<DecodeLogEntry[]>([]);
  const [transcriptExpanded, setTranscriptExpanded] = useState<boolean>(false);
  const [latestClassification, setLatestClassification] = useState<Record<string, unknown> | null>(null);
  const [decodedImage, setDecodedImage] = useState<DecodedImageState | null>(null);
  const [copiedLog, setCopiedLog] = useState<boolean>(false);

  // Verify / Test Signal state
  const [backendDefaultTests, setBackendDefaultTests] = useState<Record<string, string>>({});
  const [testText, setTestText] = useState<string>('CQ DE RINTEL K');
  const [testPlayAudio, setTestPlayAudio] = useState<boolean>(true);
  const [testRunning, setTestRunning] = useState<boolean>(false);
  const [testError, setTestError] = useState<string | null>(null);
  const [testResult, setTestResult] = useState<TestSignalResult | null>(null);

  // Auto-Translate + Quick OSINT Translator state
  const [autoTranslate, setAutoTranslate] = useState<boolean>(true);
  const [targetLang, setTargetLang] = useState<string>('en');
  const [sourceLang, setSourceLang] = useState<string>('auto');
  const [provider, setProvider] = useState<TranslateProvider>('auto');
  const [languages, setLanguages] = useState<LanguageOption[]>([...DEFAULT_LANGUAGES]);

  const [quickInput, setQuickInput] = useState<string>('');
  const [quickTranslating, setQuickTranslating] = useState<boolean>(false);
  const [quickError, setQuickError] = useState<string | null>(null);
  const [quickResult, setQuickResult] = useState<TranslateResult | null>(null);
  const [copiedTranslation, setCopiedTranslation] = useState<boolean>(false);

  // Protocol Reference Matrix & Voice STT Status
  const [matrixOpen, setMatrixOpen] = useState<boolean>(false);
  const [protocolMatrix, setProtocolMatrix] = useState<ProtocolMatrixEntry[]>([
    ...FALLBACK_PROTOCOL_MATRIX,
  ]);
  const [matrixLiveLoaded, setMatrixLiveLoaded] = useState<boolean>(false);
  const [voiceSttInfo, setVoiceSttInfo] = useState<{
    available: boolean;
    engine?: string;
    note?: string;
  } | null>(null);

  const wsRef = useRef<WebSocket | null>(null);
  const pcmQueueRef = useRef<Int16Array[]>([]);
  const pcmQueuedSamplesRef = useRef<number>(0);
  const pcmSampleRateRef = useRef<number>(12000);
  const lastWindowTextRef = useRef<string>('');
  const liveReconnectCountRef = useRef<number>(0);
  const liveLastConfigFreqRef = useRef<number>(tunedFreqHz);
  const tunedFreqRef = useRef<number>(tunedFreqHz);
  tunedFreqRef.current = tunedFreqHz;
  const modeRef = useRef<DecoderModeId>(mode);
  modeRef.current = mode;
  const rttyAutoTuneRef = useRef<boolean>(rttyAutoTune);
  rttyAutoTuneRef.current = rttyAutoTune;

  const activeModeDef = useMemo(
    () => DECODER_MODES.find((m) => m.id === mode) ?? DECODER_MODES[0],
    [mode],
  );

  const decoderParams = useMemo(() => {
    if (mode === 'rtty') {
      return {
        baud: rttyBaud,
        shift_hz: rttyShift,
        inverted: rttyInvert,
        auto_tune: rttyAutoTune,
      };
    }
    if (mode === 'sstv') {
      return {
        sstv_mode: sstvMode,
        slant_ppm: sstvSlantPpm,
      };
    }
    if (mode === 'noaa_apt') {
      return {
        false_color: noaaFalseColor,
      };
    }
    if (mode === 'drone_acoustic') {
      return {
        drone_profile: droneProfile,
      };
    }
    if (mode === 'time_signal') {
      return { standard: timeStandard };
    }
    if (mode === 'wspr_ft8') {
      return { submode: weakSubmode };
    }
    if (mode === 'auto') {
      return { language: sourceLang, auto_tune: rttyAutoTune };
    }
    if (mode === 'voice_stt') {
      return { language: sourceLang };
    }
    return {};
  }, [
    mode,
    rttyBaud,
    rttyShift,
    rttyInvert,
    rttyAutoTune,
    sstvMode,
    sstvSlantPpm,
    noaaFalseColor,
    droneProfile,
    timeStandard,
    weakSubmode,
    sourceLang,
  ]);

  // Silently sync adaptive backend discoveries (RTTY baud/shift/polarity, time standard, weak submode, encrypted lock)
  // without incrementing userParamRev -> zero WS config/reset feedback loop!
  const applyAdaptiveMetadata = useCallback(
    (meta?: Record<string, unknown> | null) => {
      if (!meta || typeof meta !== 'object') return;
      const rec =
        meta.recommended_params && typeof meta.recommended_params === 'object'
          ? (meta.recommended_params as Record<string, unknown>)
          : null;

      const rawBaud =
        typeof rec?.baud === 'number'
          ? rec.baud
          : typeof meta.baud === 'number'
            ? meta.baud
            : null;
      const rawShift =
        typeof rec?.shift_hz === 'number'
          ? rec.shift_hz
          : typeof meta.shift_hz === 'number'
            ? meta.shift_hz
            : null;
      const rawInv =
        typeof rec?.inverted === 'boolean'
          ? rec.inverted
          : typeof meta.inverted === 'boolean'
            ? meta.inverted
            : null;

      const snapBaud = (b: number): number | null => {
        const opts = [45.45, 50, 75];
        let best = opts[0];
        let bestDiff = Math.abs(b - best);
        for (const o of opts) {
          const d = Math.abs(b - o);
          if (d < bestDiff) {
            best = o;
            bestDiff = d;
          }
        }
        return bestDiff <= 4 ? best : null;
      };

      const snapShift = (sh: number): number | null => {
        const opts = [170, 425, 450, 850];
        let best = opts[0];
        let bestDiff = Math.abs(sh - best);
        for (const o of opts) {
          const d = Math.abs(sh - o);
          if (d < bestDiff) {
            best = o;
            bestDiff = d;
          }
        }
        return bestDiff <= 60 ? best : null;
      };

      if (rttyAutoTuneRef.current && (meta.auto_tuned === true || rec !== null)) {
        if (rawBaud !== null) {
          const b = snapBaud(rawBaud);
          if (b !== null) setRttyBaud(b);
        }
        if (rawShift !== null) {
          const sh = snapShift(rawShift);
          if (sh !== null) setRttyShift(sh);
        }
        if (rawInv !== null) {
          setRttyInvert(rawInv);
        }
      }

      const detStd =
        typeof rec?.standard === 'string' && rec.standard.trim()
          ? rec.standard.trim().toLowerCase()
          : typeof meta.standard === 'string' && meta.standard.trim()
            ? meta.standard.trim().toLowerCase()
            : null;
      if (detStd && detStd !== 'auto') {
        setDetectedTimeStandard(detStd.toUpperCase());
      }

      const detSub =
        typeof rec?.submode === 'string' && rec.submode.trim()
          ? rec.submode.trim().toLowerCase()
          : typeof meta.submode === 'string' && meta.submode.trim()
            ? meta.submode.trim().toLowerCase()
            : null;
      if (detSub && detSub !== 'auto') {
        setDetectedWeakSubmode(detSub.toUpperCase());
      }

      const visCodeVal = typeof meta.vis_code === 'number' ? meta.vis_code : undefined;
      const sstvModeName =
        typeof meta.sstv_mode === 'string' && meta.sstv_mode.trim()
          ? meta.sstv_mode.trim()
          : typeof rec?.sstv_mode === 'string' && rec.sstv_mode.trim()
            ? rec.sstv_mode.trim()
            : undefined;
      if (visCodeVal !== undefined || sstvModeName) {
        setDetectedVisInfo({
          visCode: visCodeVal,
          sstvMode: sstvModeName,
          parityOk:
            typeof meta.vis_parity_ok === 'boolean' ? meta.vis_parity_ok : undefined,
        });
      }

      // Drone Motor Acoustic Detector telemetry extraction
      if (
        typeof meta.alert_level === 'string' ||
        typeof meta.drone_class === 'string' ||
        typeof meta.bpf_hz === 'number' ||
        Array.isArray(meta.harmonics_hz)
      ) {
        const rawLevel = String(meta.alert_level ?? (meta.detected ? 'DETECTED' : 'NONE')).toUpperCase();
        const alertLevel: DroneTelemetryState['alertLevel'] =
          rawLevel === 'DETECTED'
            ? 'DETECTED'
            : rawLevel === 'POSSIBLE'
              ? 'POSSIBLE'
              : 'NONE';
        const rawConf = typeof meta.confidence === 'number' ? meta.confidence : 0;
        const confidencePct = Math.max(
          0,
          Math.min(100, Math.round(rawConf <= 1.0 ? rawConf * 100 : rawConf)),
        );
        const harmonicsHz = Array.isArray(meta.harmonics_hz)
          ? (meta.harmonics_hz as unknown[])
              .map((v) => Number(v))
              .filter((v) => Number.isFinite(v) && v > 0)
          : [];
        const harmonicsSnrDb = Array.isArray(meta.harmonics_snr_db)
          ? (meta.harmonics_snr_db as unknown[])
              .map((v) => Number(v))
              .filter((v) => Number.isFinite(v))
          : [];
        setDroneTelemetry({
          detected: Boolean(meta.detected ?? alertLevel === 'DETECTED'),
          alertLevel,
          confidencePct,
          bpfHz: typeof meta.bpf_hz === 'number' && Number.isFinite(meta.bpf_hz) ? meta.bpf_hz : null,
          rpm2Blade:
            typeof meta.rpm_2blade === 'number' && Number.isFinite(meta.rpm_2blade)
              ? meta.rpm_2blade
              : null,
          rpm3Blade:
            typeof meta.rpm_3blade === 'number' && Number.isFinite(meta.rpm_3blade)
              ? meta.rpm_3blade
              : null,
          droneClass:
            typeof meta.drone_class === 'string' && meta.drone_class.trim()
              ? meta.drone_class.trim()
              : 'Unknown / Ambient',
          harmonicsHz,
          harmonicsSnrDb,
          harmonicsCount:
            typeof meta.harmonics_count === 'number'
              ? meta.harmonics_count
              : harmonicsHz.length,
          motorSpreadHz:
            typeof meta.motor_spread_hz === 'number' && Number.isFinite(meta.motor_spread_hz)
              ? meta.motor_spread_hz
              : 0,
          mainsHumRejected: Boolean(meta.mains_hum_rejected),
          snrDb: typeof meta.snr_db === 'number' && Number.isFinite(meta.snr_db) ? meta.snr_db : null,
          rmsDbfs:
            typeof meta.rms_dbfs === 'number' && Number.isFinite(meta.rms_dbfs)
              ? meta.rms_dbfs
              : null,
          analysisNote:
            typeof meta.analysis_note === 'string' && meta.analysis_note.trim()
              ? meta.analysis_note.trim()
              : '',
          ts: new Date().toISOString().slice(11, 19) + 'Z',
        });
      }

      const isEncrypted = Boolean(meta.likely_encrypted_or_sync);
      const autoNote =
        typeof meta.auto_tune_note === 'string' && meta.auto_tune_note.trim()
          ? meta.auto_tune_note.trim()
          : null;

      if (autoNote || isEncrypted || meta.auto_tuned === true) {
        const parts: string[] = [];
        if (rawBaud !== null) parts.push(`${rawBaud} bd`);
        if (rawShift !== null) parts.push(`${Math.round(rawShift)} Hz`);
        if (rawInv !== null && !isEncrypted) parts.push(rawInv ? 'INV' : 'NORM');
        const summary = parts.length > 0 ? parts.join(' · ') : undefined;
        setAutoLockBanner({
          note:
            autoNote ??
            (isEncrypted
              ? 'Synchronous or encrypted military FSK traffic'
              : 'Auto-locked optimal decoder parameters'),
          encrypted: isEncrypted,
          summary,
        });
      }
    },
    [],
  );

  // Keep default test text synced with backend default_test_text when switching modes
  useEffect(() => {
    setAutoLockBanner(null);
    if (activeModeDef.id !== 'sstv') {
      setDetectedVisInfo(null);
    }
    if (activeModeDef.testable) {
      const fromApi = backendDefaultTests[activeModeDef.id];
      setTestText(fromApi ?? activeModeDef.defaultTestText);
    }
  }, [activeModeDef, backendDefaultTests]);

  // Poll live audio tap buffer status at 2 Hz
  useEffect(() => {
    const id = window.setInterval(() => {
      setTapStatus(liveAudioTap.getStatus());
    }, 500);
    return () => window.clearInterval(id);
  }, []);

  // Load live protocol catalog, default test strings & supported languages from backend
  useEffect(() => {
    let alive = true;
    fetchJson<Record<string, unknown>>('/api/decoders/modes')
      .then((raw) => {
        if (!alive) return;
        if (raw.voice_stt && typeof raw.voice_stt === 'object') {
          const vs = raw.voice_stt as Record<string, unknown>;
          setVoiceSttInfo({
            available: Boolean(vs.available),
            engine: vs.engine ? String(vs.engine) : undefined,
            note: vs.note ? String(vs.note) : undefined,
          });
        }

        const rawBuiltin = Array.isArray(raw.builtin_decoders)
          ? (raw.builtin_decoders as Record<string, unknown>[])
          : [];
        if (rawBuiltin.length > 0) {
          const defaultsMap: Record<string, string> = {};
          for (const b of rawBuiltin) {
            const bid = String(b.id ?? '');
            if (bid && typeof b.default_test_text === 'string' && b.default_test_text.trim()) {
              defaultsMap[bid] = b.default_test_text;
            }
          }
          setBackendDefaultTests(defaultsMap);
        }

        const items: ProtocolMatrixEntry[] = [];
        const rawMatrix = Array.isArray(raw.protocol_matrix)
          ? (raw.protocol_matrix as Record<string, unknown>[])
          : [];

        for (const entry of rawMatrix) {
          const name = String(entry.protocol ?? entry.name ?? '');
          if (!name) continue;
          const id = name.toLowerCase().replace(/[^a-z0-9]+/g, '-');
          const tierStr = String(entry.tier ?? '').toLowerCase();
          const isEncrypted = Boolean(entry.encrypted) || tierStr.includes('encrypt');
          let tier: ProtocolMatrixEntry['tier'] = 'builtin';
          if (isEncrypted) {
            tier = 'encrypted';
          } else if (tierStr.includes('voice') || tierStr.includes('stt')) {
            tier = 'voice';
          } else if (tierStr.includes('iq') || tierStr.includes('external')) {
            tier = 'iq_external';
          }
          items.push({
            id,
            name,
            category: String(entry.tier_label ?? entry.tier ?? tier),
            tier,
            bandwidth: entry.modulation ? String(entry.modulation) : undefined,
            notes: [
              entry.typical_bands ? String(entry.typical_bands) : null,
              entry.tool_or_note ? String(entry.tool_or_note) : null,
            ]
              .filter(Boolean)
              .join(' — '),
          });
        }

        if (items.length === 0 && rawBuiltin.length > 0) {
          for (const entry of rawBuiltin) {
            const id = String(entry.id ?? '');
            if (!id) continue;
            const tierStr = String(entry.tier ?? '').toLowerCase();
            items.push({
              id,
              name: String(entry.name ?? id.toUpperCase()),
              category: String(entry.category ?? tierStr),
              tier: tierStr.includes('stt') || tierStr.includes('voice') ? 'voice' : 'builtin',
              bandwidth: entry.typical_bands ? String(entry.typical_bands) : undefined,
              notes: entry.description ? String(entry.description) : undefined,
            });
          }
        }

        if (items.length > 0) {
          setProtocolMatrix(items);
          setMatrixLiveLoaded(true);
        }
      })
      .catch(() => {
        // Keep clean fallback catalog until backend decoders router mounts
      });

    fetchJson<Record<string, unknown>>('/api/translate/languages')
      .then((raw) => {
        if (!alive) return;
        const arr = Array.isArray(raw)
          ? raw
          : Array.isArray(raw.languages)
            ? raw.languages
            : null;
        if (arr && arr.length > 0) {
          const parsed: LanguageOption[] = arr
            .map((item: unknown) => {
              if (typeof item === 'object' && item !== null) {
                const rec = item as Record<string, unknown>;
                const code = String(rec.code ?? rec.id ?? '');
                const name = String(rec.name ?? rec.label ?? code);
                return code ? { code, name } : null;
              }
              return null;
            })
            .filter((x): x is LanguageOption => x !== null);
          if (parsed.length > 0) setLanguages(parsed);
        } else if (raw && typeof raw.languages === 'object' && raw.languages !== null) {
          const entries = Object.entries(raw.languages as Record<string, string>).map(
            ([code, name]) => ({ code, name: String(name) }),
          );
          if (entries.length > 0) setLanguages(entries);
        }
      })
      .catch(() => {
        // Default 21-language list stays active
      });

    return () => {
      alive = false;
    };
  }, []);

  const appendDecodeLog = useCallback((entry: Omit<DecodeLogEntry, 'id' | 'ts'>) => {
    const ts = new Date().toISOString().slice(11, 19) + 'Z';
    const next: DecodeLogEntry = {
      ...entry,
      id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
      ts,
    };
    setLogs((prev) => [next, ...prev].slice(0, 60));
    if (entry.classification) {
      setLatestClassification(entry.classification);
    }
  }, []);

  const updateDecodedImageFromPayload = useCallback(
    (
      payload: Record<string, unknown>,
      fallbackMode: string,
      caption?: string,
      opts?: { progressive?: boolean },
    ) => {
      const b64 =
        typeof payload.image_b64 === 'string' && payload.image_b64.length > 0
          ? payload.image_b64
          : null;
      if (!b64) return;
      const mime =
        typeof payload.image_mime === 'string' && payload.image_mime.trim()
          ? payload.image_mime.trim()
          : 'image/png';
      const meta = (payload.metadata as Record<string, unknown> | undefined) ?? null;
      const modeName = String(payload.mode ?? fallbackMode);
      const visCode = typeof meta?.vis_code === 'number' ? meta.vis_code : null;
      const sstvModeName =
        typeof meta?.sstv_mode === 'string' && meta.sstv_mode.trim()
          ? meta.sstv_mode.trim()
          : null;
      const linesDecoded =
        typeof meta?.lines_decoded === 'number' ? meta.lines_decoded : null;
      const expectedLines =
        typeof meta?.expected_lines === 'number' ? meta.expected_lines : null;
      const progressPct =
        typeof meta?.progress_pct === 'number'
          ? meta.progress_pct
          : linesDecoded !== null && expectedLines !== null && expectedLines > 0
            ? Math.min(100, Math.round((linesDecoded / expectedLines) * 100))
            : null;
      const width =
        typeof payload.image_width === 'number'
          ? payload.image_width
          : typeof meta?.width === 'number'
            ? meta.width
            : null;
      const height =
        typeof payload.image_height === 'number'
          ? payload.image_height
          : typeof meta?.height === 'number'
            ? meta.height
            : null;

      const ts = new Date().toISOString().slice(11, 19) + 'Z';
      const nextImg: DecodedImageState = {
        id: `${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
        b64,
        mime,
        mode: modeName,
        width,
        height,
        ts,
        caption,
        metadata: meta,
        isProgressive: Boolean(opts?.progressive),
        visCode,
        sstvModeName,
        linesDecoded,
        expectedLines,
        progressPct,
      };

      setDecodedImage(nextImg);
      setImageGallery((prev) => {
        if (opts?.progressive && prev.length > 0 && prev[0].isProgressive && prev[0].mode === modeName) {
          const prevLines = prev[0].linesDecoded ?? 0;
          const nextLines = linesDecoded ?? prevLines;
          // Same progressive pass: update slot 0 in place; if a fresh VIS pass restarted, prepend new slot
          if (nextLines >= prevLines || prevLines === 0) {
            return [{ ...nextImg, id: prev[0].id }, ...prev.slice(1)];
          }
        }
        return [nextImg, ...prev].slice(0, 8);
      });
    },
    [],
  );

  // Close image lightbox on Escape
  useEffect(() => {
    if (!lightboxOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setLightboxOpen(false);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [lightboxOpen]);

  // Push config updates to active /ws/decoders/live socket
  const sendLiveConfig = useCallback(
    (ws: WebSocket, resetAfter = false) => {
      if (ws.readyState !== WebSocket.OPEN) return;
      const curFreq = tunedFreqRef.current;
      liveLastConfigFreqRef.current = curFreq;
      ws.send(
        JSON.stringify({
          type: 'config',
          mode,
          sample_rate: pcmSampleRateRef.current || 12000,
          freq_hz: curFreq,
          params: decoderParams,
          auto_translate: autoTranslate,
          target_lang: targetLang,
          source_lang: sourceLang,
          translate_provider: provider,
          binary_format: 'pcm16',
          emit_interval_seconds: 0.75,
        }),
      );
      if (resetAfter) {
        ws.send(JSON.stringify({ type: 'reset', cmd: 'reset' }));
      }
    },
    [mode, decoderParams, autoTranslate, targetLang, sourceLang, provider],
  );

  const sendLiveConfigRef = useRef(sendLiveConfig);
  sendLiveConfigRef.current = sendLiveConfig;

  // Live Streaming Decoder WebSocket Lifecycle (/ws/decoders/live)
  // Includes 15s keepalive ping + automatic clean reconnect (up to 3 retries after 1.5s) on 1006/unexpected close
  useEffect(() => {
    if (!liveActive) {
      liveReconnectCountRef.current = 0;
      setLiveStatus('idle');
      return;
    }

    let cancelled = false;
    let reconnectTimer: number | null = null;
    setLiveStatus('connecting');
    setLiveError(null);
    pcmQueueRef.current = [];
    pcmQueuedSamplesRef.current = 0;
    lastWindowTextRef.current = '';

    const ws = new WebSocket(getDecodersLiveWsUrl());
    wsRef.current = ws;

    const pingTimer = window.setInterval(() => {
      if (!cancelled && wsRef.current === ws && ws.readyState === WebSocket.OPEN) {
        try {
          ws.send(JSON.stringify({ type: 'ping' }));
        } catch {
          // ignore
        }
      }
    }, 15_000);

    ws.onopen = () => {
      if (cancelled || wsRef.current !== ws) return;
      liveReconnectCountRef.current = 0;
      setLiveStatus('streaming');
      setLiveError(null);
      setLiveNote(null);
      sendLiveConfigRef.current(ws, false);
    };

    ws.onmessage = (ev: MessageEvent) => {
      if (cancelled || wsRef.current !== ws) return;
      if (typeof ev.data !== 'string') return;
      try {
        const msg = JSON.parse(ev.data) as Record<string, unknown>;
        if (msg.type === 'pong') return;
        if (msg.type === 'status') {
          if (msg.state === 'transcribing') {
            setLiveNote(
              typeof msg.message === 'string' && msg.message.trim()
                ? msg.message.trim()
                : 'Transcribing live voice…',
            );
          }
          return;
        }
        if (msg.type === 'error' || msg.error) {
          setLiveError(String(msg.error ?? msg.message ?? 'Decoder stream error'));
          return;
        }
        const classification =
          (msg.classification as Record<string, unknown> | undefined) ?? null;
        if (classification) {
          setLatestClassification(classification);
        }

        const curMode = modeRef.current;
        // Handle live progressive decoded SSTV / WEFAX / NOAA APT PNG frames
        updateDecodedImageFromPayload(msg, curMode, 'Live Satellite / Radio Image', {
          progressive: true,
        });

        const deltaText = typeof msg.delta_text === 'string' ? msg.delta_text.trim() : '';
        const windowText = typeof msg.window_text === 'string' ? msg.window_text.trim() : '';
        const fallbackText =
          typeof msg.decoded_text === 'string'
            ? msg.decoded_text.trim()
            : typeof msg.text === 'string'
              ? msg.text.trim()
              : '';
        const respMode = String(msg.mode ?? curMode).toLowerCase();
        const clsFamily =
          typeof classification?.family === 'string'
            ? classification.family.trim()
            : typeof classification?.classification === 'string'
              ? classification.classification.trim()
              : '';
        const clsReason =
          typeof classification?.reason === 'string' ? classification.reason.trim() : '';
        const metaObj = (msg.metadata as Record<string, unknown> | undefined) ?? null;
        if (metaObj) {
          applyAdaptiveMetadata(metaObj);
        }
        const metaNote =
          typeof metaObj?.note === 'string' && metaObj.note.trim()
            ? metaObj.note.trim()
            : typeof msg.note === 'string' && msg.note.trim()
              ? msg.note.trim()
              : null;

        const isClassifyOnly =
          respMode === 'classify' ||
          (deltaText.length > 0 &&
            (deltaText === clsReason ||
              /^voice-band modulated spectrum/i.test(deltaText) ||
              (clsReason.length > 10 && deltaText.includes(clsReason))));
        if (isClassifyOnly) {
          if (metaNote) {
            setLiveNote(metaNote);
          } else if (/voice/i.test(clsFamily)) {
            setLiveNote('Voice detected — transcribing (5.5s window)…');
          } else if (clsFamily) {
            setLiveNote(`${clsFamily} detected — decoding…`);
          }
          return;
        }
        const useWindow =
          !deltaText &&
          windowText.length > 0 &&
          (respMode === 'ctcss' ||
            respMode === 'time_signal' ||
            respMode === 'wspr_ft8' ||
            respMode === 'wefax' ||
            respMode === 'sstv') &&
          windowText !== lastWindowTextRef.current;
        if (useWindow) {
          lastWindowTextRef.current = windowText;
        }
        const text = deltaText || (useWindow ? windowText : '') || fallbackText;
        const translated =
          msg.translated_text !== undefined && msg.translated_text !== null
            ? String(msg.translated_text)
            : null;
        if (text || translated) {
          setLiveNote(null);
          appendDecodeLog({
            mode: String(msg.mode ?? curMode),
            decodedText: text || '(signal detected)',
            translatedText: translated,
            detectedLang: msg.detected_lang
              ? String(msg.detected_lang)
              : msg.detected_language
                ? String(msg.detected_language)
                : null,
            classification,
            metadata: metaObj,
            imageB64: typeof msg.image_b64 === 'string' ? msg.image_b64 : null,
            imageMime: typeof msg.image_mime === 'string' ? msg.image_mime : null,
          });
        } else if (metaNote) {
          setLiveNote(metaNote);
        }
      } catch {
        // Ignore malformed messages
      }
    };

    ws.onerror = () => {
      if (cancelled || wsRef.current !== ws) return;
      // onclose handles auto-reconnect or terminal error
    };

    ws.onclose = (ev) => {
      if (cancelled || wsRef.current !== ws) return;
      window.clearInterval(pingTimer);
      wsRef.current = null;
      if (ev.code !== 1000 && liveReconnectCountRef.current < 3) {
        liveReconnectCountRef.current += 1;
        const attempt = liveReconnectCountRef.current;
        setLiveStatus('connecting');
        setLiveError(`Decoder reconnecting (${attempt}/3)...`);
        reconnectTimer = window.setTimeout(() => {
          if (!cancelled) {
            setLiveReconnectSeq((s) => s + 1);
          }
        }, 1500);
        return;
      }
      setLiveActive(false);
      if (ev.code !== 1000) {
        setLiveStatus('error');
        setLiveError(ev.reason || `Decoder WS closed (code ${ev.code})`);
      } else {
        setLiveStatus('idle');
      }
    };

    const unsubTap = liveAudioTap.subscribe((pkt) => {
      // When Drone Live Mic is streaming, ignore SDR audio so mic and radio PCM never mix
      if (modeRef.current === 'drone_acoustic' && droneSourceRef.current === 'mic') {
        return;
      }
      pcmSampleRateRef.current = pkt.sampleRate;
      pcmQueueRef.current.push(pkt.samples);
      pcmQueuedSamplesRef.current += pkt.samples.length;
    });

    const flushTimer = window.setInterval(() => {
      if (ws.readyState !== WebSocket.OPEN || pcmQueuedSamplesRef.current === 0) return;
      const chunks = pcmQueueRef.current;
      const total = pcmQueuedSamplesRef.current;
      pcmQueueRef.current = [];
      pcmQueuedSamplesRef.current = 0;

      const merged = new Int16Array(total);
      let off = 0;
      for (const c of chunks) {
        merged.set(c, off);
        off += c.length;
      }
      ws.send(merged.buffer);
    }, 250);

    return () => {
      cancelled = true;
      window.clearInterval(pingTimer);
      window.clearInterval(flushTimer);
      if (reconnectTimer !== null) {
        window.clearTimeout(reconnectTimer);
      }
      unsubTap();
      ws.onopen = null;
      ws.onmessage = null;
      ws.onerror = null;
      ws.onclose = null;
      if (ws.readyState === WebSocket.OPEN) {
        try {
          ws.close(1000, 'client stop');
        } catch {
          // ignore
        }
      }
      if (wsRef.current === ws) {
        wsRef.current = null;
      }
    };
  }, [
    liveActive,
    liveReconnectSeq,
    appendDecodeLog,
    updateDecodedImageFromPayload,
    applyAdaptiveMetadata,
  ]);

  // Update live WS config + reset dynamically ONLY on user-initiated mode/param/lang changes
  // (programmatic adaptive sync updates UI state without incrementing userParamRev -> zero loop!)
  useEffect(() => {
    if (liveActive && wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
      lastWindowTextRef.current = '';
      sendLiveConfigRef.current(wsRef.current, true);
    }
  }, [liveActive, mode, userParamRev, autoTranslate, targetLang, sourceLang, provider]);

  // Live slant_ppm / false_color updates send config WITHOUT resetting in-flight satellite scanlines
  useEffect(() => {
    if (softParamRev === 0) return;
    if (liveActive && wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
      sendLiveConfigRef.current(wsRef.current, false);
    }
  }, [softParamRev, liveActive]);

  // Sync freq_hz + reset when retuning >= 2 kHz while live decoding
  useEffect(() => {
    const ws = wsRef.current;
    if (!liveActive || !ws || ws.readyState !== WebSocket.OPEN) return;
    if (Math.abs(tunedFreqHz - liveLastConfigFreqRef.current) < 2000) return;
    lastWindowTextRef.current = '';
    setAutoLockBanner(null);
    setDetectedTimeStandard(null);
    setDetectedWeakSubmode(null);
    sendLiveConfigRef.current(ws, true);
  }, [liveActive, tunedFreqHz]);

  // Capture latest 4s (or 8s for image/time modes) window -> POST /api/decoders/decode
  const handleCaptureDecode = async () => {
    const captureSec = activeModeDef.outputsImage || mode === 'time_signal' ? 8 : 4;
    const win = liveAudioTap.captureRecentWindow(captureSec);
    if (!win) {
      setLiveError(
        'No live audio buffered yet — connect an SDR (or Synth Test) in the Spectrum Analyzer first.',
      );
      return;
    }
    setCapturing(true);
    setLiveError(null);
    try {
      const audioB64 = int16ToBase64Le(win.samples);
      const res = await fetchJson<Record<string, unknown>>('/api/decoders/decode', {
        method: 'POST',
        body: JSON.stringify({
          audio_b64: audioB64,
          sample_rate: win.sampleRate,
          mode,
          params: decoderParams,
          auto_translate: autoTranslate,
          target_lang: targetLang,
          source_lang: sourceLang,
          translate_provider: provider,
        }),
      });

      const classification =
        (res.classification as Record<string, unknown> | undefined) ?? null;
      const meta = (res.metadata as Record<string, unknown> | undefined) ?? null;
      if (meta) {
        applyAdaptiveMetadata(meta);
      }
      const decoded = String(res.decoded_text ?? res.text ?? '').trim();
      const translated =
        res.translated_text !== undefined && res.translated_text !== null
          ? String(res.translated_text)
          : null;

      updateDecodedImageFromPayload(
        res,
        mode,
        `Captured ${win.durationSec.toFixed(1)}s Radio Image`,
      );

      appendDecodeLog({
        mode: String(res.mode ?? mode),
        decodedText:
          decoded ||
          (typeof res.image_b64 === 'string' && res.image_b64.length > 0
            ? `[Decoded ${String(res.mode ?? mode).toUpperCase()} Image ${res.image_width ?? ''}×${res.image_height ?? ''}]`
            : classification?.family
              ? `[Classified: ${String(classification.family)}]`
              : `(No ${mode.toUpperCase()} symbols recovered in ${win.durationSec.toFixed(1)}s capture)`),
        translatedText: translated,
        detectedLang: res.detected_lang
          ? String(res.detected_lang)
          : res.detected_language
            ? String(res.detected_language)
            : null,
        classification,
        metadata: meta,
        imageB64: typeof res.image_b64 === 'string' ? res.image_b64 : null,
        imageMime: typeof res.image_mime === 'string' ? res.image_mime : null,
      });
    } catch (err) {
      setLiveError(err instanceof Error ? err.message : 'Decode request failed');
    } finally {
      setCapturing(false);
    }
  };

  // 1-Click Verify / Test Decoder -> POST /api/decoders/test-signal
  const handleVerifyTestSignal = async () => {
    const testMode: DecoderModeId = activeModeDef.testable ? mode : 'cw';
    const payloadText =
      testText.trim() ||
      backendDefaultTests[testMode] ||
      (DECODER_MODES.find((m) => m.id === testMode)?.defaultTestText ?? 'CQ DE RINTEL K');

    setTestRunning(true);
    setTestError(null);
    try {
      const testParams =
        testMode === 'rtty' ||
        testMode === 'time_signal' ||
        testMode === 'wspr_ft8' ||
        testMode === 'sstv' ||
        testMode === 'noaa_apt' ||
        testMode === 'drone_acoustic'
          ? decoderParams
          : {};
      const res = await fetchJson<Record<string, unknown>>('/api/decoders/test-signal', {
        method: 'POST',
        body: JSON.stringify({
          mode: testMode,
          text: payloadText,
          sample_rate: 12000,
          params: testParams,
        }),
      });

      const encoded = String(res.encoded_text ?? payloadText);
      const decoded = String(res.decoded_text ?? '').trim();
      const sampleRate = Number(res.sample_rate ?? 12000);
      const durationS = typeof res.duration_s === 'number' ? res.duration_s : undefined;
      const audioB64 = typeof res.audio_b64 === 'string' ? res.audio_b64 : undefined;
      const imageB64 =
        typeof res.image_b64 === 'string' && res.image_b64.length > 0 ? res.image_b64 : null;
      const imageMime =
        typeof res.image_mime === 'string' && res.image_mime.trim()
          ? res.image_mime
          : imageB64
            ? 'image/png'
            : null;
      const imageWidth = typeof res.image_width === 'number' ? res.image_width : null;
      const imageHeight = typeof res.image_height === 'number' ? res.image_height : null;
      const meta = (res.metadata as Record<string, unknown> | undefined) ?? undefined;
      if (meta) {
        applyAdaptiveMetadata(meta);
      }
      const normEnc = encoded.replace(/\s+/g, ' ').trim().toUpperCase();
      const normDec = decoded.replace(/\s+/g, ' ').trim().toUpperCase();
      const exactMatch =
        typeof res.exact_match === 'boolean'
          ? res.exact_match
          : normDec.length > 0 &&
            (normDec === normEnc || normDec.includes(normEnc) || normEnc.includes(normDec));

      if (res.classification && typeof res.classification === 'object') {
        setLatestClassification(res.classification as Record<string, unknown>);
      }

      if (imageB64) {
        updateDecodedImageFromPayload(
          res,
          testMode,
          `Verified ${testMode.toUpperCase()} Roundtrip Test Chart`,
        );
      }

      setTestResult({
        mode: testMode,
        encodedText: encoded,
        decodedText: decoded,
        exactMatch,
        sampleRate,
        durationS,
        audioB64,
        imageB64,
        imageMime,
        imageWidth,
        imageHeight,
        metadata: meta,
      });

      if (testPlayAudio && audioB64) {
        void playPcmBase64Preview(audioB64, sampleRate, 0.35);
      }
    } catch (err) {
      setTestError(err instanceof Error ? err.message : 'Test signal verification failed');
    } finally {
      setTestRunning(false);
    }
  };

  // Cleanly stop browser microphone capture & close AudioContext
  const stopLiveMic = useCallback(() => {
    if (micProcessorRef.current) {
      micProcessorRef.current.onaudioprocess = null;
      try {
        micProcessorRef.current.disconnect();
      } catch {
        // ignore
      }
      micProcessorRef.current = null;
    }
    if (micSourceNodeRef.current) {
      try {
        micSourceNodeRef.current.disconnect();
      } catch {
        // ignore
      }
      micSourceNodeRef.current = null;
    }
    if (micZeroGainRef.current) {
      try {
        micZeroGainRef.current.disconnect();
      } catch {
        // ignore
      }
      micZeroGainRef.current = null;
    }
    if (micAudioCtxRef.current) {
      try {
        void micAudioCtxRef.current.close();
      } catch {
        // ignore
      }
      micAudioCtxRef.current = null;
    }
    if (micStreamRef.current) {
      for (const track of micStreamRef.current.getTracks()) {
        try {
          track.stop();
        } catch {
          // ignore
        }
      }
      micStreamRef.current = null;
    }
    setMicActive(false);
    setMicLevelPct(0);
  }, []);

  // Start real browser microphone PCM capture (downsampled to 12 kHz int16 LE -> /ws/decoders/live)
  const startLiveMic = useCallback(async () => {
    setMicError(null);
    if (
      typeof navigator === 'undefined' ||
      !navigator.mediaDevices ||
      typeof navigator.mediaDevices.getUserMedia !== 'function'
    ) {
      setMicError(
        'Microphone capture unavailable in this browser context — use SDR Audio, Upload WAV, or Test Drone Signal.',
      );
      setDroneSource('sdr');
      return;
    }
    stopLiveMic();
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: false,
          noiseSuppression: false,
          autoGainControl: false,
        },
      });
      micStreamRef.current = stream;

      const AudioCtxCtor =
        window.AudioContext ||
        (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
      if (!AudioCtxCtor) {
        throw new Error('Web Audio API AudioContext not supported');
      }
      const ctx = new AudioCtxCtor();
      micAudioCtxRef.current = ctx;
      if (ctx.state === 'suspended') {
        await ctx.resume();
      }

      const source = ctx.createMediaStreamSource(stream);
      micSourceNodeRef.current = source;

      const processor = ctx.createScriptProcessor(2048, 1, 1);
      micProcessorRef.current = processor;

      // Silent sink so ScriptProcessorNode pumps cleanly without speaker feedback howl
      const zeroGain = ctx.createGain();
      zeroGain.gain.value = 0;
      micZeroGainRef.current = zeroGain;

      const nativeRate = ctx.sampleRate || 48000;
      const targetRate = 12000;
      pcmSampleRateRef.current = targetRate;

      processor.onaudioprocess = (ev: AudioProcessingEvent) => {
        const ch = ev.inputBuffer.getChannelData(0);
        if (!ch || ch.length === 0) return;

        // Compute RMS dBFS for crisp live input level bar (throttled ~12 Hz)
        const now = performance.now();
        if (now - micLastLevelUpdateRef.current >= 80) {
          micLastLevelUpdateRef.current = now;
          let sumSq = 0;
          for (let i = 0; i < ch.length; i++) {
            sumSq += ch[i] * ch[i];
          }
          const rms = Math.sqrt(sumSq / ch.length);
          const db = rms > 1e-6 ? 20 * Math.log10(rms) : -90;
          const pct = Math.max(0, Math.min(100, Math.round(((db + 60) / 55) * 100)));
          setMicLevelPct(pct);
        }

        const pcm12k = downsampleFloatToInt16Pcm(ch, nativeRate, targetRate);
        if (pcm12k.length > 0) {
          pcmSampleRateRef.current = targetRate;
          pcmQueueRef.current.push(pcm12k);
          pcmQueuedSamplesRef.current += pcm12k.length;
        }
      };

      source.connect(processor);
      processor.connect(zeroGain);
      zeroGain.connect(ctx.destination);

      setDroneSource('mic');
      setMicActive(true);
      setLiveActive(true);
    } catch (err) {
      stopLiveMic();
      setDroneSource('sdr');
      const msg =
        err instanceof Error
          ? err.name === 'NotAllowedError'
            ? 'Microphone permission denied — allow mic access or use SDR Audio / Upload WAV / Test Drone Signal.'
            : err.name === 'NotFoundError'
              ? 'No local microphone detected — use SDR Audio, Upload WAV, or Test Drone Signal.'
              : `Microphone unavailable (${err.message}) — use SDR Audio, Upload WAV, or Test Drone Signal.`
          : 'Microphone unavailable — use SDR Audio, Upload WAV, or Test Drone Signal.';
      setMicError(msg);
    }
  }, [stopLiveMic]);

  // Stop live microphone automatically if switching away from drone_acoustic, stopping live decode, or unmounting
  useEffect(() => {
    if (mode !== 'drone_acoustic' || !liveActive) {
      if (micActive) {
        stopLiveMic();
        if (mode !== 'drone_acoustic') {
          setDroneSource('sdr');
        }
      }
    }
  }, [mode, liveActive, micActive, stopLiveMic]);

  useEffect(() => {
    return () => {
      stopLiveMic();
    };
  }, [stopLiveMic]);

  // 1-Click Drone Acoustic Profile Test -> POST /api/decoders/test-signal
  const handleTestDroneProfile = async () => {
    setTestRunning(true);
    setTestError(null);
    setMicError(null);
    setUploadError(null);
    try {
      const res = await fetchJson<Record<string, unknown>>('/api/decoders/test-signal', {
        method: 'POST',
        body: JSON.stringify({
          mode: 'drone_acoustic',
          text: droneProfile,
          sample_rate: 12000,
          params: { drone_profile: droneProfile },
        }),
      });
      const meta = (res.metadata as Record<string, unknown> | undefined) ?? undefined;
      if (meta) applyAdaptiveMetadata(meta);

      const decoded = String(res.decoded_text ?? '').trim();
      const sampleRate = Number(res.sample_rate ?? 12000);
      const audioB64 = typeof res.audio_b64 === 'string' ? res.audio_b64 : undefined;
      setTestResult({
        mode: 'drone_acoustic',
        encodedText: droneProfile,
        decodedText: decoded || `Analyzed ${droneProfile} acoustic signature`,
        exactMatch:
          typeof res.exact_match === 'boolean'
            ? res.exact_match
            : Boolean(meta?.detected),
        sampleRate,
        durationS: typeof res.duration_s === 'number' ? res.duration_s : undefined,
        audioB64,
        metadata: meta,
      });
      appendDecodeLog({
        mode: 'drone_acoustic',
        decodedText: decoded || `[Drone Acoustic Test: ${droneProfile}]`,
        metadata: meta ?? null,
      });
      if (testPlayAudio && audioB64) {
        void playPcmBase64Preview(audioB64, sampleRate, 0.35);
      }
    } catch (err) {
      setTestError(err instanceof Error ? err.message : 'Drone acoustic test failed');
    } finally {
      setTestRunning(false);
    }
  };

  // 1-Click Satellite Quick-Verify (ISS PD120 or NOAA APT roundtrip proof -> instant full-color PNG)
  const handleQuickSatelliteTest = async (kind: 'iss_pd120' | 'noaa_apt') => {
    setTestRunning(true);
    setTestError(null);
    setUploadError(null);
    const targetMode: DecoderModeId = kind === 'iss_pd120' ? 'sstv' : 'noaa_apt';
    const payloadText = kind === 'iss_pd120' ? 'ISS ARISS PD120' : 'NOAA-19 APT';
    const params =
      kind === 'iss_pd120'
        ? { sstv_mode: 'pd120', slant_ppm: sstvSlantPpm }
        : { false_color: noaaFalseColor };

    try {
      const res = await fetchJson<Record<string, unknown>>('/api/decoders/test-signal', {
        method: 'POST',
        body: JSON.stringify({
          mode: targetMode,
          text: payloadText,
          sample_rate: 12000,
          params,
        }),
      });
      const meta = (res.metadata as Record<string, unknown> | undefined) ?? undefined;
      if (meta) applyAdaptiveMetadata(meta);

      const imageB64 =
        typeof res.image_b64 === 'string' && res.image_b64.length > 0 ? res.image_b64 : null;
      const imageMime =
        typeof res.image_mime === 'string' && res.image_mime.trim()
          ? res.image_mime
          : imageB64
            ? 'image/png'
            : null;
      const caption =
        kind === 'iss_pd120'
          ? 'Verified ISS ARISS PD120 (VIS 95) Test Pass'
          : `Verified NOAA APT${noaaFalseColor ? ' (Thermal False-Color)' : ''} Test Pass`;
      if (imageB64) {
        updateDecodedImageFromPayload(res, targetMode, caption, { progressive: false });
      }
      const decoded = String(res.decoded_text ?? '').trim();
      setTestResult({
        mode: targetMode,
        encodedText: String(res.encoded_text ?? payloadText),
        decodedText: decoded || caption,
        exactMatch: typeof res.exact_match === 'boolean' ? res.exact_match : Boolean(imageB64),
        sampleRate: Number(res.sample_rate ?? 12000),
        durationS: typeof res.duration_s === 'number' ? res.duration_s : undefined,
        audioB64: typeof res.audio_b64 === 'string' ? res.audio_b64 : undefined,
        imageB64,
        imageMime,
        imageWidth: typeof res.image_width === 'number' ? res.image_width : null,
        imageHeight: typeof res.image_height === 'number' ? res.image_height : null,
        metadata: meta,
      });
      appendDecodeLog({
        mode: targetMode,
        decodedText: decoded || `[${caption}]`,
        metadata: meta ?? null,
        imageB64,
        imageMime,
      });
    } catch (err) {
      setTestError(err instanceof Error ? err.message : 'Satellite test signal failed');
    } finally {
      setTestRunning(false);
    }
  };

  // Upload Recorded Satellite / Weather WAV File -> POST /api/decoders/decode-file
  const handleUploadWavFile = async (file: File) => {
    setUploadingWav(true);
    setUploadError(null);
    setLiveError(null);
    try {
      const form = new FormData();
      form.append('file', file);
      form.append('mode', mode);
      form.append('params_json', JSON.stringify(decoderParams));

      const res = await fetch('/api/decoders/decode-file', {
        method: 'POST',
        body: form,
      });
      if (!res.ok) {
        let detail = `HTTP ${res.status} ${res.statusText}`;
        try {
          const body = await res.json();
          if (typeof body?.detail === 'string') detail = body.detail;
          else if (typeof body?.message === 'string') detail = body.message;
        } catch {
          // ignore
        }
        throw new Error(detail);
      }
      const data = (await res.json()) as Record<string, unknown>;
      const meta = (data.metadata as Record<string, unknown> | undefined) ?? null;
      if (meta) applyAdaptiveMetadata(meta);
      if (data.classification && typeof data.classification === 'object') {
        setLatestClassification(data.classification as Record<string, unknown>);
      }
      updateDecodedImageFromPayload(data, mode, `WAV Pass: ${file.name}`, {
        progressive: false,
      });
      const decoded = String(data.decoded_text ?? data.text ?? '').trim();
      appendDecodeLog({
        mode: String(data.mode ?? mode),
        decodedText:
          decoded ||
          (typeof data.image_b64 === 'string' && data.image_b64.length > 0
            ? `[Decoded ${String(data.mode ?? mode).toUpperCase()} from ${file.name} (${data.image_width ?? '?'}×${data.image_height ?? '?'})]`
            : `Processed ${file.name} (${mode.toUpperCase()})`),
        metadata: meta,
        imageB64: typeof data.image_b64 === 'string' ? data.image_b64 : null,
        imageMime: typeof data.image_mime === 'string' ? data.image_mime : null,
      });
    } catch (err) {
      setUploadError(err instanceof Error ? err.message : 'WAV file decode failed');
    } finally {
      setUploadingWav(false);
    }
  };

  // Clear active progressive satellite frame & send WS reset
  const handleClearImageFrame = () => {
    setDecodedImage(null);
    setDetectedVisInfo(null);
    if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify({ type: 'reset', cmd: 'reset' }));
    }
  };

  // 1-Click Satellite Quick-Tune Helper (smart-hops to VHF Web-888 if available!)
  const handleSatQuickTune = (
    targetMode: DecoderModeId,
    freqHz: number,
    demod: 'nbfm' | 'usb',
    label: string,
    sstvFormat?: SstvModeId,
  ) => {
    setMode(targetMode);
    if (sstvFormat) setSstvMode(sstvFormat);
    setUserParamRev((r) => r + 1);
    const pb = demod === 'nbfm' ? { low: -6000, high: 6000 } : { low: 200, high: 2900 };
    const res = smartTuneOrAutoHop(freqHz, demod, undefined, {
      passband: pb,
      reason: label,
    });
    const note = res.switched
      ? `Switching SDR for ${label} (${(freqHz / 1e6).toFixed(3)} MHz ${demod.toUpperCase()})…`
      : res.noCoverage
        ? `Tuned ${label} (${(freqHz / 1e6).toFixed(3)} MHz ${demod.toUpperCase()}) — upload a WAV or click Test if no VHF SDR is in range`
        : `Tuned ${label} · ${(freqHz / 1e6).toFixed(3)} MHz ${demod.toUpperCase()}`;
    setSatTuneNotice(note);
    window.setTimeout(() => setSatTuneNotice(null), 5500);
  };

  // Standalone Quick OSINT Translator -> POST /api/translate
  const handleQuickTranslate = async (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    const text = quickInput.trim();
    if (!text) return;
    setQuickTranslating(true);
    setQuickError(null);
    try {
      const res = await fetchJson<Record<string, unknown>>('/api/translate', {
        method: 'POST',
        body: JSON.stringify({
          text,
          source_lang: sourceLang,
          target_lang: targetLang,
          provider,
        }),
      });
      setQuickResult({
        translatedText: String(res.translated_text ?? res.translation ?? res.text ?? ''),
        detectedLang: String(
          res.detected_lang ?? res.detected_language ?? res.source_lang ?? sourceLang,
        ),
        targetLang: String(res.target_lang ?? targetLang),
        provider: String(res.provider ?? res.engine ?? provider),
        cached: Boolean(res.cached ?? res.from_cache ?? false),
      });
    } catch (err) {
      setQuickError(err instanceof Error ? err.message : 'Translation failed');
    } finally {
      setQuickTranslating(false);
    }
  };

  const handleCopyAllLogs = () => {
    const joined = logs
      .map(
        (l) =>
          `[${l.ts}] (${l.mode.toUpperCase()}) ${l.decodedText}${
            l.translatedText ? ` -> ${l.translatedText}` : ''
          }`,
      )
      .join('\n');
    navigator.clipboard?.writeText(joined).catch(() => {});
    setCopiedLog(true);
    window.setTimeout(() => setCopiedLog(false), 1500);
  };

  const handleCopyTranslation = () => {
    if (!quickResult?.translatedText) return;
    navigator.clipboard?.writeText(quickResult.translatedText).catch(() => {});
    setCopiedTranslation(true);
    window.setTimeout(() => setCopiedTranslation(false), 1500);
  };

  const renderModeGroup = (
    title: string,
    groupKey: DecoderModeDef['group'],
    cols: string,
  ) => {
    const groupModes = DECODER_MODES.filter((m) => m.group === groupKey);
    return (
      <div className="space-y-1">
        <div className="text-[8px] uppercase tracking-wider text-muted font-mono-num">
          {title}
        </div>
        <div className={`grid ${cols} gap-1`}>
          {groupModes.map((m) => {
            const active = mode === m.id;
            return (
              <button
                key={m.id}
                type="button"
                title={m.hint}
                onClick={() => setMode(m.id)}
                className={`inline-flex items-center justify-center gap-1 px-1.5 py-1 rounded border text-[10px] font-mono-num transition-colors truncate ${
                  active
                    ? 'border-gold bg-gold text-[var(--gold-fg)] font-semibold'
                    : 'border-rule bg-paper text-ink-2 hover:border-gold hover:text-gold'
                }`}
              >
                {m.outputsImage && <ImageIcon className="w-2.5 h-2.5 shrink-0" />}
                <span className="truncate">{m.shortLabel}</span>
              </button>
            );
          })}
        </div>
      </div>
    );
  };

  const showSatelliteViewerFirst = Boolean(activeModeDef.outputsImage);

  const renderSatelliteImageViewer = () => {
    if (!decodedImage && !activeModeDef.outputsImage && imageGallery.length === 0) {
      return null;
    }
    const isSstvFrame = decodedImage ? decodedImage.mode === 'sstv' : mode === 'sstv';
    const visLabel = !isSstvFrame
      ? null
      : decodedImage?.visCode !== null && decodedImage?.visCode !== undefined
        ? `VIS ${decodedImage.visCode}${decodedImage.sstvModeName ? ` · ${decodedImage.sstvModeName}` : ''}`
        : !decodedImage && detectedVisInfo?.visCode !== undefined
          ? `VIS ${detectedVisInfo.visCode}${detectedVisInfo.sstvMode ? ` · ${detectedVisInfo.sstvMode}` : ''}`
          : decodedImage?.sstvModeName ?? null;
    const hasProgress =
      decodedImage !== null &&
      ((decodedImage.linesDecoded !== null &&
        decodedImage.linesDecoded !== undefined &&
        decodedImage.expectedLines !== null &&
        decodedImage.expectedLines !== undefined &&
        decodedImage.expectedLines > 0) ||
        (decodedImage.progressPct !== null && decodedImage.progressPct !== undefined));
    const progressPct =
      decodedImage?.progressPct !== null && decodedImage?.progressPct !== undefined
        ? Math.max(0, Math.min(100, Math.round(decodedImage.progressPct)))
        : decodedImage?.linesDecoded && decodedImage?.expectedLines
          ? Math.max(
              0,
              Math.min(
                100,
                Math.round((decodedImage.linesDecoded / decodedImage.expectedLines) * 100),
              ),
            )
          : 0;

    return (
      <section
        data-testid="sstv-image-viewer"
        className="rounded border border-gold/80 bg-desk p-2.5 space-y-2"
      >
        {/* Header: Mode + Dimensions + VIS Lock Badge + Zoom/PNG/Clear */}
        <div className="flex items-center justify-between gap-1.5 flex-wrap">
          <div className="flex items-center gap-1.5 min-w-0 flex-wrap">
            <Satellite className="w-3.5 h-3.5 text-gold shrink-0" />
            <span className="text-[10px] font-bold uppercase tracking-wider text-gold font-mono-num truncate">
              {decodedImage
                ? `${decodedImage.mode.replace('_', ' ').toUpperCase()} Imagery${
                    decodedImage.width && decodedImage.height
                      ? ` · ${decodedImage.width}×${decodedImage.height}`
                      : ''
                  }`
                : `${mode.replace('_', ' ').toUpperCase()} Satellite Imagery Viewer`}
            </span>
            {visLabel && (
              <span
                data-testid="sstv-vis-badge"
                className="px-1.5 py-px rounded bg-forest-bg border border-forest/70 text-forest text-[9px] font-mono-num font-bold uppercase"
              >
                {visLabel}
              </span>
            )}
          </div>
          {decodedImage && (
            <div className="flex items-center gap-1 shrink-0">
              <button
                type="button"
                data-testid="sstv-lightbox-btn"
                onClick={() => setLightboxOpen(true)}
                className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded border border-rule bg-paper text-[9px] font-mono-num text-ink-2 hover:border-gold hover:text-gold"
                title="Open full-resolution satellite image lightbox"
              >
                <ZoomIn className="w-2.5 h-2.5" />
                Zoom
              </button>
              <button
                type="button"
                data-testid="sstv-download-png-btn"
                onClick={() =>
                  downloadBase64Image(decodedImage.b64, decodedImage.mime, decodedImage.mode)
                }
                className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-gold text-[var(--gold-fg)] text-[9px] font-mono-num font-semibold hover:brightness-110"
                title="Download decoded satellite/radio image as PNG"
              >
                <Download className="w-2.5 h-2.5" />
                PNG
              </button>
              <button
                type="button"
                onClick={handleClearImageFrame}
                className="p-0.5 rounded border border-rule bg-paper text-muted hover:text-crimson"
                title="Clear active image frame & reset decoder accumulator"
              >
                <Trash2 className="w-3 h-3" />
              </button>
            </div>
          )}
        </div>

        {/* Live Progressive Scanline Progress Bar */}
        {hasProgress && decodedImage && (
          <div data-testid="sstv-progress-bar" className="space-y-1">
            <div className="flex items-center justify-between text-[9px] font-mono-num text-gc-slate">
              <span>
                {decodedImage.linesDecoded !== null &&
                decodedImage.linesDecoded !== undefined &&
                decodedImage.expectedLines
                  ? `Lines ${decodedImage.linesDecoded} / ${decodedImage.expectedLines}`
                  : 'Decoding scanlines'}
              </span>
              <span className="text-gold font-bold">{progressPct}%</span>
            </div>
            <div className="w-full h-1.5 rounded-full bg-paper overflow-hidden border border-rule/70">
              <div
                className={`h-full transition-all duration-300 ${
                  progressPct >= 99 ? 'bg-forest' : 'bg-gold'
                }`}
                style={{ width: `${progressPct}%` }}
              />
            </div>
          </div>
        )}

        {/* Decoded Image Canvas (clickable to expand lightbox) or Ready Placeholder */}
        {decodedImage ? (
          <button
            type="button"
            onClick={() => setLightboxOpen(true)}
            className="w-full rounded border border-rule bg-header-bg overflow-hidden flex items-center justify-center p-1 hover:border-gold transition-colors cursor-zoom-in"
            title="Click to inspect full-resolution decoded satellite frame"
          >
            <img
              src={`data:${decodedImage.mime};base64,${decodedImage.b64}`}
              alt={`${decodedImage.mode.toUpperCase()} decoded satellite image`}
              className="w-full h-auto max-h-64 object-contain rounded-sm"
            />
          </button>
        ) : (
          <div className="rounded border border-dashed border-rule bg-paper/70 px-3 py-5 text-center space-y-1.5">
            <ImageIcon className="w-5 h-5 text-gold/70 mx-auto" />
            <div className="text-[11px] font-medium text-ink-2">
              {mode === 'sstv'
                ? 'Awaiting Live Satellite / HF SSTV Frame'
                : mode === 'noaa_apt'
                  ? 'Awaiting NOAA 15/18/19 APT Weather Satellite Pass'
                  : 'Awaiting WEFAX Weather Chart'}
            </div>
            <div className="text-[10px] text-muted leading-snug">
              Start Live Decode during an orbital pass, click{' '}
              <span className="text-gold font-semibold">Upload WAV</span> to decode a recorded pass,
              or click{' '}
              <span className="text-gold font-semibold">
                {mode === 'noaa_apt' ? 'Test NOAA APT' : 'Test ISS PD120'}
              </span>{' '}
              above for an instant roundtrip proof.
            </div>
          </div>
        )}

        {/* Caption & Metadata Chips */}
        {decodedImage && (
          <div className="flex flex-wrap items-center justify-between gap-1 text-[9px] font-mono-num text-muted">
            <span className="truncate max-w-full">
              [{decodedImage.ts}] {decodedImage.caption ?? 'Decoded Satellite Frame'}
            </span>
            <div className="flex flex-wrap gap-1">
              {formatMetaChips(decodedImage.metadata, { omitFamily: true }).map((chip, idx) => (
                <span
                  key={`${chip}-${idx}`}
                  className="px-1 rounded bg-paper border border-rule text-gc-slate"
                >
                  {chip}
                </span>
              ))}
            </div>
          </div>
        )}

        {/* Captured Frames Gallery Strip (up to 8 frames preserved across passes) */}
        {imageGallery.length > 0 && (
          <div className="pt-1.5 border-t border-rule/70 space-y-1">
            <div className="flex items-center justify-between text-[9px] font-mono-num text-muted">
              <span>Captured Frames ({imageGallery.length}/8)</span>
              {imageGallery.length > 1 && (
                <button
                  type="button"
                  onClick={() => {
                    setImageGallery([]);
                    setDecodedImage(null);
                  }}
                  className="hover:text-crimson"
                >
                  Clear All
                </button>
              )}
            </div>
            <div
              data-testid="sstv-capture-gallery"
              className="flex items-center gap-1.5 overflow-x-auto pb-0.5"
            >
              {imageGallery.map((frame) => {
                const isSelected = decodedImage?.id === frame.id;
                return (
                  <button
                    key={frame.id}
                    type="button"
                    onClick={() => setDecodedImage(frame)}
                    title={`${frame.mode.toUpperCase()} · ${frame.caption ?? frame.ts}`}
                    className={`relative shrink-0 w-16 h-12 rounded border overflow-hidden bg-header-bg transition ${
                      isSelected
                        ? 'border-gold ring-1 ring-gold'
                        : 'border-rule opacity-80 hover:opacity-100 hover:border-gold/70'
                    }`}
                  >
                    <img
                      src={`data:${frame.mime};base64,${frame.b64}`}
                      alt={frame.caption ?? frame.mode}
                      className="w-full h-full object-cover"
                    />
                    <span className="absolute bottom-0 left-0 right-0 bg-desk/85 text-[7.5px] font-mono-num text-ink px-0.5 truncate leading-tight">
                      {frame.sstvModeName ?? frame.mode.replace('_', ' ').toUpperCase()}
                    </span>
                  </button>
                );
              })}
            </div>
          </div>
        )}
      </section>
    );
  };

  return (
    <div className="flex-1 overflow-y-auto p-2.5 space-y-3 text-xs bg-paper text-ink">
      {/* Hidden WAV File Picker shared by SSTV / NOAA APT / WEFAX Upload WAV buttons */}
      <input
        ref={wavInputRef}
        data-testid="decoder-wav-file-input"
        type="file"
        accept=".wav,audio/wav"
        className="hidden"
        onChange={(e) => {
          const f = e.target.files?.[0];
          e.target.value = '';
          if (f) {
            void handleUploadWavFile(f);
          }
        }}
      />

      {/* ===================================================================
          1. UNIVERSAL MULTI-MODE DSP RADIO DECODER BAR
         =================================================================== */}
      <section className="rounded border border-rule bg-desk p-2.5 space-y-2">
        <div className="flex items-center justify-between gap-1.5">
          <div className="flex items-center gap-1.5">
            <Radio className="w-3.5 h-3.5 text-gold shrink-0" />
            <span className="text-[10px] font-bold uppercase tracking-wider text-gold font-mono-num">
              Universal DSP Radio Decoder
            </span>
          </div>
          <span
            className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded border text-[9px] font-mono-num ${
              tapStatus.isFresh
                ? 'border-forest/70 bg-forest-bg text-forest'
                : 'border-rule bg-paper text-muted'
            }`}
            title="Live PCM audio tap directly from SpectrumAnalyzer"
          >
            <span
              className={`w-1.5 h-1.5 rounded-full ${
                tapStatus.isFresh ? 'bg-forest animate-pulse' : 'bg-muted/60'
              }`}
            />
            {tapStatus.isFresh
              ? `PCM ${(tapStatus.sampleRate / 1000).toFixed(0)}k · ${tapStatus.bufferedSec.toFixed(1)}s`
              : streamState === 'connected'
                ? 'WAIT PCM'
                : 'NO AUDIO'}
          </span>
        </div>

        {/* Cleanly grouped 15-mode selector (compact summary while Transcript Expanded) */}
        {!transcriptExpanded ? (
          <>
            <div className="space-y-1.5">
              {renderModeGroup('Primary · Morse · Offline Whisper Voice', 'primary', 'grid-cols-3')}
              {renderModeGroup('Military HF & Digital Text', 'digital', 'grid-cols-3')}
              {renderModeGroup('Satellite / Radio Imagery · Atomic Time · Sync', 'image_sync', 'grid-cols-3')}
              {renderModeGroup('Signaling · Repeater Tones · Counter-UAS Acoustic', 'signaling', 'grid-cols-3')}
            </div>
            <div className="text-[10px] text-muted leading-snug">{activeModeDef.hint}</div>
          </>
        ) : (
          <div className="flex items-center justify-between gap-2 text-[10px] font-mono-num">
            <span className="text-gc-slate">
              Active Mode: <span className="text-gold font-bold">{activeModeDef.label}</span>
            </span>
            <button
              type="button"
              onClick={() => setTranscriptExpanded(false)}
              className="text-gold hover:underline"
            >
              Show All 16 Modes
            </button>
          </div>
        )}

        {/* Voice STT engine availability badge */}
        {mode === 'voice_stt' && voiceSttInfo && (
          <div
            className={`rounded border px-2 py-1 text-[10px] leading-snug ${
              voiceSttInfo.available
                ? 'border-forest/60 bg-forest-bg text-forest'
                : 'border-gold/60 bg-paper-alt text-gold'
            }`}
          >
            {voiceSttInfo.available
              ? `Offline STT Ready · ${voiceSttInfo.engine ?? 'faster-whisper'}`
              : voiceSttInfo.note ??
                'Local Whisper STT engine not installed. Install faster-whisper to enable live voice transcription.'}
          </div>
        )}

        {/* Mode-Specific Parameter Strips */}
        {mode === 'rtty' && (
          <div className="flex flex-wrap items-center justify-between gap-1.5 pt-1 border-t border-rule/70 text-[10px] font-mono-num">
            <button
              type="button"
              data-testid="rtty-autotune-toggle"
              onClick={() => {
                setRttyAutoTune((v) => !v);
                setUserParamRev((r) => r + 1);
              }}
              className={`px-1.5 py-0.5 rounded border font-semibold transition-colors ${
                rttyAutoTune
                  ? 'border-forest bg-forest-bg text-forest'
                  : 'border-rule bg-paper text-muted hover:text-ink'
              }`}
              title="Automatically detect optimal RTTY shift (170/425/450/850 Hz), baud rate (45.45/50/75), and polarity live"
            >
              Auto-Tune {rttyAutoTune ? 'ON' : 'OFF'}
            </button>
            <label className="flex items-center gap-1 text-muted">
              Baud
              <select
                data-testid="rtty-baud-select"
                value={rttyBaud}
                onChange={(e) => {
                  setRttyBaud(Number(e.target.value));
                  setRttyAutoTune(false);
                  setUserParamRev((r) => r + 1);
                }}
                className="bg-paper border border-rule rounded px-1 py-0.5 text-ink outline-none focus:border-gold"
              >
                <option value={45.45}>45.45</option>
                <option value={50}>50</option>
                <option value={75}>75</option>
              </select>
            </label>
            <label className="flex items-center gap-1 text-muted">
              Shift
              <select
                data-testid="rtty-shift-select"
                value={rttyShift}
                onChange={(e) => {
                  setRttyShift(Number(e.target.value));
                  setRttyAutoTune(false);
                  setUserParamRev((r) => r + 1);
                }}
                className="bg-paper border border-rule rounded px-1 py-0.5 text-ink outline-none focus:border-gold"
              >
                <option value={170}>170 Hz</option>
                <option value={425}>425 Hz</option>
                <option value={450}>450 Hz</option>
                <option value={850}>850 Hz</option>
              </select>
            </label>
            <button
              type="button"
              data-testid="rtty-invert-btn"
              onClick={() => {
                setRttyInvert((v) => !v);
                setRttyAutoTune(false);
                setUserParamRev((r) => r + 1);
              }}
              className={`px-1.5 py-0.5 rounded border ${
                rttyInvert
                  ? 'border-gold bg-paper-alt text-gold font-semibold'
                  : 'border-rule bg-paper text-muted hover:text-ink'
              }`}
            >
              {rttyInvert ? 'INV' : 'NORM'}
            </button>
          </div>
        )}

        {mode === 'time_signal' && (
          <div className="flex items-center justify-between gap-1.5 pt-1 border-t border-rule/70 text-[10px] font-mono-num">
            <div className="flex items-center gap-1.5">
              <span className="text-muted">Standard</span>
              {detectedTimeStandard && timeStandard === 'auto' && (
                <span className="px-1 py-px rounded bg-forest-bg border border-forest/60 text-forest text-[9px] font-bold">
                  AUTO: {detectedTimeStandard}
                </span>
              )}
            </div>
            <div className="inline-flex rounded border border-rule overflow-hidden bg-paper">
              {(['auto', 'chu', 'dcf77', 'wwv'] as const).map((std) => (
                <button
                  key={std}
                  type="button"
                  onClick={() => {
                    setTimeStandard(std);
                    setUserParamRev((r) => r + 1);
                  }}
                  className={`px-1.5 py-0.5 uppercase ${
                    timeStandard === std
                      ? 'bg-gold text-[var(--gold-fg)] font-semibold'
                      : 'text-muted hover:text-ink'
                  }`}
                >
                  {std}
                </button>
              ))}
            </div>
          </div>
        )}

        {mode === 'wspr_ft8' && (
          <div className="flex items-center justify-between gap-1.5 pt-1 border-t border-rule/70 text-[10px] font-mono-num">
            <div className="flex items-center gap-1.5">
              <span className="text-muted">Submode</span>
              {detectedWeakSubmode && weakSubmode === 'auto' && (
                <span className="px-1 py-px rounded bg-forest-bg border border-forest/60 text-forest text-[9px] font-bold">
                  AUTO: {detectedWeakSubmode}
                </span>
              )}
            </div>
            <div className="inline-flex rounded border border-rule overflow-hidden bg-paper">
              {(['auto', 'ft8', 'js8', 'wspr'] as const).map((sm) => (
                <button
                  key={sm}
                  type="button"
                  onClick={() => {
                    setWeakSubmode(sm);
                    setUserParamRev((r) => r + 1);
                  }}
                  className={`px-1.5 py-0.5 uppercase ${
                    weakSubmode === sm
                      ? 'bg-gold text-[var(--gold-fg)] font-semibold'
                      : 'text-muted hover:text-ink'
                  }`}
                >
                  {sm}
                </button>
              ))}
            </div>
          </div>
        )}

        {/* Satellite SSTV Control Bar (ISS PD120/180/240/90, Robot 36, Martin M1, Scottie S1) */}
        {mode === 'sstv' && (
          <div
            data-testid="sstv-control-bar"
            className="space-y-1.5 pt-1.5 border-t border-rule/70 text-[10px] font-mono-num"
          >
            <div className="flex items-center justify-between gap-1.5">
              <label className="flex items-center gap-1.5 flex-1 min-w-0 text-muted">
                <span className="shrink-0">Format</span>
                <select
                  data-testid="sstv-mode-select"
                  value={sstvMode}
                  onChange={(e) => {
                    setSstvMode(e.target.value as SstvModeId);
                    setUserParamRev((r) => r + 1);
                  }}
                  className="flex-1 min-w-0 bg-paper border border-rule rounded px-1.5 py-0.5 text-[10px] text-ink outline-none focus:border-gold"
                >
                  {SSTV_MODE_OPTIONS.map((opt) => (
                    <option key={opt.id} value={opt.id}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </label>
              <button
                type="button"
                data-testid="sstv-clear-frame-btn"
                onClick={handleClearImageFrame}
                className="shrink-0 px-1.5 py-0.5 rounded border border-rule bg-paper text-gc-slate hover:border-crimson hover:text-crimson"
                title="Clear active SSTV frame & send live decoder reset for a fresh satellite pass"
              >
                Clear Frame
              </button>
            </div>

            {/* Doppler / Clock Slant Correction (-500..+500 ppm) */}
            <div className="flex items-center gap-1.5">
              <span className="text-muted shrink-0">Slant</span>
              <input
                type="range"
                data-testid="sstv-slant-slider"
                min={-500}
                max={500}
                step={5}
                value={sstvSlantPpm}
                onChange={(e) => {
                  setSstvSlantPpm(Number(e.target.value));
                  setSoftParamRev((r) => r + 1);
                }}
                className="ri-slider flex-1"
                title="Fine scanline slant correction (-500 to +500 ppm) for satellite Doppler or clock drift"
              />
              <span className="text-gold w-14 text-right shrink-0">
                {sstvSlantPpm > 0 ? `+${sstvSlantPpm}` : sstvSlantPpm} ppm
              </span>
              <button
                type="button"
                data-testid="sstv-slant-reset"
                onClick={() => {
                  setSstvSlantPpm(0);
                  setSoftParamRev((r) => r + 1);
                }}
                className="p-0.5 rounded border border-rule bg-paper text-muted hover:text-gold"
                title="Reset slant correction to 0 ppm"
              >
                <RotateCcw className="w-2.5 h-2.5" />
              </button>
            </div>

            {/* Upload WAV + 1-Click Test ISS PD120 */}
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                data-testid="decoder-upload-wav-btn"
                disabled={uploadingWav}
                onClick={() => wavInputRef.current?.click()}
                className="flex-1 inline-flex items-center justify-center gap-1 py-1 px-2 rounded border border-gold/80 bg-paper text-gold font-semibold hover:bg-gold hover:text-[var(--gold-fg)] disabled:opacity-50 transition"
                title="Upload a recorded ISS / CubeSat / HF SSTV .wav audio pass to decode straight to PNG"
              >
                <Upload className="w-3 h-3" />
                {uploadingWav ? 'Decoding WAV…' : 'Upload WAV'}
              </button>
              <button
                type="button"
                data-testid="test-iss-pd120-btn"
                disabled={testRunning}
                onClick={() => void handleQuickSatelliteTest('iss_pd120')}
                className="flex-1 inline-flex items-center justify-center gap-1 py-1 px-2 rounded border border-forest/70 bg-forest-bg text-forest font-semibold hover:brightness-110 disabled:opacity-50 transition"
                title="Synthesize & decode a full-color ISS ARISS PD120 (VIS 95, 640×496) roundtrip test frame"
              >
                <FlaskConical className="w-3 h-3" />
                {testRunning ? 'Running…' : 'Test ISS PD120'}
              </button>
            </div>

            {/* 1-Click Satellite SSTV Quick-Tune Buttons */}
            <div className="flex flex-wrap items-center gap-1 pt-0.5">
              <button
                type="button"
                data-testid="quick-tune-iss-sstv"
                onClick={() =>
                  handleSatQuickTune('sstv', 145_800_000, 'nbfm', 'ISS ARISS SSTV', 'auto')
                }
                className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded border border-rule bg-paper text-[9.5px] text-ink-2 hover:border-gold hover:text-gold"
                title="Tune 145.800 MHz FM for ISS ARISS orbital PD120 SSTV passes"
              >
                <Satellite className="w-2.5 h-2.5 text-gold" />
                ISS ARISS 145.800 FM
              </button>
              <button
                type="button"
                data-testid="quick-tune-hf-sstv"
                onClick={() =>
                  handleSatQuickTune('sstv', 14_230_000, 'usb', 'HF Global SSTV', 'auto')
                }
                className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded border border-rule bg-paper text-[9.5px] text-ink-2 hover:border-gold hover:text-gold"
                title="Tune 14.230 MHz USB worldwide 20m HF SSTV calling channel"
              >
                <Radio className="w-2.5 h-2.5 text-gold" />
                HF SSTV 14.230 USB
              </button>
            </div>
          </div>
        )}

        {/* NOAA APT Weather Satellite Control Bar */}
        {mode === 'noaa_apt' && (
          <div
            data-testid="noaa-apt-control-bar"
            className="space-y-1.5 pt-1.5 border-t border-rule/70 text-[10px] font-mono-num"
          >
            <div className="flex items-center justify-between gap-1.5">
              <button
                type="button"
                data-testid="noaa-false-color-toggle"
                onClick={() => {
                  setNoaaFalseColor((v) => !v);
                  setSoftParamRev((r) => r + 1);
                }}
                className={`px-2 py-0.5 rounded border font-semibold transition-colors ${
                  noaaFalseColor
                    ? 'border-gold bg-paper-alt text-gold'
                    : 'border-rule bg-paper text-muted hover:text-ink'
                }`}
                title="Toggle False-Color Thermal IR enhancement on decoded NOAA APT imagery"
              >
                False-Color Thermal: {noaaFalseColor ? 'ON' : 'OFF'}
              </button>
              <button
                type="button"
                onClick={handleClearImageFrame}
                className="px-1.5 py-0.5 rounded border border-rule bg-paper text-gc-slate hover:border-crimson hover:text-crimson"
              >
                Clear Frame
              </button>
            </div>

            <div className="flex items-center gap-1.5">
              <button
                type="button"
                data-testid="decoder-upload-wav-btn"
                disabled={uploadingWav}
                onClick={() => wavInputRef.current?.click()}
                className="flex-1 inline-flex items-center justify-center gap-1 py-1 px-2 rounded border border-gold/80 bg-paper text-gold font-semibold hover:bg-gold hover:text-[var(--gold-fg)] disabled:opacity-50 transition"
                title="Upload a recorded NOAA 15/18/19 APT .wav satellite pass"
              >
                <Upload className="w-3 h-3" />
                {uploadingWav ? 'Decoding WAV…' : 'Upload WAV'}
              </button>
              <button
                type="button"
                data-testid="test-noaa-apt-btn"
                disabled={testRunning}
                onClick={() => void handleQuickSatelliteTest('noaa_apt')}
                className="flex-1 inline-flex items-center justify-center gap-1 py-1 px-2 rounded border border-forest/70 bg-forest-bg text-forest font-semibold hover:brightness-110 disabled:opacity-50 transition"
                title="Synthesize & decode a NOAA APT 2400 Hz AM subcarrier Sync-A/B test Earth image"
              >
                <FlaskConical className="w-3 h-3" />
                {testRunning ? 'Running…' : 'Test NOAA APT'}
              </button>
            </div>

            {/* 1-Click NOAA Satellite Quick-Tune Buttons */}
            <div className="flex flex-wrap items-center gap-1">
              {[
                { label: 'NOAA-15 · 137.620M', hz: 137_620_000 },
                { label: 'NOAA-18 · 137.9125M', hz: 137_912_500 },
                { label: 'NOAA-19 · 137.100M', hz: 137_100_000 },
              ].map((sat) => (
                <button
                  key={sat.label}
                  type="button"
                  onClick={() => handleSatQuickTune('noaa_apt', sat.hz, 'nbfm', sat.label)}
                  className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded border border-rule bg-paper text-[9.5px] text-ink-2 hover:border-gold hover:text-gold"
                >
                  <Satellite className="w-2.5 h-2.5 text-gold" />
                  {sat.label}
                </button>
              ))}
            </div>

            <div className="rounded border border-rule/80 bg-paper/70 px-2 py-1 text-[9.5px] font-sans text-gc-slate leading-snug">
              NOAA APT requires a 34–40 kHz wide-FM passband (12 kHz KiwiSDR audio narrows sidebands).
              For full Earth swaths, upload recorded SDR#/SatNOGS <span className="font-mono-num text-gold">.wav</span> passes above.
            </div>
          </div>
        )}

        {/* WEFAX Upload WAV & Clear Frame Bar */}
        {mode === 'wefax' && (
          <div className="flex items-center gap-1.5 pt-1 border-t border-rule/70 text-[10px] font-mono-num">
            <button
              type="button"
              data-testid="decoder-upload-wav-btn"
              disabled={uploadingWav}
              onClick={() => wavInputRef.current?.click()}
              className="flex-1 inline-flex items-center justify-center gap-1 py-1 px-2 rounded border border-gold/80 bg-paper text-gold font-semibold hover:bg-gold hover:text-[var(--gold-fg)] disabled:opacity-50 transition"
              title="Upload a recorded HF WEFAX weather fax .wav file"
            >
              <Upload className="w-3 h-3" />
              {uploadingWav ? 'Decoding WAV…' : 'Upload WEFAX WAV'}
            </button>
            <button
              type="button"
              onClick={handleClearImageFrame}
              className="px-2 py-1 rounded border border-rule bg-paper text-gc-slate hover:border-crimson hover:text-crimson"
            >
              Clear Frame
            </button>
          </div>
        )}

        {/* Counter-UAS Drone Motor Acoustic Detector Control Bar */}
        {mode === 'drone_acoustic' && (
          <div
            data-testid="drone-detector-panel"
            className="space-y-1.5 pt-1.5 border-t border-rule/70 text-[10px] font-mono-num"
          >
            {/* Audio Source Toggle: SDR Audio vs Live Browser Microphone */}
            <div className="flex items-center justify-between gap-1.5">
              <div className="inline-flex rounded border border-rule overflow-hidden bg-paper">
                <button
                  type="button"
                  data-testid="drone-source-sdr-btn"
                  onClick={() => {
                    stopLiveMic();
                    setMicError(null);
                    setDroneSource('sdr');
                  }}
                  className={`inline-flex items-center gap-1 px-2 py-0.5 transition-colors ${
                    droneSource === 'sdr'
                      ? 'bg-gold text-[var(--gold-fg)] font-semibold'
                      : 'text-muted hover:text-ink'
                  }`}
                  title="Analyze live demodulated audio tapped from the active SDR stream"
                >
                  <Radio className="w-2.5 h-2.5" />
                  SDR Audio
                </button>
                <button
                  type="button"
                  data-testid="drone-live-mic-btn"
                  onClick={() => {
                    if (micActive && droneSource === 'mic') {
                      stopLiveMic();
                      setDroneSource('sdr');
                    } else {
                      void startLiveMic();
                    }
                  }}
                  className={`inline-flex items-center gap-1 px-2 py-0.5 transition-colors ${
                    micActive && droneSource === 'mic'
                      ? 'bg-crimson text-[var(--gold-fg)] font-bold'
                      : 'text-ink-2 hover:text-gold'
                  }`}
                  title="Capture local browser microphone audio (downsampled 12 kHz PCM) for real-time drone rotor detection"
                >
                  {micActive && droneSource === 'mic' ? (
                    <Mic className="w-2.5 h-2.5 animate-pulse" />
                  ) : (
                    <MicOff className="w-2.5 h-2.5" />
                  )}
                  {micActive && droneSource === 'mic' ? 'MIC LIVE' : 'Live Mic'}
                </button>
              </div>

              <button
                type="button"
                data-testid="drone-upload-wav-btn"
                disabled={uploadingWav}
                onClick={() => wavInputRef.current?.click()}
                className="inline-flex items-center gap-1 px-2 py-0.5 rounded border border-gold/80 bg-paper text-gold font-semibold hover:bg-gold hover:text-[var(--gold-fg)] disabled:opacity-50 transition"
                title="Upload a recorded drone audio .wav file to detect blade-pass harmonics & RPM"
              >
                <Upload className="w-2.5 h-2.5" />
                {uploadingWav ? 'Analyzing…' : 'Upload WAV'}
              </button>
            </div>

            {/* Live Mic RMS Input Level Bar */}
            {micActive && droneSource === 'mic' && (
              <div className="flex items-center gap-2 px-2 py-1 rounded border border-crimson/60 bg-crimson-bg/40">
                <span className="inline-flex items-center gap-1 text-[9px] font-bold text-crimson shrink-0">
                  <span className="w-1.5 h-1.5 rounded-full bg-crimson animate-ping" />
                  MIC LIVE · 12k PCM
                </span>
                <div className="flex-1 h-1.5 rounded-full bg-paper overflow-hidden border border-rule/70">
                  <div
                    className={`h-full transition-all duration-75 ${
                      micLevelPct > 75
                        ? 'bg-crimson'
                        : micLevelPct > 35
                          ? 'bg-gold'
                          : 'bg-forest'
                    }`}
                    style={{ width: `${micLevelPct}%` }}
                  />
                </div>
                <span className="text-[9px] text-gc-slate w-7 text-right">{micLevelPct}%</span>
              </div>
            )}

            {/* Drone Profile Selector + Test Drone Signal Button */}
            <div className="flex items-center gap-1.5">
              <select
                data-testid="drone-profile-select"
                value={droneProfile}
                onChange={(e) => {
                  setDroneProfile(e.target.value as DroneProfileId);
                  setUserParamRev((r) => r + 1);
                }}
                className="flex-1 min-w-0 bg-paper border border-rule rounded px-1.5 py-1 text-[10px] text-ink outline-none focus:border-gold"
                title="Select synthetic UAV motor acoustic signature profile to verify detector"
              >
                {DRONE_PROFILE_OPTIONS.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.label}
                  </option>
                ))}
              </select>
              <button
                type="button"
                data-testid="test-drone-btn"
                disabled={testRunning}
                onClick={() => void handleTestDroneProfile()}
                className="shrink-0 inline-flex items-center gap-1 px-2 py-1 rounded border border-forest/70 bg-forest-bg text-forest font-semibold hover:brightness-110 disabled:opacity-50 transition"
                title="Synthesize and detect a realistic multi-rotor acoustic blade-pass signature"
              >
                <FlaskConical className="w-3 h-3" />
                {testRunning ? 'Testing…' : 'Test Drone Signal'}
              </button>
            </div>

            {micError && (
              <div
                data-testid="drone-mic-error"
                className="rounded border border-gold/70 bg-paper-alt px-2 py-1 text-[10px] font-sans text-gold leading-snug"
              >
                {micError}
              </div>
            )}
          </div>
        )}

        {satTuneNotice && (
          <div className="rounded border border-gold/60 bg-paper-alt px-2 py-1 text-[10px] font-mono-num text-gold">
            {satTuneNotice}
          </div>
        )}

        {uploadError && (
          <div className="rounded border border-crimson/70 bg-crimson-bg px-2 py-1 text-[10px] font-mono-num text-crimson">
            {uploadError}
          </div>
        )}

        {/* Live Decode Controls */}
        <div className="flex items-center gap-1.5 pt-0.5">
          <button
            type="button"
            onClick={() => setLiveActive((v) => !v)}
            className={`flex-1 inline-flex items-center justify-center gap-1.5 py-1.5 px-2 rounded text-[11px] font-mono-num font-semibold transition ${
              liveActive
                ? 'bg-crimson text-[var(--gold-fg)] hover:brightness-110'
                : 'bg-gold text-[var(--gold-fg)] hover:brightness-110'
            }`}
          >
            {liveActive ? (
              <>
                <Square className="w-3 h-3 fill-current" />
                Stop Live ({liveStatus === 'connecting' ? '...' : 'ON'})
              </>
            ) : (
              <>
                <Play className="w-3 h-3 fill-current" />
                Start Live Decode
              </>
            )}
          </button>

          <button
            type="button"
            onClick={handleCaptureDecode}
            disabled={capturing}
            className="inline-flex items-center gap-1 py-1.5 px-2 rounded border border-rule bg-paper text-[10px] font-mono-num text-ink-2 hover:border-gold hover:text-gold disabled:opacity-50"
            title="Capture latest live audio window and decode via POST /api/decoders/decode"
          >
            <Wand2 className={`w-3 h-3 ${capturing ? 'animate-spin text-gold' : ''}`} />
            {capturing
              ? 'Decoding...'
              : activeModeDef.outputsImage || mode === 'time_signal'
                ? 'Decode 8s'
                : 'Decode 4s'}
          </button>
        </div>

        {/* Source Language Lock + Auto-Translate Strip */}
        <div className="flex flex-wrap items-center justify-between gap-1.5 pt-1.5 border-t border-rule/70 text-[10px] font-mono-num">
          <div className="flex items-center gap-1">
            <label className="inline-flex items-center gap-1 text-muted" title="Lock Voice STT / source radio language (prevents noisy HF auto-detect flips)">
              <span>Src</span>
              <select
                data-testid="decoder-source-lang"
                value={sourceLang}
                onChange={(e) => setSourceLang(e.target.value)}
                className="bg-paper border border-rule rounded px-1 py-0.5 text-[10px] text-gold font-semibold outline-none focus:border-gold"
              >
                {QUICK_SOURCE_LANGS.map((l) => (
                  <option key={l.code} value={l.code}>
                    {l.label}
                  </option>
                ))}
              </select>
            </label>
            <button
              type="button"
              onClick={() => setAutoTranslate((v) => !v)}
              className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded border ${
                autoTranslate
                  ? 'border-forest bg-forest-bg text-forest font-semibold'
                  : 'border-rule bg-paper text-muted'
              }`}
            >
              <Languages className="w-3 h-3" />
              {autoTranslate ? '→' : 'Tr OFF'}
            </button>
          </div>

          <div className="flex items-center gap-1">
            <select
              value={targetLang}
              onChange={(e) => setTargetLang(e.target.value)}
              className="bg-paper border border-rule rounded px-1 py-0.5 text-[10px] text-ink outline-none focus:border-gold max-w-[92px]"
              title="Target Translation Language"
            >
              {languages.map((lang) => (
                <option key={lang.code} value={lang.code}>
                  {lang.name}
                </option>
              ))}
            </select>
            <select
              value={provider}
              onChange={(e) => setProvider(e.target.value as TranslateProvider)}
              className="bg-paper border border-rule rounded px-1 py-0.5 text-[10px] text-ink outline-none focus:border-gold"
              title="Translation Engine Provider"
            >
              <option value="auto">Auto (Web)</option>
              <option value="ollama">Local Ollama</option>
            </select>
          </div>
        </div>

        {liveError && (
          <div className="rounded border border-crimson/70 bg-crimson-bg px-2 py-1 text-[10px] font-mono-num text-crimson">
            {liveError}
          </div>
        )}
      </section>

      {/* When an imagery mode (SSTV / NOAA APT / WEFAX) is active, place the Satellite Image Viewer front-and-center */}
      {showSatelliteViewerFirst && renderSatelliteImageViewer()}

      {/* Counter-UAS Drone Motor Acoustic Telemetry HUD (front-and-center when mode === 'drone_acoustic') */}
      {mode === 'drone_acoustic' && (
        <section
          data-testid="drone-readout-card"
          className={`rounded border p-2.5 space-y-2 ${
            droneTelemetry?.alertLevel === 'DETECTED'
              ? 'border-crimson bg-desk shadow-sm'
              : droneTelemetry?.alertLevel === 'POSSIBLE'
                ? 'border-gold bg-desk'
                : 'border-rule bg-desk'
          }`}
        >
          {/* Alert Status Header */}
          <div className="flex flex-wrap items-center justify-between gap-1.5 font-mono-num">
            <div className="flex items-center gap-1.5 flex-wrap">
              {droneTelemetry?.alertLevel === 'DETECTED' ? (
                <span
                  data-testid="drone-alert-badge"
                  className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded border border-crimson bg-crimson-bg text-crimson text-[10px] font-bold animate-pulse"
                >
                  <span className="w-2 h-2 rounded-full bg-crimson" />
                  DRONE MOTOR DETECTED · {droneTelemetry.confidencePct}%
                </span>
              ) : droneTelemetry?.alertLevel === 'POSSIBLE' ? (
                <span
                  data-testid="drone-alert-badge"
                  className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded border border-gold bg-paper-alt text-gold text-[10px] font-bold"
                >
                  <span className="w-2 h-2 rounded-full bg-gold" />
                  POSSIBLE UAV · {droneTelemetry.confidencePct}%
                </span>
              ) : (
                <span
                  data-testid="drone-alert-badge"
                  className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded border border-rule bg-paper text-muted text-[10px] font-bold"
                >
                  <span className="w-1.5 h-1.5 rounded-full bg-muted/60" />
                  CLEAR{droneTelemetry ? ` · ${droneTelemetry.confidencePct}%` : ''}
                </span>
              )}

              {droneTelemetry?.mainsHumRejected && (
                <span
                  data-testid="drone-hum-rejected-pill"
                  className="px-1.5 py-0.5 rounded border border-forest/70 bg-forest-bg text-forest text-[9px] font-semibold"
                >
                  60/50 Hz Hum Rejected
                </span>
              )}
            </div>

            {droneTelemetry && (
              <span className="text-[9px] text-muted">[{droneTelemetry.ts}]</span>
            )}
          </div>

          {/* Monospace Acoustic Telemetry Grid */}
          <div className="grid grid-cols-2 gap-1.5 text-[10px] font-mono-num">
            <div className="rounded border border-rule bg-paper px-2 py-1">
              <div className="text-[8.5px] uppercase text-muted">Class</div>
              <div className="text-ink font-semibold truncate" title={droneTelemetry?.droneClass}>
                {droneTelemetry?.droneClass ?? 'Awaiting audio'}
              </div>
            </div>
            <div className="rounded border border-rule bg-paper px-2 py-1">
              <div className="text-[8.5px] uppercase text-muted">Blade-Pass Freq (BPF)</div>
              <div className="text-gold font-bold">
                {droneTelemetry?.bpfHz !== null && droneTelemetry?.bpfHz !== undefined
                  ? `${droneTelemetry.bpfHz.toFixed(1)} Hz`
                  : '—'}
              </div>
            </div>
            <div className="rounded border border-rule bg-paper px-2 py-1 col-span-2">
              <div className="text-[8.5px] uppercase text-muted">Estimated Rotor RPM</div>
              <div className="text-ink-2 font-semibold">
                {droneTelemetry?.rpm2Blade || droneTelemetry?.rpm3Blade
                  ? `${
                      droneTelemetry.rpm2Blade
                        ? `${Math.round(droneTelemetry.rpm2Blade).toLocaleString('en-US')} RPM (2-bl)`
                        : '—'
                    }  /  ${
                      droneTelemetry.rpm3Blade
                        ? `${Math.round(droneTelemetry.rpm3Blade).toLocaleString('en-US')} RPM (3-bl)`
                        : '—'
                    }`
                  : '—'}
              </div>
            </div>
            <div className="rounded border border-rule bg-paper px-2 py-1">
              <div className="text-[8.5px] uppercase text-muted">Harmonics Locked</div>
              <div className="text-forest font-bold">
                {droneTelemetry ? `${droneTelemetry.harmonicsCount} locked` : '0 locked'}
              </div>
            </div>
            <div className="rounded border border-rule bg-paper px-2 py-1">
              <div className="text-[8.5px] uppercase text-muted">Motor Spread / SNR</div>
              <div className="text-ink-2">
                {droneTelemetry
                  ? `${droneTelemetry.motorSpreadHz.toFixed(1)} Hz${
                      droneTelemetry.snrDb !== null ? ` · ${droneTelemetry.snrDb.toFixed(1)} dB` : ''
                    }`
                  : '—'}
              </div>
            </div>
          </div>

          {/* Harmonic Comb Bar Graph (harmonics_hz vs harmonics_snr_db) */}
          <div className="rounded border border-rule bg-paper p-1.5 space-y-1">
            <div className="flex items-center justify-between text-[8.5px] font-mono-num uppercase text-muted">
              <span>Harmonic Comb (BPF Overtones · SNR dB)</span>
              {droneTelemetry?.rmsDbfs !== null && droneTelemetry?.rmsDbfs !== undefined && (
                <span>RMS {droneTelemetry.rmsDbfs.toFixed(1)} dBFS</span>
              )}
            </div>
            {droneTelemetry && droneTelemetry.harmonicsHz.length > 0 ? (
              (() => {
                const count = droneTelemetry.harmonicsHz.length;
                const maxSnr = Math.max(
                  15,
                  ...droneTelemetry.harmonicsSnrDb.map((v) => Math.max(0, v)),
                );
                const maxHz = Math.max(
                  1200,
                  Math.ceil((Math.max(...droneTelemetry.harmonicsHz) + 150) / 200) * 200,
                );
                const W = 320;
                const H = 88;
                const padL = 22;
                const padR = 10;
                const padT = 12;
                const padB = 18;
                const plotW = W - padL - padR;
                const plotH = H - padT - padB;
                const barW = Math.max(8, Math.min(20, Math.floor(plotW / Math.max(8, count * 2))));

                return (
                  <svg
                    data-testid="drone-harmonic-comb"
                    viewBox={`0 0 ${W} ${H}`}
                    className="w-full h-[88px] block"
                    role="img"
                    aria-label="Drone motor acoustic harmonic comb bar graph"
                  >
                    {/* Subtle horizontal SNR grid */}
                    {[0, 0.5, 1].map((frac) => {
                      const y = padT + plotH * (1 - frac);
                      return (
                        <g key={frac}>
                          <line
                            x1={padL}
                            y1={y}
                            x2={W - padR}
                            y2={y}
                            stroke="var(--rule)"
                            strokeOpacity="0.6"
                            strokeDasharray={frac === 0 ? undefined : '2 3'}
                          />
                          <text
                            x={padL - 3}
                            y={y + 3}
                            textAnchor="end"
                            fontSize="7"
                            fill="var(--muted)"
                            fontFamily="monospace"
                          >
                            {Math.round(maxSnr * frac)}
                          </text>
                        </g>
                      );
                    })}

                    {/* Harmonic Bars */}
                    {droneTelemetry.harmonicsHz.map((hz, idx) => {
                      const snr = Math.max(0, droneTelemetry.harmonicsSnrDb[idx] ?? 0);
                      const cx = padL + Math.min(1, hz / maxHz) * plotW;
                      const h = Math.max(3, (snr / maxSnr) * plotH);
                      const y = padT + plotH - h;
                      const fill =
                        idx === 0
                          ? 'var(--crimson)'
                          : droneTelemetry.alertLevel === 'DETECTED'
                            ? 'var(--gold)'
                            : 'var(--forest)';
                      return (
                        <g key={`${hz}-${idx}`}>
                          <rect
                            x={Math.max(padL, Math.min(W - padR - barW, cx - barW / 2))}
                            y={y}
                            width={barW}
                            height={h}
                            rx="1.5"
                            fill={fill}
                            fillOpacity="0.9"
                          />
                          <text
                            x={Math.max(padL + 6, Math.min(W - padR - 6, cx))}
                            y={y - 2.5}
                            textAnchor="middle"
                            fontSize="6.5"
                            fill="var(--ink-2)"
                            fontFamily="monospace"
                          >
                            {snr.toFixed(0)}dB
                          </text>
                          <text
                            x={Math.max(padL + 8, Math.min(W - padR - 8, cx))}
                            y={H - 4}
                            textAnchor="middle"
                            fontSize="6.5"
                            fill="var(--muted)"
                            fontFamily="monospace"
                          >
                            {Math.round(hz)}
                          </text>
                        </g>
                      );
                    })}
                  </svg>
                );
              })()
            ) : (
              <div
                data-testid="drone-harmonic-comb"
                className="h-[64px] flex items-center justify-center text-[10px] font-mono-num text-muted text-center px-2"
              >
                Click Live Mic, Upload WAV, or Test Drone Signal to plot blade-pass harmonics (Hz vs SNR dB)
              </div>
            )}
          </div>

          {droneTelemetry?.analysisNote && (
            <div className="text-[10px] text-gc-slate leading-snug">
              {droneTelemetry.analysisNote}
            </div>
          )}
        </section>
      )}

      {/* ===================================================================
          2. FRONT-AND-CENTER LIVE DECODED TRANSCRIPT (RESIZABLE + EXPANDABLE)
         =================================================================== */}
      <section className="rounded border border-rule bg-desk p-2.5 space-y-2">
        <div className="flex items-center justify-between gap-1.5">
          <span className="text-[10px] font-bold uppercase tracking-wider text-gold font-mono-num flex items-center gap-1.5">
            <Activity className="w-3.5 h-3.5 text-gold" />
            Decoded Transcript ({logs.length})
            {liveActive && (
              <span className="w-1.5 h-1.5 rounded-full bg-forest animate-pulse" />
            )}
          </span>
          <div className="flex items-center gap-1">
            <button
              type="button"
              data-testid="transcript-expand-btn"
              onClick={() => setTranscriptExpanded((v) => !v)}
              className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded border text-[10px] font-mono-num transition-colors ${
                transcriptExpanded
                  ? 'border-gold bg-gold text-[var(--gold-fg)] font-semibold'
                  : 'border-rule bg-paper text-gc-slate hover:border-gold hover:text-gold'
              }`}
              title={
                transcriptExpanded
                  ? 'Return Decoded Transcript to compact height'
                  : 'Expand Decoded Transcript for large live broadcast caption reading'
              }
            >
              {transcriptExpanded ? (
                <>
                  <Minimize2 className="w-3 h-3" />
                  Compact
                </>
              ) : (
                <>
                  <Maximize2 className="w-3 h-3" />
                  Expand
                </>
              )}
            </button>
            <button
              type="button"
              onClick={handleCopyAllLogs}
              disabled={logs.length === 0}
              className="p-1 rounded border border-rule bg-paper text-muted hover:text-gold disabled:opacity-40"
              title="Copy decoded transcript"
            >
              {copiedLog ? (
                <Check className="w-3 h-3 text-forest" />
              ) : (
                <Copy className="w-3 h-3" />
              )}
            </button>
            <button
              type="button"
              onClick={() => {
                setLogs([]);
                setLiveNote(null);
                setAutoLockBanner(null);
                setDetectedTimeStandard(null);
                setDetectedWeakSubmode(null);
                setLatestClassification(null);
                lastWindowTextRef.current = '';
                if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
                  wsRef.current.send(JSON.stringify({ type: 'reset' }));
                }
              }}
              disabled={logs.length === 0 && !liveNote && !autoLockBanner}
              className="p-1 rounded border border-rule bg-paper text-muted hover:text-crimson disabled:opacity-40"
              title="Clear transcript & reset live decoder session"
            >
              <Trash2 className="w-3 h-3" />
            </button>
          </div>
        </div>

        {/* Adaptive Auto-Lock / Synchronous Encrypted Traffic Banner */}
        {autoLockBanner && (
          <div
            data-testid="auto-lock-banner"
            className={`rounded border px-2 py-1 text-[10px] font-mono-num space-y-0.5 ${
              autoLockBanner.encrypted
                ? 'border-gold bg-paper-alt text-gold'
                : 'border-forest/70 bg-forest-bg text-forest'
            }`}
          >
            <div className="font-bold uppercase tracking-tight">
              {autoLockBanner.encrypted
                ? `LOCKED ${autoLockBanner.summary ? `${autoLockBanner.summary} · ` : ''}SYNC / ENCRYPTED TRAFFIC`
                : `AUTO-LOCKED${autoLockBanner.summary ? `: ${autoLockBanner.summary}` : ''}`}
            </div>
            {autoLockBanner.note && (
              <div className="text-[9.5px] opacity-90 leading-snug">
                {autoLockBanner.note}
              </div>
            )}
          </div>
        )}

        {/* Live Signal Classification Banner */}
        {latestClassification && (
          <div className="rounded border border-gold/50 bg-paper-alt px-2 py-1 text-[10px] font-mono-num flex flex-wrap items-center justify-between gap-1">
            <span className="text-gold font-semibold">
              {String(
                latestClassification.family ??
                  latestClassification.signal_type ??
                  latestClassification.label ??
                  'Classified Signal',
              )}
            </span>
            <div className="flex items-center gap-1.5 text-gc-slate">
              {formatMetaChips(latestClassification, { omitFamily: true }).map((chip, idx) => (
                <span
                  key={`${chip}-${idx}`}
                  className="px-1 rounded bg-desk border border-rule text-[9px]"
                >
                  {chip}
                </span>
              ))}
            </div>
          </div>
        )}

        {/* Large, draggable (resize-y) live broadcast caption reader */}
        <div
          data-testid="decoded-transcript-box"
          className={`${
            transcriptExpanded
              ? 'h-[62vh] min-h-[380px]'
              : 'min-h-[280px] max-h-[520px]'
          } resize-y overflow-y-auto rounded border border-rule bg-paper p-3 space-y-3`}
        >
          {liveNote && (
            <div className="rounded border border-gold/40 bg-paper-alt/70 px-2.5 py-1.5 text-[11px] font-mono-num text-gold/95 italic">
              {liveNote}
            </div>
          )}

          {logs.length === 0 ? (
            <div className="text-[12px] text-muted leading-relaxed">
              Ready at <span className="font-mono-num text-ink-2">{(tunedFreqHz / 1000).toFixed(2)} kHz</span>. Click{' '}
              <span className="text-gold font-semibold">Start Live Decode</span>,{' '}
              <span className="text-gold font-semibold">Decode 4s</span>, or run{' '}
              <span className="text-gold font-semibold">Verify / Test Decoder</span> below.
              <div className="mt-1.5 text-[10px] font-mono-num text-muted/80">
                Tip: Drag the bottom-right corner of this transcript box or click Expand for full-height live captions.
              </div>
            </div>
          ) : (
            logs.map((entry) => {
              const chips = formatMetaChips(entry.metadata);
              const eibiStation =
                typeof entry.metadata?.eibi_station === 'string' &&
                entry.metadata.eibi_station.trim()
                  ? entry.metadata.eibi_station.trim()
                  : null;
              return (
                <div
                  key={entry.id}
                  className="border-b last:border-b-0 border-rule/70 pb-2.5 last:pb-0 space-y-1.5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-1 text-[10px] font-mono-num text-muted">
                    <div className="flex items-center gap-1.5 flex-wrap">
                      <span>[{entry.ts}]</span>
                      <span className="px-1.5 py-px rounded bg-desk border border-rule text-gold font-semibold uppercase">
                        {entry.mode === 'voice_stt' ? 'VOICE' : entry.mode}
                      </span>
                      {entry.detectedLang && (
                        <span className="px-1.5 py-px rounded bg-forest-bg border border-forest/60 text-forest font-bold uppercase">
                          {entry.detectedLang}
                        </span>
                      )}
                      {eibiStation && (
                        <span className="text-ink-2 font-medium truncate max-w-[160px]">
                          {eibiStation}
                        </span>
                      )}
                    </div>
                    <div className="flex items-center gap-1">
                      {chips.slice(0, 3).map((c, idx) => (
                        <span
                          key={`${c}-${idx}`}
                          className="px-1 rounded bg-desk border border-rule text-[9px]"
                        >
                          {c}
                        </span>
                      ))}
                    </div>
                  </div>

                  {/* Original Foreign / Decoded Radio Text */}
                  <div className="text-[12.5px] leading-relaxed text-ink-2 break-words whitespace-pre-wrap">
                    {entry.decodedText}
                  </div>

                  {/* Prominent Broadcast-Caption English Translation */}
                  {entry.translatedText && (
                    <div className="text-[13.5px] font-medium text-gold leading-snug pl-2.5 py-1 border-l-2 border-gold bg-paper-alt/60 rounded-r break-words whitespace-pre-wrap">
                      {entry.translatedText}
                    </div>
                  )}
                </div>
              );
            })
          )}
        </div>
      </section>

      {/* ===================================================================
          3. LIVE DECODED SATELLITE / RADIO IMAGE VIEWER (shown here when in text mode)
         =================================================================== */}
      {!showSatelliteViewerFirst && renderSatelliteImageViewer()}

      {/* ===================================================================
          4. 1-CLICK "VERIFY / TEST DECODER" ROUNDTRIP PROOF (ALL 13 TESTABLE MODES)
         =================================================================== */}
      <section className="rounded border border-rule bg-desk p-2.5 space-y-2">
        <div className="flex items-center justify-between">
          <span className="text-[10px] font-bold uppercase tracking-wider text-gold font-mono-num flex items-center gap-1">
            <FlaskConical className="w-3 h-3" />
            Verify DSP Decoder (Modulate → Demod)
          </span>
          <label className="inline-flex items-center gap-1 text-[10px] font-mono-num text-muted cursor-pointer">
            <input
              type="checkbox"
              checked={testPlayAudio}
              onChange={(e) => setTestPlayAudio(e.target.checked)}
              className="accent-[var(--gold)]"
            />
            Play Tone
          </label>
        </div>

        <div className="flex items-center gap-1.5">
          <input
            type="text"
            value={testText}
            onChange={(e) => setTestText(e.target.value)}
            placeholder="Test payload (e.g. CQ DE RINTEL K)"
            className="flex-1 min-w-0 px-2 py-1 rounded border border-rule bg-paper text-[11px] font-mono-num text-ink outline-none focus:border-gold"
          />
          <button
            type="button"
            onClick={handleVerifyTestSignal}
            disabled={testRunning}
            className="shrink-0 inline-flex items-center gap-1 px-2.5 py-1 rounded border border-gold bg-paper-alt text-gold text-[10px] font-mono-num font-semibold hover:bg-gold hover:text-[var(--gold-fg)] disabled:opacity-50 transition"
          >
            <FlaskConical className="w-3 h-3" />
            {testRunning
              ? 'Testing...'
              : `Verify ${(activeModeDef.testable ? mode : 'cw').toUpperCase()}`}
          </button>
        </div>

        {testError && (
          <div className="rounded border border-crimson/70 bg-crimson-bg px-2 py-1 text-[10px] font-mono-num text-crimson">
            {testError}
          </div>
        )}

        {testResult && (
          <div className="rounded border border-rule bg-paper p-2 space-y-1 font-mono-num text-[10px]">
            <div className="flex items-center justify-between gap-1">
              <span
                className={`px-1.5 py-0.5 rounded border text-[9px] font-bold ${
                  testResult.exactMatch
                    ? 'border-forest bg-forest-bg text-forest'
                    : 'border-gold bg-paper-alt text-gold'
                }`}
              >
                {testResult.exactMatch
                  ? `ROUNDTRIP VERIFIED · ${testResult.mode.toUpperCase()}`
                  : `DECODED · ${testResult.mode.toUpperCase()}`}
              </span>
              <div className="flex items-center gap-1">
                {testResult.imageB64 && (
                  <button
                    type="button"
                    onClick={() =>
                      downloadBase64Image(
                        testResult.imageB64!,
                        testResult.imageMime ?? 'image/png',
                        testResult.mode,
                      )
                    }
                    className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded border border-gold/70 bg-desk text-gold hover:bg-gold hover:text-[var(--gold-fg)] text-[9px]"
                  >
                    <Download className="w-2.5 h-2.5" />
                    PNG
                  </button>
                )}
                {testResult.audioB64 && (
                  <button
                    type="button"
                    onClick={() =>
                      void playPcmBase64Preview(
                        testResult.audioB64!,
                        testResult.sampleRate,
                        0.4,
                      )
                    }
                    className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded border border-rule bg-desk text-gc-slate hover:border-gold hover:text-gold text-[9px]"
                  >
                    <Volume2 className="w-2.5 h-2.5" />
                    Replay
                  </button>
                )}
              </div>
            </div>
            <div>
              <span className="text-muted">TX: </span>
              <span className="text-ink-2 break-words">{testResult.encodedText}</span>
            </div>
            <div>
              <span className="text-muted">RX: </span>
              <span className="text-forest font-semibold break-words">
                {testResult.decodedText || '(image frame)'}
              </span>
            </div>
            {testResult.imageB64 && (
              <div className="pt-1">
                <img
                  src={`data:${testResult.imageMime ?? 'image/png'};base64,${testResult.imageB64}`}
                  alt={`${testResult.mode} roundtrip test preview`}
                  className="w-full h-auto max-h-36 object-contain rounded border border-rule bg-header-bg"
                />
              </div>
            )}
            {formatMetaChips(testResult.metadata).length > 0 && (
              <div className="flex flex-wrap gap-1 pt-0.5">
                {formatMetaChips(testResult.metadata).map((chip, idx) => (
                  <span
                    key={`${chip}-${idx}`}
                    className="px-1.5 py-0.5 rounded bg-desk border border-rule text-[9px] text-gc-slate"
                  >
                    {chip}
                  </span>
                ))}
              </div>
            )}
          </div>
        )}
      </section>

      {/* ===================================================================
          5. STANDALONE QUICK OSINT TRANSLATOR (58 LANGUAGES)
         =================================================================== */}
      <section className="rounded border border-rule bg-desk p-2.5 space-y-2">
        <div className="flex items-center justify-between gap-1">
          <span className="text-[10px] font-bold uppercase tracking-wider text-gold font-mono-num flex items-center gap-1">
            <Languages className="w-3.5 h-3.5" />
            Quick OSINT Translator
          </span>
          {logs.length > 0 && (
            <button
              type="button"
              onClick={() => setQuickInput(logs[0].decodedText)}
              className="text-[9px] font-mono-num text-gc-slate hover:text-gold underline"
            >
              Pull Last Decode
            </button>
          )}
        </div>

        <form onSubmit={handleQuickTranslate} className="space-y-1.5">
          <div className="flex items-center gap-1 text-[10px] font-mono-num">
            <select
              value={sourceLang}
              onChange={(e) => setSourceLang(e.target.value)}
              className="flex-1 min-w-0 bg-paper border border-rule rounded px-1.5 py-1 text-ink outline-none focus:border-gold"
              title="Source Language"
            >
              <option value="auto">Auto-Detect</option>
              {languages.map((lang) => (
                <option key={lang.code} value={lang.code}>
                  {lang.name}
                </option>
              ))}
            </select>
            <span className="text-muted">→</span>
            <select
              value={targetLang}
              onChange={(e) => setTargetLang(e.target.value)}
              className="flex-1 min-w-0 bg-paper border border-rule rounded px-1.5 py-1 text-ink outline-none focus:border-gold"
              title="Target Language"
            >
              {languages.map((lang) => (
                <option key={lang.code} value={lang.code}>
                  {lang.name}
                </option>
              ))}
            </select>
          </div>

          <textarea
            rows={3}
            value={quickInput}
            onChange={(e) => setQuickInput(e.target.value)}
            placeholder="Paste foreign radio intercept, station note, or OSINT dispatch (Russian, Arabic, Chinese, Ukrainian, Farsi, Spanish...)"
            className="w-full rounded border border-rule bg-paper p-2 text-xs text-ink placeholder:text-muted outline-none focus:border-gold resize-none"
          />

          <div className="flex items-center justify-between gap-1.5">
            <span className="text-[9px] font-mono-num text-muted">
              Engine: {provider === 'ollama' ? 'Local Ollama' : 'Auto (Web + Cache)'}
            </span>
            <button
              type="submit"
              disabled={quickTranslating || !quickInput.trim()}
              className="px-3 py-1 rounded bg-gold text-[var(--gold-fg)] font-mono-num font-semibold text-[11px] hover:brightness-110 disabled:opacity-50"
            >
              {quickTranslating ? 'Translating...' : 'Translate'}
            </button>
          </div>
        </form>

        {quickError && (
          <div className="rounded border border-crimson/70 bg-crimson-bg px-2 py-1 text-[10px] font-mono-num text-crimson">
            {quickError}
          </div>
        )}

        {quickResult && (
          <div className="rounded border border-forest/60 bg-paper p-2 space-y-1.5">
            <div className="flex items-center justify-between gap-1 text-[9px] font-mono-num">
              <div className="flex items-center gap-1 flex-wrap">
                <span className="px-1.5 py-0.5 rounded bg-forest-bg border border-forest text-forest font-bold uppercase">
                  {quickResult.detectedLang} → {quickResult.targetLang}
                </span>
                <span className="px-1.5 py-0.5 rounded bg-desk border border-rule text-gc-slate">
                  {quickResult.provider}
                </span>
                {quickResult.cached && (
                  <span className="px-1.5 py-0.5 rounded bg-paper-alt border border-gold/60 text-gold">
                    CACHED
                  </span>
                )}
              </div>
              <button
                type="button"
                onClick={handleCopyTranslation}
                className="p-0.5 rounded text-muted hover:text-gold"
                title="Copy translation"
              >
                {copiedTranslation ? (
                  <Check className="w-3 h-3 text-forest" />
                ) : (
                  <Copy className="w-3 h-3" />
                )}
              </button>
            </div>
            <div className="text-xs text-ink leading-relaxed whitespace-pre-wrap break-words">
              {quickResult.translatedText}
            </div>
          </div>
        )}
      </section>

      {/* ===================================================================
          6. PROTOCOL REFERENCE MATRIX (GET /api/decoders/modes)
         =================================================================== */}
      <section className="rounded border border-rule bg-desk overflow-hidden">
        <button
          type="button"
          onClick={() => setMatrixOpen((v) => !v)}
          className="w-full flex items-center justify-between px-2.5 py-2 text-left hover:bg-paper-alt/60 transition-colors"
        >
          <span className="inline-flex items-center gap-1.5 text-[10px] font-bold uppercase tracking-wider text-ink-2 font-mono-num">
            {matrixOpen ? (
              <ChevronDown className="w-3.5 h-3.5 text-gold" />
            ) : (
              <ChevronRight className="w-3.5 h-3.5 text-gold" />
            )}
            Protocol Reference Matrix ({protocolMatrix.length})
          </span>
          <span className="text-[9px] font-mono-num text-muted">
            {matrixLiveLoaded ? 'LIVE CATALOG' : 'SPEC'}
          </span>
        </button>

        {matrixOpen && (
          <div className="border-t border-rule divide-y divide-rule/60">
            {protocolMatrix.map((row) => {
              const badgeClass =
                row.tier === 'builtin'
                  ? 'border-forest bg-forest-bg text-forest'
                  : row.tier === 'voice'
                    ? 'border-gold bg-paper-alt text-gold'
                    : row.tier === 'encrypted'
                      ? 'border-crimson bg-crimson-bg text-crimson'
                      : 'border-rule bg-paper text-accent-alt';
              const badgeLabel =
                row.tier === 'builtin'
                  ? 'LIVE DSP'
                  : row.tier === 'voice'
                    ? 'VOICE AI'
                    : row.tier === 'encrypted'
                      ? 'ENCRYPTED'
                      : 'IQ / EXT';

              return (
                <div key={row.id} className="px-2.5 py-1.5 space-y-0.5 bg-paper/40">
                  <div className="flex items-center justify-between gap-1.5">
                    <span className="text-[11px] font-semibold text-ink flex items-center gap-1">
                      {row.tier === 'encrypted' && (
                        <ShieldAlert className="w-3 h-3 text-crimson shrink-0" />
                      )}
                      {row.name}
                    </span>
                    <span
                      className={`shrink-0 px-1.5 py-0.5 rounded border text-[8px] font-mono-num font-bold ${badgeClass}`}
                    >
                      {badgeLabel}
                    </span>
                  </div>
                  <div className="text-[10px] text-muted leading-snug">
                    {row.bandwidth ? `[${row.bandwidth}] ` : ''}
                    {row.notes ?? row.category}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>

      {/* Full-Resolution Expandable Satellite Image Lightbox Modal */}
      {lightboxOpen && decodedImage && (
        <div
          data-testid="sstv-image-lightbox"
          onClick={() => setLightboxOpen(false)}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-4 backdrop-blur-sm"
        >
          <div
            onClick={(e) => e.stopPropagation()}
            className="max-w-4xl w-full max-h-[90vh] flex flex-col rounded border border-gold bg-paper shadow-panel overflow-hidden"
          >
            <div className="flex items-center justify-between gap-2 px-3 py-2 border-b border-rule bg-desk">
              <div className="flex items-center gap-2 min-w-0">
                <Satellite className="w-4 h-4 text-gold shrink-0" />
                <span className="text-xs font-bold font-mono-num uppercase text-gold truncate">
                  {decodedImage.mode.replace('_', ' ').toUpperCase()}
                  {decodedImage.sstvModeName ? ` · ${decodedImage.sstvModeName}` : ''}
                  {decodedImage.visCode !== null && decodedImage.visCode !== undefined
                    ? ` (VIS ${decodedImage.visCode})`
                    : ''}
                  {decodedImage.width && decodedImage.height
                    ? ` · ${decodedImage.width}×${decodedImage.height}`
                    : ''}
                </span>
              </div>
              <div className="flex items-center gap-1.5 shrink-0">
                <button
                  type="button"
                  onClick={() =>
                    downloadBase64Image(decodedImage.b64, decodedImage.mime, decodedImage.mode)
                  }
                  className="inline-flex items-center gap-1 px-2 py-1 rounded bg-gold text-[var(--gold-fg)] text-[10px] font-mono-num font-semibold hover:brightness-110"
                >
                  <Download className="w-3 h-3" />
                  Download PNG
                </button>
                <button
                  type="button"
                  onClick={() => setLightboxOpen(false)}
                  className="p-1 rounded border border-rule bg-paper text-muted hover:text-ink"
                  title="Close Lightbox (Esc)"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>
            </div>
            <div className="flex-1 min-h-0 overflow-auto p-3 flex items-center justify-center bg-header-bg">
              <img
                src={`data:${decodedImage.mime};base64,${decodedImage.b64}`}
                alt={decodedImage.caption ?? 'Full-resolution satellite frame'}
                className="max-w-full max-h-[74vh] object-contain rounded-sm"
              />
            </div>
            <div className="px-3 py-1.5 border-t border-rule bg-desk flex flex-wrap items-center justify-between gap-2 text-[10px] font-mono-num text-muted">
              <span>
                [{decodedImage.ts}] {decodedImage.caption ?? 'Decoded Satellite Frame'}
              </span>
              <div className="flex flex-wrap gap-1">
                {formatMetaChips(decodedImage.metadata, { omitFamily: true }).map((chip, idx) => (
                  <span
                    key={`lb-${chip}-${idx}`}
                    className="px-1.5 py-0.5 rounded bg-paper border border-rule text-gc-slate"
                  >
                    {chip}
                  </span>
                ))}
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

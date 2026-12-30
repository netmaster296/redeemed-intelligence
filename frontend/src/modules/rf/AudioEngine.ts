export interface WavRecordingMeta {
  freqHz?: number;
  mode?: string;
  receiverName?: string;
}

export interface WavRecordingResult {
  blob: Blob;
  filename: string;
  durationSec: number;
  sampleRate: number;
  sampleCount: number;
}

export interface AudioEngineStats {
  isRunning: boolean;
  isSuspended: boolean;
  sampleRate: number;
  bufferMs: number;
  underruns: number;
  resyncs: number;
  squelchEnabled: boolean;
  squelchOpen: boolean;
  squelchDbm: number;
  isRecording: boolean;
  recordedSeconds: number;
  volume: number;
  muted: boolean;
}

const TARGET_BUFFER_SEC = 0.12; // 120 ms jitter buffer target
const MIN_LEAD_SEC = 0.015; // 15 ms safety floor before resync
const SOFT_DRIFT_SEC = 0.35; // >350 ms: drop excess frame to drain smoothly
const HARD_DRIFT_SEC = 0.75; // >750 ms: flush scheduled nodes & resync cleanly
const SQUELCH_HYSTERESIS_DB = 1.5;
const SQUELCH_HANG_MS = 160;
const GAIN_RAMP_TC_SEC = 0.012; // 12 ms click-free gain smoothing
const MAX_RECORDING_SAMPLES = 12000 * 60 * 30; // ~30 min @ 12 kHz safety cap

const HOST_IS_LITTLE_ENDIAN = (() => {
  const buf = new ArrayBuffer(2);
  new DataView(buf).setUint16(0, 0x0102, true);
  return new Uint8Array(buf)[0] === 0x02;
})();

function sanitizeSlug(value: string): string {
  return value
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 28);
}

function encodeWavPcm16(chunks: Int16Array[], totalSamples: number, sampleRate: number): Blob {
  const dataBytes = totalSamples * 2;
  const buffer = new ArrayBuffer(44 + dataBytes);
  const view = new DataView(buffer);

  const writeAscii = (offset: number, str: string) => {
    for (let i = 0; i < str.length; i++) {
      view.setUint8(offset + i, str.charCodeAt(i));
    }
  };

  writeAscii(0, 'RIFF');
  view.setUint32(4, 36 + dataBytes, true);
  writeAscii(8, 'WAVE');
  writeAscii(12, 'fmt ');
  view.setUint32(16, 16, true); // PCM fmt chunk length
  view.setUint16(20, 1, true); // AudioFormat = 1 (PCM)
  view.setUint16(22, 1, true); // NumChannels = 1 (Mono)
  view.setUint32(24, sampleRate, true); // SampleRate
  view.setUint32(28, sampleRate * 2, true); // ByteRate = SampleRate * Channels * BytesPerSample
  view.setUint16(32, 2, true); // BlockAlign = Channels * BytesPerSample
  view.setUint16(34, 16, true); // BitsPerSample
  writeAscii(36, 'data');
  view.setUint32(40, dataBytes, true);

  let byteCursor = 44;
  if (HOST_IS_LITTLE_ENDIAN) {
    const out = new Int16Array(buffer, 44, totalSamples);
    let sampleOffset = 0;
    for (const chunk of chunks) {
      out.set(chunk, sampleOffset);
      sampleOffset += chunk.length;
    }
  } else {
    for (const chunk of chunks) {
      for (let i = 0; i < chunk.length; i++) {
        view.setInt16(byteCursor, chunk[i], true);
        byteCursor += 2;
      }
    }
  }

  return new Blob([buffer], { type: 'audio/wav' });
}

export interface PcmTapPacket {
  samples: Int16Array;
  sampleRate: number;
  smeterDbm: number;
  timestampMs: number;
}

export interface PcmCaptureWindow {
  samples: Int16Array;
  sampleRate: number;
  durationSec: number;
}

export function int16ToBase64Le(samples: Int16Array): string {
  const byteLen = samples.length * 2;
  let bytes: Uint8Array;
  if (HOST_IS_LITTLE_ENDIAN) {
    bytes = new Uint8Array(samples.buffer, samples.byteOffset, byteLen);
  } else {
    bytes = new Uint8Array(byteLen);
    const dv = new DataView(bytes.buffer);
    for (let i = 0; i < samples.length; i++) {
      dv.setInt16(i * 2, samples[i], true);
    }
  }
  // Chunked String.fromCharCode avoids call stack overflow on large buffers
  const chunkSize = 0x8000;
  let binary = '';
  for (let i = 0; i < bytes.length; i += chunkSize) {
    const sub = bytes.subarray(i, Math.min(bytes.length, i + chunkSize));
    binary += String.fromCharCode(...sub);
  }
  return btoa(binary);
}

export function base64LeToInt16(b64: string): Int16Array {
  const binary = atob(b64);
  const byteLen = binary.length - (binary.length % 2);
  const bytes = new Uint8Array(byteLen);
  for (let i = 0; i < byteLen; i++) {
    bytes[i] = binary.charCodeAt(i);
  }
  const sampleCount = byteLen / 2;
  if (HOST_IS_LITTLE_ENDIAN) {
    return new Int16Array(bytes.buffer, 0, sampleCount);
  }
  const out = new Int16Array(sampleCount);
  const dv = new DataView(bytes.buffer);
  for (let i = 0; i < sampleCount; i++) {
    out[i] = dv.getInt16(i * 2, true);
  }
  return out;
}

/**
 * Shared zero-overhead PCM tap & 8-second circular rolling buffer connecting
 * SpectrumAnalyzer's live WebSocket audio stream directly to DecoderTranslatorPanel.
 */
class LiveAudioTapBus {
  private readonly maxRingSamples = 96_000; // 8 s @ 12 kHz
  private ring = new Int16Array(this.maxRingSamples);
  private writePos = 0;
  private filled = 0;
  private sampleRate = 12000;
  private lastPacketMs = 0;
  private listeners = new Set<(packet: PcmTapPacket) => void>();

  public publish(samples: Int16Array, sampleRate: number, smeterDbm: number): void {
    const n = samples.length;
    if (n === 0) return;

    if (sampleRate > 0 && sampleRate !== this.sampleRate) {
      this.sampleRate = sampleRate;
      this.writePos = 0;
      this.filled = 0;
    }

    const cap = this.maxRingSamples;
    if (n >= cap) {
      this.ring.set(samples.subarray(n - cap), 0);
      this.writePos = 0;
      this.filled = cap;
    } else {
      const firstPart = Math.min(n, cap - this.writePos);
      this.ring.set(samples.subarray(0, firstPart), this.writePos);
      if (firstPart < n) {
        this.ring.set(samples.subarray(firstPart), 0);
      }
      this.writePos = (this.writePos + n) % cap;
      this.filled = Math.min(cap, this.filled + n);
    }

    const now = performance.now();
    this.lastPacketMs = now;

    if (this.listeners.size > 0) {
      const copy = new Int16Array(n);
      copy.set(samples);
      const packet: PcmTapPacket = {
        samples: copy,
        sampleRate: this.sampleRate,
        smeterDbm,
        timestampMs: now,
      };
      for (const cb of this.listeners) {
        try {
          cb(packet);
        } catch {
          // Isolate subscriber errors from real-time audio path
        }
      }
    }
  }

  public clear(): void {
    this.writePos = 0;
    this.filled = 0;
    this.lastPacketMs = 0;
  }

  public subscribe(listener: (packet: PcmTapPacket) => void): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  public getStatus(): { bufferedSec: number; sampleRate: number; isFresh: boolean } {
    const isFresh = this.lastPacketMs > 0 && performance.now() - this.lastPacketMs < 2500;
    return {
      bufferedSec: this.filled / Math.max(1, this.sampleRate),
      sampleRate: this.sampleRate,
      isFresh,
    };
  }

  public captureRecentWindow(seconds = 4): PcmCaptureWindow | null {
    const want = Math.min(
      this.filled,
      Math.max(1, Math.round(seconds * this.sampleRate)),
    );
    if (want <= 0) return null;
    const out = new Int16Array(want);
    const cap = this.maxRingSamples;
    const start = (this.writePos - want + cap) % cap;
    const firstPart = Math.min(want, cap - start);
    out.set(this.ring.subarray(start, start + firstPart), 0);
    if (firstPart < want) {
      out.set(this.ring.subarray(0, want - firstPart), firstPart);
    }
    return {
      samples: out,
      sampleRate: this.sampleRate,
      durationSec: want / this.sampleRate,
    };
  }
}

export const liveAudioTap = new LiveAudioTapBus();

/**
 * Audition a short 16-bit LE PCM base64 clip cleanly (e.g., DSP decoder test signals).
 */
export async function playPcmBase64Preview(
  audioB64: string,
  sampleRate = 12000,
  volume = 0.45,
): Promise<void> {
  const Ctor =
    window.AudioContext ||
    (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (!Ctor) return;
  const samples = base64LeToInt16(audioB64);
  if (samples.length === 0) return;

  const safeRate = Math.max(8000, Math.min(96000, Math.round(sampleRate || 12000)));
  const ctx = new Ctor();
  try {
    if (ctx.state === 'suspended') {
      await ctx.resume();
    }
    const buf = ctx.createBuffer(1, samples.length, safeRate);
    const ch = buf.getChannelData(0);
    for (let i = 0; i < samples.length; i++) {
      ch[i] = samples[i] / 32768;
    }
    const gain = ctx.createGain();
    gain.gain.value = Math.max(0.05, Math.min(1, volume));
    const src = ctx.createBufferSource();
    src.buffer = buf;
    src.connect(gain);
    gain.connect(ctx.destination);
    src.onended = () => {
      ctx.close().catch(() => {});
    };
    src.start();
  } catch {
    ctx.close().catch(() => {});
  }
}

export class AudioEngine {
  private ctx: AudioContext | null = null;
  private analyserNode: AnalyserNode | null = null;
  private gainNode: GainNode | null = null;
  private activeSources = new Set<AudioBufferSourceNode>();
  private freqBinsBuf: Float32Array<ArrayBuffer> | null = null;
  private fallbackBinsBuf = new Float32Array(128);

  private nextPlayTime = 0;
  private lastSampleRate = 12000;
  private underruns = 0;
  private resyncs = 0;

  private volume = 0.75;
  private muted = false;
  private squelchEnabled = false;
  private squelchDbm = -105;
  private squelchOpen = true;
  private squelchCloseDeadlineMs = 0;

  // Live WAV recording state
  private recording = false;
  private recordedChunks: Int16Array[] = [];
  private recordedSampleCount = 0;
  private recordingSampleRate = 12000;
  private recordingMeta: WavRecordingMeta = {};

  private listeners = new Set<() => void>();
  private lastNotifyMs = 0;
  private disposed = false;

  public subscribe(listener: () => void): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  private emit(force = false): void {
    const now = performance.now();
    if (!force && now - this.lastNotifyMs < 150) return;
    this.lastNotifyMs = now;
    for (const fn of this.listeners) {
      fn();
    }
  }

  private createContextIfNeeded(): AudioContext | null {
    if (this.disposed) return null;
    if (this.ctx) return this.ctx;

    const Ctor =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!Ctor) return null;

    const ctx = new Ctor();
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 2048;
    analyser.smoothingTimeConstant = 0.65;
    analyser.minDecibels = -105;
    analyser.maxDecibels = -15;

    const gain = ctx.createGain();
    gain.gain.value = this.computeEffectiveGain();
    analyser.connect(gain);
    gain.connect(ctx.destination);

    ctx.onstatechange = () => {
      this.emit(true);
    };

    this.ctx = ctx;
    this.analyserNode = analyser;
    this.gainNode = gain;
    this.freqBinsBuf = new Float32Array(new ArrayBuffer(analyser.frequencyBinCount * 4));
    this.nextPlayTime = 0;
    return ctx;
  }

  public async ensureStarted(): Promise<boolean> {
    const ctx = this.createContextIfNeeded();
    if (!ctx) return false;
    if (ctx.state === 'suspended') {
      try {
        await ctx.resume();
      } catch {
        // Browser autoplay policy requires a user gesture
      }
    }
    this.applyGainSmooth();
    this.emit(true);
    return ctx.state === 'running';
  }

  public async resume(): Promise<boolean> {
    return this.ensureStarted();
  }

  private computeEffectiveGain(): number {
    if (this.muted) return 0;
    if (this.squelchEnabled && !this.squelchOpen) return 0;
    // Slight perceptual curve for natural volume feel
    const v = Math.max(0, Math.min(1, this.volume));
    return v * v;
  }

  private applyGainSmooth(): void {
    if (!this.ctx || !this.gainNode) return;
    const target = this.computeEffectiveGain();
    const now = this.ctx.currentTime;
    try {
      this.gainNode.gain.cancelScheduledValues(now);
      this.gainNode.gain.setTargetAtTime(target, now, GAIN_RAMP_TC_SEC);
    } catch {
      this.gainNode.gain.value = target;
    }
  }

  public setVolume(volume: number): void {
    this.volume = Math.max(0, Math.min(1, volume));
    this.applyGainSmooth();
    this.emit(true);
  }

  public setMuted(muted: boolean): void {
    this.muted = muted;
    this.applyGainSmooth();
    this.emit(true);
  }

  public setSquelch(enabled: boolean, thresholdDbm: number): void {
    this.squelchEnabled = enabled;
    this.squelchDbm = thresholdDbm;
    if (!enabled) {
      this.squelchOpen = true;
    }
    this.applyGainSmooth();
    this.emit(true);
  }

  private updateSquelchGate(smeterDbm: number): void {
    if (!this.squelchEnabled) {
      if (!this.squelchOpen) {
        this.squelchOpen = true;
        this.applyGainSmooth();
        this.emit(true);
      }
      return;
    }

    const nowMs = performance.now();
    if (smeterDbm >= this.squelchDbm) {
      this.squelchCloseDeadlineMs = nowMs + SQUELCH_HANG_MS;
      if (!this.squelchOpen) {
        this.squelchOpen = true;
        this.applyGainSmooth();
        this.emit(true);
      }
    } else if (smeterDbm < this.squelchDbm - SQUELCH_HYSTERESIS_DB) {
      if (this.squelchOpen && nowMs >= this.squelchCloseDeadlineMs) {
        this.squelchOpen = false;
        this.applyGainSmooth();
        this.emit(true);
      }
    }
  }

  /**
   * Push an incoming binary Audio frame payload (little-endian int16 mono PCM).
   */
  public pushPcm(
    buffer: ArrayBuffer,
    byteOffset: number,
    byteLength: number,
    sampleRate: number,
    smeterDbm: number,
  ): void {
    if (this.disposed) return;

    const sampleCount = Math.floor(byteLength / 2);
    if (sampleCount <= 0) return;

    const safeRate = Math.max(8000, Math.min(96000, Math.round(sampleRate || 12000)));
    this.lastSampleRate = safeRate;
    this.updateSquelchGate(smeterDbm);

    // Decode little-endian Int16 PCM safely
    let int16View: Int16Array;
    if (HOST_IS_LITTLE_ENDIAN && byteOffset % 2 === 0) {
      int16View = new Int16Array(buffer, byteOffset, sampleCount);
    } else {
      const dv = new DataView(buffer, byteOffset, sampleCount * 2);
      int16View = new Int16Array(sampleCount);
      for (let i = 0; i < sampleCount; i++) {
        int16View[i] = dv.getInt16(i * 2, true);
      }
    }

    // Feed shared zero-overhead live audio tap & rolling ring buffer for DSP decoders
    liveAudioTap.publish(int16View, safeRate, smeterDbm);

    // Record raw PCM regardless of AudioContext mute state (respecting safety cap)
    if (this.recording) {
      if (this.recordedSampleCount === 0) {
        this.recordingSampleRate = safeRate;
      }
      if (this.recordedSampleCount + sampleCount <= MAX_RECORDING_SAMPLES) {
        const copy = new Int16Array(sampleCount);
        copy.set(int16View);
        this.recordedChunks.push(copy);
        this.recordedSampleCount += sampleCount;
      }
    }

    // Lazily create context if not yet created; only schedule if running
    const ctx = this.ctx ?? this.createContextIfNeeded();
    if (!ctx || !this.gainNode || ctx.state !== 'running') {
      this.emit(false);
      return;
    }

    const now = ctx.currentTime;
    const queuedLead = this.nextPlayTime - now;

    // Drift control: prevent infinite latency accumulation
    if (queuedLead > HARD_DRIFT_SEC) {
      this.stopAllSources();
      this.nextPlayTime = now + TARGET_BUFFER_SEC;
      this.resyncs += 1;
    } else if (queuedLead > SOFT_DRIFT_SEC) {
      // Smoothly drop this excess packet so playout drains back toward 120 ms without a click
      this.resyncs += 1;
      this.emit(false);
      return;
    }

    let applyFadeIn = false;
    if (this.nextPlayTime === 0 || this.nextPlayTime < now + MIN_LEAD_SEC) {
      if (this.nextPlayTime !== 0) {
        this.underruns += 1;
      }
      this.nextPlayTime = now + TARGET_BUFFER_SEC;
      applyFadeIn = true;
    }

    const audioBuffer = ctx.createBuffer(1, sampleCount, safeRate);
    const channelData = audioBuffer.getChannelData(0);
    const invScale = 1 / 32768;
    for (let i = 0; i < sampleCount; i++) {
      channelData[i] = int16View[i] * invScale;
    }

    // Apply tiny ~2 ms de-click fade-in when starting or recovering from underrun
    if (applyFadeIn) {
      const rampSamples = Math.min(sampleCount, Math.max(8, Math.floor(safeRate * 0.002)));
      for (let i = 0; i < rampSamples; i++) {
        channelData[i] *= i / rampSamples;
      }
    }

    const source = ctx.createBufferSource();
    source.buffer = audioBuffer;
    source.connect(this.analyserNode ?? this.gainNode);

    this.activeSources.add(source);
    source.onended = () => {
      this.activeSources.delete(source);
      try {
        source.disconnect();
      } catch {
        // Already disconnected
      }
    };

    try {
      source.start(this.nextPlayTime);
      this.nextPlayTime += audioBuffer.duration;
    } catch {
      this.activeSources.delete(source);
      this.nextPlayTime = now + TARGET_BUFFER_SEC;
    }

    this.emit(false);
  }

  private stopAllSources(): void {
    for (const src of this.activeSources) {
      try {
        src.onended = null;
        src.stop();
        src.disconnect();
      } catch {
        // Ignore already-ended nodes
      }
    }
    this.activeSources.clear();
  }

  /**
   * Flush scheduled audio immediately (used on retune, receiver switch, or disconnect).
   */
  public reset(): void {
    this.stopAllSources();
    this.nextPlayTime = 0;
    liveAudioTap.clear();
    this.emit(true);
  }

  public startRecording(meta: WavRecordingMeta = {}): void {
    this.recordedChunks = [];
    this.recordedSampleCount = 0;
    this.recordingSampleRate = this.lastSampleRate || 12000;
    this.recordingMeta = { ...meta };
    this.recording = true;
    this.emit(true);
  }

  public stopRecording(): WavRecordingResult | null {
    if (!this.recording) return null;
    this.recording = false;

    const chunks = this.recordedChunks;
    const total = this.recordedSampleCount;
    const rate = this.recordingSampleRate || 12000;

    this.recordedChunks = [];
    this.recordedSampleCount = 0;
    this.emit(true);

    if (total === 0) return null;

    const blob = encodeWavPcm16(chunks, total, rate);
    const ts = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19) + 'Z';
    const freqPart = this.recordingMeta.freqHz
      ? `${(this.recordingMeta.freqHz / 1000).toFixed(1)}kHz`
      : 'rf';
    const modePart = this.recordingMeta.mode ? sanitizeSlug(this.recordingMeta.mode) : 'pcm';
    const rxPart = this.recordingMeta.receiverName
      ? `-${sanitizeSlug(this.recordingMeta.receiverName)}`
      : '';
    const filename = `redeemed-intel-${freqPart}-${modePart}${rxPart}-${ts}.wav`;

    return {
      blob,
      filename,
      durationSec: total / rate,
      sampleRate: rate,
      sampleCount: total,
    };
  }

  public static downloadWav(result: WavRecordingResult): void {
    const url = URL.createObjectURL(result.blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = result.filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    window.setTimeout(() => URL.revokeObjectURL(url), 5000);
  }

  public getStats(): AudioEngineStats {
    const isRunning = this.ctx?.state === 'running';
    const isSuspended = !this.ctx || this.ctx.state === 'suspended';
    const bufferMs =
      isRunning && this.ctx && this.nextPlayTime > this.ctx.currentTime
        ? Math.round((this.nextPlayTime - this.ctx.currentTime) * 1000)
        : 0;
    return {
      isRunning,
      isSuspended,
      sampleRate: this.lastSampleRate,
      bufferMs,
      underruns: this.underruns,
      resyncs: this.resyncs,
      squelchEnabled: this.squelchEnabled,
      squelchOpen: this.squelchOpen,
      squelchDbm: this.squelchDbm,
      isRecording: this.recording,
      recordedSeconds: this.recording
        ? this.recordedSampleCount / (this.recordingSampleRate || 12000)
        : 0,
      volume: this.volume,
      muted: this.muted,
    };
  }

  public getAnalyser(): AnalyserNode | null {
    return this.analyserNode;
  }

  /**
   * Returns live audio-band STFT power bins (dB) + sampleRate for the PassbandDragBar
   * micro-spectrogram. Uses native Web Audio AnalyserNode when running, and falls back to
   * a lightweight Hann-windowed DFT of liveAudioTap PCM when AudioContext is suspended.
   */
  public getAudioSpectrum(): { binsDb: Float32Array; sampleRate: number } | null {
    if (this.ctx && this.ctx.state === 'running' && this.analyserNode && this.freqBinsBuf) {
      this.analyserNode.getFloatFrequencyData(this.freqBinsBuf);
      return { binsDb: this.freqBinsBuf, sampleRate: this.ctx.sampleRate };
    }

    const tapStatus = liveAudioTap.getStatus();
    if (!tapStatus.isFresh) return null;
    const win = liveAudioTap.captureRecentWindow(0.032);
    if (!win || win.samples.length < 128) return null;

    const N = 256;
    const src = win.samples;
    const start = Math.max(0, src.length - N);
    const len = Math.min(N, src.length);
    const out = this.fallbackBinsBuf; // 128 positive-frequency bins (0 .. sampleRate/2)
    const twoPiOverN = (2 * Math.PI) / len;
    const invNorm = 1 / (32768 * len * 0.5);

    for (let k = 0; k < out.length; k++) {
      let re = 0;
      let im = 0;
      const wStep = twoPiOverN * k;
      for (let n = 0; n < len; n++) {
        const hann = 0.5 * (1 - Math.cos(twoPiOverN * n));
        const x = src[start + n] * hann;
        const ang = wStep * n;
        re += x * Math.cos(ang);
        im -= x * Math.sin(ang);
      }
      const mag = Math.sqrt(re * re + im * im) * invNorm;
      const db = 20 * Math.log10(Math.max(1e-6, mag));
      // Smooth slightly against previous frame
      out[k] = out[k] === 0 ? db : out[k] * 0.55 + db * 0.45;
    }
    return { binsDb: out, sampleRate: win.sampleRate };
  }

  public dispose(): void {
    this.disposed = true;
    this.recording = false;
    this.recordedChunks = [];
    this.recordedSampleCount = 0;
    this.stopAllSources();
    if (this.ctx) {
      this.ctx.onstatechange = null;
      this.ctx.close().catch(() => {});
      this.ctx = null;
      this.analyserNode = null;
      this.gainNode = null;
      this.freqBinsBuf = null;
    }
    this.listeners.clear();
  }
}

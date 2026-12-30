import React, { useEffect } from 'react';
import {
  Compass,
  HelpCircle,
  Keyboard,
  Radio,
  Sliders,
  Waves,
  X,
} from 'lucide-react';
import { useIntelStore } from '../../store/useIntelStore';

const WORKFLOW_STEPS = [
  {
    step: '01',
    title: 'Pin on Map',
    desc: 'Click empty map or right-click anywhere to drop a Target Pin (or click any Aircraft, Ship, Conflict, Satellite, or Intel arc).',
  },
  {
    step: '02',
    title: 'Auto-Connect',
    desc: 'Hit Auto-Connect Near Target/Map. Redeemed Intelligence ranks up to 8 nearby drop-free Web-888 / open-API SDRs and auto-fails over if one is busy.',
  },
  {
    step: '03',
    title: 'Click / Drag Waterfall',
    desc: 'Click signals to tune, drag filter skirts to trim static/interference, or click Snap 5k / Peak Snap to zero-beat broadcast carriers.',
  },
  {
    step: '04',
    title: 'Live Decode',
    desc: 'Toggle LIVE DECODE (AUTO + EN) for real-time Whisper voice speech-to-text, Morse CW, RTTY, ALE, NAVTEX, WEFAX, or SSTV with English translation.',
  },
];

const WATERFALL_GESTURES = [
  { gesture: 'Click spectrum / waterfall', action: 'Tune VFO immediately to clicked frequency' },
  { gesture: 'Shift + Drag horizontally', action: 'Sweep and set symmetric filter bandwidth' },
  { gesture: 'Drag gold left / right skirt edge', action: 'Trim low-cut or high-cut passband filter live' },
  { gesture: 'Drag shaded passband body', action: 'Slide VFO frequency while preserving bandwidth' },
  { gesture: 'Mouse wheel over waterfall', action: 'Zoom spectrum span in / out around tuned VFO' },
  { gesture: 'Drag Audio STFT bar (below controls)', action: 'Fine-tune audio filter at any RF zoom level' },
];

const MODE_GUIDE = [
  {
    mode: 'AM',
    bw: '8 – 12 kHz',
    use: 'Shortwave broadcast news/music (3–26 MHz), WWV/CHU time signals, VHF Airband (108–137 MHz).',
  },
  {
    mode: 'USB',
    bw: '2.4 – 2.7 kHz',
    use: 'Military HFGCS (4724/8992/11175 kHz), HF Air Traffic / VOLMET, Maritime GMDSS, WEFAX, FT8, Ham ≥10 MHz.',
  },
  {
    mode: 'LSB',
    bw: '2.4 – 2.7 kHz',
    use: 'Amateur SSB voice below 10 MHz (160m, 80m, 40m — e.g. 7.150 MHz).',
  },
  {
    mode: 'CW',
    bw: '400 – 600 Hz',
    use: 'Morse code beacons, naval CW (e.g. 4331 kHz), amateur CW & weak-signal DX.',
  },
  {
    mode: 'NBFM',
    bw: '10 – 12 kHz',
    use: 'VHF/UHF FM repeaters (2m/70cm), Marine VHF Ch16, ISS/NOAA satellites — NOT for HF below 28 MHz!',
  },
  {
    mode: 'IQ',
    bw: '10 – 12 kHz',
    use: 'Raw quadrature baseband for wideband digital analysis or external DSP tools.',
  },
];

const SHORTCUTS = [
  { keys: 'M', desc: 'Mute / unmute live radio audio' },
  { keys: '[ / ]  or  ← / →', desc: 'Step tuned frequency ±1 kHz (Shift = ±5 kHz)' },
  { keys: '+ / -', desc: 'Zoom RF waterfall in / out' },
  { keys: 'S', desc: 'Snap VFO to nearest 5 kHz shortwave broadcast channel' },
  { keys: 'L', desc: 'Toggle LIVE DECODE strip on / off' },
  { keys: '?', desc: 'Open / close this Quick Guide & Shortcuts modal' },
  { keys: 'Esc', desc: 'Close active modal or popover' },
];

export const HelpModal: React.FC = () => {
  const open = useIntelStore((s) => s.helpOpen);
  const setOpen = useIntelStore((s) => s.setHelpOpen);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setOpen(false);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, setOpen]);

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm"
      onClick={(e) => {
        if (e.target === e.currentTarget) setOpen(false);
      }}
      data-testid="help-modal"
    >
      <div
        className="flex max-h-[86vh] w-full max-w-[780px] flex-col overflow-hidden rounded-md border shadow-panel"
        style={{ background: 'var(--paper)', borderColor: 'var(--rule)' }}
      >
        {/* Header */}
        <div
          className="flex items-center justify-between border-b px-4 py-3"
          style={{
            background: 'var(--header-bg)',
            borderColor: 'var(--header-accent)',
          }}
        >
          <div className="flex items-center gap-2.5">
            <HelpCircle className="h-4 w-4 text-gold" />
            <div>
              <h2
                className="text-[13.5px] font-bold tracking-wider"
                style={{ color: 'var(--header-accent)' }}
              >
                REDEEMED INTELLIGENCE // OPERATOR QUICK GUIDE &amp; SHORTCUTS
              </h2>
              <p className="text-[11px] text-muted">
                4-step SIGINT workflow, waterfall gestures, demodulation cheat sheet &amp; hotkeys
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => setOpen(false)}
            className="rounded p-1 text-muted transition-colors hover:bg-paper-alt hover:text-ink"
            aria-label="Close Quick Guide"
            data-testid="help-modal-close"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Body */}
        <div className="space-y-4 overflow-y-auto p-4">
          {/* 4-Step Workflow */}
          <section>
            <div className="mb-2 flex items-center gap-1.5 text-[10.5px] font-bold uppercase tracking-wider text-gold">
              <Compass className="h-3.5 w-3.5" />
              4-Step Live SIGINT Workflow
            </div>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4">
              {WORKFLOW_STEPS.map((s) => (
                <div
                  key={s.step}
                  className="rounded border p-2.5"
                  style={{
                    background: 'var(--paper-alt)',
                    borderColor: 'var(--rule)',
                  }}
                >
                  <div className="flex items-center gap-1.5">
                    <span
                      className="rounded px-1.5 py-0.5 text-[10px] font-bold font-mono-num"
                      style={{
                        background: 'var(--gold)',
                        color: 'var(--gold-fg)',
                      }}
                    >
                      {s.step}
                    </span>
                    <span className="text-[11.5px] font-bold text-ink">{s.title}</span>
                  </div>
                  <p className="mt-1.5 text-[10.5px] leading-relaxed text-ink-2">
                    {s.desc}
                  </p>
                </div>
              ))}
            </div>
          </section>

          {/* Waterfall Gestures + Keyboard Shortcuts (2 columns) */}
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            <section
              className="rounded border p-3"
              style={{ background: 'var(--desk)', borderColor: 'var(--rule)' }}
            >
              <div className="mb-2 flex items-center gap-1.5 text-[10.5px] font-bold uppercase tracking-wider text-gold">
                <Waves className="h-3.5 w-3.5" />
                Waterfall &amp; Passband Gestures
              </div>
              <div className="space-y-1.5">
                {WATERFALL_GESTURES.map((g) => (
                  <div
                    key={g.gesture}
                    className="flex flex-col gap-0.5 border-b pb-1.5 last:border-b-0 last:pb-0"
                    style={{ borderColor: 'var(--rule)' }}
                  >
                    <span className="text-[11px] font-semibold text-ink font-mono-num">
                      {g.gesture}
                    </span>
                    <span className="text-[10.5px] text-muted">{g.action}</span>
                  </div>
                ))}
              </div>
            </section>

            <section
              className="rounded border p-3"
              style={{ background: 'var(--desk)', borderColor: 'var(--rule)' }}
            >
              <div className="mb-2 flex items-center gap-1.5 text-[10.5px] font-bold uppercase tracking-wider text-gold">
                <Keyboard className="h-3.5 w-3.5" />
                Keyboard Shortcuts
              </div>
              <div className="space-y-1.5">
                {SHORTCUTS.map((sc) => (
                  <div
                    key={sc.keys}
                    className="flex items-center justify-between gap-2 border-b pb-1.5 last:border-b-0 last:pb-0"
                    style={{ borderColor: 'var(--rule)' }}
                  >
                    <kbd
                      className="shrink-0 rounded border px-1.5 py-0.5 text-[10.5px] font-bold text-gold font-mono-num"
                      style={{
                        background: 'var(--paper-alt)',
                        borderColor: 'var(--rule-hi)',
                      }}
                    >
                      {sc.keys}
                    </kbd>
                    <span className="text-right text-[10.5px] text-ink-2">
                      {sc.desc}
                    </span>
                  </div>
                ))}
              </div>
              <p className="mt-2 text-[10px] text-muted">
                Shortcuts are automatically ignored while typing in search, frequency, or modal inputs.
              </p>
            </section>
          </div>

          {/* Demodulation Mode Cheat Sheet */}
          <section>
            <div className="mb-2 flex items-center gap-1.5 text-[10.5px] font-bold uppercase tracking-wider text-gold">
              <Radio className="h-3.5 w-3.5" />
              Demodulation Mode Cheat Sheet
            </div>
            <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2 lg:grid-cols-3">
              {MODE_GUIDE.map((m) => (
                <div
                  key={m.mode}
                  className="rounded border px-2.5 py-2"
                  style={{
                    background: 'var(--paper-alt)',
                    borderColor: 'var(--rule)',
                  }}
                >
                  <div className="flex items-center justify-between">
                    <span className="text-[11.5px] font-bold text-gold font-mono-num">
                      {m.mode}
                    </span>
                    <span className="rounded bg-desk px-1.5 py-0.5 text-[9.5px] text-gc-slate font-mono-num">
                      {m.bw}
                    </span>
                  </div>
                  <p className="mt-1 text-[10.5px] leading-snug text-ink-2">{m.use}</p>
                </div>
              ))}
            </div>
          </section>

          {/* Footer tip */}
          <div
            className="flex flex-wrap items-center justify-between gap-2 rounded border px-3 py-2 text-[10.5px] text-muted"
            style={{ background: 'var(--desk)', borderColor: 'var(--rule)' }}
          >
            <span className="flex items-center gap-1.5">
              <Sliders className="h-3.5 w-3.5 text-forest" />
              Tip: Drag the horizontal &amp; vertical splitters to resize the waterfall or right-hand Decode transcript dock.
            </span>
            <button
              type="button"
              onClick={() => setOpen(false)}
              className="rounded px-3 py-1 text-[11px] font-bold transition-opacity hover:opacity-90"
              style={{ background: 'var(--gold)', color: 'var(--gold-fg)' }}
            >
              Got It
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};

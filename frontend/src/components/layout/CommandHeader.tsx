import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  Columns2,
  HelpCircle,
  Map as MapIcon,
  PanelRightClose,
  PanelRightOpen,
  Radio,
  Search,
  Waves,
  X,
} from 'lucide-react';
import { useIntelStore } from '../../store/useIntelStore';
import {
  formatFrequency,
  formatReceiverTypeLabel,
  parseFrequencyInput,
  type AppTheme,
  type LayoutMode,
  type Repeater,
  type SdrReceiver,
} from '../../types/rf';

interface QuickJumpItem {
  kind: 'freq' | 'coords' | 'receiver' | 'repeater';
  label: string;
  sublabel: string;
  badge: string;
  freqHz?: number;
  lat?: number;
  lon?: number;
  receiver?: SdrReceiver;
  repeater?: Repeater;
}

function formatUtcClock(date: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${date.getUTCFullYear()}-${pad(date.getUTCMonth() + 1)}-${pad(
    date.getUTCDate(),
  )} ${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())}:${pad(
    date.getUTCSeconds(),
  )} UTC`;
}

function dbmToSUnit(dbm: number): string {
  if (dbm >= -73) {
    const over = Math.round(dbm + 73);
    return over > 0 ? `S9+${over}` : 'S9';
  }
  const s = Math.max(1, Math.min(9, Math.round((dbm + 127) / 6)));
  return `S${s}`;
}

export const CommandHeader: React.FC = () => {
  const health = useIntelStore((s) => s.health);
  const receivers = useIntelStore((s) => s.receivers);
  const repeaters = useIntelStore((s) => s.repeaters);
  const activeStreamReceiver = useIntelStore((s) => s.activeStreamReceiver);
  const streamState = useIntelStore((s) => s.streamState);
  const isSimulated = useIntelStore((s) => s.isSimulated);
  const smeterDbm = useIntelStore((s) => s.smeterDbm);
  const tunedFreqHz = useIntelStore((s) => s.tunedFreqHz);
  const layoutMode = useIntelStore((s) => s.layoutMode);
  const rightDockOpen = useIntelStore((s) => s.rightDockOpen);
  const theme = useIntelStore((s) => s.theme);

  const setLayoutMode = useIntelStore((s) => s.setLayoutMode);
  const setRightDockOpen = useIntelStore((s) => s.setRightDockOpen);
  const setHelpOpen = useIntelStore((s) => s.setHelpOpen);
  const helpOpen = useIntelStore((s) => s.helpOpen);
  const setTheme = useIntelStore((s) => s.setTheme);
  const setTunedFreq = useIntelStore((s) => s.setTunedFreq);
  const tuneToReceiver = useIntelStore((s) => s.tuneToReceiver);
  const selectReceiver = useIntelStore((s) => s.selectReceiver);
  const flyToLocation = useIntelStore((s) => s.flyToLocation);
  const setTargetPin = useIntelStore((s) => s.setTargetPin);

  const [utcNow, setUtcNow] = useState<string>(() => formatUtcClock(new Date()));
  const [query, setQuery] = useState('');
  const [dropdownOpen, setDropdownOpen] = useState(false);
  const searchBoxRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const id = window.setInterval(() => setUtcNow(formatUtcClock(new Date())), 1000);
    return () => window.clearInterval(id);
  }, []);

  useEffect(() => {
    const handleOutside = (e: MouseEvent) => {
      if (searchBoxRef.current && !searchBoxRef.current.contains(e.target as Node)) {
        setDropdownOpen(false);
      }
    };
    document.addEventListener('mousedown', handleOutside);
    return () => document.removeEventListener('mousedown', handleOutside);
  }, []);

  const onlineCount = useMemo(
    () => receivers.filter((r) => r.online).length,
    [receivers],
  );

  const suggestions = useMemo<QuickJumpItem[]>(() => {
    const trimmed = query.trim();
    if (!trimmed) return [];
    const items: QuickJumpItem[] = [];

    // Check coordinate pair "lat, lon"
    const coordMatch = trimmed.match(
      /^(-?\d{1,2}(?:\.\d+)?)\s*[,;\s]\s*(-?\d{1,3}(?:\.\d+)?)$/,
    );
    if (coordMatch) {
      const lat = parseFloat(coordMatch[1]);
      const lon = parseFloat(coordMatch[2]);
      if (lat >= -90 && lat <= 90 && lon >= -180 && lon <= 180) {
        items.push({
          kind: 'coords',
          label: `Drop Target Pin @ ${lat.toFixed(4)}, ${lon.toFixed(4)}`,
          sublabel: 'Fly map & find nearest capable SDR receivers',
          badge: 'GEO',
          lat,
          lon,
        });
      }
    }

    // Check frequency expression
    const parsedHz = parseFrequencyInput(trimmed);
    if (parsedHz !== null && parsedHz >= 3 && parsedHz <= 300_000_000_000) {
      items.push({
        kind: 'freq',
        label: `Tune ${formatFrequency(parsedHz)}`,
        sublabel: `${(parsedHz / 1000).toFixed(2)} kHz · Jump VFO & identify signal`,
        badge: 'FREQ',
        freqHz: parsedHz,
      });
    }

    const q = trimmed.toLowerCase();
    // Match repeaters / beacons
    let repHits = 0;
    for (const rep of repeaters) {
      if (repHits >= 4) break;
      const hay = `${rep.callsign} ${rep.name} ${rep.location ?? ''} ${rep.country ?? ''}`.toLowerCase();
      if (hay.includes(q)) {
        items.push({
          kind: 'repeater',
          label: `${rep.callsign || rep.name}`,
          sublabel: `${formatFrequency(rep.freq_hz)} · ${rep.location ?? rep.country ?? rep.mode ?? 'Transmitter'}`,
          badge: 'TX',
          freqHz: rep.freq_hz,
          lat: rep.lat ?? undefined,
          lon: rep.lon ?? undefined,
          repeater: rep,
        });
        repHits++;
      }
    }

    // Match SDR receivers
    let rxHits = 0;
    for (const rx of receivers) {
      if (rxHits >= 5) break;
      const hay = `${rx.name} ${rx.location ?? ''} ${rx.grid ?? ''} ${rx.type}`.toLowerCase();
      if (hay.includes(q)) {
        const typeLabel = formatReceiverTypeLabel(rx.type);
        items.push({
          kind: 'receiver',
          label: rx.name,
          sublabel: `${rx.location ?? rx.grid ?? rx.url} · ${rx.streamable ? `${typeLabel} LIVE` : typeLabel}`,
          badge: rx.type === 'web888' ? 'WEB-888' : rx.streamable ? 'SDR' : 'WEB',
          receiver: rx,
        });
        rxHits++;
      }
    }

    return items.slice(0, 8);
  }, [query, receivers, repeaters]);

  const executeJump = (item: QuickJumpItem) => {
    if (item.kind === 'freq' && item.freqHz) {
      setTunedFreq(item.freqHz);
    } else if (item.kind === 'coords' && item.lat !== undefined && item.lon !== undefined) {
      flyToLocation(item.lat, item.lon, 6);
      void setTargetPin(item.lat, item.lon);
    } else if (item.kind === 'repeater' && item.repeater) {
      setTunedFreq(item.repeater.freq_hz);
      if (item.repeater.lat !== null && item.repeater.lon !== null) {
        flyToLocation(item.repeater.lat, item.repeater.lon, 7);
        void setTargetPin(item.repeater.lat, item.repeater.lon);
      }
    } else if (item.kind === 'receiver' && item.receiver) {
      selectReceiver(item.receiver);
      if (item.receiver.lat !== null && item.receiver.lon !== null) {
        flyToLocation(item.receiver.lat, item.receiver.lon, 7);
      }
      if (item.receiver.streamable) {
        tuneToReceiver(item.receiver);
      }
    }
    setQuery('');
    setDropdownOpen(false);
  };

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (suggestions.length > 0) {
      executeJump(suggestions[0]);
      return;
    }
    const parsed = parseFrequencyInput(query);
    if (parsed !== null) {
      setTunedFreq(parsed);
      setQuery('');
      setDropdownOpen(false);
    }
  };

  const isBackendHealthy = health?.status === 'ok' || health?.status === 'healthy';

  const layoutButtons: { id: LayoutMode; label: string; icon: React.ReactNode }[] = [
    { id: 'split', label: 'Split', icon: <Columns2 className="h-3.5 w-3.5" /> },
    { id: 'map', label: 'Map', icon: <MapIcon className="h-3.5 w-3.5" /> },
    { id: 'spectrum', label: 'RF', icon: <Waves className="h-3.5 w-3.5" /> },
  ];

  return (
    <header
      className="relative z-40 flex h-[44px] w-full shrink-0 items-center justify-between gap-2 px-3"
      style={{
        background: 'var(--header-bg)',
        color: 'var(--header-fg)',
        borderBottom: '3px double var(--header-accent)',
      }}
    >
      {/* Brand Lockup */}
      <div className="flex shrink-0 items-center gap-2.5">
        <div
          className="flex h-7 w-7 items-center justify-center rounded border"
          style={{
            borderColor: 'var(--header-accent)',
            background: 'color-mix(in srgb, var(--header-accent) 12%, transparent)',
          }}
        >
          <svg
            viewBox="0 0 24 24"
            className="h-4 w-4"
            fill="none"
            stroke="var(--header-accent)"
            strokeWidth="1.9"
          >
            <circle cx="12" cy="12" r="9" strokeOpacity="0.45" />
            <circle cx="12" cy="12" r="5" />
            <circle cx="12" cy="12" r="1.4" fill="var(--header-accent)" />
            <path d="M12 2v3M12 19v3M2 12h3M19 12h3" strokeLinecap="round" />
          </svg>
        </div>
        <div className="flex flex-col leading-none">
          <div className="flex items-baseline gap-1.5">
            <span
              className="text-[14px] font-bold tracking-[0.11em]"
              style={{
                fontFamily: 'var(--serif)',
                fontStyle: 'italic',
                color: 'var(--header-accent)',
              }}
            >
              REDEEMED
            </span>
            <span className="text-[10.5px] font-semibold tracking-[0.16em] opacity-90">
              INTELLIGENCE
            </span>
          </div>
          <span
            className="text-[9.5px] tracking-[0.06em]"
            style={{ color: 'var(--header-tagline)' }}
          >
            SIGINT // Multi-Domain Command
          </span>
        </div>
      </div>

      {/* Quick Frequency / Callsign / Location Jump Bar */}
      <div ref={searchBoxRef} className="relative mx-2 max-w-[340px] flex-1">
        <form onSubmit={handleSubmit} className="relative flex items-center">
          <Search className="pointer-events-none absolute left-2.5 h-3.5 w-3.5 text-muted" />
          <input
            type="text"
            value={query}
            onFocus={() => setDropdownOpen(true)}
            onChange={(e) => {
              setQuery(e.target.value);
              setDropdownOpen(true);
            }}
            placeholder="Jump freq (10M, 4625k), callsign, city, lat,lon..."
            className="w-full rounded border py-1 pl-8 pr-7 text-[11.5px] outline-none transition-colors font-mono-num"
            style={{
              background: 'var(--paper)',
              borderColor: dropdownOpen ? 'var(--header-accent)' : 'var(--rule)',
              color: 'var(--ink)',
            }}
          />
          {query && (
            <button
              type="button"
              onClick={() => setQuery('')}
              className="absolute right-2 text-muted hover:text-ink"
              aria-label="Clear search"
            >
              <X className="h-3 w-3" />
            </button>
          )}
        </form>

        {dropdownOpen && suggestions.length > 0 && (
          <div
            className="absolute left-0 right-0 top-[34px] z-50 overflow-hidden rounded border shadow-panel"
            style={{ background: 'var(--paper)', borderColor: 'var(--rule)' }}
          >
            {suggestions.map((item, idx) => (
              <button
                key={`${item.kind}-${idx}-${item.label}`}
                type="button"
                onClick={() => executeJump(item)}
                className="flex w-full items-center justify-between gap-2 border-b px-2.5 py-1.5 text-left transition-colors last:border-b-0 hover:bg-paper-alt"
                style={{ borderColor: 'var(--rule)' }}
              >
                <div className="min-w-0">
                  <div className="truncate text-[11.5px] font-medium text-ink">
                    {item.label}
                  </div>
                  <div className="truncate text-[10px] text-muted">{item.sublabel}</div>
                </div>
                <span
                  className="shrink-0 rounded px-1.5 py-0.5 text-[9.5px] font-semibold tracking-wider font-mono-num"
                  style={{
                    background:
                      item.badge === 'SDR' || item.badge === 'WEB-888'
                        ? 'var(--forest-bg)'
                        : 'color-mix(in srgb, var(--gold) 18%, transparent)',
                    color:
                      item.badge === 'SDR' || item.badge === 'WEB-888'
                        ? 'var(--forest)'
                        : 'var(--gold)',
                  }}
                >
                  {item.badge}
                </span>
              </button>
            ))}
          </div>
        )}
      </div>

      {/* Live Stream Chip + S-Meter + UTC Clock + Controls */}
      <div className="flex shrink-0 items-center gap-2">
        {/* Active Receiver & S-Meter Status Pill */}
        <div
          className="hidden items-center gap-2 rounded border px-2 py-0.5 text-[11px] xl:flex"
          style={{
            background:
              streamState === 'connected' && !isSimulated
                ? 'var(--forest-bg)'
                : streamState === 'error'
                  ? 'var(--crimson-bg)'
                  : 'var(--paper)',
            borderColor:
              streamState === 'connected' && !isSimulated
                ? 'var(--forest)'
                : streamState === 'connected' && isSimulated
                  ? 'var(--gold)'
                  : streamState === 'error'
                    ? 'var(--crimson)'
                    : 'var(--rule)',
          }}
        >
          <Radio
            className="h-3 w-3 shrink-0"
            style={{
              color:
                streamState === 'connected' && !isSimulated
                  ? 'var(--forest)'
                  : streamState === 'connected' && isSimulated
                    ? 'var(--gold)'
                    : streamState === 'error'
                      ? 'var(--crimson)'
                      : 'var(--muted)',
            }}
          />
          <span
            className="max-w-[140px] truncate font-medium"
            style={{
              color:
                streamState === 'connected' && !isSimulated
                  ? 'var(--forest)'
                  : streamState === 'connected' && isSimulated
                    ? 'var(--gold)'
                    : 'var(--ink-2)',
            }}
          >
            {streamState === 'connected'
              ? isSimulated
                ? 'SIMULATED SYNTH'
                : activeStreamReceiver?.name ?? 'LIVE KIWISDR'
              : streamState === 'connecting'
                ? 'CONNECTING…'
                : streamState === 'error'
                  ? 'STREAM ERR'
                  : formatFrequency(tunedFreqHz)}
          </span>
          {smeterDbm !== null && streamState === 'connected' && (
            <span
              className="border-l pl-1.5 font-semibold font-mono-num"
              style={{
                borderColor: 'var(--rule)',
                color: 'var(--header-accent)',
              }}
            >
              {smeterDbm.toFixed(1)} dBm ({dbmToSUnit(smeterDbm)})
            </span>
          )}
        </div>

        {/* UTC Clock */}
        <div
          className="hidden items-center gap-1.5 rounded border px-2 py-0.5 text-[11px] font-mono-num md:flex"
          style={{
            background: 'var(--paper)',
            borderColor: 'var(--rule)',
            color: 'var(--ink-2)',
          }}
          title="Coordinated Universal Time"
        >
          <span>{utcNow}</span>
        </div>

        {/* Backend Health Dot */}
        <div
          className="flex items-center gap-1.5 rounded border px-2 py-0.5 text-[10.5px] font-mono-num"
          style={{
            background: 'var(--paper)',
            borderColor: 'var(--rule)',
            color: isBackendHealthy ? 'var(--forest)' : 'var(--crimson)',
          }}
          title={
            isBackendHealthy
              ? `Backend Online · ${onlineCount} live SDRs loaded`
              : 'Backend API offline or unreachable on :8000'
          }
        >
          <span
            className={`h-2 w-2 rounded-full ${isBackendHealthy ? 'animate-pulse' : ''}`}
            style={{
              background: isBackendHealthy ? 'var(--forest)' : 'var(--crimson)',
            }}
          />
          <Activity className="hidden h-3 w-3 sm:block" />
          <span className="hidden lg:inline">
            {isBackendHealthy ? `${onlineCount} RX` : 'OFFLINE'}
          </span>
        </div>

        {/* Layout Switcher */}
        <div
          className="flex items-center overflow-hidden rounded border"
          style={{ borderColor: 'var(--rule)', background: 'var(--paper)' }}
          role="group"
          aria-label="Workspace Layout"
        >
          {layoutButtons.map((btn) => {
            const active = layoutMode === btn.id;
            return (
              <button
                key={btn.id}
                type="button"
                onClick={() => setLayoutMode(btn.id)}
                className="flex items-center gap-1 px-2 py-1 text-[10.5px] font-medium transition-colors"
                style={{
                  background: active ? 'var(--header-accent)' : 'transparent',
                  color: active ? 'var(--gold-fg)' : 'var(--ink-2)',
                }}
                title={`${btn.label} View`}
              >
                {btn.icon}
                <span className="hidden sm:inline">{btn.label}</span>
              </button>
            );
          })}
        </div>

        {/* Right Dock Collapse Toggle */}
        <button
          type="button"
          onClick={() => setRightDockOpen(!rightDockOpen)}
          className="flex h-[26px] w-[26px] items-center justify-center rounded border transition-colors hover:border-gold"
          style={{
            background: 'var(--paper)',
            borderColor: 'var(--rule)',
            color: rightDockOpen ? 'var(--header-accent)' : 'var(--muted)',
          }}
          title={rightDockOpen ? 'Collapse Signal Intel Panel' : 'Expand Signal Intel Panel'}
          aria-label="Toggle Signal Intel Panel"
        >
          {rightDockOpen ? (
            <PanelRightClose className="h-3.5 w-3.5" />
          ) : (
            <PanelRightOpen className="h-3.5 w-3.5" />
          )}
        </button>

        {/* Quick Guide & Shortcuts Help Button */}
        <button
          type="button"
          onClick={() => setHelpOpen(!helpOpen)}
          data-testid="help-guide-btn"
          className="flex h-[26px] w-[26px] items-center justify-center rounded border transition-colors hover:border-gold"
          style={{
            background: helpOpen ? 'var(--header-accent)' : 'var(--paper)',
            borderColor: helpOpen ? 'var(--header-accent)' : 'var(--rule)',
            color: helpOpen ? 'var(--gold-fg)' : 'var(--header-accent)',
          }}
          title="Operator Quick Guide & Keyboard Shortcuts (?)"
          aria-label="Open Operator Quick Guide and Shortcuts"
        >
          <HelpCircle className="h-3.5 w-3.5" />
        </button>

        {/* GuerrillaCite Theme Switcher */}
        <select
          className="theme-select"
          value={theme}
          onChange={(e) => setTheme(e.target.value as AppTheme)}
          aria-label="Theme"
          title="Switch UI Theme"
        >
          <option value="dark">GuerrillaCite Dark</option>
          <option value="cyan">Tactical Cyan</option>
          <option value="light">GuerrillaCite Light</option>
        </select>
      </div>
    </header>
  );
};

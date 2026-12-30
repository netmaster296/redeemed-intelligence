import React, { Component, useEffect, useRef, useState } from 'react';
import { postClientTelemetry } from './api/client';
import { CommandHeader } from './components/layout/CommandHeader';
import { DomainBlueprintBanner } from './components/layout/DomainBlueprintBanner';
import { DomainRail } from './components/layout/DomainRail';
import { LayerControl } from './components/map/LayerControl';
import { StreetViewPanel } from './components/map/StreetViewPanel';
import { TacticalMap } from './components/map/TacticalMap';
import { HelpModal } from './components/modals/HelpModal';
import { InterceptLogModal } from './components/modals/InterceptLogModal';
import { SettingsModal } from './components/modals/SettingsModal';
import { FullSpectrumBar, SignalIntelPanel, SpectrumAnalyzer } from './modules/rf';
import { useIntelStore } from './store/useIntelStore';
import type { AppTheme } from './types/rf';

interface ErrorBoundaryState {
  hasError: boolean;
  message: string;
}

class PanelErrorBoundary extends Component<
  { name: string; children: React.ReactNode },
  ErrorBoundaryState
> {
  constructor(props: { name: string; children: React.ReactNode }) {
    super(props);
    this.state = { hasError: false, message: '' };
  }

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { hasError: true, message: error.message || 'Render error' };
  }

  render() {
    if (this.state.hasError) {
      return (
        <div
          className="flex h-full w-full flex-col items-center justify-center gap-2 p-4 text-center text-[12px]"
          style={{ background: 'var(--paper)', color: 'var(--crimson)' }}
        >
          <div className="font-bold">{this.props.name} encountered an error</div>
          <div className="text-[11px] text-muted font-mono-num">{this.state.message}</div>
          <button
            type="button"
            onClick={() => this.setState({ hasError: false, message: '' })}
            className="rounded border px-2.5 py-1 text-[11px] font-semibold text-ink"
            style={{ borderColor: 'var(--rule)' }}
          >
            Retry Module
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}

export function App() {
  const layoutMode = useIntelStore((s) => s.layoutMode);
  const rightDockOpen = useIntelStore((s) => s.rightDockOpen);
  const setTheme = useIntelStore((s) => s.setTheme);
  const bootstrapAll = useIntelStore((s) => s.bootstrapAll);
  const refreshHealth = useIntelStore((s) => s.refreshHealth);

  // Resizable bottom dock percentage in Split View (default 42%)
  const [bottomPct, setBottomPct] = useState<number>(42);
  const [dragging, setDragging] = useState(false);
  const centerColumnRef = useRef<HTMLDivElement>(null);

  // Resizable right Signal Intel / Decode dock width (default 380px, clamped 320..760px, persisted)
  const [rightDockWidth, setRightDockWidth] = useState<number>(() => {
    try {
      const raw = window.localStorage.getItem('ri_right_dock_w');
      const parsed = raw ? parseInt(raw, 10) : NaN;
      if (Number.isFinite(parsed)) {
        return Math.max(320, Math.min(760, parsed));
      }
    } catch {
      // ignore storage read failure
    }
    return 380;
  });
  const [draggingRight, setDraggingRight] = useState(false);
  const rightDockWidthRef = useRef<number>(rightDockWidth);
  rightDockWidthRef.current = rightDockWidth;

  // Initialize persisted theme (GuerrillaCite Dark default) & bootstrap backend feeds
  useEffect(() => {
    try {
      const saved = window.localStorage.getItem('ri_theme');
      if (saved === 'dark' || saved === 'cyan' || saved === 'light') {
        setTheme(saved as AppTheme);
      } else {
        setTheme('dark');
      }
    } catch {
      setTheme('dark');
    }

    void bootstrapAll();
    const healthTimer = window.setInterval(() => {
      void refreshHealth();
    }, 30_000);
    return () => window.clearInterval(healthTimer);
  }, [bootstrapAll, refreshHealth, setTheme]);

  // Lightweight live session telemetry heartbeat (every 2s when visible,
  // only posting on state change or every 6s while actively connected)
  useEffect(() => {
    let lastSerialized = '';
    let lastSentAt = 0;

    const sendHeartbeat = () => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') {
        return;
      }
      const s = useIntelStore.getState();
      if (s.health?.status === 'offline') {
        return;
      }
      const rx = s.activeStreamReceiver;
      const enabledLayers = Object.entries(s.layers)
        .filter(([, cfg]) => cfg.visible)
        .map(([id]) => id);
      const payload = {
        receiver: rx
          ? {
              id: rx.id,
              name: rx.name,
              url: rx.url,
              location: rx.location ?? null,
              lat: rx.lat,
              lon: rx.lon,
              type: rx.type,
              freq_min_hz: rx.freq_min_hz,
              freq_max_hz: rx.freq_max_hz,
            }
          : null,
        stream_state: s.streamState,
        stream_driver: s.streamDriver,
        is_simulated: s.isSimulated,
        stream_error: s.streamError,
        tuned_freq_hz: s.tunedFreqHz,
        demod_mode: s.demodMode,
        passband: s.passband,
        smeter_dbm:
          s.smeterDbm !== null ? Math.round(s.smeterDbm * 10) / 10 : null,
        active_domain: s.activeDomain,
        layout_mode: s.layoutMode,
        map_center: s.mapCenter,
        enabled_layers: enabledLayers,
        target_pin: s.targetPin,
        matched_count: s.matchedReceivers.length,
      };
      const serialized = JSON.stringify(payload);
      const now = Date.now();
      const changed = serialized !== lastSerialized;
      const connectedKeepalive =
        s.streamState === 'connected' && now - lastSentAt >= 6_000;
      if (changed || connectedKeepalive) {
        lastSerialized = serialized;
        lastSentAt = now;
        postClientTelemetry(payload);
      }
    };

    const timer = window.setInterval(sendHeartbeat, 2_000);
    return () => window.clearInterval(timer);
  }, []);

  // Global Help (?) & Escape modal shortcuts (strictly ignored when typing in inputs)
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      const tag = target?.tagName?.toLowerCase();
      const inEditable =
        tag === 'input' ||
        tag === 'textarea' ||
        tag === 'select' ||
        Boolean(target?.isContentEditable);

      if (e.key === 'Escape') {
        const st = useIntelStore.getState();
        if (st.helpOpen) {
          st.setHelpOpen(false);
        } else if (st.settingsOpen) {
          st.setSettingsOpen(false);
        } else if (st.interceptLogOpen) {
          st.setInterceptLogOpen(false);
        } else if (st.streetViewPickMode) {
          st.setStreetViewPickMode(false);
        } else if (st.streetViewTarget) {
          st.closeStreetView();
        }
        return;
      }

      if (inEditable || e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === '?') {
        e.preventDefault();
        const st = useIntelStore.getState();
        st.setHelpOpen(!st.helpOpen);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);

  // Smooth drag-resize handler for Split View horizontal divider
  useEffect(() => {
    if (!dragging) return;
    const onMove = (e: MouseEvent) => {
      const rect = centerColumnRef.current?.getBoundingClientRect();
      if (!rect || rect.height <= 0) return;
      const fromBottom = rect.bottom - e.clientY;
      const pct = (fromBottom / rect.height) * 100;
      setBottomPct(Math.max(24, Math.min(76, pct)));
    };
    const onUp = () => setDragging(false);
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
    document.body.style.cursor = 'row-resize';
    return () => {
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
      document.body.style.cursor = '';
    };
  }, [dragging]);

  // Smooth drag-resize handler for Right Signal Intel / Decode dock vertical splitter
  useEffect(() => {
    if (!draggingRight) return;
    const onMove = (e: MouseEvent) => {
      const maxAllowed = Math.max(320, Math.min(760, window.innerWidth - 360));
      const next = Math.round(
        Math.max(320, Math.min(maxAllowed, window.innerWidth - e.clientX)),
      );
      rightDockWidthRef.current = next;
      setRightDockWidth(next);
    };
    const onUp = () => {
      setDraggingRight(false);
      try {
        window.localStorage.setItem('ri_right_dock_w', String(rightDockWidthRef.current));
      } catch {
        // ignore storage write failure
      }
    };
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
    document.body.style.cursor = 'col-resize';
    return () => {
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
      document.body.style.cursor = '';
    };
  }, [draggingRight]);

  const showMap = layoutMode === 'split' || layoutMode === 'map';
  const showSpectrum = layoutMode === 'split' || layoutMode === 'spectrum';

  return (
    <div
      className="flex h-screen w-screen flex-col overflow-hidden"
      style={{ background: 'var(--desk)', color: 'var(--ink)' }}
    >
      {/* Top Command Header (44px) */}
      <CommandHeader />

      {/* Main Command Workspace */}
      <div className="flex min-h-0 flex-1 overflow-hidden">
        {/* Left Slim Domain Rail (52px) */}
        <DomainRail />

        {/* Center Multi-Map + Resizable Bottom RF Spectrum Column */}
        <div
          ref={centerColumnRef}
          className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden"
        >
          {/* Multi-Map Tactical Canvas */}
          {showMap && (
            <div
              className="relative min-h-0 w-full overflow-hidden"
              style={{
                height: layoutMode === 'map' ? '100%' : `${100 - bottomPct}%`,
              }}
            >
              <TacticalMap />
              <LayerControl />
              <StreetViewPanel />
              <DomainBlueprintBanner />
            </div>
          )}

          {/* Draggable Horizontal Resize Handle */}
          {layoutMode === 'split' && (
            <div
              role="separator"
              aria-orientation="horizontal"
              aria-label="Resize map and spectrum panels"
              onMouseDown={() => setDragging(true)}
              className="group relative z-20 flex h-[6px] w-full shrink-0 cursor-row-resize items-center justify-center border-y transition-colors"
              style={{
                background: dragging ? 'var(--gold)' : 'var(--header-bg)',
                borderColor: dragging ? 'var(--gold)' : 'var(--rule)',
              }}
            >
              <span
                className="h-[2px] w-12 rounded-full transition-colors group-hover:bg-gold"
                style={{
                  background: dragging ? 'var(--gold-fg)' : 'var(--rule-hi)',
                }}
              />
            </div>
          )}

          {/* Bottom RF Spectrum Dock */}
          {showSpectrum && (
            <div
              className="flex min-h-0 w-full flex-col overflow-hidden"
              style={{
                height: layoutMode === 'spectrum' ? '100%' : `${bottomPct}%`,
                background: 'var(--paper)',
              }}
            >
              <PanelErrorBoundary name="Full Spectrum Bar">
                <FullSpectrumBar />
              </PanelErrorBoundary>
              <div className="min-h-0 flex-1 overflow-hidden">
                <PanelErrorBoundary name="Spectrum Analyzer">
                  <SpectrumAnalyzer />
                </PanelErrorBoundary>
              </div>
            </div>
          )}
        </div>

        {/* Right Signal Intelligence & Decoder Dock (resizable 320..760px, collapsible) */}
        {rightDockOpen && (
          <>
            <div
              role="separator"
              aria-orientation="vertical"
              aria-label="Resize Signal Intel and Decoder dock"
              data-testid="right-dock-resizer"
              title="Drag to resize right dock (double-click to reset to 380px)"
              onMouseDown={(e) => {
                e.preventDefault();
                setDraggingRight(true);
              }}
              onDoubleClick={() => {
                setRightDockWidth(380);
                try {
                  window.localStorage.setItem('ri_right_dock_w', '380');
                } catch {
                  // ignore storage failure
                }
              }}
              className="group relative z-20 flex h-full w-[6px] shrink-0 cursor-col-resize items-center justify-center border-l transition-colors"
              style={{
                background: draggingRight ? 'var(--gold)' : 'var(--header-bg)',
                borderColor: draggingRight ? 'var(--gold)' : 'var(--rule)',
              }}
            >
              <span
                className="h-12 w-[2px] rounded-full transition-colors group-hover:bg-gold"
                style={{
                  background: draggingRight ? 'var(--gold-fg)' : 'var(--rule-hi)',
                }}
              />
            </div>

            <aside
              data-testid="right-dock"
              className="flex h-full shrink-0 flex-col overflow-hidden border-l"
              style={{
                width: `${rightDockWidth}px`,
                background: 'var(--paper)',
                borderColor: 'var(--rule)',
              }}
            >
              <PanelErrorBoundary name="Signal Intel Panel">
                <SignalIntelPanel />
              </PanelErrorBoundary>
            </aside>
          </>
        )}
      </div>

      {/* Modals */}
      <SettingsModal />
      <InterceptLogModal />
      <HelpModal />
    </div>
  );
}

export default App;

import React, { useMemo, useState } from 'react';
import {
  Box,
  ChevronDown,
  ChevronUp,
  Compass,
  Eye,
  EyeOff,
  Filter,
  Layers,
  Loader2,
  Lock,
  Map as MapIcon,
  RotateCcw,
  X,
} from 'lucide-react';
import { useIntelStore } from '../../store/useIntelStore';
import type { BaseMapStyle, MapLayerId, MapPresetId } from '../../types/rf';
import { receiverMatchesBand } from './geoUtils';

const BASE_MAPS: { id: BaseMapStyle; label: string }[] = [
  { id: 'dark', label: 'Dark Tactical' },
  { id: 'satellite', label: 'Satellite' },
  { id: 'topo', label: 'Topographic' },
  { id: 'light', label: 'Light Street' },
];

const MAP_PRESETS: { id: MapPresetId; label: string; title: string }[] = [
  {
    id: 'rf',
    label: 'RF Global',
    title: 'Receivers, SatNOGS, Repeaters, Solar Terminator & Propagation Rings',
  },
  {
    id: 'military',
    label: 'Military Ops',
    title: 'Military ADS-B, Conflict Events, Military Sats, Public Intel, Terminator & Receivers',
  },
  {
    id: 'maritime',
    label: 'Maritime & Cables',
    title: 'Live AIS Vessels, Submarine Cables, Repeaters, Receivers & Terminator',
  },
  {
    id: 'space',
    label: 'Space & Intel',
    title: 'Orbital Satellites, SatNOGS Ground Stations, Public Intel & Terminator',
  },
];

export const LayerControl: React.FC = () => {
  const baseMap = useIntelStore((s) => s.baseMap);
  const setBaseMap = useIntelStore((s) => s.setBaseMap);
  const layers = useIntelStore((s) => s.layers);
  const toggleLayer = useIntelStore((s) => s.toggleLayer);
  const setLayerOpacity = useIntelStore((s) => s.setLayerOpacity);
  const activeMapPreset = useIntelStore((s) => s.activeMapPreset);
  const applyMapPreset = useIntelStore((s) => s.applyMapPreset);
  const clearExtraLayers = useIntelStore((s) => s.clearExtraLayers);
  const terrainExaggeration = useIntelStore((s) => s.terrainExaggeration);
  const setTerrainExaggeration = useIntelStore((s) => s.setTerrainExaggeration);

  const health = useIntelStore((s) => s.health);
  const receivers = useIntelStore((s) => s.receivers);
  const satnogsStations = useIntelStore((s) => s.satnogsStations);
  const repeaters = useIntelStore((s) => s.repeaters);
  const bandFilter = useIntelStore((s) => s.bandFilter);
  const setBandFilter = useIntelStore((s) => s.setBandFilter);
  const targetPin = useIntelStore((s) => s.targetPin);
  const activeStreamReceiver = useIntelStore((s) => s.activeStreamReceiver);
  const matchedReceivers = useIntelStore((s) => s.matchedReceivers);

  const aircraftGeo = useIntelStore((s) => s.aircraftGeo);
  const vesselsGeo = useIntelStore((s) => s.vesselsGeo);
  const eventsGeo = useIntelStore((s) => s.eventsGeo);
  const satellitesGeo = useIntelStore((s) => s.satellitesGeo);
  const cablesGeo = useIntelStore((s) => s.cablesGeo);
  const intelPointsGeo = useIntelStore((s) => s.intelPointsGeo);
  const osintLoading = useIntelStore((s) => s.osintLoading);

  const [expanded, setExpanded] = useState(true);

  const osintMounted = Boolean(health?.routers?.osint_http);
  const intelMounted = Boolean(health?.routers?.intel_http);

  const visibleReceiversCount = useMemo(() => {
    return receivers.filter(
      (r) =>
        r.lat !== null &&
        r.lon !== null &&
        receiverMatchesBand(r.freq_min_hz, r.freq_max_hz, bandFilter),
    ).length;
  }, [receivers, bandFilter]);

  const onlineReceiversCount = useMemo(() => {
    return receivers.filter(
      (r) =>
        r.online &&
        r.lat !== null &&
        r.lon !== null &&
        receiverMatchesBand(r.freq_min_hz, r.freq_max_hz, bandFilter),
    ).length;
  }, [receivers, bandFilter]);

  const activeLayerCount = Object.values(layers).filter((l) => l.visible).length;

  const scene3dItems: {
    id: MapLayerId;
    label: string;
    color: string;
    badge: string;
    hasOpacity: boolean;
  }[] = [
    {
      id: 'terrain3d',
      label: '3D Terrain Elevation',
      color: '#5dc98a',
      badge: `${terrainExaggeration.toFixed(1)}× DEM`,
      hasOpacity: false,
    },
    {
      id: 'buildings3d',
      label: '3D Buildings & Runways',
      color: '#f2be42',
      badge: 'Z≥10.5',
      hasOpacity: true,
    },
    {
      id: 'models3d',
      label: '3D Aircraft & Ships',
      color: '#7dd3fc',
      badge: '3D GL',
      hasOpacity: false,
    },
  ];

  const rfLayerItems: {
    id: MapLayerId;
    label: string;
    color: string;
    shape: 'circle' | 'diamond' | 'line' | 'ring';
    countLabel: string;
  }[] = [
    {
      id: 'receivers',
      label: 'Global SDR Receivers',
      color: 'var(--forest)',
      shape: 'circle',
      countLabel: `${onlineReceiversCount}/${visibleReceiversCount}`,
    },
    {
      id: 'satnogs',
      label: 'SatNOGS Ground Stations',
      color: 'var(--satnogs)',
      shape: 'circle',
      countLabel: String(satnogsStations.length),
    },
    {
      id: 'repeaters',
      label: 'Repeaters & Transmitters',
      color: 'var(--gold)',
      shape: 'diamond',
      countLabel: String(repeaters.filter((r) => r.lat !== null && r.lon !== null).length),
    },
    {
      id: 'terminator',
      label: 'Day/Night Solar Terminator',
      color: 'var(--brass)',
      shape: 'line',
      countLabel: 'LIVE',
    },
    {
      id: 'propagation',
      label: 'RF Propagation & Rings',
      color: 'var(--accent-alt)',
      shape: 'ring',
      countLabel: targetPin
        ? `${Math.min(5, matchedReceivers.length)} ARC`
        : activeStreamReceiver
          ? 'RX'
          : 'IDLE',
    },
  ];

  const multiDomainItems: {
    id: MapLayerId;
    label: string;
    feedTag: string;
    color: string;
    mounted: boolean;
    count: number;
  }[] = [
    {
      id: 'aircraft',
      label: 'ADS-B Aircraft (Mil/Civil)',
      feedTag: 'adsb.lol',
      color: '#f06e67',
      mounted: osintMounted,
      count: aircraftGeo.features.length,
    },
    {
      id: 'vessels',
      label: 'AIS Maritime Ships',
      feedTag: 'Digitraffic',
      color: '#38bdf8',
      mounted: osintMounted,
      count: vesselsGeo.features.length,
    },
    {
      id: 'satellites',
      label: 'Orbital Satellites (SGP4)',
      feedTag: 'CelesTrak',
      color: '#c084fc',
      mounted: osintMounted,
      count: satellitesGeo.features.length,
    },
    {
      id: 'events',
      label: 'Conflict / Thermal / Seismic',
      feedTag: 'GDELT · EONET',
      color: '#fb923c',
      mounted: osintMounted,
      count: eventsGeo.features.length,
    },
    {
      id: 'cables',
      label: 'Submarine Fiber Cables',
      feedTag: 'TeleGeography',
      color: '#2dd4bf',
      mounted: osintMounted,
      count: cablesGeo.features.length,
    },
    {
      id: 'intel',
      label: 'Public Intel & Origin Arcs',
      feedTag: 'FedReg · CISA',
      color: '#f2be42',
      mounted: intelMounted,
      count: intelPointsGeo.features.length,
    },
  ];

  return (
    <div
      className="pointer-events-auto absolute left-2.5 top-2.5 z-20 flex max-h-[calc(100%-20px)] w-[248px] flex-col"
      data-testid="layer-control"
    >
      <div
        className="flex min-h-0 flex-1 flex-col overflow-hidden rounded-md border shadow-panel backdrop-blur-md"
        style={{
          background: 'color-mix(in srgb, var(--paper) 93%, transparent)',
          borderColor: 'var(--rule)',
        }}
      >
        {/* Header Bar */}
        <button
          type="button"
          onClick={() => setExpanded((v) => !v)}
          data-testid="layer-control-toggle"
          className="flex w-full shrink-0 items-center justify-between px-2.5 py-1.5 text-left transition-colors hover:bg-paper-alt"
        >
          <div className="flex items-center gap-1.5">
            <Layers className="h-3.5 w-3.5 text-gold" />
            <span className="text-[10.5px] font-bold uppercase tracking-wider text-ink">
              Map &amp; Overlay Stack
            </span>
          </div>
          <div className="flex items-center gap-1.5">
            <span className="rounded bg-paper-alt px-1.5 py-0.5 text-[9.5px] font-semibold text-gold font-mono-num">
              {activeLayerCount} ON
            </span>
            {expanded ? (
              <ChevronUp className="h-3.5 w-3.5 text-muted" />
            ) : (
              <ChevronDown className="h-3.5 w-3.5 text-muted" />
            )}
          </div>
        </button>

        {expanded && (
          <div
            className="min-h-0 flex-1 space-y-2 overflow-y-auto border-t p-2"
            style={{ borderColor: 'var(--rule)' }}
          >
            {/* Operational Map Preset Strip */}
            <div data-testid="map-preset-strip">
              <div className="mb-1 flex items-center justify-between">
                <span className="flex items-center gap-1 text-[9px] font-bold uppercase tracking-wider text-muted">
                  <Compass className="h-2.5 w-2.5 text-gold" />
                  Operational Presets
                </span>
                <button
                  type="button"
                  onClick={clearExtraLayers}
                  data-testid="clear-extra-layers-btn"
                  title="Disable extra overlays (keep core SDR receivers, terminator & rings)"
                  className="inline-flex items-center gap-0.5 rounded border px-1.5 py-0.5 text-[9px] font-semibold text-muted transition-colors hover:border-gold hover:text-gold"
                  style={{ borderColor: 'var(--rule)', background: 'var(--desk)' }}
                >
                  <RotateCcw className="h-2.5 w-2.5" />
                  Clear Extra
                </button>
              </div>
              <div className="grid grid-cols-2 gap-1">
                {MAP_PRESETS.map((preset) => {
                  const active = activeMapPreset === preset.id;
                  return (
                    <button
                      key={preset.id}
                      type="button"
                      data-testid={`map-preset-${preset.id}`}
                      title={preset.title}
                      onClick={() => applyMapPreset(preset.id)}
                      className="truncate rounded border px-1.5 py-1 text-[10px] font-semibold transition-colors"
                      style={{
                        background: active
                          ? 'color-mix(in srgb, var(--gold) 20%, var(--paper-alt))'
                          : 'var(--paper-alt)',
                        borderColor: active ? 'var(--gold)' : 'var(--rule)',
                        color: active ? 'var(--gold)' : 'var(--ink-2)',
                      }}
                    >
                      {preset.label}
                    </button>
                  );
                })}
              </div>
            </div>

            {/* Base Map Switcher */}
            <div>
              <div className="mb-1 flex items-center gap-1 text-[9px] font-bold uppercase tracking-wider text-muted">
                <MapIcon className="h-2.5 w-2.5" />
                Base Map Layer
              </div>
              <div className="grid grid-cols-2 gap-1">
                {BASE_MAPS.map((bm) => {
                  const active = baseMap === bm.id;
                  return (
                    <button
                      key={bm.id}
                      type="button"
                      onClick={() => setBaseMap(bm.id)}
                      className="rounded border px-2 py-1 text-[10.5px] font-semibold transition-colors"
                      style={{
                        background: active ? 'var(--gold)' : 'var(--paper-alt)',
                        borderColor: active ? 'var(--gold)' : 'var(--rule)',
                        color: active ? 'var(--gold-fg)' : 'var(--ink-2)',
                      }}
                    >
                      {bm.label}
                    </button>
                  );
                })}
              </div>
            </div>

            {/* Active Band Filter Pill if set */}
            {bandFilter && (
              <div
                className="flex items-center justify-between rounded border px-2 py-1 text-[10.5px]"
                style={{
                  background: 'color-mix(in srgb, var(--gold) 14%, transparent)',
                  borderColor: 'var(--gold)',
                  color: 'var(--gold)',
                }}
              >
                <span className="flex items-center gap-1 font-semibold font-mono-num">
                  <Filter className="h-3 w-3" />
                  Band Filter: {bandFilter}
                </span>
                <button
                  type="button"
                  onClick={() => setBandFilter(null)}
                  className="rounded p-0.5 hover:bg-black/20"
                  title="Clear band filter"
                >
                  <X className="h-3 w-3" />
                </button>
              </div>
            )}

            {/* 3D Terrain, Extruded Buildings, Runways & WebGL Models */}
            <div
              className="space-y-1 border-t pt-2"
              style={{ borderColor: 'var(--rule)' }}
              data-testid="layer-3d-section"
            >
              <div className="flex items-center justify-between text-[9.5px] font-bold uppercase tracking-wider text-muted">
                <span className="flex items-center gap-1">
                  <Box className="h-2.5 w-2.5 text-gold" />
                  3D Scene &amp; Models
                </span>
                {layers.terrain3d.visible && (
                  <button
                    type="button"
                    onClick={() =>
                      setTerrainExaggeration(
                        terrainExaggeration >= 2.2
                          ? 1.0
                          : Math.round((terrainExaggeration + 0.5) * 10) / 10,
                      )
                    }
                    title="Cycle 3D terrain relief exaggeration (1.0× / 1.5× / 2.0× / 2.5×)"
                    className="rounded border px-1 py-0 text-[8.5px] font-mono-num text-gold hover:border-gold"
                    style={{ borderColor: 'var(--rule)', background: 'var(--desk)' }}
                  >
                    Relief {terrainExaggeration.toFixed(1)}×
                  </button>
                )}
              </div>

              {scene3dItems.map((item) => {
                const state = layers[item.id];
                return (
                  <div
                    key={item.id}
                    className="rounded border px-2 py-1"
                    style={{
                      background: 'var(--paper-alt)',
                      borderColor: state.visible ? 'var(--rule-hi)' : 'var(--rule)',
                      opacity: state.visible ? 1 : 0.65,
                    }}
                  >
                    <div className="flex items-center justify-between gap-1.5">
                      <label className="flex min-w-0 cursor-pointer items-center gap-1.5">
                        <input
                          type="checkbox"
                          data-testid={`layer-toggle-${item.id}`}
                          checked={state.visible}
                          onChange={() => toggleLayer(item.id)}
                          className="h-3 w-3 cursor-pointer accent-[#f2be42]"
                        />
                        <span
                          className="inline-block h-2 w-2 shrink-0 rounded-sm"
                          style={{ background: item.color }}
                        />
                        <span className="truncate text-[10.5px] font-medium text-ink">
                          {item.label}
                        </span>
                      </label>
                      <span className="shrink-0 rounded bg-desk px-1.5 py-0.5 text-[9px] font-semibold text-gc-slate font-mono-num">
                        {item.badge}
                      </span>
                    </div>

                    {state.visible && item.hasOpacity && (
                      <div className="mt-1 flex items-center gap-2 pl-4">
                        <span className="text-[9px] text-muted">Opacity</span>
                        <input
                          type="range"
                          min={0.2}
                          max={1}
                          step={0.05}
                          value={state.opacity}
                          onChange={(e) =>
                            setLayerOpacity(item.id, parseFloat(e.target.value))
                          }
                          className="ri-slider flex-1"
                        />
                        <span className="w-7 text-right text-[9px] text-muted font-mono-num">
                          {Math.round(state.opacity * 100)}%
                        </span>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>

            {/* Active RF & Geo Overlays */}
            <div className="space-y-1.5">
              <div className="text-[9.5px] font-bold uppercase tracking-wider text-muted">
                RF &amp; Geospatial Overlays
              </div>

              {rfLayerItems.map((item) => {
                const state = layers[item.id];
                return (
                  <div
                    key={item.id}
                    className="rounded border px-2 py-1.5"
                    style={{
                      background: 'var(--paper-alt)',
                      borderColor: state.visible ? 'var(--rule-hi)' : 'var(--rule)',
                      opacity: state.visible ? 1 : 0.65,
                    }}
                  >
                    <div className="flex items-center justify-between gap-1.5">
                      <label className="flex min-w-0 cursor-pointer items-center gap-1.5">
                        <input
                          type="checkbox"
                          checked={state.visible}
                          onChange={() => toggleLayer(item.id)}
                          className="h-3 w-3 cursor-pointer accent-[#f2be42]"
                        />
                        {item.shape === 'diamond' ? (
                          <span
                            className="inline-block h-2 w-2 shrink-0 rotate-45"
                            style={{ background: item.color }}
                          />
                        ) : item.shape === 'ring' ? (
                          <span
                            className="inline-block h-2.5 w-2.5 shrink-0 rounded-full border-2"
                            style={{ borderColor: item.color }}
                          />
                        ) : item.shape === 'line' ? (
                          <span
                            className="inline-block h-0.5 w-3 shrink-0"
                            style={{ background: item.color }}
                          />
                        ) : (
                          <span
                            className="inline-block h-2 w-2 shrink-0 rounded-full"
                            style={{ background: item.color }}
                          />
                        )}
                        <span className="truncate text-[11px] font-medium text-ink">
                          {item.label}
                        </span>
                      </label>

                      <div className="flex shrink-0 items-center gap-1">
                        <span className="rounded bg-desk px-1.5 py-0.5 text-[9.5px] font-semibold text-gc-slate font-mono-num">
                          {item.countLabel}
                        </span>
                        <button
                          type="button"
                          onClick={() => toggleLayer(item.id)}
                          className="text-muted hover:text-gold"
                          aria-label={`Toggle ${item.label}`}
                        >
                          {state.visible ? (
                            <Eye className="h-3 w-3" />
                          ) : (
                            <EyeOff className="h-3 w-3" />
                          )}
                        </button>
                      </div>
                    </div>

                    {state.visible && (
                      <div className="mt-1.5 flex items-center gap-2 pl-4">
                        <span className="text-[9.5px] text-muted">Opacity</span>
                        <input
                          type="range"
                          min={0.1}
                          max={1}
                          step={0.05}
                          value={state.opacity}
                          onChange={(e) =>
                            setLayerOpacity(item.id, parseFloat(e.target.value))
                          }
                          className="ri-slider flex-1"
                        />
                        <span className="w-7 text-right text-[9.5px] text-muted font-mono-num">
                          {Math.round(state.opacity * 100)}%
                        </span>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>

            {/* Multi-Domain OSINT & Public Intel Overlays (Live when mounted, Phase 2 Ready otherwise) */}
            <div
              className="space-y-1.5 border-t pt-2"
              style={{ borderColor: 'var(--rule)' }}
            >
              <div className="flex items-center justify-between text-[9.5px] font-bold uppercase tracking-wider text-muted">
                <span>
                  {osintMounted || intelMounted
                    ? 'Multi-Domain OSINT & Intel'
                    : 'Phase 2 Overlays (Ready)'}
                </span>
                {!(osintMounted || intelMounted) && <Lock className="h-2.5 w-2.5" />}
              </div>

              {multiDomainItems.map((ov) => {
                const state = layers[ov.id];
                const loading = Boolean(osintLoading[ov.id]);

                if (!ov.mounted) {
                  return (
                    <div
                      key={ov.id}
                      className="flex items-center justify-between rounded border border-dashed px-2 py-1 opacity-60"
                      style={{ borderColor: 'var(--rule)', background: 'var(--desk)' }}
                    >
                      <label className="flex items-center gap-1.5 text-[10.5px] text-muted">
                        <input type="checkbox" disabled className="h-3 w-3 opacity-50" />
                        <span className="truncate">{ov.label}</span>
                      </label>
                      <span className="shrink-0 text-[9px] text-muted font-mono-num">
                        {ov.feedTag}
                      </span>
                    </div>
                  );
                }

                return (
                  <div
                    key={ov.id}
                    className="rounded border px-2 py-1.5"
                    style={{
                      background: 'var(--paper-alt)',
                      borderColor: state.visible ? 'var(--rule-hi)' : 'var(--rule)',
                      opacity: state.visible ? 1 : 0.72,
                    }}
                  >
                    <div className="flex items-center justify-between gap-1.5">
                      <label className="flex min-w-0 cursor-pointer items-center gap-1.5">
                        <input
                          type="checkbox"
                          checked={state.visible}
                          onChange={() => toggleLayer(ov.id)}
                          className="h-3 w-3 cursor-pointer accent-[#f2be42]"
                        />
                        <span
                          className="inline-block h-2 w-2 shrink-0 rounded-full"
                          style={{ background: ov.color }}
                        />
                        <span className="truncate text-[10.5px] font-medium text-ink">
                          {ov.label}
                        </span>
                      </label>
                      <span className="flex shrink-0 items-center gap-1 rounded bg-desk px-1.5 py-0.5 text-[9.5px] font-semibold text-gc-slate font-mono-num">
                        {loading ? (
                          <Loader2 className="h-2.5 w-2.5 animate-spin text-gold" />
                        ) : state.visible ? (
                          ov.count
                        ) : (
                          ov.feedTag
                        )}
                      </span>
                    </div>

                    {state.visible && (
                      <div className="mt-1.5 flex items-center gap-2 pl-4">
                        <span className="text-[9.5px] text-muted">Opacity</span>
                        <input
                          type="range"
                          min={0.1}
                          max={1}
                          step={0.05}
                          value={state.opacity}
                          onChange={(e) =>
                            setLayerOpacity(ov.id, parseFloat(e.target.value))
                          }
                          className="ri-slider flex-1"
                        />
                        <span className="w-7 text-right text-[9.5px] text-muted font-mono-num">
                          {Math.round(state.opacity * 100)}%
                        </span>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        )}
      </div>
    </div>
  );
};

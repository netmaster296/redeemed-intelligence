import React, { useState } from 'react';
import {
  ArrowLeft,
  ExternalLink,
  Languages,
  Layers,
  MapPin,
  Radio,
  RefreshCw,
  Sparkles,
  X,
} from 'lucide-react';
import { api } from '../../api/client';
import { useIntelStore } from '../../store/useIntelStore';
import type {
  DomainId,
  OsintAircraftMode,
  OsintEventCategory,
  OsintSatelliteGroup,
} from '../../types/rf';

interface DomainBlueprintSpec {
  title: string;
  subtitle: string;
  feeds: string[];
  rfCorrelation: string;
}

const DOMAIN_BLUEPRINTS: Record<Exclude<DomainId, 'rf'>, DomainBlueprintSpec> = {
  aviation: {
    title: 'Aviation / ADS-B Tracking',
    subtitle: 'Real-time military & civil transponder tracks + VHF/HF airband correlation',
    feeds: ['adsb.lol (Unfiltered Military/Civil)', 'OpenSky Network', 'HFGCS / Airband'],
    rfCorrelation:
      'Click any aircraft on the map to tune HFGCS 11175 kHz / Guard 121.5 MHz and cue nearest SDRs.',
  },
  maritime: {
    title: 'Maritime / AIS Vessel Intelligence',
    subtitle: 'Live AIS vessel locations, headings, destinations & coastal marine RF links',
    feeds: ['Digitraffic Live AIS', 'AISstream.io (Optional Key)', 'Marine Ch16 / GMDSS'],
    rfCorrelation:
      'Click any ship on the map to tune Marine VHF 156.8 MHz or 2182 kHz GMDSS and match nearest SDRs.',
  },
  satellites: {
    title: 'Satellites / Orbital Telemetry',
    subtitle: 'Live CelesTrak SGP4 positions, 90-min ground tracks & SatNOGS downlink cueing',
    feeds: ['CelesTrak GP/TLE (Stations/Mil/Weather/Amateur)', 'SatNOGS Active Transponders'],
    rfCorrelation:
      'Click any satellite on the map to project its 90-minute orbital ground track and inspect downlinks.',
  },
  events: {
    title: 'Conflict, Thermal & Seismic Events',
    subtitle: 'Live GDELT military engagements, NASA EONET wildfires/thermal & USGS earthquakes',
    feeds: ['GDELT 2.0 Geo Military', 'NASA EONET Thermal', 'USGS Seismic 2.5+'],
    rfCorrelation:
      'Click any incident on the map to drop an RF target pin and lock onto regional HF/VHF/UHF SDR monitors.',
  },
  cyber: {
    title: 'Submarine Cables & Global Infrastructure',
    subtitle: 'Live TeleGeography subsea fiber-optic routes & telecommunications landing corridors',
    feeds: ['TeleGeography Submarine Cable Map', 'Global Landing Stations'],
    rfCorrelation:
      'Correlates subsea cable chokepoints with maritime AIS vessels and regional RF surveillance nodes.',
  },
  intel: {
    title: 'Public Intelligence Releases & Origin-to-Theater Arcs',
    subtitle: 'Official U.S./UN/CISA/GDELT public releases mapped from issuing agency to theater',
    feeds: ['U.S. Federal Register (DoD/OFAC/State)', 'CISA KEV Cyber', 'State Dept Advisories', 'GDELT Intel'],
    rfCorrelation:
      'Geolocates issuing agency HQ -> affected theater arcs on the map with 1-click translation.',
  },
};

const INTEL_CATEGORIES = [
  'all',
  'defense',
  'sanctions',
  'cyber',
  'advisory',
  'crisis',
  'geoint',
];

export const DomainBlueprintBanner: React.FC = () => {
  const activeDomain = useIntelStore((s) => s.activeDomain);
  const health = useIntelStore((s) => s.health);
  const platformModules = useIntelStore((s) => s.platformModules);
  const setActiveDomain = useIntelStore((s) => s.setActiveDomain);

  const aircraftGeo = useIntelStore((s) => s.aircraftGeo);
  const vesselsGeo = useIntelStore((s) => s.vesselsGeo);
  const eventsGeo = useIntelStore((s) => s.eventsGeo);
  const satellitesGeo = useIntelStore((s) => s.satellitesGeo);
  const cablesGeo = useIntelStore((s) => s.cablesGeo);
  const intelPointsGeo = useIntelStore((s) => s.intelPointsGeo);
  const intelArcsGeo = useIntelStore((s) => s.intelArcsGeo);
  const osintLoading = useIntelStore((s) => s.osintLoading);

  const aircraftMode = useIntelStore((s) => s.aircraftMode);
  const setAircraftMode = useIntelStore((s) => s.setAircraftMode);
  const eventCategory = useIntelStore((s) => s.eventCategory);
  const setEventCategory = useIntelStore((s) => s.setEventCategory);
  const satelliteGroup = useIntelStore((s) => s.satelliteGroup);
  const setSatelliteGroup = useIntelStore((s) => s.setSatelliteGroup);
  const intelCategory = useIntelStore((s) => s.intelCategory);
  const setIntelCategory = useIntelStore((s) => s.setIntelCategory);

  const refreshAircraft = useIntelStore((s) => s.refreshAircraft);
  const refreshVessels = useIntelStore((s) => s.refreshVessels);
  const refreshEvents = useIntelStore((s) => s.refreshEvents);
  const refreshSatellites = useIntelStore((s) => s.refreshSatellites);
  const refreshCables = useIntelStore((s) => s.refreshCables);
  const refreshIntelReleases = useIntelStore((s) => s.refreshIntelReleases);
  const flyToLocation = useIntelStore((s) => s.flyToLocation);
  const setTargetPin = useIntelStore((s) => s.setTargetPin);

  const [translations, setTranslations] = useState<Record<string, string>>({});
  const [translatingKey, setTranslatingKey] = useState<string | null>(null);

  if (activeDomain === 'rf') return null;

  const spec = DOMAIN_BLUEPRINTS[activeDomain];
  const backendMod = platformModules.find((m) => m.id === activeDomain);
  const isLive =
    activeDomain === 'intel'
      ? Boolean(health?.routers?.intel_http)
      : Boolean(health?.routers?.osint_http);

  const handleTranslate = async (key: string, text: string) => {
    if (!health?.routers?.decoders_http) return;
    setTranslatingKey(key);
    try {
      const res = await api.translateText(text, 'en', 'auto');
      setTranslations((prev) => ({ ...prev, [key]: res.translated_text }));
    } catch {
      // ignore translation error cleanly
    } finally {
      setTranslatingKey(null);
    }
  };

  // Live Public Intelligence Releases Drawer (non-blocking top-right floating card)
  if (activeDomain === 'intel' && isLive) {
    const items = intelPointsGeo.features.slice(0, 40);
    return (
      <div className="pointer-events-none absolute right-12 top-3 z-20 w-[min(430px,calc(100%-300px))]">
        <div
          className="pointer-events-auto flex max-h-[calc(100%-24px)] flex-col overflow-hidden rounded-md border shadow-panel backdrop-blur-md"
          style={{
            background: 'color-mix(in srgb, var(--paper) 95%, transparent)',
            borderColor: 'var(--gold)',
            maxHeight: '420px',
          }}
        >
          <div
            className="flex items-center justify-between border-b px-3 py-2"
            style={{ background: 'var(--header-bg)', borderColor: 'var(--rule)' }}
          >
            <div>
              <div className="flex items-center gap-2">
                <span
                  className="rounded px-1.5 py-0.5 text-[9.5px] font-bold font-mono-num"
                  style={{ background: 'var(--forest-bg)', color: 'var(--forest)' }}
                >
                  LIVE INTEL
                </span>
                <span className="text-[12px] font-bold text-ink">
                  Public Intelligence Releases
                </span>
              </div>
              <div className="text-[10px] text-muted font-mono-num">
                {intelPointsGeo.features.length} releases · {intelArcsGeo.features.length} origin→theater arcs
              </div>
            </div>
            <div className="flex items-center gap-1">
              <button
                type="button"
                onClick={() => void refreshIntelReleases(true)}
                className="rounded p-1 text-muted hover:text-gold"
                title="Force refresh public intel feeds"
              >
                <RefreshCw
                  className={`h-3.5 w-3.5 ${osintLoading.intel ? 'animate-spin text-gold' : ''}`}
                />
              </button>
              <button
                type="button"
                onClick={() => setActiveDomain('rf')}
                className="rounded p-1 text-muted hover:text-ink"
                aria-label="Close Public Intel Drawer"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
          </div>

          {/* Category filter pills */}
          <div
            className="flex flex-wrap gap-1 border-b px-2.5 py-1.5"
            style={{ background: 'var(--desk)', borderColor: 'var(--rule)' }}
          >
            {INTEL_CATEGORIES.map((cat) => {
              const active = intelCategory === cat;
              return (
                <button
                  key={cat}
                  type="button"
                  onClick={() => setIntelCategory(cat)}
                  className="rounded px-2 py-0.5 text-[10px] font-semibold uppercase font-mono-num transition-colors"
                  style={{
                    background: active ? 'var(--gold)' : 'var(--paper-alt)',
                    color: active ? 'var(--gold-fg)' : 'var(--ink-2)',
                  }}
                >
                  {cat}
                </button>
              );
            })}
          </div>

          {/* Releases List */}
          <div className="flex-1 space-y-1.5 overflow-y-auto p-2.5">
            {items.length === 0 ? (
              <div className="py-6 text-center text-[11px] text-muted">
                {osintLoading.intel
                  ? 'Fetching official public intelligence releases…'
                  : 'No intelligence releases for this category.'}
              </div>
            ) : (
              items.map((feat, idx) => {
                const p = feat.properties ?? {};
                const key = String(p.id ?? idx);
                const title = String(p.title ?? 'Intelligence Release');
                const origin = String(p.origin_name ?? p.source ?? 'Public Source');
                const target = String(p.target_name ?? p.target_scope ?? '');
                const url = p.url ? String(p.url) : '';
                const coords =
                  feat.geometry?.type === 'Point' && Array.isArray(feat.geometry.coordinates)
                    ? (feat.geometry.coordinates as [number, number])
                    : null;

                return (
                  <div
                    key={key}
                    className="rounded border p-2 transition-colors hover:border-gold"
                    style={{ background: 'var(--paper-alt)', borderColor: 'var(--rule)' }}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="text-[11px] font-semibold leading-snug text-ink">
                        {translations[key] ?? title}
                      </div>
                      {url && (
                        <a
                          href={url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="shrink-0 text-gold hover:opacity-80"
                          title="Open Official Source"
                        >
                          <ExternalLink className="h-3 w-3" />
                        </a>
                      )}
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[10px] text-muted font-mono-num">
                      <span className="text-gold">{origin}</span>
                      {target && <span>→ {target}</span>}
                      {Boolean(p.category) && (
                        <span className="uppercase text-gc-slate">[{String(p.category)}]</span>
                      )}
                    </div>
                    <div className="mt-1.5 flex items-center gap-1.5">
                      {coords && (
                        <button
                          type="button"
                          onClick={() => {
                            flyToLocation(coords[1], coords[0], 5);
                            void setTargetPin(coords[1], coords[0]);
                          }}
                          className="inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[9.5px] font-semibold text-ink-2 hover:border-gold hover:text-gold"
                          style={{ borderColor: 'var(--rule)', background: 'var(--desk)' }}
                        >
                          <MapPin className="h-2.5 w-2.5" />
                          Locate + RF Pin
                        </button>
                      )}
                      {health?.routers?.decoders_http && (
                        <button
                          type="button"
                          disabled={translatingKey === key}
                          onClick={() => void handleTranslate(key, title)}
                          className="inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[9.5px] font-semibold text-ink-2 hover:border-gold hover:text-gold disabled:opacity-50"
                          style={{ borderColor: 'var(--rule)', background: 'var(--desk)' }}
                        >
                          <Languages className="h-2.5 w-2.5" />
                          {translatingKey === key ? 'Translating…' : 'Translate EN'}
                        </button>
                      )}
                    </div>
                  </div>
                );
              })
            )}
          </div>
        </div>
      </div>
    );
  }

  // Live Multi-Domain OSINT Strip when osint_http is mounted
  if (isLive) {
    const liveCount =
      activeDomain === 'aviation'
        ? aircraftGeo.features.length
        : activeDomain === 'maritime'
          ? vesselsGeo.features.length
          : activeDomain === 'events'
            ? eventsGeo.features.length
            : activeDomain === 'satellites'
              ? satellitesGeo.features.length
              : cablesGeo.features.length;

    const handleRefresh = () => {
      if (activeDomain === 'aviation') void refreshAircraft();
      if (activeDomain === 'maritime') void refreshVessels();
      if (activeDomain === 'events') void refreshEvents();
      if (activeDomain === 'satellites') void refreshSatellites();
      if (activeDomain === 'cyber') void refreshCables();
    };

    return (
      <div className="pointer-events-none absolute left-1/2 top-3 z-20 w-[min(560px,calc(100%-320px))] -translate-x-1/2">
        <div
          className="pointer-events-auto rounded-md border px-3 py-2 shadow-panel backdrop-blur-md"
          style={{
            background: 'color-mix(in srgb, var(--paper) 94%, transparent)',
            borderColor: 'var(--forest)',
          }}
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <span
                className="rounded px-1.5 py-0.5 text-[9.5px] font-bold font-mono-num"
                style={{ background: 'var(--forest-bg)', color: 'var(--forest)' }}
              >
                LIVE FEED · {liveCount}
              </span>
              <span className="text-[12px] font-bold text-ink">{spec.title}</span>
            </div>

            <div className="flex items-center gap-1.5">
              {activeDomain === 'aviation' && (
                <div className="flex overflow-hidden rounded border text-[10px] font-mono-num" style={{ borderColor: 'var(--rule)' }}>
                  {(
                    [
                      ['mil', 'MIL GLOBAL'],
                      ['area', 'AREA ALL'],
                      ['emergency', 'EMERG 7700'],
                    ] as [OsintAircraftMode, string][]
                  ).map(([modeKey, label]) => (
                    <button
                      key={modeKey}
                      type="button"
                      onClick={() => setAircraftMode(modeKey)}
                      className="px-2 py-0.5 font-semibold"
                      style={{
                        background: aircraftMode === modeKey ? 'var(--gold)' : 'var(--desk)',
                        color: aircraftMode === modeKey ? 'var(--gold-fg)' : 'var(--ink-2)',
                      }}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              )}

              {activeDomain === 'satellites' && (
                <select
                  value={satelliteGroup}
                  onChange={(e) => setSatelliteGroup(e.target.value as OsintSatelliteGroup)}
                  className="rounded border px-1.5 py-0.5 text-[10px] font-mono-num outline-none"
                  style={{
                    background: 'var(--desk)',
                    borderColor: 'var(--rule)',
                    color: 'var(--ink)',
                  }}
                >
                  <option value="all">ALL ORBITS</option>
                  <option value="stations">STATIONS (ISS/CSS)</option>
                  <option value="military">MILITARY</option>
                  <option value="weather">WEATHER (NOAA/METEOR)</option>
                  <option value="amateur">AMATEUR</option>
                </select>
              )}

              {activeDomain === 'events' && (
                <select
                  value={eventCategory}
                  onChange={(e) => setEventCategory(e.target.value as OsintEventCategory)}
                  className="rounded border px-1.5 py-0.5 text-[10px] font-mono-num outline-none"
                  style={{
                    background: 'var(--desk)',
                    borderColor: 'var(--rule)',
                    color: 'var(--ink)',
                  }}
                >
                  <option value="all">ALL EVENTS</option>
                  <option value="military">MILITARY / GDELT</option>
                  <option value="thermal">THERMAL / EONET</option>
                  <option value="seismic">SEISMIC / USGS</option>
                </select>
              )}

              <button
                type="button"
                onClick={handleRefresh}
                className="rounded border p-1 text-muted hover:border-gold hover:text-gold"
                style={{ borderColor: 'var(--rule)', background: 'var(--desk)' }}
                title="Refresh overlay feed"
              >
                <RefreshCw className="h-3 w-3" />
              </button>
              <button
                type="button"
                onClick={() => setActiveDomain('rf')}
                className="rounded p-1 text-muted hover:text-ink"
                aria-label="Return to RF domain"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
          <p className="mt-1 text-[10.5px] text-muted">{spec.rfCorrelation}</p>
        </div>
      </div>
    );
  }

  // Fallback Phase 2 Blueprint Banner if backend router not yet mounted
  const feeds =
    backendMod?.planned_feeds && backendMod.planned_feeds.length > 0
      ? backendMod.planned_feeds
      : spec.feeds;

  return (
    <div className="pointer-events-none absolute left-1/2 top-3 z-20 w-[min(600px,calc(100%-300px))] -translate-x-1/2">
      <div
        className="pointer-events-auto rounded-md border p-3 shadow-panel backdrop-blur-md"
        style={{
          background: 'color-mix(in srgb, var(--paper) 94%, transparent)',
          borderColor: 'var(--gold)',
        }}
      >
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <span
                className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-bold tracking-wider font-mono-num"
                style={{
                  background: 'color-mix(in srgb, var(--gold) 20%, transparent)',
                  color: 'var(--gold)',
                }}
              >
                <Sparkles className="h-3 w-3" />
                OVERLAY MODULE BLUEPRINT
              </span>
              <h3 className="text-[13px] font-semibold text-ink">
                {backendMod?.name ?? spec.title}
              </h3>
            </div>
            <p className="mt-1 text-[11.5px] text-ink-2">{spec.subtitle}</p>
          </div>
          <button
            type="button"
            onClick={() => setActiveDomain('rf')}
            className="rounded p-1 text-muted transition-colors hover:bg-paper-alt hover:text-ink"
            aria-label="Close module blueprint"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="mt-2 flex flex-wrap items-center gap-1.5">
          <span className="inline-flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wider text-muted">
            <Layers className="h-3 w-3" />
            Live Feeds:
          </span>
          {feeds.map((feed) => (
            <span
              key={feed}
              className="rounded border px-2 py-0.5 text-[10px] font-mono-num"
              style={{
                background: 'var(--paper-alt)',
                borderColor: 'var(--rule)',
                color: 'var(--ink-2)',
              }}
            >
              {feed}
            </span>
          ))}
        </div>

        <div
          className="mt-2.5 flex flex-wrap items-center justify-between gap-2 border-t pt-2"
          style={{ borderColor: 'var(--rule)' }}
        >
          <span className="flex items-center gap-1.5 text-[10.5px] text-muted">
            <Radio className="h-3.5 w-3.5 text-forest" />
            {spec.rfCorrelation}
          </span>
          <button
            type="button"
            onClick={() => setActiveDomain('rf')}
            className="inline-flex shrink-0 items-center gap-1 rounded px-2.5 py-1 text-[11px] font-semibold transition-opacity hover:opacity-90"
            style={{ background: 'var(--gold)', color: 'var(--gold-fg)' }}
          >
            <ArrowLeft className="h-3 w-3" />
            Return to RF SIGINT
          </button>
        </div>
      </div>
    </div>
  );
};

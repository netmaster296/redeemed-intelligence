import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Bookmark as BookmarkIcon,
  Clock,
  Crosshair,
  ExternalLink,
  Globe,
  MapPin,
  Radio,
  RefreshCw,
  Satellite,
  Search,
  Settings,
  Signal,
  Trash2,
  Waves,
} from 'lucide-react';
import { api } from '../../api/client';
import { useIntelStore } from '../../store/useIntelStore';
import {
  classifyBandFromHz,
  formatFrequency,
  formatReceiverTypeLabel,
  type DemodMode,
  type EibiEntry,
  type Repeater,
  type RepeaterBookResponse,
  type SatnogsTransmitter,
  type SdrReceiver,
  type SpectrumIdentifyResponse,
} from '../../types/rf';
import { DecoderTranslatorPanel } from './DecoderTranslatorPanel';

type IntelTab = 'intel' | 'decode' | 'receivers' | 'repeaters' | 'eibi' | 'intercepts';
type ReceiverSort = 'snr' | 'distance' | 'slots' | 'name';

function haversineKm(lat1: number, lon1: number, lat2: number, lon2: number): number {
  const R = 6371;
  const dLat = ((lat2 - lat1) * Math.PI) / 180;
  const dLon = ((lon2 - lon1) * Math.PI) / 180;
  const a =
    Math.sin(dLat / 2) ** 2 +
    Math.cos((lat1 * Math.PI) / 180) *
      Math.cos((lat2 * Math.PI) / 180) *
      Math.sin(dLon / 2) ** 2;
  return R * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}

function inferDemodMode(rawMode?: string | null, freqHz?: number): DemodMode {
  const m = (rawMode ?? '').toLowerCase();
  if (m.includes('lsb')) return 'lsb';
  if (m.includes('usb') || m.includes('ssb') || m.includes('ft8') || m.includes('ale') || m.includes('hfdl'))
    return 'usb';
  if (m.includes('cw') || m.includes('morse') || m.includes('fsk') || m.includes('msk')) return 'cw';
  if (m.includes('fm') || m.includes('nfm') || m.includes('apt') || m.includes('dmr') || m.includes('p25'))
    return 'nbfm';
  if (m.includes('am')) return 'am';
  if (m.includes('iq') || m.includes('ads-b')) return 'iq';
  if (freqHz !== undefined) {
    if (freqHz < 100_000) return 'cw';
    if (freqHz >= 30_000_000) return 'nbfm';
    if (freqHz >= 3_500_000 && freqHz <= 7_300_000) return 'lsb';
  }
  return 'am';
}

export const SignalIntelPanel: React.FC = () => {
  const receivers = useIntelStore((s) => s.receivers);
  const receiversLoading = useIntelStore((s) => s.receiversLoading);
  const activeStreamReceiver = useIntelStore((s) => s.activeStreamReceiver);
  const tunedFreqHz = useIntelStore((s) => s.tunedFreqHz);
  const targetPin = useIntelStore((s) => s.targetPin);
  const matchedReceivers = useIntelStore((s) => s.matchedReceivers);
  const bandFilter = useIntelStore((s) => s.bandFilter);
  const eibiEntries = useIntelStore((s) => s.eibiEntries);
  const repeaters = useIntelStore((s) => s.repeaters);
  const satnogsTransmitters = useIntelStore((s) => s.satnogsTransmitters);
  const bookmarks = useIntelStore((s) => s.bookmarks);
  const spectrumBands = useIntelStore((s) => s.spectrumBands);

  const tuneToReceiver = useIntelStore((s) => s.tuneToReceiver);
  const selectReceiver = useIntelStore((s) => s.selectReceiver);
  const smartTuneOrAutoHop = useIntelStore((s) => s.smartTuneOrAutoHop);
  const setDemodMode = useIntelStore((s) => s.setDemodMode);
  const setBandFilter = useIntelStore((s) => s.setBandFilter);
  const setTargetPin = useIntelStore((s) => s.setTargetPin);
  const flyToLocation = useIntelStore((s) => s.flyToLocation);
  const refreshReceivers = useIntelStore((s) => s.refreshReceivers);
  const deleteBookmark = useIntelStore((s) => s.deleteBookmark);
  const setSettingsOpen = useIntelStore((s) => s.setSettingsOpen);
  const setInterceptLogOpen = useIntelStore((s) => s.setInterceptLogOpen);

  const [activeTab, setActiveTab] = useState<IntelTab>('intel');

  // Tab 1: Live Signal Identification
  const [identifyData, setIdentifyData] = useState<SpectrumIdentifyResponse | null>(null);
  const [identifyLoading, setIdentifyLoading] = useState<boolean>(false);
  const [identifyError, setIdentifyError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    const timer = window.setTimeout(async () => {
      setIdentifyLoading(true);
      setIdentifyError(null);
      try {
        const res = await api.identifyFrequency(
          tunedFreqHz,
          targetPin?.lat,
          targetPin?.lon,
        );
        if (alive) {
          setIdentifyData(res);
          setIdentifyLoading(false);
        }
      } catch (err) {
        if (alive) {
          setIdentifyError(err instanceof Error ? err.message : 'Identify failed');
          setIdentifyLoading(false);
        }
      }
    }, 220);

    return () => {
      alive = false;
      window.clearTimeout(timer);
    };
  }, [tunedFreqHz, targetPin?.lat, targetPin?.lon]);

  // Tab 2: Receivers filters
  const [rxQuery, setRxQuery] = useState<string>('');
  const [rxStreamableOnly, setRxStreamableOnly] = useState<boolean>(false);
  const [rxWeb888Only, setRxWeb888Only] = useState<boolean>(false);
  const [rxOnlineOnly, setRxOnlineOnly] = useState<boolean>(true);
  const [rxInBandOnly, setRxInBandOnly] = useState<boolean>(false);
  const [rxSort, setRxSort] = useState<ReceiverSort>('snr');
  const [rxVisibleLimit, setRxVisibleLimit] = useState<number>(60);

  useEffect(() => {
    setRxVisibleLimit(60);
  }, [rxQuery, rxStreamableOnly, rxWeb888Only, rxOnlineOnly, rxInBandOnly, bandFilter, rxSort]);

  const matchDistanceById = useMemo(() => {
    const map = new Map<string, { distance_km: number; bearing_deg: number; note: string }>();
    for (const m of matchedReceivers) {
      map.set(m.receiver.id, {
        distance_km: m.distance_km,
        bearing_deg: m.bearing_deg,
        note: m.propagation_note,
      });
    }
    return map;
  }, [matchedReceivers]);

  const filteredReceivers = useMemo(() => {
    const q = rxQuery.trim().toLowerCase();
    const bandDef = bandFilter
      ? spectrumBands?.itu_bands.find((b) => b.code === bandFilter)
      : null;

    const refLat = targetPin?.lat ?? activeStreamReceiver?.lat ?? null;
    const refLon = targetPin?.lon ?? activeStreamReceiver?.lon ?? null;

    const rows = receivers
      .filter((rx) => {
        if (rxStreamableOnly && !rx.streamable) return false;
        if (rxWeb888Only && rx.type !== 'web888' && (rx.users_max ?? 0) < 20) return false;
        if (rxOnlineOnly && !rx.online) return false;
        if (rxInBandOnly && (tunedFreqHz < rx.freq_min_hz || tunedFreqHz > rx.freq_max_hz)) {
          return false;
        }
        if (bandDef) {
          if (rx.freq_max_hz < bandDef.freq_min_hz || rx.freq_min_hz > bandDef.freq_max_hz) {
            return false;
          }
        }
        if (q) {
          const hay = `${rx.name} ${rx.location ?? ''} ${rx.grid ?? ''} ${rx.type} ${rx.antenna ?? ''} ${rx.sdr_hw ?? ''} ${rx.url}`.toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      })
      .map((rx) => {
        const matched = matchDistanceById.get(rx.id);
        const distKm =
          matched?.distance_km ??
          (refLat !== null && refLon !== null && rx.lat !== null && rx.lon !== null
            ? haversineKm(refLat, refLon, rx.lat, rx.lon)
            : null);
        return { rx, distKm, matched };
      });

    rows.sort((a, b) => {
      if (rxSort === 'distance') {
        const da = a.distKm ?? 999_999;
        const db = b.distKm ?? 999_999;
        return da - db;
      }
      if (rxSort === 'slots') {
        const sa = (a.rx.users_max ?? 0) - (a.rx.users ?? 0);
        const sb = (b.rx.users_max ?? 0) - (b.rx.users ?? 0);
        return sb - sa;
      }
      if (rxSort === 'name') {
        return a.rx.name.localeCompare(b.rx.name);
      }
      // Default: streamable first, then SNR descending
      if (a.rx.streamable !== b.rx.streamable) return a.rx.streamable ? -1 : 1;
      const snrA = a.rx.snr_hf ?? a.rx.snr_all ?? -99;
      const snrB = b.rx.snr_hf ?? b.rx.snr_all ?? -99;
      return snrB - snrA;
    });

    return rows;
  }, [
    receivers,
    rxQuery,
    rxStreamableOnly,
    rxWeb888Only,
    rxOnlineOnly,
    rxInBandOnly,
    bandFilter,
    spectrumBands,
    tunedFreqHz,
    targetPin,
    activeStreamReceiver,
    matchDistanceById,
    rxSort,
  ]);

  // Tab 3: Repeaters & SatNOGS Orbital
  const [repSubTab, setRepSubTab] = useState<'all' | 'repeaters' | 'sats'>('all');
  const [repQuery, setRepQuery] = useState<string>('');
  const [rbLoading, setRbLoading] = useState<boolean>(false);
  const [rbResult, setRbResult] = useState<RepeaterBookResponse | null>(null);

  const handleRepeaterBookLookup = async () => {
    setRbLoading(true);
    try {
      const res = await api.queryRepeaterBook({
        lat: targetPin?.lat,
        lon: targetPin?.lon,
        band: bandFilter ?? undefined,
      });
      setRbResult(res);
    } catch (err) {
      setRbResult({
        configured: false,
        status: 'error',
        message: err instanceof Error ? err.message : 'RepeaterBook query failed',
        repeaters: [],
      });
    } finally {
      setRbLoading(false);
    }
  };

  const mergedRepeaters = useMemo(() => {
    const combined = [...(rbResult?.repeaters ?? []), ...repeaters];
    const q = repQuery.trim().toLowerCase();
    return combined.filter((r) => {
      if (!q) return true;
      const hay = `${r.callsign} ${r.name} ${r.location ?? ''} ${r.country ?? ''} ${r.mode ?? ''} ${r.notes ?? ''} ${(r.freq_hz / 1e6).toFixed(3)}`.toLowerCase();
      return hay.includes(q);
    });
  }, [repeaters, rbResult, repQuery]);

  const filteredSats = useMemo(() => {
    const q = repQuery.trim().toLowerCase();
    return satnogsTransmitters
      .filter((tx) => {
        if (!tx.downlink_low && !tx.uplink_low) return false;
        if (!q) return true;
        const fMhz = ((tx.downlink_low ?? tx.uplink_low ?? 0) / 1e6).toFixed(3);
        const hay = `${tx.description} ${tx.satellite_name ?? ''} ${tx.mode ?? ''} ${tx.norad_cat_id ?? ''} ${tx.service ?? ''} ${fMhz}`.toLowerCase();
        return hay.includes(q);
      })
      .slice(0, 80);
  }, [satnogsTransmitters, repQuery]);

  const handleSelectRepeater = (rep: Repeater) => {
    const mode = inferDemodMode(rep.mode, rep.freq_hz);
    const anchor =
      rep.lat !== null && rep.lon !== null ? { lat: rep.lat, lon: rep.lon } : undefined;
    smartTuneOrAutoHop(rep.freq_hz, mode, anchor, { reason: rep.callsign || rep.name });
    if (rep.lat !== null && rep.lon !== null) {
      setTargetPin(rep.lat, rep.lon);
      flyToLocation(rep.lat, rep.lon, 7);
    }
  };

  const handleSelectSatTx = (tx: SatnogsTransmitter) => {
    const freq = tx.downlink_low ?? tx.uplink_low;
    if (!freq) return;
    smartTuneOrAutoHop(freq, inferDemodMode(tx.mode, freq), undefined, {
      reason: tx.satellite_name || tx.description,
    });
  };

  // Tab 4: EiBi Live Schedule
  const [eibiQuery, setEibiQuery] = useState<string>('');
  const [eibiOnAirOnly, setEibiOnAirOnly] = useState<boolean>(true);
  const [eibiNearVfo, setEibiNearVfo] = useState<boolean>(false);
  const [eibiList, setEibiList] = useState<EibiEntry[]>([]);
  const [eibiLoading, setEibiLoading] = useState<boolean>(false);

  const loadEibi = useCallback(async () => {
    setEibiLoading(true);
    try {
      const params: {
        freq_khz?: number;
        tolerance_khz?: number;
        on_air_only?: boolean;
        q?: string;
        limit?: number;
      } = {
        on_air_only: eibiOnAirOnly || undefined,
        q: eibiQuery.trim() || undefined,
        limit: 200,
      };
      if (eibiNearVfo && tunedFreqHz <= 35_000_000) {
        params.freq_khz = tunedFreqHz / 1000;
        params.tolerance_khz = 250;
      }
      const rows = await api.getEibi(params);
      setEibiList(rows);
    } catch {
      setEibiList(eibiEntries);
    } finally {
      setEibiLoading(false);
    }
  }, [eibiOnAirOnly, eibiQuery, eibiNearVfo, tunedFreqHz, eibiEntries]);

  useEffect(() => {
    if (activeTab !== 'eibi') return;
    const t = window.setTimeout(() => {
      loadEibi();
    }, 200);
    return () => window.clearTimeout(t);
  }, [activeTab, loadEibi]);

  const handleSelectEibi = (entry: EibiEntry) => {
    const label = `${entry.station} ${entry.remarks ?? ''} ${entry.language ?? ''}`.toLowerCase();
    let mode: DemodMode = 'am';
    if (
      label.includes('-cw') ||
      /\bcw\b/.test(label) ||
      label.includes('morse') ||
      label.includes('beacon') ||
      entry.freq_hz < 150_000
    ) {
      mode = 'cw';
    } else if (label.includes('lsb')) {
      mode = 'lsb';
    } else if (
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
      label.includes('usb') ||
      label.includes('hfgcs')
    ) {
      mode = 'usb';
    }
    smartTuneOrAutoHop(entry.freq_hz, mode, undefined, { reason: entry.station });
  };

  // Tab 5: Intercepts filter
  const [bmQuery, setBmQuery] = useState<string>('');
  const filteredBookmarks = useMemo(() => {
    const q = bmQuery.trim().toLowerCase();
    if (!q) return bookmarks;
    return bookmarks.filter((b) => {
      const hay = `${b.title} ${b.mode} ${b.receiver_name ?? ''} ${b.tags.join(' ')} ${b.notes ?? ''} ${formatFrequency(b.freq_hz)}`.toLowerCase();
      return hay.includes(q);
    });
  }, [bookmarks, bmQuery]);

  const handleRetuneBookmark = (bm: (typeof bookmarks)[number]) => {
    const mode = inferDemodMode(bm.mode, bm.freq_hz);
    const matchedRx = bm.receiver_id
      ? receivers.find((r) => r.id === bm.receiver_id && r.streamable)
      : undefined;
    if (matchedRx) {
      tuneToReceiver(matchedRx, bm.freq_hz, mode);
    } else {
      const anchor =
        bm.lat != null && bm.lon != null ? { lat: bm.lat, lon: bm.lon } : undefined;
      smartTuneOrAutoHop(bm.freq_hz, mode, anchor, { reason: bm.title });
    }
    if (bm.lat != null && bm.lon != null) {
      flyToLocation(bm.lat, bm.lon, 6);
    }
  };

  const tabs: { id: IntelTab; label: string; title: string; count?: number }[] = [
    { id: 'intel', label: 'Intel', title: 'Signal Identification & Allocations' },
    { id: 'decode', label: 'Decode', title: 'Decode & Translate (DSP + Multi-Language Translator)' },
    { id: 'receivers', label: 'SDRs', title: 'Global Federated SDR Receivers', count: receivers.length },
    {
      id: 'repeaters',
      label: 'Rep/Sat',
      title: 'Repeaters, Beacons & SatNOGS Orbital Transponders',
      count: repeaters.length + satnogsTransmitters.length,
    },
    { id: 'eibi', label: 'EiBi', title: 'EiBi Live Shortwave Broadcast Schedule' },
    { id: 'intercepts', label: 'Saved', title: 'Saved Intercept Bookmarks', count: bookmarks.length },
  ];

  const handleLocateReceiver = (rx: SdrReceiver) => {
    selectReceiver(rx);
    if (rx.lat !== null && rx.lon !== null) {
      flyToLocation(rx.lat, rx.lon, 7);
    }
  };

  return (
    <div className="flex flex-col h-full w-full bg-paper text-ink overflow-hidden">
      {/* Multi-Tab Header Bar */}
      <div className="grid grid-cols-6 border-b border-rule bg-desk shrink-0">
        {tabs.map((tab) => {
          const active = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              title={tab.title}
              onClick={() => setActiveTab(tab.id)}
              className={`relative flex flex-col items-center justify-center py-2 px-0.5 text-[10px] font-medium transition-colors border-r last:border-r-0 border-rule ${
                active
                  ? 'bg-paper text-gold font-semibold'
                  : 'text-muted hover:text-ink hover:bg-paper/60'
              }`}
            >
              {active && <span className="absolute bottom-0 left-0 right-0 h-[2px] bg-gold" />}
              <span className="truncate max-w-full">{tab.label}</span>
              {tab.count !== undefined && (
                <span className="text-[9px] font-mono-num opacity-75">
                  {tab.count > 999 ? `${(tab.count / 1000).toFixed(1)}k` : tab.count}
                </span>
              )}
            </button>
          );
        })}
      </div>

      {/* TAB: DECODE & TRANSLATE */}
      {activeTab === 'decode' && <DecoderTranslatorPanel />}

      {/* ===================================================================
          TAB 1: SIGNAL INTEL (/api/rf/spectrum/identify)
         =================================================================== */}
      {activeTab === 'intel' && (
        <div className="flex-1 overflow-y-auto p-2.5 space-y-3 text-xs">
          {/* Tuned Frequency Summary Card */}
          <div className="rounded border border-rule bg-desk p-2.5 space-y-1.5">
            <div className="flex items-start justify-between gap-2">
              <div>
                <div className="text-[10px] uppercase tracking-wider text-muted font-mono-num">
                  Active Target Frequency
                </div>
                <div className="text-base font-bold font-mono-num text-gold leading-tight">
                  {formatFrequency(tunedFreqHz, 4)}
                </div>
                <div className="text-[10px] font-mono-num text-gc-slate">
                  {(tunedFreqHz / 1000).toLocaleString('en-US', {
                    minimumFractionDigits: 2,
                    maximumFractionDigits: 2,
                  })}{' '}
                  kHz
                </div>
              </div>
              <div className="text-right">
                <span className="inline-block px-1.5 py-0.5 rounded border border-gold/60 bg-paper-alt text-gold font-mono-num text-[10px] font-bold">
                  {identifyData?.itu_band?.code ?? classifyBandFromHz(tunedFreqHz)}
                </span>
                {identifyData?.itu_band?.wavelength && (
                  <div className="text-[10px] font-mono-num text-muted mt-0.5">
                    λ {identifyData.itu_band.wavelength}
                  </div>
                )}
              </div>
            </div>

            {identifyData?.itu_band && (
              <div className="pt-1.5 border-t border-rule/70 space-y-1">
                <div className="text-[11px] font-medium text-ink-2">
                  {identifyData.itu_band.name}
                </div>
                <p className="text-[11px] text-gc-slate leading-snug">
                  {identifyData.itu_band.propagation}
                </p>
              </div>
            )}

            {identifyLoading && (
              <div className="text-[10px] font-mono-num text-gold animate-pulse">
                Resolving spectrum allocations & schedules...
              </div>
            )}
            {identifyError && (
              <div className="text-[10px] font-mono-num text-crimson">{identifyError}</div>
            )}
          </div>

          {/* Matching Sub-Allocations */}
          <section className="space-y-1.5">
            <div className="flex items-center justify-between">
              <h3 className="text-[10px] font-bold uppercase tracking-wider text-muted font-mono-num">
                Spectrum Allocations ({identifyData?.allocations.length ?? 0})
              </h3>
            </div>
            {identifyData && identifyData.allocations.length > 0 ? (
              <div className="space-y-1.5">
                {identifyData.allocations.map((alloc, i) => (
                  <div
                    key={`${alloc.name}-${i}`}
                    className="rounded border border-rule bg-desk p-2 space-y-1"
                  >
                    <div className="flex items-start justify-between gap-1.5">
                      <span className="font-semibold text-ink text-[11px]">
                        {alloc.name}
                      </span>
                      <span className="shrink-0 px-1.5 py-0.5 rounded bg-paper-alt border border-rule text-[9px] font-mono-num uppercase text-gold">
                        {alloc.category}
                      </span>
                    </div>
                    <div className="text-[10px] font-mono-num text-muted">
                      {formatFrequency(alloc.freq_min_hz, 2)} –{' '}
                      {formatFrequency(alloc.freq_max_hz, 2)}
                    </div>
                    <p className="text-[11px] text-gc-slate leading-snug">
                      {alloc.description}
                    </p>
                    {alloc.typical_modes && alloc.typical_modes.length > 0 && (
                      <div className="flex flex-wrap gap-1 pt-0.5">
                        {alloc.typical_modes.map((m) => (
                          <button
                            key={m}
                            type="button"
                            onClick={() => setDemodMode(inferDemodMode(m, tunedFreqHz))}
                            className="px-1.5 py-0.5 rounded border border-rule bg-paper text-[9px] font-mono-num text-ink-2 hover:border-gold hover:text-gold"
                            title={`Switch demodulator for ${m}`}
                          >
                            {m}
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            ) : (
              <div className="rounded border border-rule/60 bg-desk/60 p-2 text-[11px] text-muted">
                General {identifyData?.itu_band?.code ?? classifyBandFromHz(tunedFreqHz)} allocation — no narrow sub-allocation match at this exact frequency.
              </div>
            )}
          </section>

          {/* Active EiBi Stations at Tuned Frequency */}
          <section className="space-y-1.5">
            <h3 className="text-[10px] font-bold uppercase tracking-wider text-muted font-mono-num flex items-center gap-1.5">
              <Clock className="w-3 h-3 text-forest" />
              EiBi Shortwave Stations ({identifyData?.eibi_matches.length ?? 0})
            </h3>
            {identifyData && identifyData.eibi_matches.length > 0 ? (
              <div className="space-y-1">
                {identifyData.eibi_matches.slice(0, 12).map((st, idx) => (
                  <button
                    key={`${st.freq_khz}-${st.station}-${st.time_utc}-${idx}`}
                    type="button"
                    onClick={() => handleSelectEibi(st)}
                    className="w-full text-left rounded border border-rule bg-desk hover:border-gold p-2 transition-colors"
                  >
                    <div className="flex items-center justify-between gap-1.5">
                      <span className="font-semibold text-ink text-[11px] truncate">
                        {st.station}
                      </span>
                      {st.on_air_now && (
                        <span className="shrink-0 px-1.5 py-0.5 rounded bg-forest-bg border border-forest text-forest text-[9px] font-mono-num font-bold">
                          ON AIR
                        </span>
                      )}
                    </div>
                    <div className="flex items-center justify-between text-[10px] font-mono-num text-muted mt-0.5">
                      <span className="text-gold">{st.freq_khz.toFixed(1)} kHz</span>
                      <span>
                        {st.time_utc} UTC · {[st.itu, st.language, st.target].filter(Boolean).join(' / ')}
                      </span>
                    </div>
                  </button>
                ))}
              </div>
            ) : (
              <div className="text-[11px] text-muted px-1">
                No scheduled EiBi broadcasts within tolerance of current frequency.
              </div>
            )}
          </section>

          {/* SatNOGS Orbital Transponders */}
          {identifyData && identifyData.satnogs_transmitters.length > 0 && (
            <section className="space-y-1.5">
              <h3 className="text-[10px] font-bold uppercase tracking-wider text-muted font-mono-num flex items-center gap-1.5">
                <Satellite className="w-3 h-3 text-[var(--satnogs,#a78bfa)]" />
                SatNOGS Orbital Transponders ({identifyData.satnogs_transmitters.length})
              </h3>
              <div className="space-y-1">
                {identifyData.satnogs_transmitters.slice(0, 8).map((tx) => (
                  <button
                    key={tx.uuid}
                    type="button"
                    onClick={() => handleSelectSatTx(tx)}
                    className="w-full text-left rounded border border-rule bg-desk hover:border-gold p-2 transition-colors"
                  >
                    <div className="flex items-center justify-between gap-1">
                      <span className="font-semibold text-ink text-[11px] truncate">
                        {tx.satellite_name || tx.description}
                      </span>
                      {tx.norad_cat_id && (
                        <span className="text-[9px] font-mono-num text-[var(--satnogs,#a78bfa)]">
                          NORAD {tx.norad_cat_id}
                        </span>
                      )}
                    </div>
                    <div className="text-[10px] font-mono-num text-muted mt-0.5 flex justify-between">
                      <span className="text-gold">
                        {tx.downlink_low ? formatFrequency(tx.downlink_low, 3) : '—'}
                      </span>
                      <span>
                        {[tx.mode, tx.baud ? `${tx.baud}bd` : null].filter(Boolean).join(' · ')}
                      </span>
                    </div>
                  </button>
                ))}
              </div>
            </section>
          )}

          {/* Matching Repeaters & Reference Beacons */}
          {identifyData && identifyData.repeaters.length > 0 && (
            <section className="space-y-1.5">
              <h3 className="text-[10px] font-bold uppercase tracking-wider text-muted font-mono-num flex items-center gap-1.5">
                <Radio className="w-3 h-3 text-gold" />
                Matching Repeaters / Beacons ({identifyData.repeaters.length})
              </h3>
              <div className="space-y-1">
                {identifyData.repeaters.slice(0, 8).map((rep) => (
                  <button
                    key={String(rep.id)}
                    type="button"
                    onClick={() => handleSelectRepeater(rep)}
                    className="w-full text-left rounded border border-rule bg-desk hover:border-gold p-2 transition-colors"
                  >
                    <div className="flex items-center justify-between">
                      <span className="font-semibold text-ink text-[11px]">
                        {rep.callsign} · {rep.name}
                      </span>
                      <span className="text-[10px] font-mono-num text-gold">
                        {formatFrequency(rep.freq_hz, 3)}
                      </span>
                    </div>
                    <div className="text-[10px] text-muted mt-0.5">
                      {[rep.mode, rep.tone ? `PL ${rep.tone}` : null, rep.location, rep.country]
                        .filter(Boolean)
                        .join(' · ')}
                    </div>
                  </button>
                ))}
              </div>
            </section>
          )}

          {/* Signal Modulation Identification Guide */}
          <section className="space-y-1.5">
            <h3 className="text-[10px] font-bold uppercase tracking-wider text-muted font-mono-num flex items-center gap-1.5">
              <Waves className="w-3 h-3 text-gold" />
              Modulation & Signal Guide
            </h3>
            <div className="space-y-1">
              {(identifyData?.suggested_modes && identifyData.suggested_modes.length > 0
                ? identifyData.suggested_modes
                : (spectrumBands?.modes ?? []).slice(0, 8)
              ).map((m) => (
                <div
                  key={m.code}
                  className="rounded border border-rule bg-desk p-2 space-y-0.5"
                >
                  <div className="flex items-center justify-between gap-1">
                    <span className="font-semibold text-ink text-[11px]">
                      {m.name}
                    </span>
                    <button
                      type="button"
                      onClick={() => setDemodMode(inferDemodMode(m.demod_mode, tunedFreqHz))}
                      className="px-1.5 py-0.5 rounded border border-rule bg-paper text-[9px] font-mono-num text-gold hover:border-gold uppercase"
                    >
                      {m.demod_mode}
                      {m.bandwidth_label ? ` · ${m.bandwidth_label}` : ''}
                    </button>
                  </div>
                  <p className="text-[10px] text-gc-slate leading-snug">{m.description}</p>
                  {m.cues && (
                    <p className="text-[10px] text-muted italic leading-snug">
                      Cue: {m.cues}
                    </p>
                  )}
                </div>
              ))}
            </div>
          </section>
        </div>
      )}

      {/* ===================================================================
          TAB 2: GLOBAL RECEIVERS DIRECTORY (800+ live federated SDRs)
         =================================================================== */}
      {activeTab === 'receivers' && (
        <div className="flex-1 flex flex-col min-h-0">
          <div className="p-2 border-b border-rule bg-desk space-y-1.5 shrink-0">
            <div className="flex items-center gap-1.5">
              <div className="relative flex-1">
                <Search className="w-3.5 h-3.5 text-muted absolute left-2 top-1/2 -translate-y-1/2" />
                <input
                  type="text"
                  value={rxQuery}
                  onChange={(e) => setRxQuery(e.target.value)}
                  placeholder="Search 800+ SDRs (city, callsign, antenna)..."
                  className="w-full pl-7 pr-2 py-1 rounded border border-rule bg-paper text-xs text-ink placeholder:text-muted outline-none focus:border-gold"
                />
              </div>
              <button
                type="button"
                onClick={() => refreshReceivers(true)}
                disabled={receiversLoading}
                className="p-1.5 rounded border border-rule bg-paper text-gc-slate hover:border-gold hover:text-gold disabled:opacity-50"
                title="Force refresh live SDR directories"
              >
                <RefreshCw
                  className={`w-3.5 h-3.5 ${receiversLoading ? 'animate-spin text-gold' : ''}`}
                />
              </button>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-1 text-[10px] font-mono-num">
              <div className="flex items-center gap-1 flex-wrap">
                <button
                  type="button"
                  onClick={() => setRxStreamableOnly((v) => !v)}
                  className={`px-1.5 py-0.5 rounded border ${
                    rxStreamableOnly
                      ? 'border-forest bg-forest-bg text-forest'
                      : 'border-rule bg-paper text-muted hover:text-ink'
                  }`}
                >
                  Streamable
                </button>
                <button
                  type="button"
                  onClick={() => setRxWeb888Only((v) => !v)}
                  className={`px-1.5 py-0.5 rounded border ${
                    rxWeb888Only
                      ? 'border-gold bg-paper-alt text-gold font-semibold'
                      : 'border-rule bg-paper text-muted hover:text-ink'
                  }`}
                  title="Filter to indefinite open-API Web-888 & 20+ slot wideband SDRs"
                >
                  Web-888 / Open
                </button>
                <button
                  type="button"
                  onClick={() => setRxOnlineOnly((v) => !v)}
                  className={`px-1.5 py-0.5 rounded border ${
                    rxOnlineOnly
                      ? 'border-gold bg-paper-alt text-gold'
                      : 'border-rule bg-paper text-muted hover:text-ink'
                  }`}
                >
                  Online
                </button>
                <button
                  type="button"
                  onClick={() => setRxInBandOnly((v) => !v)}
                  className={`px-1.5 py-0.5 rounded border ${
                    rxInBandOnly
                      ? 'border-gold bg-paper-alt text-gold'
                      : 'border-rule bg-paper text-muted hover:text-ink'
                  }`}
                  title="Show only receivers covering current tuned frequency"
                >
                  In-Band
                </button>
                {bandFilter && (
                  <button
                    type="button"
                    onClick={() => setBandFilter(null)}
                    className="px-1.5 py-0.5 rounded bg-gold text-[var(--gold-fg)] font-semibold"
                    title="Clear band filter"
                  >
                    {bandFilter} ×
                  </button>
                )}
              </div>

              <select
                value={rxSort}
                onChange={(e) => setRxSort(e.target.value as ReceiverSort)}
                className="bg-paper border border-rule rounded px-1 py-0.5 text-[10px] text-ink outline-none focus:border-gold"
                title="Sort receivers"
              >
                <option value="snr">Sort: SNR</option>
                <option value="distance">
                  Sort: Distance {targetPin ? '(Pin)' : ''}
                </option>
                <option value="slots">Sort: Free Slots</option>
                <option value="name">Sort: Name</option>
              </select>
            </div>

            <div className="text-[10px] font-mono-num text-muted flex justify-between">
              <span>
                Showing {Math.min(rxVisibleLimit, filteredReceivers.length)} of{' '}
                {filteredReceivers.length} matching ({receivers.length} total)
              </span>
              {targetPin && (
                <span className="text-gold">
                  Pin {targetPin.lat.toFixed(1)}, {targetPin.lon.toFixed(1)}
                </span>
              )}
            </div>
          </div>

          <div className="flex-1 overflow-y-auto p-2 space-y-1.5">
            {filteredReceivers.slice(0, rxVisibleLimit).map(({ rx, distKm, matched }) => {
              const isStreaming = activeStreamReceiver?.id === rx.id;
              const isWeb888 = rx.type === 'web888';
              const isTunable =
                rx.streamable || (rx.online && (rx.type === 'kiwisdr' || rx.type === 'web888'));
              const snr = rx.snr_hf ?? rx.snr_all;
              const isFull =
                rx.users_max !== null &&
                rx.users_max !== undefined &&
                rx.users !== null &&
                rx.users !== undefined &&
                rx.users >= rx.users_max;

              return (
                <div
                  key={rx.id}
                  className={`rounded border p-2 space-y-1.5 transition-colors ${
                    isStreaming
                      ? 'border-forest bg-forest-bg/40'
                      : 'border-rule bg-desk hover:border-gold/70'
                  }`}
                >
                  <div className="flex items-start justify-between gap-1.5">
                    <div className="min-w-0">
                      <div className="flex items-center gap-1.5">
                        <span
                          className={`w-2 h-2 rounded-full shrink-0 ${
                            isTunable
                              ? isFull
                                ? 'bg-gold'
                                : 'bg-forest'
                              : rx.online
                                ? 'bg-accent-alt'
                                : 'bg-muted/50'
                          }`}
                        />
                        <span className="text-xs font-semibold text-ink truncate">
                          {rx.name}
                        </span>
                      </div>
                      <div className="text-[10px] text-muted truncate mt-0.5">
                        {[rx.location, rx.grid].filter(Boolean).join(' · ') || rx.url}
                      </div>
                    </div>

                    <span
                      className={`shrink-0 px-1 py-0.5 rounded border text-[9px] font-mono-num uppercase ${
                        isWeb888
                          ? 'bg-paper-alt border-gold/70 text-gold font-semibold'
                          : 'bg-paper-alt border-rule text-gc-slate'
                      }`}
                    >
                      {formatReceiverTypeLabel(rx.type)}
                    </span>
                  </div>

                  <div className="flex items-center justify-between text-[10px] font-mono-num text-gc-slate">
                    <span>
                      {formatFrequency(rx.freq_min_hz, 0)}–{formatFrequency(rx.freq_max_hz, 0)}
                      {rx.freq_offset_hz ? ` (+${formatFrequency(rx.freq_offset_hz, 1)})` : ''}
                    </span>
                    <div className="flex items-center gap-2">
                      {snr !== null && snr !== undefined && (
                        <span className="inline-flex items-center gap-0.5 text-forest">
                          <Signal className="w-2.5 h-2.5" />
                          {snr}dB
                        </span>
                      )}
                      {rx.users !== null && rx.users_max !== null && (
                        <span className={isFull ? 'text-crimson' : 'text-ink-2'}>
                          {rx.users}/{rx.users_max}
                        </span>
                      )}
                      {distKm !== null && (
                        <span className="text-gold">{Math.round(distKm)} km</span>
                      )}
                    </div>
                  </div>

                  {rx.antenna && (
                    <div className="text-[10px] text-muted truncate" title={rx.antenna}>
                      Ant: {rx.antenna}
                    </div>
                  )}

                  {matched?.note && (
                    <div className="text-[10px] text-gold/90 truncate">{matched.note}</div>
                  )}

                  <div className="flex items-center gap-1.5 pt-0.5">
                    {isTunable ? (
                      <button
                        type="button"
                        onClick={() => tuneToReceiver(rx)}
                        className={`flex-1 inline-flex items-center justify-center gap-1 py-1 px-2 rounded text-[10px] font-mono-num font-semibold transition ${
                          isStreaming
                            ? 'bg-forest text-[var(--gold-fg)]'
                            : 'bg-gold text-[var(--gold-fg)] hover:brightness-110'
                        }`}
                      >
                        <Radio className="w-3 h-3" />
                        {isStreaming ? 'STREAMING' : 'TUNE'}
                      </button>
                    ) : (
                      <a
                        href={rx.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="flex-1 inline-flex items-center justify-center gap-1 py-1 px-2 rounded border border-rule bg-paper text-[10px] font-mono-num text-ink-2 hover:border-gold hover:text-gold"
                      >
                        <ExternalLink className="w-3 h-3" />
                        OPEN UI
                      </a>
                    )}

                    {rx.lat !== null && rx.lon !== null && (
                      <button
                        type="button"
                        onClick={() => handleLocateReceiver(rx)}
                        className="inline-flex items-center gap-1 py-1 px-2 rounded border border-rule bg-paper text-[10px] font-mono-num text-gc-slate hover:border-gold hover:text-gold"
                        title="Fly tactical map to this SDR receiver"
                      >
                        <MapPin className="w-3 h-3" />
                        LOCATE
                      </button>
                    )}
                  </div>
                </div>
              );
            })}

            {filteredReceivers.length > rxVisibleLimit && (
              <button
                type="button"
                onClick={() => setRxVisibleLimit((n) => n + 80)}
                className="w-full py-1.5 rounded border border-rule bg-desk text-xs font-mono-num text-gold hover:border-gold"
              >
                Load More ({filteredReceivers.length - rxVisibleLimit} remaining)
              </button>
            )}

            {filteredReceivers.length === 0 && (
              <div className="text-center py-8 text-xs text-muted">
                No receivers match the current filters.
              </div>
            )}
          </div>
        </div>
      )}

      {/* ===================================================================
          TAB 3: REPEATERS & SATNOGS ORBITAL TRANSMITTERS
         =================================================================== */}
      {activeTab === 'repeaters' && (
        <div className="flex-1 flex flex-col min-h-0">
          <div className="p-2 border-b border-rule bg-desk space-y-1.5 shrink-0">
            <div className="relative">
              <Search className="w-3.5 h-3.5 text-muted absolute left-2 top-1/2 -translate-y-1/2" />
              <input
                type="text"
                value={repQuery}
                onChange={(e) => setRepQuery(e.target.value)}
                placeholder="Search repeaters, beacons, satellites, NORAD..."
                className="w-full pl-7 pr-2 py-1 rounded border border-rule bg-paper text-xs text-ink placeholder:text-muted outline-none focus:border-gold"
              />
            </div>

            <div className="flex items-center justify-between gap-1 text-[10px] font-mono-num">
              <div className="inline-flex rounded border border-rule overflow-hidden bg-paper">
                {(['all', 'repeaters', 'sats'] as const).map((st) => (
                  <button
                    key={st}
                    type="button"
                    onClick={() => setRepSubTab(st)}
                    className={`px-2 py-0.5 uppercase ${
                      repSubTab === st
                        ? 'bg-gold text-[var(--gold-fg)] font-semibold'
                        : 'text-muted hover:text-ink'
                    }`}
                  >
                    {st === 'all' ? 'All' : st === 'repeaters' ? 'Repeaters' : 'SatNOGS'}
                  </button>
                ))}
              </div>

              <button
                type="button"
                onClick={handleRepeaterBookLookup}
                disabled={rbLoading}
                className="inline-flex items-center gap-1 px-2 py-0.5 rounded border border-gold/70 bg-paper text-gold hover:bg-paper-alt disabled:opacity-50"
                title="Query live RepeaterBook API using configured token"
              >
                <Globe className={`w-3 h-3 ${rbLoading ? 'animate-spin' : ''}`} />
                RepeaterBook
              </button>
            </div>

            {rbResult && !rbResult.configured && (
              <div className="rounded border border-gold/60 bg-paper-alt p-2 text-[10px] space-y-1">
                <div className="text-gold font-semibold">RepeaterBook API Not Configured</div>
                <p className="text-gc-slate leading-snug">
                  {rbResult.message ||
                    'Add your free RepeaterBook API token & email in Settings to query live regional repeaters.'}
                </p>
                <button
                  type="button"
                  onClick={() => setSettingsOpen(true)}
                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-gold text-[var(--gold-fg)] font-semibold"
                >
                  <Settings className="w-2.5 h-2.5" />
                  Open Settings
                </button>
              </div>
            )}

            {rbResult && rbResult.configured && (
              <div className="text-[10px] font-mono-num text-forest">
                RepeaterBook live: +{rbResult.repeaters.length} repeaters loaded
              </div>
            )}
          </div>

          <div className="flex-1 overflow-y-auto p-2 space-y-1.5">
            {(repSubTab === 'all' || repSubTab === 'repeaters') &&
              mergedRepeaters.map((rep, idx) => (
                <button
                  key={`rep-${rep.id}-${idx}`}
                  type="button"
                  onClick={() => handleSelectRepeater(rep)}
                  className="w-full text-left rounded border border-rule bg-desk hover:border-gold p-2 space-y-0.5 transition-colors"
                >
                  <div className="flex items-center justify-between gap-1">
                    <span className="text-xs font-semibold text-ink truncate">
                      {rep.callsign} · {rep.name}
                    </span>
                    <span className="shrink-0 text-[10px] font-mono-num font-bold text-gold">
                      {formatFrequency(rep.freq_hz, 3)}
                    </span>
                  </div>
                  <div className="flex items-center justify-between text-[10px] font-mono-num text-muted">
                    <span className="truncate">
                      {[rep.location, rep.country].filter(Boolean).join(', ') || 'Global'}
                    </span>
                    <span>
                      {[
                        rep.mode,
                        rep.tone ? `PL ${rep.tone}` : null,
                        rep.offset_hz
                          ? `${rep.offset_hz > 0 ? '+' : ''}${(rep.offset_hz / 1000).toFixed(0)}k`
                          : null,
                      ]
                        .filter(Boolean)
                        .join(' · ')}
                    </span>
                  </div>
                  {rep.notes && (
                    <div className="text-[10px] text-gc-slate truncate">{rep.notes}</div>
                  )}
                </button>
              ))}

            {(repSubTab === 'all' || repSubTab === 'sats') &&
              filteredSats.map((tx) => {
                const freq = tx.downlink_low ?? tx.uplink_low ?? 0;
                return (
                  <button
                    key={tx.uuid}
                    type="button"
                    onClick={() => handleSelectSatTx(tx)}
                    className="w-full text-left rounded border border-rule bg-desk hover:border-gold p-2 space-y-0.5 transition-colors"
                  >
                    <div className="flex items-center justify-between gap-1">
                      <span className="inline-flex items-center gap-1 text-xs font-semibold text-ink truncate">
                        <Satellite className="w-3 h-3 text-[var(--satnogs,#a78bfa)] shrink-0" />
                        <span className="truncate">
                          {tx.satellite_name || tx.description}
                        </span>
                      </span>
                      <span className="shrink-0 text-[10px] font-mono-num font-bold text-[var(--satnogs,#a78bfa)]">
                        {formatFrequency(freq, 3)}
                      </span>
                    </div>
                    <div className="flex items-center justify-between text-[10px] font-mono-num text-muted">
                      <span className="truncate">{tx.description}</span>
                      <span className="shrink-0 ml-1">
                        {[
                          tx.norad_cat_id ? `#${tx.norad_cat_id}` : null,
                          tx.mode,
                          tx.baud ? `${tx.baud}bd` : null,
                        ]
                          .filter(Boolean)
                          .join(' · ')}
                      </span>
                    </div>
                  </button>
                );
              })}

            {mergedRepeaters.length === 0 && filteredSats.length === 0 && (
              <div className="text-center py-8 text-xs text-muted">
                No matching repeaters or orbital transmitters.
              </div>
            )}
          </div>
        </div>
      )}

      {/* ===================================================================
          TAB 4: EiBi LIVE GLOBAL SHORTWAVE SCHEDULE
         =================================================================== */}
      {activeTab === 'eibi' && (
        <div className="flex-1 flex flex-col min-h-0">
          <div className="p-2 border-b border-rule bg-desk space-y-1.5 shrink-0">
            <div className="relative">
              <Search className="w-3.5 h-3.5 text-muted absolute left-2 top-1/2 -translate-y-1/2" />
              <input
                type="text"
                value={eibiQuery}
                onChange={(e) => setEibiQuery(e.target.value)}
                placeholder="Filter station, country, language, kHz..."
                className="w-full pl-7 pr-2 py-1 rounded border border-rule bg-paper text-xs text-ink placeholder:text-muted outline-none focus:border-gold"
              />
            </div>

            <div className="flex items-center justify-between gap-1 text-[10px] font-mono-num">
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  onClick={() => setEibiOnAirOnly((v) => !v)}
                  className={`inline-flex items-center gap-1 px-2 py-0.5 rounded border font-semibold ${
                    eibiOnAirOnly
                      ? 'border-forest bg-forest-bg text-forest'
                      : 'border-rule bg-paper text-muted hover:text-ink'
                  }`}
                >
                  <span
                    className={`w-1.5 h-1.5 rounded-full ${
                      eibiOnAirOnly ? 'bg-forest animate-pulse' : 'bg-muted'
                    }`}
                  />
                  ON AIR NOW
                </button>
                <button
                  type="button"
                  onClick={() => setEibiNearVfo((v) => !v)}
                  className={`inline-flex items-center gap-1 px-2 py-0.5 rounded border ${
                    eibiNearVfo
                      ? 'border-gold bg-paper-alt text-gold'
                      : 'border-rule bg-paper text-muted hover:text-ink'
                  }`}
                  title="Filter to stations within ±250 kHz of current VFO"
                >
                  <Crosshair className="w-2.5 h-2.5" />
                  Near VFO
                </button>
              </div>
              <span className="text-muted">
                {eibiLoading ? 'Loading...' : `${eibiList.length} entries`}
              </span>
            </div>
          </div>

          <div className="flex-1 overflow-y-auto p-2 space-y-1">
            {eibiList.map((entry, idx) => (
              <button
                key={`${entry.freq_khz}-${entry.station}-${entry.time_utc}-${idx}`}
                type="button"
                onClick={() => handleSelectEibi(entry)}
                className="w-full text-left rounded border border-rule bg-desk hover:border-gold p-2 transition-colors"
              >
                <div className="flex items-center justify-between gap-1.5">
                  <span className="text-xs font-semibold text-ink truncate">
                    {entry.station}
                  </span>
                  <div className="flex items-center gap-1 shrink-0">
                    {entry.on_air_now && (
                      <span className="px-1 py-0.5 rounded bg-forest-bg border border-forest text-forest text-[8px] font-mono-num font-bold">
                        ON AIR
                      </span>
                    )}
                    <span className="text-[11px] font-mono-num font-bold text-gold">
                      {entry.freq_khz.toFixed(1)} kHz
                    </span>
                  </div>
                </div>
                <div className="flex items-center justify-between text-[10px] font-mono-num text-muted mt-0.5">
                  <span>{entry.time_utc} UTC</span>
                  <span className="truncate ml-2">
                    {[entry.itu, entry.language, entry.target, entry.remarks]
                      .filter(Boolean)
                      .join(' · ')}
                  </span>
                </div>
              </button>
            ))}

            {!eibiLoading && eibiList.length === 0 && (
              <div className="text-center py-8 text-xs text-muted">
                No EiBi shortwave entries match the current filter.
              </div>
            )}
          </div>
        </div>
      )}

      {/* ===================================================================
          TAB 5: SAVED INTERCEPTS (BOOKMARKS)
         =================================================================== */}
      {activeTab === 'intercepts' && (
        <div className="flex-1 flex flex-col min-h-0">
          <div className="p-2 border-b border-rule bg-desk space-y-1.5 shrink-0">
            <div className="flex items-center gap-1.5">
              <div className="relative flex-1">
                <Search className="w-3.5 h-3.5 text-muted absolute left-2 top-1/2 -translate-y-1/2" />
                <input
                  type="text"
                  value={bmQuery}
                  onChange={(e) => setBmQuery(e.target.value)}
                  placeholder="Filter saved intercepts..."
                  className="w-full pl-7 pr-2 py-1 rounded border border-rule bg-paper text-xs text-ink placeholder:text-muted outline-none focus:border-gold"
                />
              </div>
              <button
                type="button"
                onClick={() => setInterceptLogOpen(true)}
                className="px-2 py-1 rounded border border-rule bg-paper text-[10px] font-mono-num text-gold hover:border-gold shrink-0"
              >
                Full Log
              </button>
            </div>
          </div>

          <div className="flex-1 overflow-y-auto p-2 space-y-1.5">
            {filteredBookmarks.map((bm) => (
              <div
                key={String(bm.id)}
                className="rounded border border-rule bg-desk p-2 space-y-1"
              >
                <div className="flex items-start justify-between gap-1.5">
                  <button
                    type="button"
                    onClick={() => handleRetuneBookmark(bm)}
                    className="text-left min-w-0 flex-1 group"
                    title="Click to retune to this saved intercept"
                  >
                    <div className="flex items-center gap-1">
                      <BookmarkIcon className="w-3 h-3 text-gold shrink-0" />
                      <span className="text-xs font-semibold text-ink group-hover:text-gold truncate">
                        {bm.title}
                      </span>
                    </div>
                    <div className="text-[10px] font-mono-num text-gold mt-0.5">
                      {formatFrequency(bm.freq_hz, 3)} · {bm.mode.toUpperCase()}
                      {bm.smeter_dbm != null ? ` · ${bm.smeter_dbm.toFixed(1)} dBm` : ''}
                    </div>
                  </button>

                  <button
                    type="button"
                    onClick={() => deleteBookmark(bm.id)}
                    className="p-1 rounded text-muted hover:text-crimson hover:bg-crimson-bg/50"
                    title="Delete intercept bookmark"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </div>

                {bm.receiver_name && (
                  <div className="text-[10px] text-muted truncate">
                    RX: {bm.receiver_name}
                  </div>
                )}

                {bm.notes && (
                  <p className="text-[11px] text-gc-slate leading-snug">{bm.notes}</p>
                )}

                {bm.tags.length > 0 && (
                  <div className="flex flex-wrap gap-1 pt-0.5">
                    {bm.tags.map((tag, idx) => (
                      <span
                        key={`${tag}-${idx}`}
                        className="px-1.5 py-0.5 rounded bg-paper-alt border border-rule text-[9px] font-mono-num text-gc-slate"
                      >
                        #{tag}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            ))}

            {filteredBookmarks.length === 0 && (
              <div className="text-center py-8 px-4 text-xs text-muted space-y-1">
                <div>No saved RF intercepts yet.</div>
                <div className="text-[10px]">
                  Click <span className="text-gold font-mono-num">Log</span> in the
                  Spectrum Analyzer toolbar to save a signal bookmark.
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
};

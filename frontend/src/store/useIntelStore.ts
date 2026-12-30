import { create } from 'zustand';
import { api } from '../api/client';
import {
  DEFAULT_PASSBANDS,
  type AppTheme,
  type BaseMapStyle,
  type Bookmark,
  type BookmarkCreate,
  type DemodMode,
  type DomainId,
  type EibiEntry,
  type GeoJSONFeatureCollection,
  type GeoPoint,
  type HealthStatus,
  type IntelReleasesResponse,
  type LayoutMode,
  type MapLayerId,
  type MapLayerState,
  type MapPresetId,
  type OsintAircraftMode,
  type OsintEventCategory,
  type OsintSatelliteGroup,
  type Passband,
  type PlatformModule,
  type ReceiverMatch,
  type Repeater,
  type SatelliteTrackMeta,
  type SatnogsStation,
  type SatnogsTransmitter,
  type SdrReceiver,
  type SmartTuneResult,
  type SpectrumBandsResponse,
  type StreamDriver,
  type StreamReceiverInfo,
  type StreamState,
  type StreetViewFov,
  type StreetViewTarget,
} from '../types/rf';

export interface MapFlyTarget {
  lat: number;
  lon: number;
  zoom?: number;
  pitch?: number;
  bearing?: number;
  ts: number;
}

let freqMatchDebounceTimer: ReturnType<typeof setTimeout> | null = null;
let matchRequestSeq = 0;

function cancelPendingFreqMatch(): void {
  if (freqMatchDebounceTimer !== null) {
    clearTimeout(freqMatchDebounceTimer);
    freqMatchDebounceTimer = null;
  }
}

export interface AutoConnectProgress {
  attempt: number;
  total: number;
  skipped: string[];
  currentName: string;
  lastReason?: string;
}

export function isLongLivedOpenSdr(rx: SdrReceiver): boolean {
  return rx.type === 'web888' || (rx.users_max ?? 0) >= 20;
}

function haversineKm(lat1: number, lon1: number, lat2: number, lon2: number): number {
  const R = 6371.0088;
  const toRad = (d: number) => (d * Math.PI) / 180;
  const dLat = toRad(lat2 - lat1);
  const dLon = toRad(lon2 - lon1);
  const a =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.atan2(Math.sqrt(a), Math.sqrt(Math.max(0, 1 - a)));
}

export function rankStreamableCandidates(
  receivers: SdrReceiver[],
  matchedReceivers: ReceiverMatch[],
  freqHz: number,
  maxCount = 8,
  anchor?: GeoPoint | null,
): SdrReceiver[] {
  const seenIds = new Set<string>();
  const seenUrls = new Set<string>();
  const out: SdrReceiver[] = [];

  const hasFreeSlot = (rx: SdrReceiver): boolean =>
    rx.users === null ||
    rx.users === undefined ||
    rx.users_max === null ||
    rx.users_max === undefined ||
    rx.users_max <= 0 ||
    rx.users < rx.users_max;

  const isEligible = (rx: SdrReceiver, checkBand: boolean): boolean => {
    if (!rx || rx.offline || !rx.online) return false;
    const isCompat =
      rx.streamable ||
      ((rx.type === 'kiwisdr' || rx.type === 'web888') && /^https?:\/\//i.test(rx.url));
    if (!isCompat) return false;
    if (checkBand && !(rx.freq_min_hz <= freqHz && freqHz <= rx.freq_max_hz)) {
      return false;
    }
    return true;
  };

  const pushUnique = (rx: SdrReceiver) => {
    if (out.length >= maxCount) return;
    const urlKey = (rx.url || '').trim().toLowerCase().replace(/\/+$/, '');
    if (seenIds.has(rx.id) || (urlKey && seenUrls.has(urlKey))) return;
    seenIds.add(rx.id);
    if (urlKey) seenUrls.add(urlKey);
    out.push(rx);
  };

  const hasValidAnchor =
    anchor !== null &&
    anchor !== undefined &&
    Number.isFinite(anchor.lat) &&
    Number.isFinite(anchor.lon);

  if (hasValidAnchor) {
    // Combine and deduplicate all eligible in-band receivers (both matched and global)
    const poolIds = new Set<string>();
    const poolUrls = new Set<string>();
    const pool: SdrReceiver[] = [];
    const addToPool = (rx: SdrReceiver) => {
      if (!isEligible(rx, true)) return;
      const urlKey = (rx.url || '').trim().toLowerCase().replace(/\/+$/, '');
      if (poolIds.has(rx.id) || (urlKey && poolUrls.has(urlKey))) return;
      poolIds.add(rx.id);
      if (urlKey) poolUrls.add(urlKey);
      pool.push(rx);
    };

    for (const m of matchedReceivers) {
      if (m.in_band) addToPool(m.receiver);
    }
    for (const rx of receivers) {
      addToPool(rx);
    }

    const distKm = (rx: SdrReceiver): number =>
      rx.lat !== null && rx.lon !== null
        ? haversineKm(anchor.lat, anchor.lon, rx.lat, rx.lon)
        : 20_000;

    const effectiveDist = (rx: SdrReceiver): number => {
      const d = distKm(rx);
      const freePenalty = hasFreeSlot(rx) ? 0 : 2500;
      const snr = rx.snr_hf ?? rx.snr_all ?? 0;
      const snrBonus = Math.min(200, Math.max(0, snr) * 4);
      const loadPenalty = ((rx.users ?? 0) / Math.max(1, rx.users_max ?? 4)) * 60;
      return d + freePenalty - snrBonus + loadPenalty;
    };

    const tier1 = pool
      .filter(isLongLivedOpenSdr)
      .sort((a, b) => effectiveDist(a) - effectiveDist(b));
    const tier2 = pool
      .filter((rx) => !isLongLivedOpenSdr(rx))
      .sort((a, b) => effectiveDist(a) - effectiveDist(b));

    const nearestTier1Dist = tier1.length > 0 ? distKm(tier1[0]) : Infinity;
    const closeFreeTier2 = tier2.filter((rx) => hasFreeSlot(rx) && distKm(rx) <= 1200);

    if (nearestTier1Dist > 3500 && closeFreeTier2.length > 0) {
      // Remote region without a nearby Web-888: interleave local <1200 km SDRs with nearest open-API Web-888s
      const maxLocal = Math.min(2, closeFreeTier2.length);
      for (let i = 0; i < Math.max(maxLocal, tier1.length); i++) {
        if (i < maxLocal) pushUnique(closeFreeTier2[i]);
        if (i < tier1.length) pushUnique(tier1[i]);
        if (out.length >= maxCount) break;
      }
      for (const rx of tier2) {
        pushUnique(rx);
        if (out.length >= maxCount) break;
      }
    } else {
      // Standard case: Tier 1 (Web-888 / >=20-slot open-API) nearest-first, then Tier 2 nearest-first
      for (const rx of tier1) {
        pushUnique(rx);
        if (out.length >= maxCount) break;
      }
      for (const rx of tier2) {
        pushUnique(rx);
        if (out.length >= maxCount) break;
      }
    }

    return out;
  }

  // Fallback without geo anchor: Tier 1 (matched -> global SNR/load), then Tier 2
  const sortGlobal = (list: SdrReceiver[]): SdrReceiver[] =>
    [...list].sort((a, b) => {
      const freeDiff = Number(hasFreeSlot(b)) - Number(hasFreeSlot(a));
      if (freeDiff !== 0) return freeDiff;
      const snrA = a.snr_hf ?? a.snr_all ?? -999;
      const snrB = b.snr_hf ?? b.snr_all ?? -999;
      if (snrB !== snrA) return snrB - snrA;
      const loadA = (a.users ?? 0) / Math.max(1, a.users_max ?? 4);
      const loadB = (b.users ?? 0) / Math.max(1, b.users_max ?? 4);
      return loadA - loadB;
    });

  const matchedInBand = matchedReceivers
    .filter((m) => m.in_band && isEligible(m.receiver, true))
    .map((m) => m.receiver);
  const globalInBand = sortGlobal(receivers.filter((rx) => isEligible(rx, true)));

  const matchedOpen = matchedInBand.filter(isLongLivedOpenSdr);
  for (const rx of matchedOpen) {
    if (hasFreeSlot(rx)) pushUnique(rx);
  }
  for (const rx of matchedOpen) {
    if (!hasFreeSlot(rx)) pushUnique(rx);
  }
  for (const rx of globalInBand) {
    if (isLongLivedOpenSdr(rx)) pushUnique(rx);
    if (out.length >= maxCount) break;
  }

  if (out.length < maxCount) {
    for (const rx of matchedInBand) {
      if (!isLongLivedOpenSdr(rx) && hasFreeSlot(rx)) pushUnique(rx);
    }
    for (const rx of matchedInBand) {
      if (!isLongLivedOpenSdr(rx) && !hasFreeSlot(rx)) pushUnique(rx);
    }
    for (const rx of globalInBand) {
      if (!isLongLivedOpenSdr(rx)) pushUnique(rx);
      if (out.length >= maxCount) break;
    }
  }

  return out;
}

export interface IntelStoreState {
  // Core RF Receiver & Stream State (LOCKED CONTRACT)
  receivers: SdrReceiver[];
  selectedReceiver: SdrReceiver | null;
  activeStreamReceiver: SdrReceiver | null;
  streamDriver: StreamDriver;
  streamCommandSeq: number;
  tunedFreqHz: number;
  demodMode: DemodMode;
  passband: Passband;
  smeterDbm: number | null;
  streamState: StreamState;
  streamError: string | null;
  isSimulated: boolean;
  streamReceiverInfo: StreamReceiverInfo | null;
  autoConnectQueue: SdrReceiver[];
  autoConnectProgress: AutoConnectProgress | null;

  // Spatial Targeting & Filtering (LOCKED CONTRACT)
  targetPin: GeoPoint | null;
  matchedReceivers: ReceiverMatch[];
  bandFilter: string | null;

  // Intelligence Catalogs (LOCKED CONTRACT)
  eibiEntries: EibiEntry[];
  repeaters: Repeater[];
  satnogsStations: SatnogsStation[];
  satnogsTransmitters: SatnogsTransmitter[];
  bookmarks: Bookmark[];
  spectrumBands: SpectrumBandsResponse | null;

  // Multi-Domain Live OSINT & Public Intelligence Overlays
  aircraftGeo: GeoJSONFeatureCollection;
  vesselsGeo: GeoJSONFeatureCollection;
  eventsGeo: GeoJSONFeatureCollection;
  satellitesGeo: GeoJSONFeatureCollection;
  satelliteTrackGeo: GeoJSONFeatureCollection;
  activeSatelliteTrackMeta: SatelliteTrackMeta | null;
  cablesGeo: GeoJSONFeatureCollection;
  intelPointsGeo: GeoJSONFeatureCollection;
  intelArcsGeo: GeoJSONFeatureCollection;
  intelSources: IntelReleasesResponse['sources'];
  aircraftMode: OsintAircraftMode;
  eventCategory: OsintEventCategory;
  satelliteGroup: OsintSatelliteGroup;
  intelCategory: string;
  osintLoading: Partial<Record<MapLayerId, boolean>>;

  // Loading & Telemetry
  receiversLoading: boolean;
  receiversUpdatedAt: string | null;
  receiversError: string | null;
  health: HealthStatus | null;
  platformModules: PlatformModule[];

  // Command Shell & Multi-Map UI State
  theme: AppTheme;
  activeDomain: DomainId;
  layoutMode: LayoutMode;
  rightDockOpen: boolean;
  settingsOpen: boolean;
  interceptLogOpen: boolean;
  helpOpen: boolean;
  activeMapPreset: MapPresetId | null;
  quickDecodeRequestedSeq: number;
  quickDecodeRequestedMode: string | null;
  quickDecodeRequestedTranslate: boolean | null;
  baseMap: BaseMapStyle;
  layers: Record<MapLayerId, MapLayerState>;
  mapCenter: GeoPoint;
  mapPitch: number;
  terrainExaggeration: number;
  streetViewTarget: StreetViewTarget | null;
  streetViewPickMode: boolean;
  streetViewFov: StreetViewFov | null;
  mapFlyTarget: MapFlyTarget | null;

  // Actions (LOCKED CONTRACT + Shell helpers)
  tuneToReceiver: (
    rx: SdrReceiver,
    freqHz?: number,
    mode?: DemodMode,
    passband?: Passband,
  ) => void;
  startAutoConnect: (
    candidates: SdrReceiver[],
    freqHz?: number,
    mode?: DemodMode,
    passband?: Passband,
  ) => boolean;
  advanceAutoConnect: (reason?: string) => boolean;
  clearAutoConnect: () => void;
  pinAndAutoConnect: (
    lat: number,
    lon: number,
    freqHz?: number,
    mode?: DemodMode,
    passband?: Passband,
  ) => Promise<boolean>;
  startSimulatedStream: (freqHz?: number, mode?: DemodMode) => void;
  disconnectStream: () => void;
  selectReceiver: (rx: SdrReceiver | null) => void;
  setTunedFreq: (hz: number) => void;
  smartTuneOrAutoHop: (
    freqHz: number,
    mode?: DemodMode,
    anchor?: GeoPoint | null,
    opts?: { passband?: Passband; reason?: string },
  ) => SmartTuneResult;
  requestQuickDecode: (mode?: string, opts?: { autoTranslate?: boolean }) => void;
  setDemodMode: (mode: DemodMode) => void;
  setPassband: (low: number, high: number) => void;
  setSmeterDbm: (dbm: number | null) => void;
  setStreamStatus: (
    state: StreamState,
    opts?: {
      error?: string | null;
      isSimulated?: boolean;
      receiverInfo?: StreamReceiverInfo | null;
    },
  ) => void;
  setBandFilter: (band: string | null) => void;
  setTargetPin: (lat: number, lon: number) => Promise<void>;
  clearTargetPin: () => void;
  flyToLocation: (
    lat: number,
    lon: number,
    zoom?: number,
    opts?: { pitch?: number; bearing?: number; enable3d?: boolean },
  ) => void;

  // Async Data Actions
  refreshReceivers: (force?: boolean) => Promise<void>;
  refreshSatnogs: () => Promise<void>;
  refreshRepeaters: () => Promise<void>;
  refreshEibi: (params?: {
    freq_khz?: number;
    tolerance_khz?: number;
    on_air_only?: boolean;
    q?: string;
    limit?: number;
  }) => Promise<void>;
  refreshSpectrumBands: () => Promise<void>;
  refreshBookmarks: () => Promise<void>;
  refreshHealth: () => Promise<void>;
  refreshAircraft: (opts?: { lat?: number; lon?: number }) => Promise<void>;
  refreshVessels: () => Promise<void>;
  refreshEvents: () => Promise<void>;
  refreshSatellites: () => Promise<void>;
  loadSatelliteTrack: (noradId: number | string) => Promise<void>;
  clearSatelliteTrack: () => void;
  refreshCables: () => Promise<void>;
  refreshIntelReleases: (force?: boolean) => Promise<void>;
  setAircraftMode: (mode: OsintAircraftMode) => void;
  setEventCategory: (cat: OsintEventCategory) => void;
  setSatelliteGroup: (group: OsintSatelliteGroup) => void;
  setIntelCategory: (cat: string) => void;
  bootstrapAll: () => Promise<void>;
  addBookmark: (data: BookmarkCreate) => Promise<Bookmark>;
  deleteBookmark: (id: string | number) => Promise<void>;

  // UI Actions
  setTheme: (theme: AppTheme) => void;
  setActiveDomain: (domain: DomainId) => void;
  setLayoutMode: (mode: LayoutMode) => void;
  setRightDockOpen: (open: boolean) => void;
  setSettingsOpen: (open: boolean) => void;
  setInterceptLogOpen: (open: boolean) => void;
  setHelpOpen: (open: boolean) => void;
  applyMapPreset: (preset: MapPresetId) => void;
  clearExtraLayers: () => void;
  setBaseMap: (style: BaseMapStyle) => void;
  setMapCenter: (lat: number, lon: number) => void;
  setMapPitch: (pitch: number) => void;
  setTerrainExaggeration: (exaggeration: number) => void;
  openStreetView: (target: StreetViewTarget) => void;
  closeStreetView: () => void;
  setStreetViewPickMode: (on: boolean) => void;
  setStreetViewFov: (fov: StreetViewFov | null) => void;
  toggleLayer: (layer: MapLayerId) => void;
  setLayerOpacity: (layer: MapLayerId, opacity: number) => void;
}

export const useIntelStore = create<IntelStoreState>((set, get) => ({
  receivers: [],
  selectedReceiver: null,
  activeStreamReceiver: null,
  streamDriver: 'kiwi',
  streamCommandSeq: 0,
  tunedFreqHz: 10_000_000,
  demodMode: 'am',
  passband: { ...DEFAULT_PASSBANDS.am },
  smeterDbm: null,
  streamState: 'disconnected',
  streamError: null,
  isSimulated: false,
  streamReceiverInfo: null,
  autoConnectQueue: [],
  autoConnectProgress: null,

  targetPin: null,
  matchedReceivers: [],
  bandFilter: null,

  eibiEntries: [],
  repeaters: [],
  satnogsStations: [],
  satnogsTransmitters: [],
  bookmarks: [],
  spectrumBands: null,

  aircraftGeo: { type: 'FeatureCollection', features: [] },
  vesselsGeo: { type: 'FeatureCollection', features: [] },
  eventsGeo: { type: 'FeatureCollection', features: [] },
  satellitesGeo: { type: 'FeatureCollection', features: [] },
  satelliteTrackGeo: { type: 'FeatureCollection', features: [] },
  activeSatelliteTrackMeta: null,
  cablesGeo: { type: 'FeatureCollection', features: [] },
  intelPointsGeo: { type: 'FeatureCollection', features: [] },
  intelArcsGeo: { type: 'FeatureCollection', features: [] },
  intelSources: {},
  aircraftMode: 'mil',
  eventCategory: 'all',
  satelliteGroup: 'all',
  intelCategory: 'all',
  osintLoading: {},

  receiversLoading: false,
  receiversUpdatedAt: null,
  receiversError: null,
  health: null,
  platformModules: [],

  theme: 'dark',
  activeDomain: 'rf',
  layoutMode: 'split',
  rightDockOpen: true,
  settingsOpen: false,
  interceptLogOpen: false,
  helpOpen: false,
  activeMapPreset: 'rf',
  quickDecodeRequestedSeq: 0,
  quickDecodeRequestedMode: null,
  quickDecodeRequestedTranslate: null,
  baseMap: 'dark',
  layers: {
    receivers: { visible: true, opacity: 0.95 },
    satnogs: { visible: true, opacity: 0.85 },
    repeaters: { visible: true, opacity: 0.9 },
    terminator: { visible: true, opacity: 0.42 },
    propagation: { visible: true, opacity: 0.8 },
    aircraft: { visible: false, opacity: 0.95 },
    vessels: { visible: false, opacity: 0.9 },
    events: { visible: false, opacity: 0.9 },
    satellites: { visible: false, opacity: 0.95 },
    cables: { visible: false, opacity: 0.65 },
    intel: { visible: false, opacity: 0.9 },
    terrain3d: { visible: true, opacity: 1.0 },
    buildings3d: { visible: true, opacity: 0.88 },
    models3d: { visible: true, opacity: 1.0 },
  },
  mapCenter: { lat: 26, lon: 10 },
  mapPitch: 0,
  terrainExaggeration: 1.5,
  streetViewTarget: null,
  streetViewPickMode: false,
  streetViewFov: null,
  mapFlyTarget: null,

  tuneToReceiver: (rx, freqHz, mode, passband) => {
    const cur = get();
    const defaultRxFreq =
      10_000_000 >= rx.freq_min_hz && 10_000_000 <= rx.freq_max_hz
        ? 10_000_000
        : Math.round((rx.freq_min_hz + rx.freq_max_hz) / 2);
    const nextFreq =
      freqHz !== undefined
        ? Math.max(3, Math.round(freqHz))
        : cur.tunedFreqHz >= rx.freq_min_hz && cur.tunedFreqHz <= rx.freq_max_hz
          ? cur.tunedFreqHz
          : defaultRxFreq;
    const nextMode = mode ?? cur.demodMode;
    const nextPassband = passband
      ? { low: Math.round(passband.low), high: Math.round(passband.high) }
      : mode !== undefined
        ? { ...DEFAULT_PASSBANDS[mode] }
        : cur.passband;

    // Both 'kiwisdr' and 'web888' speak the KiwiSDR protocol -> driver: 'kiwi'
    set({
      selectedReceiver: rx,
      activeStreamReceiver: rx,
      streamDriver: 'kiwi',
      streamCommandSeq: cur.streamCommandSeq + 1,
      tunedFreqHz: nextFreq,
      demodMode: nextMode,
      passband: nextPassband,
      streamState: 'connecting',
      streamError: null,
      isSimulated: false,
      smeterDbm: null,
      autoConnectQueue: [],
      autoConnectProgress: null,
    });
  },

  startAutoConnect: (candidates, freqHz, mode, passband) => {
    const deduped: SdrReceiver[] = [];
    const seen = new Set<string>();
    for (const rx of candidates) {
      if (!rx || seen.has(rx.id)) continue;
      seen.add(rx.id);
      deduped.push(rx);
      if (deduped.length >= 8) break;
    }
    if (deduped.length === 0) {
      set({ autoConnectQueue: [], autoConnectProgress: null });
      return false;
    }
    const cur = get();
    const first = deduped[0];
    const defaultRxFreq =
      10_000_000 >= first.freq_min_hz && 10_000_000 <= first.freq_max_hz
        ? 10_000_000
        : Math.round((first.freq_min_hz + first.freq_max_hz) / 2);
    const nextFreq =
      freqHz !== undefined
        ? Math.max(3, Math.round(freqHz))
        : cur.tunedFreqHz >= first.freq_min_hz && cur.tunedFreqHz <= first.freq_max_hz
          ? cur.tunedFreqHz
          : defaultRxFreq;
    const nextMode = mode ?? cur.demodMode;
    const nextPassband = passband
      ? { low: Math.round(passband.low), high: Math.round(passband.high) }
      : mode !== undefined
        ? { ...DEFAULT_PASSBANDS[mode] }
        : cur.passband;

    set({
      selectedReceiver: first,
      activeStreamReceiver: first,
      streamDriver: 'kiwi',
      streamCommandSeq: cur.streamCommandSeq + 1,
      tunedFreqHz: nextFreq,
      demodMode: nextMode,
      passband: nextPassband,
      streamState: 'connecting',
      streamError: null,
      isSimulated: false,
      smeterDbm: null,
      autoConnectQueue: deduped.slice(1),
      autoConnectProgress: {
        attempt: 1,
        total: deduped.length,
        skipped: [],
        currentName: first.name,
      },
    });
    return true;
  },

  advanceAutoConnect: (reason) => {
    const cur = get();
    if (cur.autoConnectQueue.length === 0) {
      set({ autoConnectQueue: [], autoConnectProgress: null });
      return false;
    }
    const [next, ...rest] = cur.autoConnectQueue;
    const prevProg = cur.autoConnectProgress;
    const failedName =
      prevProg?.currentName ?? cur.activeStreamReceiver?.name ?? 'Previous SDR';
    const skipped = [...(prevProg?.skipped ?? []), failedName];
    const attempt = (prevProg?.attempt ?? 1) + 1;
    const total = prevProg?.total ?? skipped.length + rest.length + 1;

    set({
      selectedReceiver: next,
      activeStreamReceiver: next,
      streamDriver: 'kiwi',
      streamCommandSeq: cur.streamCommandSeq + 1,
      streamState: 'connecting',
      streamError: null,
      isSimulated: false,
      smeterDbm: null,
      autoConnectQueue: rest,
      autoConnectProgress: {
        attempt,
        total,
        skipped,
        currentName: next.name,
        lastReason: reason,
      },
    });
    return true;
  },

  clearAutoConnect: () => set({ autoConnectQueue: [], autoConnectProgress: null }),

  pinAndAutoConnect: async (lat, lon, freqHz, mode, passband) => {
    const cur = get();
    const targetFreq =
      freqHz !== undefined
        ? Math.max(3, Math.min(300_000_000_000, Math.round(freqHz)))
        : cur.tunedFreqHz;
    const targetMode = mode ?? cur.demodMode;
    const targetPassband = passband
      ? { low: Math.round(passband.low), high: Math.round(passband.high) }
      : mode !== undefined
        ? { ...DEFAULT_PASSBANDS[mode] }
        : cur.passband;

    set({
      targetPin: { lat, lon },
      tunedFreqHz: targetFreq,
      demodMode: targetMode,
      passband: targetPassband,
    });

    cancelPendingFreqMatch();
    const reqSeq = ++matchRequestSeq;
    let matches: ReceiverMatch[] = [];
    try {
      const res = await api.matchReceivers(targetFreq, lat, lon, 12);
      if (reqSeq !== matchRequestSeq) return false;
      matches = res.matches;
      set({ matchedReceivers: matches });
    } catch {
      if (reqSeq === matchRequestSeq) set({ matchedReceivers: [] });
    }

    const candidates = rankStreamableCandidates(
      get().receivers,
      matches,
      targetFreq,
      8,
      { lat, lon },
    );
    if (candidates.length === 0) {
      return false;
    }
    return get().startAutoConnect(candidates, targetFreq, targetMode, targetPassband);
  },

  startSimulatedStream: (freqHz, mode) => {
    const cur = get();
    const nextFreq = freqHz !== undefined ? Math.max(3, Math.round(freqHz)) : cur.tunedFreqHz;
    const nextMode = mode ?? cur.demodMode;
    const nextPassband =
      mode !== undefined ? { ...DEFAULT_PASSBANDS[mode] } : cur.passband;

    set({
      activeStreamReceiver: null,
      streamDriver: 'simulated',
      streamCommandSeq: cur.streamCommandSeq + 1,
      tunedFreqHz: nextFreq,
      demodMode: nextMode,
      passband: nextPassband,
      streamState: 'connecting',
      streamError: null,
      isSimulated: true,
      smeterDbm: null,
      autoConnectQueue: [],
      autoConnectProgress: null,
    });
  },

  disconnectStream: () => {
    set((s) => ({
      activeStreamReceiver: null,
      streamState: 'disconnected',
      streamError: null,
      smeterDbm: null,
      streamReceiverInfo: null,
      isSimulated: false,
      streamCommandSeq: s.streamCommandSeq + 1,
      autoConnectQueue: [],
      autoConnectProgress: null,
    }));
  },

  selectReceiver: (rx) => set({ selectedReceiver: rx }),

  setTunedFreq: (hz) => {
    const clamped = Math.max(3, Math.min(300_000_000_000, Math.round(hz)));
    set({ tunedFreqHz: clamped });
    cancelPendingFreqMatch();
    if (!get().targetPin) return;
    freqMatchDebounceTimer = setTimeout(() => {
      freqMatchDebounceTimer = null;
      const latest = get();
      const pin = latest.targetPin;
      if (!pin) return;
      const reqSeq = ++matchRequestSeq;
      api
        .matchReceivers(latest.tunedFreqHz, pin.lat, pin.lon, 15)
        .then((res) => {
          if (reqSeq === matchRequestSeq && get().targetPin) {
            set({ matchedReceivers: res.matches });
          }
        })
        .catch(() => {
          // non-fatal background update
        });
    }, 450);
  },

  smartTuneOrAutoHop: (freqHz, mode, anchor, opts) => {
    const cur = get();
    const clamped = Math.max(3, Math.min(300_000_000_000, Math.round(freqHz)));
    const nextMode = mode ?? cur.demodMode;
    const nextPassband: Passband = opts?.passband
      ? {
          low: Math.round(opts.passband.low),
          high: Math.round(opts.passband.high),
        }
      : mode !== undefined
        ? { ...DEFAULT_PASSBANDS[mode] }
        : cur.passband;

    // Update VFO frequency/mode/passband immediately
    set({
      tunedFreqHz: clamped,
      demodMode: nextMode,
      passband: nextPassband,
    });

    // Keep target pin receiver matches fresh (debounced) if pinned
    cancelPendingFreqMatch();
    if (cur.targetPin) {
      freqMatchDebounceTimer = setTimeout(() => {
        freqMatchDebounceTimer = null;
        const latest = get();
        const pin = latest.targetPin;
        if (!pin) return;
        const reqSeq = ++matchRequestSeq;
        api
          .matchReceivers(latest.tunedFreqHz, pin.lat, pin.lon, 15)
          .then((res) => {
            if (reqSeq === matchRequestSeq && get().targetPin) {
              set({ matchedReceivers: res.matches });
            }
          })
          .catch(() => {
            // non-fatal background update
          });
      }, 450);
    }

    const effectiveAnchor = anchor ?? cur.targetPin ?? cur.mapCenter;
    const isLiveSession =
      (cur.streamState === 'connected' || cur.streamState === 'connecting') &&
      !cur.isSimulated &&
      cur.activeStreamReceiver !== null;

    if (isLiveSession && cur.activeStreamReceiver) {
      const rx = cur.activeStreamReceiver;
      const info = cur.streamReceiverInfo;
      const rxMin = info?.freq_min_hz ?? rx.freq_min_hz;
      const rxMax =
        info?.freq_max_hz ??
        (info?.bandwidth_hz
          ? (info.freq_offset_hz ?? 0) + info.bandwidth_hz
          : rx.freq_max_hz);
      const outOfBand = clamped < rxMin || clamped > rxMax;

      if (outOfBand) {
        const candidates = rankStreamableCandidates(
          cur.receivers,
          cur.matchedReceivers,
          clamped,
          8,
          effectiveAnchor,
        );
        if (candidates.length > 0) {
          get().startAutoConnect(candidates, clamped, nextMode);
          if (opts?.passband) {
            set({ passband: nextPassband });
          }
          return {
            switched: true,
            receiverName: candidates[0].name,
            noCoverage: false,
            reason: opts?.reason,
          };
        }
        return {
          switched: false,
          noCoverage: true,
          reason: opts?.reason,
        };
      }
      return { switched: false, noCoverage: false, reason: opts?.reason };
    }

    // Standby or simulated: report whether any public streamable SDR covers the target freq
    const candidates = rankStreamableCandidates(
      cur.receivers,
      cur.matchedReceivers,
      clamped,
      1,
      effectiveAnchor,
    );
    return {
      switched: false,
      noCoverage: cur.receivers.length > 0 && candidates.length === 0,
      reason: opts?.reason,
    };
  },

  requestQuickDecode: (mode, opts) =>
    set((s) => ({
      quickDecodeRequestedSeq: s.quickDecodeRequestedSeq + 1,
      quickDecodeRequestedMode: mode ?? 'auto',
      quickDecodeRequestedTranslate:
        opts?.autoTranslate !== undefined ? opts.autoTranslate : null,
    })),

  setDemodMode: (mode) =>
    set({
      demodMode: mode,
      passband: { ...DEFAULT_PASSBANDS[mode] },
    }),

  setPassband: (low, high) =>
    set({
      passband: { low: Math.round(low), high: Math.round(high) },
    }),

  setSmeterDbm: (dbm) => set({ smeterDbm: dbm }),

  setStreamStatus: (state, opts) =>
    set((cur) => ({
      streamState: state,
      streamError: opts?.error !== undefined ? opts.error : state === 'error' ? cur.streamError : null,
      isSimulated: opts?.isSimulated !== undefined ? opts.isSimulated : cur.isSimulated,
      streamReceiverInfo:
        opts?.receiverInfo !== undefined ? opts.receiverInfo : cur.streamReceiverInfo,
      ...(state === 'connected'
        ? { autoConnectQueue: [], autoConnectProgress: null }
        : {}),
    })),

  setBandFilter: (band) => set({ bandFilter: band }),

  setTargetPin: async (lat, lon) => {
    cancelPendingFreqMatch();
    const reqSeq = ++matchRequestSeq;
    const freqHz = get().tunedFreqHz;
    set({ targetPin: { lat, lon } });
    try {
      const res = await api.matchReceivers(freqHz, lat, lon, 15);
      if (reqSeq === matchRequestSeq && get().targetPin) {
        set({ matchedReceivers: res.matches });
      }
    } catch {
      if (reqSeq === matchRequestSeq) set({ matchedReceivers: [] });
    }
  },

  clearTargetPin: () => {
    cancelPendingFreqMatch();
    matchRequestSeq += 1;
    set({ targetPin: null, matchedReceivers: [] });
  },

  flyToLocation: (lat, lon, zoom = 6, opts) => {
    set((s) => {
      const nextLayers = opts?.enable3d
        ? {
            ...s.layers,
            terrain3d: { ...s.layers.terrain3d, visible: true },
            buildings3d: { ...s.layers.buildings3d, visible: true },
            models3d: { ...s.layers.models3d, visible: true },
          }
        : s.layers;
      return {
        layers: nextLayers,
        ...(opts?.pitch !== undefined ? { mapPitch: opts.pitch } : {}),
        mapFlyTarget: {
          lat,
          lon,
          zoom,
          pitch: opts?.pitch,
          bearing: opts?.bearing,
          ts: Date.now(),
        },
      };
    });
  },

  refreshReceivers: async (force = false) => {
    set({ receiversLoading: true, receiversError: null });
    try {
      const res = force
        ? await api.refreshReceivers()
        : await api.getReceivers({ limit: 2500 });
      set({
        receivers: res.receivers,
        receiversUpdatedAt: res.updated_at,
        receiversLoading: false,
      });
    } catch (err) {
      set({
        receiversLoading: false,
        receiversError: err instanceof Error ? err.message : 'Failed to load receivers',
      });
    }
  },

  refreshSatnogs: async () => {
    const [stationsRes, txRes] = await Promise.allSettled([
      api.getSatnogsStations({ limit: 500 }),
      api.getSatnogsTransmitters({ limit: 1000 }),
    ]);
    if (stationsRes.status === 'fulfilled') {
      set({ satnogsStations: stationsRes.value });
    }
    if (txRes.status === 'fulfilled') {
      set({ satnogsTransmitters: txRes.value });
    }
  },

  refreshRepeaters: async () => {
    try {
      const list = await api.getRepeaters({ limit: 500 });
      set({ repeaters: list });
    } catch {
      // handled gracefully
    }
  },

  refreshEibi: async (params) => {
    try {
      const entries = await api.getEibi({ limit: 500, ...params });
      set({ eibiEntries: entries });
    } catch {
      // handled gracefully
    }
  },

  refreshSpectrumBands: async () => {
    try {
      const bands = await api.getSpectrumBands();
      set({ spectrumBands: bands });
    } catch {
      // handled gracefully
    }
  },

  refreshBookmarks: async () => {
    try {
      const bookmarks = await api.getBookmarks();
      set({ bookmarks });
    } catch {
      // handled gracefully
    }
  },

  refreshHealth: async () => {
    const [healthRes, modsRes] = await Promise.allSettled([
      api.getHealth(),
      api.getPlatformModules(),
    ]);
    if (healthRes.status === 'fulfilled') {
      set({ health: healthRes.value });
    } else {
      set({ health: { status: 'offline' } });
    }
    if (modsRes.status === 'fulfilled') {
      set({ platformModules: modsRes.value });
    }
  },

  refreshAircraft: async (opts) => {
    const st = get();
    if (!st.health?.routers?.osint_http) return;
    set((s) => ({ osintLoading: { ...s.osintLoading, aircraft: true } }));
    try {
      let params: {
        mode: OsintAircraftMode;
        lat?: number;
        lon?: number;
        dist_nm?: number;
      };
      if (st.aircraftMode === 'area') {
        const anchor =
          opts?.lat !== undefined && opts?.lon !== undefined
            ? { lat: opts.lat, lon: opts.lon }
            : st.targetPin ?? st.mapCenter;
        params = {
          mode: 'area',
          lat: Number(anchor.lat.toFixed(4)),
          lon: Number(anchor.lon.toFixed(4)),
          dist_nm: 250,
        };
      } else {
        params = { mode: st.aircraftMode };
      }
      const fc = await api.getOsintAircraft(params);
      set((s) => ({
        aircraftGeo: fc,
        osintLoading: { ...s.osintLoading, aircraft: false },
      }));
    } catch {
      set((s) => ({ osintLoading: { ...s.osintLoading, aircraft: false } }));
    }
  },

  refreshVessels: async () => {
    if (!get().health?.routers?.osint_http) return;
    set((s) => ({ osintLoading: { ...s.osintLoading, vessels: true } }));
    try {
      const fc = await api.getOsintVessels({ limit: 500 });
      set((s) => ({
        vesselsGeo: fc,
        osintLoading: { ...s.osintLoading, vessels: false },
      }));
    } catch {
      set((s) => ({ osintLoading: { ...s.osintLoading, vessels: false } }));
    }
  },

  refreshEvents: async () => {
    const st = get();
    if (!st.health?.routers?.osint_http) return;
    set((s) => ({ osintLoading: { ...s.osintLoading, events: true } }));
    try {
      const fc = await api.getOsintEvents({ category: st.eventCategory });
      set((s) => ({
        eventsGeo: fc,
        osintLoading: { ...s.osintLoading, events: false },
      }));
    } catch {
      set((s) => ({ osintLoading: { ...s.osintLoading, events: false } }));
    }
  },

  refreshSatellites: async () => {
    const st = get();
    if (!st.health?.routers?.osint_http) return;
    set((s) => ({ osintLoading: { ...s.osintLoading, satellites: true } }));
    try {
      const fc = await api.getOsintSatellites({ group: st.satelliteGroup });
      set((s) => ({
        satellitesGeo: fc,
        osintLoading: { ...s.osintLoading, satellites: false },
      }));
    } catch {
      set((s) => ({ osintLoading: { ...s.osintLoading, satellites: false } }));
    }
  },

  loadSatelliteTrack: async (noradId) => {
    if (!get().health?.routers?.osint_http) return;
    try {
      const fc = await api.getOsintSatelliteTrack(noradId, {
        minutes: 90,
        include_footprint: true,
        include_satnogs: true,
      });
      const meta = fc.metadata as SatelliteTrackMeta | undefined;
      set({
        satelliteTrackGeo: fc,
        activeSatelliteTrackMeta: meta
          ? {
              norad_id: Number(meta.norad_id ?? noradId),
              name: String(meta.name ?? `NORAD ${noradId}`),
              groups: meta.groups,
              duration_min: meta.duration_min ?? 90,
              satnogs_db_url: meta.satnogs_db_url,
              satnogs_transmitters: Array.isArray(meta.satnogs_transmitters)
                ? meta.satnogs_transmitters
                : [],
            }
          : { norad_id: Number(noradId), name: `NORAD ${noradId}`, duration_min: 90 },
      });
    } catch {
      set({
        satelliteTrackGeo: { type: 'FeatureCollection', features: [] },
        activeSatelliteTrackMeta: null,
      });
    }
  },

  clearSatelliteTrack: () =>
    set({
      satelliteTrackGeo: { type: 'FeatureCollection', features: [] },
      activeSatelliteTrackMeta: null,
    }),

  refreshCables: async () => {
    if (!get().health?.routers?.osint_http) return;
    set((s) => ({ osintLoading: { ...s.osintLoading, cables: true } }));
    try {
      const fc = await api.getOsintCables();
      set((s) => ({
        cablesGeo: fc,
        osintLoading: { ...s.osintLoading, cables: false },
      }));
    } catch {
      set((s) => ({ osintLoading: { ...s.osintLoading, cables: false } }));
    }
  },

  refreshIntelReleases: async (force = false) => {
    const st = get();
    if (!st.health?.routers?.intel_http) return;
    set((s) => ({ osintLoading: { ...s.osintLoading, intel: true } }));
    try {
      const category = st.intelCategory === 'all' ? undefined : st.intelCategory;
      const res = force
        ? await api.refreshIntelReleases({ category, limit: 150 })
        : await api.getIntelReleases({ category, limit: 150 });
      set((s) => ({
        intelPointsGeo: res.features,
        intelArcsGeo: res.arcs,
        intelSources: res.sources,
        osintLoading: { ...s.osintLoading, intel: false },
      }));
    } catch {
      set((s) => ({ osintLoading: { ...s.osintLoading, intel: false } }));
    }
  },

  setAircraftMode: (mode) => {
    set({ aircraftMode: mode });
    if (get().layers.aircraft.visible) {
      void get().refreshAircraft();
    }
  },

  setEventCategory: (cat) => {
    set({ eventCategory: cat });
    if (get().layers.events.visible) {
      void get().refreshEvents();
    }
  },

  setSatelliteGroup: (group) => {
    set({ satelliteGroup: group });
    if (get().layers.satellites.visible) {
      void get().refreshSatellites();
    }
  },

  setIntelCategory: (cat) => {
    set({ intelCategory: cat });
    if (get().layers.intel.visible || get().activeDomain === 'intel') {
      void get().refreshIntelReleases(false);
    }
  },

  bootstrapAll: async () => {
    const state = get();
    await Promise.allSettled([
      state.refreshHealth(),
      state.refreshReceivers(false),
      state.refreshSpectrumBands(),
      state.refreshRepeaters(),
      state.refreshSatnogs(),
      state.refreshEibi({ on_air_only: true, limit: 300 }),
      state.refreshBookmarks(),
    ]);
  },

  addBookmark: async (data) => {
    const created = await api.createBookmark(data);
    set((s) => ({ bookmarks: [created, ...s.bookmarks] }));
    return created;
  },

  deleteBookmark: async (id) => {
    await api.deleteBookmark(id);
    set((s) => ({
      bookmarks: s.bookmarks.filter((b) => String(b.id) !== String(id)),
    }));
  },

  setTheme: (theme) => {
    if (typeof document !== 'undefined') {
      document.documentElement.setAttribute('data-theme', theme);
    }
    try {
      window.localStorage.setItem('ri_theme', theme);
    } catch {
      // ignore storage failure
    }
    set({ theme });
  },
  setActiveDomain: (domain) => {
    set({ activeDomain: domain });
    const st = get();
    const domainToLayer: Partial<Record<DomainId, MapLayerId>> = {
      aviation: 'aircraft',
      maritime: 'vessels',
      satellites: 'satellites',
      events: 'events',
      cyber: 'cables',
      intel: 'intel',
    };
    const targetLayer = domainToLayer[domain];
    if (!targetLayer) return;
    const mounted =
      targetLayer === 'intel'
        ? Boolean(st.health?.routers?.intel_http)
        : Boolean(st.health?.routers?.osint_http);
    if (!mounted) return;
    if (!st.layers[targetLayer].visible) {
      st.toggleLayer(targetLayer);
    } else {
      if (targetLayer === 'aircraft') void st.refreshAircraft();
      if (targetLayer === 'vessels') void st.refreshVessels();
      if (targetLayer === 'events') void st.refreshEvents();
      if (targetLayer === 'satellites') void st.refreshSatellites();
      if (targetLayer === 'cables') void st.refreshCables();
      if (targetLayer === 'intel') void st.refreshIntelReleases();
    }
  },
  setLayoutMode: (mode) => set({ layoutMode: mode }),
  setRightDockOpen: (open) => set({ rightDockOpen: open }),
  setSettingsOpen: (open) => set({ settingsOpen: open }),
  setInterceptLogOpen: (open) => set({ interceptLogOpen: open }),
  setHelpOpen: (open) => set({ helpOpen: open }),

  applyMapPreset: (preset) => {
    const cur = get();
    const osintReady = Boolean(cur.health?.routers?.osint_http);
    const intelReady = Boolean(cur.health?.routers?.intel_http);

    const presetOn: Record<MapPresetId, MapLayerId[]> = {
      rf: ['receivers', 'satnogs', 'repeaters', 'terminator', 'propagation'],
      military: ['aircraft', 'events', 'satellites', 'intel', 'terminator', 'receivers'],
      maritime: ['vessels', 'cables', 'repeaters', 'receivers', 'terminator'],
      space: ['satellites', 'satnogs', 'intel', 'terminator'],
    };

    const enabledSet = new Set<MapLayerId>(presetOn[preset]);
    const preserve3d = new Set<MapLayerId>(['terrain3d', 'buildings3d', 'models3d']);
    const nextLayers: Record<MapLayerId, MapLayerState> = { ...cur.layers };
    for (const id of Object.keys(nextLayers) as MapLayerId[]) {
      if (preserve3d.has(id)) continue;
      const wantsOn = enabledSet.has(id);
      const isOsintLayer =
        id === 'aircraft' ||
        id === 'vessels' ||
        id === 'events' ||
        id === 'satellites' ||
        id === 'cables';
      const allowed =
        id === 'intel' ? intelReady : isOsintLayer ? osintReady : true;
      nextLayers[id] = {
        ...nextLayers[id],
        visible: wantsOn && allowed,
      };
    }

    const patch: Partial<IntelStoreState> = {
      layers: nextLayers,
      activeMapPreset: preset,
    };
    if (preset === 'military') {
      patch.aircraftMode = 'mil';
      patch.satelliteGroup = 'military';
    } else if (preset === 'space') {
      patch.satelliteGroup = 'all';
    }
    set(patch);

    const st = get();
    if (nextLayers.aircraft.visible) void st.refreshAircraft();
    if (nextLayers.vessels.visible) void st.refreshVessels();
    if (nextLayers.events.visible) void st.refreshEvents();
    if (nextLayers.satellites.visible) void st.refreshSatellites();
    if (nextLayers.cables.visible && st.cablesGeo.features.length === 0) {
      void st.refreshCables();
    }
    if (nextLayers.intel.visible) void st.refreshIntelReleases(false);
  },

  clearExtraLayers: () => {
    const cur = get();
    const keepOn = new Set<MapLayerId>(['receivers', 'terminator', 'propagation']);
    const preserve3d = new Set<MapLayerId>(['terrain3d', 'buildings3d', 'models3d']);
    const nextLayers: Record<MapLayerId, MapLayerState> = { ...cur.layers };
    for (const id of Object.keys(nextLayers) as MapLayerId[]) {
      if (preserve3d.has(id)) continue;
      nextLayers[id] = {
        ...nextLayers[id],
        visible: keepOn.has(id),
      };
    }
    set({
      layers: nextLayers,
      activeMapPreset: null,
      bandFilter: null,
      satelliteTrackGeo: { type: 'FeatureCollection', features: [] },
      activeSatelliteTrackMeta: null,
    });
  },

  setBaseMap: (style) => set({ baseMap: style }),
  setMapCenter: (lat, lon) => set({ mapCenter: { lat, lon } }),
  setMapPitch: (pitch) => set({ mapPitch: Math.max(0, Math.min(82, Math.round(pitch))) }),
  setTerrainExaggeration: (exaggeration) =>
    set({ terrainExaggeration: Math.max(0.5, Math.min(3.5, exaggeration)) }),
  openStreetView: (target) =>
    set({
      streetViewTarget: target,
      streetViewPickMode: false,
      streetViewFov: {
        lat: target.lat,
        lon: target.lon,
        heading: target.heading ?? 0,
        fovDeg: 75,
      },
    }),
  closeStreetView: () =>
    set({
      streetViewTarget: null,
      streetViewFov: null,
    }),
  setStreetViewPickMode: (on) => set({ streetViewPickMode: on }),
  setStreetViewFov: (fov) => set({ streetViewFov: fov }),

  toggleLayer: (layer) => {
    const nextVisible = !get().layers[layer].visible;
    set((s) => ({
      activeMapPreset: null,
      layers: {
        ...s.layers,
        [layer]: {
          ...s.layers[layer],
          visible: nextVisible,
        },
      },
    }));
    if (nextVisible) {
      const st = get();
      if (layer === 'aircraft') void st.refreshAircraft();
      if (layer === 'vessels') void st.refreshVessels();
      if (layer === 'events') void st.refreshEvents();
      if (layer === 'satellites') void st.refreshSatellites();
      if (layer === 'cables' && st.cablesGeo.features.length === 0) void st.refreshCables();
      if (layer === 'intel') void st.refreshIntelReleases();
    }
  },

  setLayerOpacity: (layer, opacity) =>
    set((s) => ({
      layers: {
        ...s.layers,
        [layer]: {
          ...s.layers[layer],
          opacity: Math.max(0.05, Math.min(1, opacity)),
        },
      },
    })),
}));

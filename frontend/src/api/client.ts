import type {
  AircraftAtcResponse,
  Bookmark,
  BookmarkCreate,
  CustomReceiverCreate,
  EibiEntry,
  GeoJSONFeatureCollection,
  HealthStatus,
  IntelReleasesResponse,
  OsintAircraftMode,
  OsintEventCategory,
  OsintSatelliteGroup,
  PlatformModule,
  ReceiverMatch,
  ReceiverMatchResponse,
  ReceiversResponse,
  Repeater,
  RepeaterBookResponse,
  RepeaterCreate,
  SatnogsStation,
  SatnogsTransmitter,
  SdrReceiver,
  SpectrumBandsResponse,
  SpectrumIdentifyResponse,
  StreetViewResponse,
  TranslationResponse,
} from '../types/rf';

const API_BASE = '/api';

async function requestJson<T>(
  path: string,
  init?: RequestInit,
): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      ...(init?.body instanceof FormData ? {} : { 'Content-Type': 'application/json' }),
      ...(init?.headers ?? {}),
    },
  });
  if (!res.ok) {
    let detail = `HTTP ${res.status} ${res.statusText}`;
    try {
      const payload = await res.json();
      if (typeof payload?.detail === 'string') {
        detail = payload.detail;
      } else if (typeof payload?.message === 'string') {
        detail = payload.message;
      }
    } catch {
      // ignore non-JSON error body
    }
    throw new Error(detail);
  }
  return (await res.json()) as T;
}

function toQuery(params: Record<string, string | number | boolean | undefined | null>): string {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== '') {
      qs.set(k, String(v));
    }
  }
  const str = qs.toString();
  return str ? `?${str}` : '';
}

function normalizeReceiver(raw: Record<string, unknown>): SdrReceiver {
  const offline =
    typeof raw.offline === 'boolean'
      ? raw.offline
      : typeof raw.offline === 'string'
        ? raw.offline.toLowerCase() === 'yes' || raw.offline.toLowerCase() === 'true'
        : typeof raw.online === 'boolean'
          ? !raw.online
          : false;
  const online = typeof raw.online === 'boolean' ? raw.online : !offline;
  const latVal = raw.lat !== undefined && raw.lat !== null ? Number(raw.lat) : null;
  const lonVal = raw.lon !== undefined && raw.lon !== null ? Number(raw.lon) : null;
  const freqMin = Number(raw.freq_min_hz ?? 0);
  const freqMax = Number(raw.freq_max_hz ?? 30_000_000);
  const url = String(raw.url ?? '');
  const type = String(raw.type ?? 'kiwisdr').toLowerCase();
  const isKiwiCompat = type === 'kiwisdr' || type === 'web888';
  const streamable =
    typeof raw.streamable === 'boolean'
      ? raw.streamable
      : online && isKiwiCompat && /^https?:\/\//i.test(url);
  const freqOffset =
    raw.freq_offset_hz !== undefined && raw.freq_offset_hz !== null
      ? Number(raw.freq_offset_hz)
      : null;

  return {
    id: String(raw.id ?? url ?? Math.random().toString(36).slice(2)),
    name: String(raw.name ?? raw.location ?? url ?? 'Unknown SDR'),
    type,
    url,
    lat: latVal !== null && Number.isFinite(latVal) ? latVal : null,
    lon: lonVal !== null && Number.isFinite(lonVal) ? lonVal : null,
    grid: (raw.grid as string | null) ?? null,
    location: (raw.location as string | null) ?? (raw.loc as string | null) ?? null,
    antenna: (raw.antenna as string | null) ?? null,
    sdr_hw: (raw.sdr_hw as string | null) ?? null,
    bands: (raw.bands as string | null) ?? null,
    freq_min_hz: Number.isFinite(freqMin) ? freqMin : 0,
    freq_max_hz: Number.isFinite(freqMax) && freqMax > 0 ? freqMax : 30_000_000,
    freq_offset_hz: freqOffset !== null && Number.isFinite(freqOffset) ? freqOffset : null,
    users: raw.users !== undefined && raw.users !== null ? Number(raw.users) : null,
    users_max:
      raw.users_max !== undefined && raw.users_max !== null ? Number(raw.users_max) : null,
    snr_all:
      raw.snr_all !== undefined && raw.snr_all !== null
        ? Number(raw.snr_all)
        : raw.snr !== undefined && raw.snr !== null
          ? Number(raw.snr)
          : null,
    snr_hf: raw.snr_hf !== undefined && raw.snr_hf !== null ? Number(raw.snr_hf) : null,
    offline,
    online,
    streamable,
    source: raw.source ? String(raw.source) : undefined,
    is_custom: Boolean(raw.is_custom),
  };
}

function normalizeBookmark(raw: Record<string, unknown>): Bookmark {
  let tags: string[] = [];
  if (Array.isArray(raw.tags)) {
    tags = raw.tags.map(String);
  } else if (typeof raw.tags_json === 'string') {
    try {
      const parsed = JSON.parse(raw.tags_json);
      if (Array.isArray(parsed)) tags = parsed.map(String);
    } catch {
      tags = [];
    }
  }
  return {
    id: (raw.id as string | number) ?? '',
    title: String(raw.title ?? 'Untitled Intercept'),
    freq_hz: Number(raw.freq_hz ?? 0),
    mode: String(raw.mode ?? 'am'),
    receiver_id: (raw.receiver_id as string | null) ?? null,
    receiver_name: (raw.receiver_name as string | null) ?? null,
    lat: raw.lat !== undefined && raw.lat !== null ? Number(raw.lat) : null,
    lon: raw.lon !== undefined && raw.lon !== null ? Number(raw.lon) : null,
    smeter_dbm:
      raw.smeter_dbm !== undefined && raw.smeter_dbm !== null
        ? Number(raw.smeter_dbm)
        : null,
    tags,
    notes: (raw.notes as string | null) ?? null,
    created_at: String(raw.created_at ?? new Date().toISOString()),
  };
}

function normalizeEibi(raw: Record<string, unknown>): EibiEntry {
  const freqKhz = Number(raw.freq_khz ?? Number(raw.freq_hz ?? 0) / 1000);
  const freqHz = Number(raw.freq_hz ?? Math.round(freqKhz * 1000));
  return {
    freq_khz: freqKhz,
    freq_hz: freqHz,
    time_utc: String(raw.time_utc ?? raw.time ?? ''),
    days: raw.days ? String(raw.days) : undefined,
    itu: raw.itu ? String(raw.itu) : undefined,
    station: String(raw.station ?? raw.name ?? 'Unknown'),
    language: raw.language ? String(raw.language) : raw.lng ? String(raw.lng) : undefined,
    target: raw.target ? String(raw.target) : undefined,
    remarks: raw.remarks ? String(raw.remarks) : undefined,
    on_air_now: Boolean(raw.on_air_now),
  };
}

function normalizeMatch(raw: Record<string, unknown>): ReceiverMatch {
  const rxRaw = (raw.receiver as Record<string, unknown>) ?? raw;
  return {
    receiver: normalizeReceiver(rxRaw),
    distance_km: Number(raw.distance_km ?? 0),
    bearing_deg: Number(raw.bearing_deg ?? 0),
    score: Number(raw.score ?? 0),
    in_band: Boolean(raw.in_band ?? true),
    propagation_mode: String(raw.propagation_mode ?? 'skywave_hf'),
    propagation_note: String(raw.propagation_note ?? ''),
  };
}

export const api = {
  // Platform & Geo
  async getHealth(): Promise<HealthStatus> {
    return requestJson<HealthStatus>('/health');
  },

  async getPlatformModules(): Promise<PlatformModule[]> {
    const res = await requestJson<PlatformModule[] | { modules: PlatformModule[] }>(
      '/platform/modules',
    );
    return Array.isArray(res) ? res : (res.modules ?? []);
  },

  async getTerminator(): Promise<GeoJSONFeatureCollection> {
    return requestJson<GeoJSONFeatureCollection>('/geo/terminator');
  },

  async getRangeRings(
    lat: number,
    lon: number,
    freqHz: number,
  ): Promise<GeoJSONFeatureCollection> {
    return requestJson<GeoJSONFeatureCollection>(
      `/geo/range-rings${toQuery({ lat, lon, freq_hz: freqHz })}`,
    );
  },

  // Receivers
  async getReceivers(params?: {
    band?: string;
    freq_hz?: number;
    online_only?: boolean;
    type?: string;
    q?: string;
    limit?: number;
  }): Promise<ReceiversResponse> {
    const raw = await requestJson<Record<string, unknown>>(
      `/rf/receivers${toQuery(params ?? {})}`,
    );
    const list = Array.isArray(raw.receivers)
      ? (raw.receivers as Record<string, unknown>[]).map(normalizeReceiver)
      : [];
    return {
      total: Number(raw.total ?? list.length),
      online: Number(raw.online ?? list.filter((r) => r.online).length),
      streamable: Number(raw.streamable ?? list.filter((r) => r.streamable).length),
      updated_at: (raw.updated_at as string | null) ?? null,
      sources: (raw.sources as Record<string, unknown>) ?? {},
      receivers: list,
    };
  },

  async refreshReceivers(): Promise<ReceiversResponse> {
    const raw = await requestJson<Record<string, unknown>>('/rf/receivers/refresh', {
      method: 'POST',
    });
    const list = Array.isArray(raw.receivers)
      ? (raw.receivers as Record<string, unknown>[]).map(normalizeReceiver)
      : [];
    return {
      total: Number(raw.total ?? list.length),
      online: Number(raw.online ?? list.filter((r) => r.online).length),
      streamable: Number(raw.streamable ?? list.filter((r) => r.streamable).length),
      updated_at: (raw.updated_at as string | null) ?? new Date().toISOString(),
      sources: (raw.sources as Record<string, unknown>) ?? {},
      receivers: list,
    };
  },

  async addCustomReceiver(payload: CustomReceiverCreate): Promise<SdrReceiver> {
    const raw = await requestJson<Record<string, unknown>>('/rf/receivers/custom', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
    return normalizeReceiver(
      (raw.receiver as Record<string, unknown>) ?? raw,
    );
  },

  async deleteCustomReceiver(id: string): Promise<void> {
    await requestJson(`/rf/receivers/custom/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    });
  },

  // SatNOGS
  async getSatnogsStations(params?: {
    q?: string;
    limit?: number;
  }): Promise<SatnogsStation[]> {
    const raw = await requestJson<SatnogsStation[] | { stations: SatnogsStation[] }>(
      `/rf/satnogs/stations${toQuery(params ?? {})}`,
    );
    return Array.isArray(raw) ? raw : (raw.stations ?? []);
  },

  async getSatnogsTransmitters(params?: {
    freq_hz?: number;
    q?: string;
    limit?: number;
  }): Promise<SatnogsTransmitter[]> {
    const raw = await requestJson<
      SatnogsTransmitter[] | { transmitters: SatnogsTransmitter[] }
    >(`/rf/satnogs/transmitters${toQuery(params ?? {})}`);
    return Array.isArray(raw) ? raw : (raw.transmitters ?? []);
  },

  // EiBi Shortwave Schedule
  async getEibi(params?: {
    freq_khz?: number;
    tolerance_khz?: number;
    on_air_only?: boolean;
    q?: string;
    limit?: number;
  }): Promise<EibiEntry[]> {
    const raw = await requestJson<
      Record<string, unknown>[] | { entries: Record<string, unknown>[] }
    >(`/rf/eibi${toQuery(params ?? {})}`);
    const arr = Array.isArray(raw) ? raw : (raw.entries ?? []);
    return arr.map(normalizeEibi);
  },

  // Full Spectrum Reference & Identification
  async getSpectrumBands(): Promise<SpectrumBandsResponse> {
    const raw = await requestJson<Record<string, unknown>>('/rf/spectrum/bands');
    return {
      itu_bands: (raw.itu_bands ?? raw.bands ?? []) as SpectrumBandsResponse['itu_bands'],
      allocations: (raw.allocations ??
        raw.sub_allocations ??
        []) as SpectrumBandsResponse['allocations'],
      modes: (raw.modes ??
        raw.mode_profiles ??
        []) as SpectrumBandsResponse['modes'],
    };
  },

  async identifyFrequency(
    freqHz: number,
    lat?: number,
    lon?: number,
  ): Promise<SpectrumIdentifyResponse> {
    const raw = await requestJson<Record<string, unknown>>(
      `/rf/spectrum/identify${toQuery({ freq_hz: Math.round(freqHz), lat, lon })}`,
    );
    const eibiRaw = (raw.eibi_matches ?? raw.eibi ?? []) as Record<string, unknown>[];
    const nearestRaw = (raw.nearest_receivers ?? raw.matches ?? []) as Record<
      string,
      unknown
    >[];
    return {
      freq_hz: Number(raw.freq_hz ?? freqHz),
      freq_khz: Number(raw.freq_khz ?? freqHz / 1000),
      freq_mhz: Number(raw.freq_mhz ?? freqHz / 1_000_000),
      itu_band: (raw.itu_band ?? raw.band ?? null) as SpectrumIdentifyResponse['itu_band'],
      allocations: (raw.allocations ??
        raw.sub_allocations ??
        []) as SpectrumIdentifyResponse['allocations'],
      eibi_matches: Array.isArray(eibiRaw) ? eibiRaw.map(normalizeEibi) : [],
      satnogs_transmitters: (raw.satnogs_transmitters ??
        raw.transmitters ??
        []) as SatnogsTransmitter[],
      repeaters: (raw.repeaters ?? []) as Repeater[],
      nearest_receivers: Array.isArray(nearestRaw)
        ? nearestRaw.map(normalizeMatch)
        : undefined,
      suggested_modes: (raw.suggested_modes ??
        raw.modes ??
        []) as SpectrumIdentifyResponse['suggested_modes'],
    };
  },

  // Spatial Receiver Matching
  async matchReceivers(
    freqHz: number,
    lat: number,
    lon: number,
    limit = 15,
  ): Promise<ReceiverMatchResponse> {
    const raw = await requestJson<Record<string, unknown>>(
      `/rf/match${toQuery({ freq_hz: Math.round(freqHz), lat, lon, limit })}`,
    );
    const arr = (raw.matches ?? raw.receivers ?? []) as Record<string, unknown>[];
    return {
      freq_hz: Number(raw.freq_hz ?? freqHz),
      lat: Number(raw.lat ?? lat),
      lon: Number(raw.lon ?? lon),
      propagation_mode: raw.propagation_mode ? String(raw.propagation_mode) : undefined,
      matches: Array.isArray(arr) ? arr.map(normalizeMatch) : [],
    };
  },

  // Repeaters & Transmitters
  async getRepeaters(params?: {
    band?: string;
    q?: string;
    lat?: number;
    lon?: number;
    limit?: number;
  }): Promise<Repeater[]> {
    const raw = await requestJson<Repeater[] | { repeaters: Repeater[] }>(
      `/rf/repeaters${toQuery(params ?? {})}`,
    );
    return Array.isArray(raw) ? raw : (raw.repeaters ?? []);
  },

  async addRepeater(payload: RepeaterCreate): Promise<Repeater> {
    return requestJson<Repeater>('/rf/repeaters', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  async importRepeatersCsv(file: File): Promise<{ imported: number; message?: string }> {
    const form = new FormData();
    form.append('file', file);
    return requestJson<{ imported: number; message?: string }>(
      '/rf/repeaters/import-csv',
      {
        method: 'POST',
        body: form,
      },
    );
  },

  async queryRepeaterBook(params?: {
    country?: string;
    state?: string;
    band?: string;
    lat?: number;
    lon?: number;
  }): Promise<RepeaterBookResponse> {
    const raw = await requestJson<Record<string, unknown>>(
      `/rf/repeaters/repeaterbook${toQuery(params ?? {})}`,
    );
    return {
      configured: Boolean(raw.configured ?? raw.status === 'ok'),
      status: raw.status ? String(raw.status) : undefined,
      message: raw.message ? String(raw.message) : undefined,
      count: raw.count !== undefined ? Number(raw.count) : undefined,
      repeaters: Array.isArray(raw.repeaters) ? (raw.repeaters as Repeater[]) : [],
    };
  },

  // Bookmarks (Intercept Log)
  async getBookmarks(): Promise<Bookmark[]> {
    const raw = await requestJson<
      Record<string, unknown>[] | { bookmarks: Record<string, unknown>[] }
    >('/bookmarks');
    const arr = Array.isArray(raw) ? raw : (raw.bookmarks ?? []);
    return arr.map(normalizeBookmark);
  },

  async createBookmark(payload: BookmarkCreate): Promise<Bookmark> {
    const raw = await requestJson<Record<string, unknown>>('/bookmarks', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
    return normalizeBookmark((raw.bookmark as Record<string, unknown>) ?? raw);
  },

  async deleteBookmark(id: string | number): Promise<void> {
    await requestJson(`/bookmarks/${encodeURIComponent(String(id))}`, {
      method: 'DELETE',
    });
  },

  getBookmarksExportUrl(format: 'json' | 'csv'): string {
    return `${API_BASE}/bookmarks/export?format=${format}`;
  },

  // Settings
  async getSettings(): Promise<Record<string, string>> {
    const raw = await requestJson<
      Record<string, string> | { settings: Record<string, string> }
    >('/settings');
    if (raw && typeof raw === 'object' && 'settings' in raw && raw.settings) {
      return raw.settings as Record<string, string>;
    }
    return raw as Record<string, string>;
  },

  async updateSettings(settings: Record<string, string>): Promise<Record<string, string>> {
    const raw = await requestJson<
      Record<string, string> | { settings: Record<string, string> }
    >('/settings', {
      method: 'PUT',
      body: JSON.stringify({ settings }),
    });
    if (raw && typeof raw === 'object' && 'settings' in raw && raw.settings) {
      return raw.settings as Record<string, string>;
    }
    return raw as Record<string, string>;
  },

  // Multi-Domain Live OSINT Map Overlays
  async getOsintSummary(): Promise<Record<string, unknown>> {
    return requestJson<Record<string, unknown>>('/osint/summary');
  },

  async getOsintAircraft(params?: {
    mode?: OsintAircraftMode;
    lat?: number;
    lon?: number;
    dist_nm?: number;
    limit?: number;
    force_refresh?: boolean;
  }): Promise<GeoJSONFeatureCollection> {
    const raw = await requestJson<Record<string, unknown>>(
      `/osint/aircraft${toQuery(params ?? {})}`,
    );
    return extractFeatureCollection(raw);
  },

  async getAircraftAtc(params: {
    lat: number;
    lon: number;
    altitude_ft?: number | null;
    is_military?: boolean;
    callsign?: string | null;
  }): Promise<AircraftAtcResponse> {
    const raw = await requestJson<Record<string, unknown>>(
      `/osint/aircraft/atc${toQuery({
        lat: Number(params.lat.toFixed(5)),
        lon: Number(params.lon.toFixed(5)),
        altitude_ft:
          params.altitude_ft !== undefined &&
          params.altitude_ft !== null &&
          Number.isFinite(params.altitude_ft)
            ? Math.round(params.altitude_ft)
            : undefined,
        is_military: params.is_military ? true : false,
        callsign: params.callsign?.trim() || undefined,
      })}`,
    );

    const vhfSdrsRaw = Array.isArray(raw.vhf_sdrs)
      ? (raw.vhf_sdrs as Record<string, unknown>[])
      : [];
    const vhfSdrs = vhfSdrsRaw
      .filter((item) => item && typeof item === 'object' && item.receiver)
      .map((item) => ({
        receiver: normalizeReceiver(item.receiver as Record<string, unknown>),
        distance_km: Number(item.distance_km ?? 0),
        freq_hz: Number(item.freq_hz ?? 0),
        mode: String(item.mode ?? 'am'),
        passband:
          item.passband && typeof item.passband === 'object'
            ? {
                low: Number((item.passband as Record<string, unknown>).low ?? -4000),
                high: Number((item.passband as Record<string, unknown>).high ?? 4000),
              }
            : { low: -4000, high: 4000 },
      }));

    const bestRaw = raw.best_live_action as Record<string, unknown> | null | undefined;
    const bestLiveAction = bestRaw
      ? {
          kind: String(bestRaw.kind ?? 'hf_atc'),
          freq_hz: Number(bestRaw.freq_hz ?? 0),
          mode: String(bestRaw.mode ?? 'usb'),
          passband:
            bestRaw.passband && typeof bestRaw.passband === 'object'
              ? {
                  low: Number((bestRaw.passband as Record<string, unknown>).low ?? 150),
                  high: Number((bestRaw.passband as Record<string, unknown>).high ?? 2850),
                }
              : undefined,
          label: String(bestRaw.label ?? ''),
          receiver:
            bestRaw.receiver && typeof bestRaw.receiver === 'object'
              ? normalizeReceiver(bestRaw.receiver as Record<string, unknown>)
              : null,
        }
      : null;

    return {
      phase: String(raw.phase ?? 'enroute_artcc'),
      phase_label: String(raw.phase_label ?? raw.phase ?? 'En-Route'),
      los_km: Number(raw.los_km ?? 200),
      is_daylight: Boolean(raw.is_daylight ?? true),
      facility: String(raw.facility ?? 'Regional ATC'),
      primary_vhf: (raw.primary_vhf as AircraftAtcResponse['primary_vhf']) ?? null,
      nearest_airport:
        (raw.nearest_airport as AircraftAtcResponse['nearest_airport']) ?? null,
      artcc: (raw.artcc as AircraftAtcResponse['artcc']) ?? null,
      vhf_sdr_in_range: Boolean(raw.vhf_sdr_in_range && vhfSdrs.length > 0),
      vhf_sdrs: vhfSdrs,
      vhf_coverage_note: String(raw.vhf_coverage_note ?? ''),
      hf_channels: Array.isArray(raw.hf_channels)
        ? (raw.hf_channels as AircraftAtcResponse['hf_channels'])
        : [],
      best_live_action: bestLiveAction,
    };
  },

  async getOsintVessels(params?: {
    limit?: number;
    moving_only?: boolean;
    min_sog_kt?: number;
    ship_category?: string;
    force_refresh?: boolean;
  }): Promise<GeoJSONFeatureCollection> {
    const raw = await requestJson<Record<string, unknown>>(
      `/osint/vessels${toQuery(params ?? {})}`,
    );
    return extractFeatureCollection(raw);
  },

  async getOsintEvents(params?: {
    category?: OsintEventCategory;
    limit?: number;
    force_refresh?: boolean;
  }): Promise<GeoJSONFeatureCollection> {
    const raw = await requestJson<Record<string, unknown>>(
      `/osint/events${toQuery(params ?? {})}`,
    );
    return extractFeatureCollection(raw);
  },

  async getOsintSatellites(params?: {
    group?: OsintSatelliteGroup;
    limit?: number;
    force_refresh?: boolean;
  }): Promise<GeoJSONFeatureCollection> {
    const raw = await requestJson<Record<string, unknown>>(
      `/osint/satellites${toQuery(params ?? {})}`,
    );
    return extractFeatureCollection(raw);
  },

  async getOsintSatelliteTrack(
    noradId: number | string,
    params?: {
      minutes?: number;
      step_sec?: number;
      include_footprint?: boolean;
      include_satnogs?: boolean;
    },
  ): Promise<GeoJSONFeatureCollection> {
    const raw = await requestJson<Record<string, unknown>>(
      `/osint/satellites/${encodeURIComponent(String(noradId))}/track${toQuery(params ?? {})}`,
    );
    return extractFeatureCollection(raw);
  },

  async getOsintCables(params?: {
    q?: string;
    limit?: number;
    include_landing_points?: boolean;
    force_refresh?: boolean;
  }): Promise<GeoJSONFeatureCollection> {
    const raw = await requestJson<Record<string, unknown>>(
      `/osint/cables${toQuery(params ?? {})}`,
    );
    return extractFeatureCollection(raw);
  },

  async getStreetView(
    lat: number,
    lon: number,
    heading?: number | null,
    radiusM = 1500,
    limit = 12,
  ): Promise<StreetViewResponse> {
    return requestJson<StreetViewResponse>(
      `/osint/streetview${toQuery({
        lat: Number(lat.toFixed(6)),
        lon: Number(lon.toFixed(6)),
        heading:
          heading !== undefined && heading !== null && Number.isFinite(heading)
            ? Math.round(((heading % 360) + 360) % 360)
            : undefined,
        radius_m: radiusM,
        limit,
      })}`,
    );
  },

  // Public Intelligence Releases & Origin-to-Theater Arcs
  async getIntelReleases(params?: {
    source?: string;
    category?: string;
    country?: string;
    q?: string;
    limit?: number;
    arcs_only?: boolean;
  }): Promise<IntelReleasesResponse> {
    const raw = await requestJson<Record<string, unknown>>(
      `/intel/releases${toQuery(params ?? {})}`,
    );
    const features = extractFeatureCollection(
      (raw.features as Record<string, unknown>) ?? raw,
    );
    const arcs = extractFeatureCollection(
      (raw.arcs as Record<string, unknown>) ?? { type: 'FeatureCollection', features: [] },
    );
    return {
      total: Number(raw.total ?? features.features.length),
      updated_at: (raw.updated_at as string | null) ?? null,
      sources:
        (raw.sources as IntelReleasesResponse['sources']) ?? {},
      features,
      arcs,
    };
  },

  async refreshIntelReleases(params?: {
    source?: string;
    category?: string;
    limit?: number;
  }): Promise<IntelReleasesResponse> {
    // POST /api/intel/refresh refreshes SQLite caches and returns summary counts;
    // follow immediately with GET /api/intel/releases to retrieve freshly built features & arcs.
    await requestJson<Record<string, unknown>>(
      `/intel/refresh${toQuery({ source: params?.source })}`,
      { method: 'POST' },
    );
    return this.getIntelReleases({
      source: params?.source,
      category: params?.category,
      limit: params?.limit ?? 150,
    });
  },

  // Multi-Language Translator
  async translateText(
    text: string,
    targetLang = 'en',
    sourceLang = 'auto',
  ): Promise<TranslationResponse> {
    return requestJson<TranslationResponse>('/translate', {
      method: 'POST',
      body: JSON.stringify({
        text,
        source_lang: sourceLang,
        target_lang: targetLang,
        provider: 'auto',
      }),
    });
  },

  // Live Session Telemetry Heartbeat (fire-and-forget, zero console noise)
  postClientTelemetry(payload: Record<string, unknown>): void {
    postClientTelemetry(payload);
  },
};

export function postClientTelemetry(payload: Record<string, unknown>): void {
  try {
    void fetch(`${API_BASE}/telemetry/client`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      keepalive: true,
    }).catch(() => {
      // silent catch so backend restarts produce zero console noise
    });
  } catch {
    // ignore synchronous serialization/network errors
  }
}

function extractFeatureCollection(raw: Record<string, unknown> | null | undefined): GeoJSONFeatureCollection {
  if (!raw || typeof raw !== 'object') {
    return { type: 'FeatureCollection', features: [] };
  }
  if (raw.type === 'FeatureCollection' && Array.isArray(raw.features)) {
    return {
      type: 'FeatureCollection',
      features: raw.features as GeoJSONFeatureCollection['features'],
      properties: raw.properties as Record<string, unknown> | undefined,
      metadata: raw.metadata as Record<string, unknown> | undefined,
    };
  }
  if (
    raw.geojson &&
    typeof raw.geojson === 'object' &&
    (raw.geojson as Record<string, unknown>).type === 'FeatureCollection'
  ) {
    return raw.geojson as unknown as GeoJSONFeatureCollection;
  }
  if (
    raw.features &&
    typeof raw.features === 'object' &&
    !Array.isArray(raw.features) &&
    (raw.features as Record<string, unknown>).type === 'FeatureCollection'
  ) {
    return raw.features as unknown as GeoJSONFeatureCollection;
  }
  if (Array.isArray(raw.features)) {
    return {
      type: 'FeatureCollection',
      features: raw.features as GeoJSONFeatureCollection['features'],
      metadata: raw.metadata as Record<string, unknown> | undefined,
    };
  }
  return { type: 'FeatureCollection', features: [] };
}

export function getRfStreamWsUrl(): string {
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${protocol}//${window.location.host}/ws/rf/stream`;
}

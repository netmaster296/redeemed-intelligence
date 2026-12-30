export type DemodMode = 'am' | 'usb' | 'lsb' | 'cw' | 'nbfm' | 'iq';

export type StreamDriver = 'kiwi' | 'simulated';

export type StreamState = 'disconnected' | 'connecting' | 'connected' | 'error';

export type LayoutMode = 'split' | 'map' | 'spectrum';

export type DomainId =
  | 'rf'
  | 'aviation'
  | 'maritime'
  | 'satellites'
  | 'events'
  | 'cyber'
  | 'intel';

export type BaseMapStyle = 'dark' | 'satellite' | 'topo' | 'light';

export type AppTheme = 'dark' | 'cyan' | 'light';

export type MapPresetId = 'rf' | 'military' | 'maritime' | 'space';

export interface SmartTuneResult {
  switched: boolean;
  receiverName?: string;
  noCoverage?: boolean;
  reason?: string;
}

export type OsintAircraftMode = 'mil' | 'area' | 'ladd' | 'pia' | 'emergency';

export type OsintEventCategory = 'all' | 'military' | 'thermal' | 'seismic';

export type OsintSatelliteGroup = 'all' | 'stations' | 'military' | 'weather' | 'amateur';

export interface SatnogsTrackTransmitter {
  uuid?: string;
  description?: string;
  downlink_hz: number;
  uplink_hz?: number | null;
  mode?: string;
  baud?: number | null;
  status?: string;
}

export interface SatelliteTrackMeta {
  norad_id: number;
  name: string;
  groups?: string[];
  duration_min?: number;
  satnogs_db_url?: string;
  satnogs_transmitters?: SatnogsTrackTransmitter[];
}

export type MapLayerId =
  | 'receivers'
  | 'satnogs'
  | 'repeaters'
  | 'terminator'
  | 'propagation'
  | 'aircraft'
  | 'vessels'
  | 'events'
  | 'satellites'
  | 'cables'
  | 'intel'
  | 'terrain3d'
  | 'buildings3d'
  | 'models3d';

export interface MapLayerState {
  visible: boolean;
  opacity: number;
}

export interface Passband {
  low: number;
  high: number;
}

export interface GeoPoint {
  lat: number;
  lon: number;
}

export const DEFAULT_PASSBANDS: Record<DemodMode, Passband> = {
  am: { low: -4000, high: 4000 },
  usb: { low: 300, high: 2700 },
  lsb: { low: -2700, high: -300 },
  cw: { low: 300, high: 700 },
  nbfm: { low: -6000, high: 6000 },
  iq: { low: -5000, high: 5000 },
};

export type SdrReceiverType =
  | 'kiwisdr'
  | 'web888'
  | 'phantomsdr'
  | 'websdr'
  | 'openwebrx'
  | 'custom'
  | (string & {});

export function formatReceiverTypeLabel(type?: string | null): string {
  const t = (type ?? '').trim().toLowerCase();
  if (t === 'web888') return 'WEB-888';
  if (t === 'kiwisdr') return 'KIWISDR';
  if (t === 'phantomsdr') return 'PHANTOMSDR';
  if (t === 'websdr') return 'WEBSDR';
  if (t === 'openwebrx') return 'OPENWEBRX';
  return t ? t.toUpperCase() : 'SDR';
}

export interface SdrReceiver {
  id: string;
  name: string;
  type: SdrReceiverType;
  url: string;
  lat: number | null;
  lon: number | null;
  grid?: string | null;
  location?: string | null;
  antenna?: string | null;
  sdr_hw?: string | null;
  bands?: string | null;
  freq_min_hz: number;
  freq_max_hz: number;
  freq_offset_hz?: number | null;
  users?: number | null;
  users_max?: number | null;
  snr_all?: number | null;
  snr_hf?: number | null;
  offline: boolean;
  online: boolean;
  streamable: boolean;
  source?: string;
  is_custom?: boolean;
}

export interface ReceiversResponse {
  total: number;
  online: number;
  streamable?: number;
  updated_at: string | null;
  sources: Record<string, unknown>;
  receivers: SdrReceiver[];
}

export interface ReceiverMatch {
  receiver: SdrReceiver;
  distance_km: number;
  bearing_deg: number;
  score: number;
  in_band: boolean;
  propagation_mode: string;
  propagation_note: string;
}

export interface ReceiverMatchResponse {
  freq_hz: number;
  lat: number;
  lon: number;
  propagation_mode?: string;
  matches: ReceiverMatch[];
}

export interface SatnogsAntenna {
  antenna_type?: string;
  antenna_type_name?: string;
  frequency?: number | null;
  frequency_max?: number | null;
  band?: string;
}

export interface SatnogsStation {
  id: number | string;
  name: string;
  lat: number;
  lon: number;
  altitude?: number | null;
  status?: string;
  qthlocator?: string | null;
  description?: string | null;
  observations?: number;
  antenna?: SatnogsAntenna[];
  bands?: string[];
  min_freq_hz?: number | null;
  max_freq_hz?: number | null;
}

export interface SatnogsTransmitter {
  uuid: string;
  description: string;
  alive?: boolean;
  status?: string;
  type?: string;
  uplink_low?: number | null;
  uplink_high?: number | null;
  downlink_low?: number | null;
  downlink_high?: number | null;
  mode?: string | null;
  baud?: number | null;
  norad_cat_id?: number | null;
  satellite_name?: string | null;
  service?: string | null;
}

export interface EibiEntry {
  freq_khz: number;
  freq_hz: number;
  time_utc: string;
  days?: string;
  itu?: string;
  station: string;
  language?: string;
  target?: string;
  remarks?: string;
  on_air_now: boolean;
}

export interface Repeater {
  id: string | number;
  callsign: string;
  name: string;
  freq_hz: number;
  offset_hz?: number | null;
  tone?: string | null;
  mode?: string | null;
  lat: number | null;
  lon: number | null;
  location?: string | null;
  country?: string | null;
  band?: string | null;
  category?: string | null;
  source?: string;
  notes?: string | null;
  is_custom?: boolean;
}

export interface ItuBand {
  code: string;
  name: string;
  itu_number?: number;
  freq_min_hz: number;
  freq_max_hz: number;
  wavelength?: string;
  propagation: string;
  uses: string[];
}

export interface SubAllocation {
  id?: string;
  name: string;
  short_label?: string;
  band: string;
  freq_min_hz: number;
  freq_max_hz: number;
  center_freq_hz?: number;
  category: string;
  typical_modes?: string[];
  default_mode?: string;
  description: string;
  notes?: string;
}

export interface SignalModeProfile {
  code: string;
  name: string;
  demod_mode: string;
  bandwidth_hz?: number;
  bandwidth_label?: string;
  description: string;
  cues?: string;
}

export interface SpectrumBandsResponse {
  itu_bands: ItuBand[];
  allocations: SubAllocation[];
  modes: SignalModeProfile[];
}

export interface SpectrumIdentifyResponse {
  freq_hz: number;
  freq_khz: number;
  freq_mhz: number;
  itu_band: ItuBand | null;
  allocations: SubAllocation[];
  eibi_matches: EibiEntry[];
  satnogs_transmitters: SatnogsTransmitter[];
  repeaters: Repeater[];
  nearest_receivers?: ReceiverMatch[];
  suggested_modes?: SignalModeProfile[];
}

export interface Bookmark {
  id: string | number;
  title: string;
  freq_hz: number;
  mode: string;
  receiver_id?: string | null;
  receiver_name?: string | null;
  lat?: number | null;
  lon?: number | null;
  smeter_dbm?: number | null;
  tags: string[];
  notes?: string | null;
  created_at: string;
}

export interface BookmarkCreate {
  title: string;
  freq_hz: number;
  mode: string;
  receiver_id?: string | null;
  receiver_name?: string | null;
  lat?: number | null;
  lon?: number | null;
  smeter_dbm?: number | null;
  tags?: string[];
  notes?: string | null;
}

export interface CustomReceiverCreate {
  name: string;
  type: string;
  url: string;
  lat: number;
  lon: number;
  grid?: string;
  location?: string;
  antenna?: string;
  sdr_hw?: string;
  freq_min_hz: number;
  freq_max_hz: number;
}

export interface RepeaterCreate {
  callsign: string;
  name: string;
  freq_hz: number;
  offset_hz?: number | null;
  tone?: string;
  mode?: string;
  lat?: number | null;
  lon?: number | null;
  location?: string;
  country?: string;
  notes?: string;
}

export interface RepeaterBookResponse {
  configured: boolean;
  status?: string;
  message?: string;
  count?: number;
  repeaters: Repeater[];
}

export interface PlatformModule {
  id: string;
  name: string;
  status: 'active' | 'planned' | string;
  description?: string;
  planned_feeds?: string[];
}

export interface RouterMountStatus {
  rf_http?: boolean;
  rf_ws?: boolean;
  osint_http?: boolean;
  intel_http?: boolean;
  decoders_http?: boolean;
}

export interface HealthStatus {
  status: string;
  version?: string;
  utc?: string;
  uptime_seconds?: number;
  modules?: string[];
  routers?: RouterMountStatus;
}

export interface IntelReleaseItem {
  id?: string;
  title: string;
  summary?: string;
  category?: string;
  source?: string;
  url?: string;
  published_at?: string;
  origin_name?: string;
  origin_country?: string;
  origin_lat?: number | null;
  origin_lon?: number | null;
  target_name?: string;
  target_scope?: string;
  target_lat?: number | null;
  target_lon?: number | null;
  has_origin_arc?: boolean;
  severity?: string;
}

export interface IntelReleasesResponse {
  total: number;
  updated_at: string | null;
  sources: Record<string, { ok?: boolean; count?: number; error?: string | null }>;
  features: GeoJSONFeatureCollection;
  arcs: GeoJSONFeatureCollection;
}

export interface TranslationResponse {
  translated_text: string;
  detected_lang?: string;
  source_lang?: string;
  target_lang?: string;
  provider?: string;
}

export interface AircraftAtcFreq {
  freq_hz: number;
  freq_mhz: number;
  type: string;
  description?: string;
  mode?: string;
}

export interface AircraftAtcAirport {
  ident: string;
  name: string;
  distance_km: number;
  municipality?: string | null;
  country?: string | null;
  frequencies: AircraftAtcFreq[];
  liveatc_url?: string | null;
}

export interface AircraftAtcArtcc {
  code: string;
  name: string;
  freq_mhz?: number | null;
  freq_hz?: number | null;
}

export interface AircraftAtcVhfSdr {
  receiver: SdrReceiver;
  distance_km: number;
  freq_hz: number;
  mode: string;
  passband?: Passband;
}

export interface AircraftAtcHfChannel {
  freq_hz: number;
  freq_khz: number;
  mode: string;
  passband?: Passband;
  label: string;
  kind?: string;
  note?: string;
}

export interface AircraftAtcBestAction {
  kind: 'vhf_sdr' | 'hf_atc' | string;
  freq_hz: number;
  mode: string;
  passband?: Passband;
  label: string;
  receiver?: SdrReceiver | null;
}

export interface AircraftAtcResponse {
  phase: 'terminal_tower' | 'terminal_approach' | 'enroute_artcc' | 'oceanic_hf' | string;
  phase_label: string;
  los_km: number;
  is_daylight: boolean;
  facility: string;
  primary_vhf: AircraftAtcFreq | null;
  nearest_airport: AircraftAtcAirport | null;
  artcc: AircraftAtcArtcc | null;
  vhf_sdr_in_range: boolean;
  vhf_sdrs: AircraftAtcVhfSdr[];
  vhf_coverage_note: string;
  hf_channels: AircraftAtcHfChannel[];
  best_live_action?: AircraftAtcBestAction | null;
}

export interface StreetViewTarget {
  lat: number;
  lon: number;
  heading?: number | null;
  label?: string;
  entityType?: string;
}

export interface StreetViewFov {
  lat: number;
  lon: number;
  heading: number;
  fovDeg: number;
}

export interface StreetViewPhoto {
  id: string;
  provider: 'panoramax' | 'wikimedia' | 'mapillary' | string;
  lat: number;
  lon: number;
  distance_m: number;
  heading_deg: number | null;
  is_360: boolean;
  fov_deg?: number | null;
  image_url: string;
  thumb_url: string;
  captured_at?: string | null;
  title?: string | null;
  attribution?: string | null;
}

export interface StreetViewNearestAirport {
  icao?: string | null;
  ident?: string | null;
  name: string;
  distance_km: number;
  elevation_ft?: number | null;
}

export interface StreetViewExternalLinks {
  google_street_view: string;
  mapillary: string;
  panoramax: string;
  osm: string;
}

export interface StreetViewResponse {
  lat: number;
  lon: number;
  heading_deg: number | null;
  radius_m: number;
  total: number;
  photos: StreetViewPhoto[];
  nearest_airport: StreetViewNearestAirport | null;
  external_links: StreetViewExternalLinks;
  sources: Record<string, string>;
  cached: boolean;
  utc: string;
}

export interface StreamReceiverInfo {
  center_freq_hz?: number;
  bandwidth_hz?: number;
  freq_offset_hz?: number;
  freq_min_hz?: number;
  freq_max_hz?: number;
  wf_fft_size?: number;
  zoom_max?: number;
  audio_rate?: number;
  wf_cal?: number;
}

export interface GeoJSONFeature {
  type: 'Feature';
  geometry: {
    type: string;
    coordinates: unknown;
  };
  properties: Record<string, unknown>;
}

export interface GeoJSONFeatureCollection {
  type: 'FeatureCollection';
  features: GeoJSONFeature[];
  properties?: Record<string, unknown>;
  metadata?: Record<string, unknown>;
}

export function normalizeOsintDemodMode(raw?: string | null): DemodMode {
  const m = (raw ?? '').trim().toLowerCase();
  if (m === 'am') return 'am';
  if (m === 'usb') return 'usb';
  if (m === 'lsb') return 'lsb';
  if (m === 'cw') return 'cw';
  if (m === 'fm' || m === 'nbfm' || m === 'nfm') return 'nbfm';
  if (m === 'iq' || m === 'adsb' || m === 'qpsk' || m === 'pm') return 'iq';
  return 'am';
}

export function formatFrequency(hz: number, decimals?: number): string {
  if (!Number.isFinite(hz)) return '—';
  const abs = Math.abs(hz);
  if (abs >= 1e9) {
    return `${(hz / 1e9).toFixed(decimals ?? 4)} GHz`;
  }
  if (abs >= 1e6) {
    return `${(hz / 1e6).toFixed(decimals ?? 4)} MHz`;
  }
  if (abs >= 1e3) {
    return `${(hz / 1e3).toFixed(decimals ?? 2)} kHz`;
  }
  return `${hz.toFixed(decimals ?? 1)} Hz`;
}

export function parseFrequencyInput(raw: string): number | null {
  const cleaned = raw.trim().toLowerCase().replace(/,/g, '');
  if (!cleaned) return null;
  const match = cleaned.match(/^([0-9]*\.?[0-9]+)\s*(ghz|g|mhz|m|khz|k|hz)?$/);
  if (!match) return null;
  const value = parseFloat(match[1]);
  if (!Number.isFinite(value) || value <= 0) return null;
  const unit = match[2];
  if (unit === 'ghz' || unit === 'g') return Math.round(value * 1e9);
  if (unit === 'mhz' || unit === 'm') return Math.round(value * 1e6);
  if (unit === 'khz' || unit === 'k') return Math.round(value * 1e3);
  if (unit === 'hz') return Math.round(value);
  // Heuristic when no unit is given: <= 300 -> MHz, > 300 and <= 30000 -> kHz, > 30000 -> Hz
  if (value <= 300) return Math.round(value * 1e6);
  if (value <= 30000) return Math.round(value * 1e3);
  return Math.round(value);
}

export function classifyBandFromHz(hz: number): string {
  if (hz < 30) return 'ELF';
  if (hz < 300) return 'SLF';
  if (hz < 3_000) return 'ULF';
  if (hz < 30_000) return 'VLF';
  if (hz < 300_000) return 'LF';
  if (hz < 3_000_000) return 'MF';
  if (hz < 30_000_000) return 'HF';
  if (hz < 300_000_000) return 'VHF';
  if (hz < 3_000_000_000) return 'UHF';
  if (hz < 30_000_000_000) return 'SHF';
  return 'EHF';
}

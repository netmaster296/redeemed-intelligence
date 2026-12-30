import type {
  GeoJSONFeature,
  GeoJSONFeatureCollection,
  ReceiverMatch,
  StreetViewFov,
} from '../../types/rf';

export const ITU_BAND_BOUNDS: Record<string, [number, number]> = {
  ELF: [3, 30],
  SLF: [30, 300],
  ULF: [300, 3_000],
  VLF: [3_000, 30_000],
  LF: [30_000, 300_000],
  MF: [300_000, 3_000_000],
  HF: [3_000_000, 30_000_000],
  VHF: [30_000_000, 300_000_000],
  UHF: [300_000_000, 3_000_000_000],
  SHF: [3_000_000_000, 30_000_000_000],
  EHF: [30_000_000_000, 300_000_000_000],
};

export function receiverMatchesBand(
  freqMinHz: number,
  freqMaxHz: number,
  bandFilter: string | null,
): boolean {
  if (!bandFilter) return true;
  const bounds = ITU_BAND_BOUNDS[bandFilter.toUpperCase()];
  if (!bounds) return true;
  const [bMin, bMax] = bounds;
  return freqMaxHz >= bMin && freqMinHz <= bMax;
}

export function latLonToMaidenhead(lat: number, lon: number): string {
  if (!Number.isFinite(lat) || !Number.isFinite(lon)) return '------';
  const clampedLat = Math.max(-89.9999, Math.min(89.9999, lat));
  const normLon = ((((lon + 180) % 360) + 360) % 360);
  const adjLat = clampedLat + 90;

  const fieldLon = Math.floor(normLon / 20);
  const fieldLat = Math.floor(adjLat / 10);
  const sqLon = Math.floor((normLon % 20) / 2);
  const sqLat = Math.floor(adjLat % 10);
  const subLon = Math.floor(((normLon % 2) / 2) * 24);
  const subLat = Math.floor((adjLat % 1) * 24);

  const A = 'A'.charCodeAt(0);
  const a = 'a'.charCodeAt(0);
  return (
    String.fromCharCode(A + fieldLon) +
    String.fromCharCode(A + fieldLat) +
    String(sqLon) +
    String(sqLat) +
    String.fromCharCode(a + subLon) +
    String.fromCharCode(a + subLat)
  );
}

/**
 * Generates spherical great-circle segments between two coordinates,
 * splitting cleanly across the antimeridian (±180° lon) to prevent wrap artifacts.
 */
export function buildGreatCircleSegments(
  lat1: number,
  lon1: number,
  lat2: number,
  lon2: number,
  steps = 40,
): [number, number][][] {
  const toRad = (d: number) => (d * Math.PI) / 180;
  const toDeg = (r: number) => (r * 180) / Math.PI;

  const phi1 = toRad(lat1);
  const lam1 = toRad(lon1);
  const phi2 = toRad(lat2);
  const lam2 = toRad(lon2);

  const cosD = Math.max(
    -1,
    Math.min(
      1,
      Math.sin(phi1) * Math.sin(phi2) +
        Math.cos(phi1) * Math.cos(phi2) * Math.cos(lam2 - lam1),
    ),
  );
  const d = Math.acos(cosD);
  if (d < 1e-6) {
    return [
      [
        [lon1, lat1],
        [lon2, lat2],
      ],
    ];
  }

  const sinD = Math.sin(d);
  const points: [number, number][] = [];
  for (let i = 0; i <= steps; i++) {
    const f = i / steps;
    const A = Math.sin((1 - f) * d) / sinD;
    const B = Math.sin(f * d) / sinD;
    const x = A * Math.cos(phi1) * Math.cos(lam1) + B * Math.cos(phi2) * Math.cos(lam2);
    const y = A * Math.cos(phi1) * Math.sin(lam1) + B * Math.cos(phi2) * Math.sin(lam2);
    const z = A * Math.sin(phi1) + B * Math.sin(phi2);
    const lat = toDeg(Math.atan2(z, Math.sqrt(x * x + y * y)));
    const lon = toDeg(Math.atan2(y, x));
    points.push([lon, lat]);
  }

  // Split whenever consecutive longitudes jump > 180°
  const segments: [number, number][][] = [];
  let current: [number, number][] = [points[0]];
  for (let i = 1; i < points.length; i++) {
    const prev = points[i - 1];
    const curr = points[i];
    if (Math.abs(curr[0] - prev[0]) > 180) {
      if (current.length >= 2) segments.push(current);
      current = [curr];
    } else {
      current.push(curr);
    }
  }
  if (current.length >= 2) segments.push(current);
  return segments;
}

export function buildBearingLinesGeoJson(
  pin: { lat: number; lon: number } | null,
  matches: ReceiverMatch[],
): GeoJSONFeatureCollection {
  if (!pin || matches.length === 0) {
    return { type: 'FeatureCollection', features: [] };
  }
  const features: GeoJSONFeature[] = [];
  const top = matches.slice(0, 5);
  for (let idx = 0; idx < top.length; idx++) {
    const m = top[idx];
    if (m.receiver.lat === null || m.receiver.lon === null) continue;
    const segments = buildGreatCircleSegments(
      pin.lat,
      pin.lon,
      m.receiver.lat,
      m.receiver.lon,
      44,
    );
    features.push({
      type: 'Feature',
      geometry: {
        type: 'MultiLineString',
        coordinates: segments,
      },
      properties: {
        rank: idx + 1,
        receiver_name: m.receiver.name,
        distance_km: Math.round(m.distance_km),
        bearing_deg: Math.round(m.bearing_deg),
        in_band: m.in_band,
      },
    });
  }
  return { type: 'FeatureCollection', features };
}

/**
 * Builds a translucent geodesic Camera FOV wedge Polygon + origin Point
 * for visualizing the active Street View / 360° camera look direction on the map.
 */
export function buildCameraFovConeGeoJson(
  fov: StreetViewFov | null,
  radiusMeters = 180,
): GeoJSONFeatureCollection {
  if (!fov || !Number.isFinite(fov.lat) || !Number.isFinite(fov.lon)) {
    return EMPTY_FC;
  }

  const earthR = 6_371_000;
  const toRad = (d: number) => (d * Math.PI) / 180;
  const toDeg = (r: number) => (r * 180) / Math.PI;

  const lat1 = toRad(fov.lat);
  const lon1 = toRad(fov.lon);
  const angularDist = radiusMeters / earthR;
  const halfFov = Math.max(15, Math.min(140, fov.fovDeg || 70)) / 2;
  const startDeg = fov.heading - halfFov;
  const endDeg = fov.heading + halfFov;
  const steps = 16;

  const ring: [number, number][] = [[fov.lon, fov.lat]];
  for (let i = 0; i <= steps; i++) {
    const brg = toRad(startDeg + ((endDeg - startDeg) * i) / steps);
    const sinLat2 =
      Math.sin(lat1) * Math.cos(angularDist) +
      Math.cos(lat1) * Math.sin(angularDist) * Math.cos(brg);
    const lat2 = Math.asin(Math.max(-1, Math.min(1, sinLat2)));
    const lon2 =
      lon1 +
      Math.atan2(
        Math.sin(brg) * Math.sin(angularDist) * Math.cos(lat1),
        Math.cos(angularDist) - Math.sin(lat1) * Math.sin(lat2),
      );
    ring.push([toDeg(lon2), toDeg(lat2)]);
  }
  ring.push([fov.lon, fov.lat]);

  return {
    type: 'FeatureCollection',
    features: [
      {
        type: 'Feature',
        geometry: {
          type: 'Polygon',
          coordinates: [ring],
        },
        properties: {
          heading: Math.round(fov.heading),
          fov_deg: Math.round(fov.fovDeg),
        },
      },
      {
        type: 'Feature',
        geometry: {
          type: 'Point',
          coordinates: [fov.lon, fov.lat],
        },
        properties: {
          heading: Math.round(fov.heading),
        },
      },
    ],
  };
}

export const EMPTY_FC: GeoJSONFeatureCollection = {
  type: 'FeatureCollection',
  features: [],
};

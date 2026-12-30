import React, { useEffect, useMemo, useRef, useState } from 'react';
import maplibregl, { type GeoJSONSource, type Map as MapLibreMap } from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';
import { Box, Camera, Compass, Crosshair, ExternalLink, Radio, X } from 'lucide-react';
import { api } from '../../api/client';
import { rankStreamableCandidates, useIntelStore } from '../../store/useIntelStore';
import {
  formatFrequency,
  formatReceiverTypeLabel,
  normalizeOsintDemodMode,
  type AircraftAtcResponse,
  type AppTheme,
  type BaseMapStyle,
  type GeoJSONFeatureCollection,
  type MapLayerId,
  type MapLayerState,
  type Passband,
  type SdrReceiver,
} from '../../types/rf';
import {
  buildBearingLinesGeoJson,
  buildCameraFovConeGeoJson,
  EMPTY_FC,
  latLonToMaidenhead,
  receiverMatchesBand,
} from './geoUtils';
import { ThreeModelsLayer } from './ThreeModelsLayer';

const BASE_LAYER_GROUPS: Record<BaseMapStyle, string[]> = {
  dark: ['base-dark', 'base-dark-labels'],
  satellite: ['base-satellite'],
  topo: ['base-topo'],
  light: ['base-light'],
};

function applyBaseMapToMap(map: MapLibreMap, baseMap: BaseMapStyle): void {
  for (const [styleKey, layerIds] of Object.entries(BASE_LAYER_GROUPS)) {
    const vis = styleKey === baseMap ? 'visible' : 'none';
    for (const layerId of layerIds) {
      if (map.getLayer(layerId)) {
        map.setLayoutProperty(layerId, 'visibility', vis);
      }
    }
  }
}

function applySkyToMap(
  map: MapLibreMap,
  theme: AppTheme,
  baseMap: BaseMapStyle,
): void {
  try {
    if (theme === 'light' || baseMap === 'light') {
      map.setSky({
        'sky-color': '#9fc4e8',
        'sky-horizon-blend': 0.5,
        'horizon-color': '#dce8f5',
        'horizon-fog-blend': 0.6,
        'fog-color': '#e8eef5',
        'fog-ground-blend': 0.4,
      });
    } else if (theme === 'cyan') {
      map.setSky({
        'sky-color': '#06111c',
        'sky-horizon-blend': 0.45,
        'horizon-color': '#10293d',
        'horizon-fog-blend': 0.6,
        'fog-color': '#091521',
        'fog-ground-blend': 0.35,
      });
    } else {
      map.setSky({
        'sky-color': '#0a0d14',
        'sky-horizon-blend': 0.48,
        'horizon-color': '#211d18',
        'horizon-fog-blend': 0.65,
        'fog-color': '#14171f',
        'fog-ground-blend': 0.35,
      });
    }
  } catch {
    // setSky optional if WebGL backend does not support atmospheric sky
  }
}

function applyTerrainToMap(
  map: MapLibreMap,
  enabled: boolean,
  exaggeration: number,
): void {
  try {
    if (enabled && map.getSource('terrain-dem')) {
      map.setTerrain({ source: 'terrain-dem', exaggeration });
    } else {
      map.setTerrain(null);
    }
  } catch {
    // Gracefully skip if DEM terrain cannot attach in software WebGL
  }
  if (map.getLayer('terrain-hillshade')) {
    map.setLayoutProperty('terrain-hillshade', 'visibility', enabled ? 'visible' : 'none');
  }
}

function applyLayersToMap(
  map: MapLibreMap,
  layers: Record<MapLayerId, MapLayerState>,
): void {
  const setVis = (id: string, visible: boolean) => {
    if (map.getLayer(id)) {
      map.setLayoutProperty(id, 'visibility', visible ? 'visible' : 'none');
    }
  };

  // 3D Extruded Buildings & Real Airport Runways / Taxiways / Aprons
  const b3dVis = layers.buildings3d.visible;
  setVis('buildings-3d-layer', b3dVis);
  setVis('aeroway-apron-layer', b3dVis);
  setVis('aeroway-taxiway-layer', b3dVis);
  setVis('aeroway-runway-fill', b3dVis);
  setVis('aeroway-runway-line', b3dVis);
  setVis('aeroway-runway-labels', b3dVis);
  if (map.getLayer('buildings-3d-layer')) {
    map.setPaintProperty(
      'buildings-3d-layer',
      'fill-extrusion-opacity',
      layers.buildings3d.opacity,
    );
  }

  setVis('receivers-layer', layers.receivers.visible);
  if (map.getLayer('receivers-layer')) {
    map.setPaintProperty('receivers-layer', 'circle-opacity', layers.receivers.opacity);
    map.setPaintProperty('receivers-layer', 'circle-stroke-opacity', layers.receivers.opacity);
  }

  setVis('satnogs-layer', layers.satnogs.visible);
  if (map.getLayer('satnogs-layer')) {
    map.setPaintProperty('satnogs-layer', 'circle-opacity', layers.satnogs.opacity);
  }

  setVis('repeaters-layer', layers.repeaters.visible);
  if (map.getLayer('repeaters-layer')) {
    map.setPaintProperty('repeaters-layer', 'icon-opacity', layers.repeaters.opacity);
  }

  setVis('terminator-fill', layers.terminator.visible);
  setVis('terminator-line', layers.terminator.visible);
  if (map.getLayer('terminator-fill')) {
    map.setPaintProperty('terminator-fill', 'fill-opacity', layers.terminator.opacity);
  }
  if (map.getLayer('terminator-line')) {
    map.setPaintProperty(
      'terminator-line',
      'line-opacity',
      Math.min(1, layers.terminator.opacity * 1.7),
    );
  }

  setVis('range-rings-fill', layers.propagation.visible);
  setVis('range-rings-line', layers.propagation.visible);
  setVis('bearing-lines-layer', layers.propagation.visible);
  if (map.getLayer('range-rings-line')) {
    map.setPaintProperty('range-rings-line', 'line-opacity', layers.propagation.opacity);
  }
  if (map.getLayer('bearing-lines-layer')) {
    map.setPaintProperty('bearing-lines-layer', 'line-opacity', layers.propagation.opacity);
  }

  // 2D/3D LOD Crossfade: softly fade 2D icons at zoom >= 11.2 when 3D WebGL models are ON
  // while keeping hit targets 100% clickable!
  const models3dOn = layers.models3d.visible;

  setVis('aircraft-layer', layers.aircraft.visible);
  if (map.getLayer('aircraft-layer')) {
    if (models3dOn) {
      map.setPaintProperty('aircraft-layer', 'icon-opacity', [
        'interpolate',
        ['linear'],
        ['zoom'],
        10.8,
        layers.aircraft.opacity,
        11.8,
        Math.min(0.22, layers.aircraft.opacity),
      ]);
    } else {
      map.setPaintProperty('aircraft-layer', 'icon-opacity', layers.aircraft.opacity);
    }
  }

  setVis('vessels-layer', layers.vessels.visible);
  if (map.getLayer('vessels-layer')) {
    if (models3dOn) {
      map.setPaintProperty('vessels-layer', 'icon-opacity', [
        'interpolate',
        ['linear'],
        ['zoom'],
        10.8,
        layers.vessels.opacity,
        11.8,
        Math.min(0.22, layers.vessels.opacity),
      ]);
    } else {
      map.setPaintProperty('vessels-layer', 'icon-opacity', layers.vessels.opacity);
    }
  }

  setVis('events-layer', layers.events.visible);
  if (map.getLayer('events-layer')) {
    map.setPaintProperty('events-layer', 'circle-opacity', layers.events.opacity);
  }

  setVis('satellites-layer', layers.satellites.visible);
  setVis('satellite-track-layer', layers.satellites.visible);
  setVis('satellite-footprint-fill', layers.satellites.visible);
  setVis('satellite-footprint-line', layers.satellites.visible);
  if (map.getLayer('satellites-layer')) {
    map.setPaintProperty('satellites-layer', 'icon-opacity', layers.satellites.opacity);
  }
  if (map.getLayer('satellite-track-layer')) {
    map.setPaintProperty('satellite-track-layer', 'line-opacity', layers.satellites.opacity * 0.9);
  }
  if (map.getLayer('satellite-footprint-line')) {
    map.setPaintProperty('satellite-footprint-line', 'line-opacity', layers.satellites.opacity * 0.5);
  }

  setVis('cables-layer', layers.cables.visible);
  if (map.getLayer('cables-layer')) {
    map.setPaintProperty('cables-layer', 'line-opacity', layers.cables.opacity);
  }

  setVis('intel-points-layer', layers.intel.visible);
  setVis('intel-arcs-layer', layers.intel.visible);
  if (map.getLayer('intel-points-layer')) {
    map.setPaintProperty('intel-points-layer', 'circle-opacity', layers.intel.opacity);
  }
  if (map.getLayer('intel-arcs-layer')) {
    map.setPaintProperty('intel-arcs-layer', 'line-opacity', layers.intel.opacity * 0.8);
  }
}

function createDiamondIcon(): ImageData {
  const size = 28;
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext('2d')!;
  ctx.save();
  ctx.translate(size / 2, size / 2);
  ctx.rotate(Math.PI / 4);
  ctx.fillStyle = '#f2be42';
  ctx.strokeStyle = '#111317';
  ctx.lineWidth = 2.5;
  const s = 11;
  ctx.fillRect(-s / 2, -s / 2, s, s);
  ctx.strokeRect(-s / 2, -s / 2, s, s);
  ctx.restore();
  return ctx.getImageData(0, 0, size, size);
}

function createTargetIcon(): ImageData {
  const size = 36;
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext('2d')!;
  const c = size / 2;
  ctx.strokeStyle = '#f06e67';
  ctx.lineWidth = 2.2;
  ctx.beginPath();
  ctx.arc(c, c, 11, 0, Math.PI * 2);
  ctx.stroke();

  ctx.strokeStyle = '#f2be42';
  ctx.lineWidth = 1.6;
  ctx.beginPath();
  ctx.moveTo(c, 2);
  ctx.lineTo(c, 9);
  ctx.moveTo(c, size - 9);
  ctx.lineTo(c, size - 2);
  ctx.moveTo(2, c);
  ctx.lineTo(9, c);
  ctx.moveTo(size - 9, c);
  ctx.lineTo(size - 2, c);
  ctx.stroke();

  ctx.fillStyle = '#f06e67';
  ctx.beginPath();
  ctx.arc(c, c, 3.2, 0, Math.PI * 2);
  ctx.fill();
  return ctx.getImageData(0, 0, size, size);
}

function createAircraftIcon(fillColor: string): ImageData {
  const size = 32;
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext('2d')!;
  ctx.translate(size / 2, size / 2);
  ctx.fillStyle = fillColor;
  ctx.strokeStyle = '#0c0e12';
  ctx.lineWidth = 1.5;
  ctx.beginPath();
  ctx.moveTo(0, -12);
  ctx.lineTo(2.4, -4);
  ctx.lineTo(12, 1.5);
  ctx.lineTo(12, 4);
  ctx.lineTo(2.4, 2);
  ctx.lineTo(2, 8.5);
  ctx.lineTo(5.5, 11);
  ctx.lineTo(5.5, 12.5);
  ctx.lineTo(0, 10.5);
  ctx.lineTo(-5.5, 12.5);
  ctx.lineTo(-5.5, 11);
  ctx.lineTo(-2, 8.5);
  ctx.lineTo(-2.4, 2);
  ctx.lineTo(-12, 4);
  ctx.lineTo(-12, 1.5);
  ctx.lineTo(-2.4, -4);
  ctx.closePath();
  ctx.fill();
  ctx.stroke();
  return ctx.getImageData(0, 0, size, size);
}

function createVesselIcon(): ImageData {
  const size = 26;
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext('2d')!;
  ctx.translate(size / 2, size / 2);
  ctx.fillStyle = '#38bdf8';
  ctx.strokeStyle = '#0c0e12';
  ctx.lineWidth = 1.6;
  ctx.beginPath();
  ctx.moveTo(0, -9);
  ctx.lineTo(5.5, 7);
  ctx.lineTo(0, 4.5);
  ctx.lineTo(-5.5, 7);
  ctx.closePath();
  ctx.fill();
  ctx.stroke();
  return ctx.getImageData(0, 0, size, size);
}

function createSatelliteIcon(): ImageData {
  const size = 28;
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext('2d')!;
  ctx.translate(size / 2, size / 2);
  ctx.fillStyle = '#c084fc';
  ctx.strokeStyle = '#0c0e12';
  ctx.lineWidth = 1.4;
  // Solar wings
  ctx.fillRect(-11, -3, 7, 6);
  ctx.strokeRect(-11, -3, 7, 6);
  ctx.fillRect(4, -3, 7, 6);
  ctx.strokeRect(4, -3, 7, 6);
  // Core bus
  ctx.fillStyle = '#f2be42';
  ctx.fillRect(-3, -4, 6, 8);
  ctx.strokeRect(-3, -4, 6, 8);
  return ctx.getImageData(0, 0, size, size);
}

function buildInitialStyle(initialBase: BaseMapStyle): maplibregl.StyleSpecification {
  return {
    version: 8,
    glyphs: 'https://tiles.openfreemap.org/fonts/{fontstack}/{range}.pbf',
    sources: {
      'terrain-dem': {
        type: 'raster-dem',
        tiles: [
          'https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png',
        ],
        encoding: 'terrarium',
        tileSize: 256,
        maxzoom: 15,
        attribution: 'Elevation © Mapzen / AWS Open Data',
      },
      openfreemap: {
        type: 'vector',
        url: 'https://tiles.openfreemap.org/planet',
        attribution: 'Vector © OpenFreeMap / OpenStreetMap',
      },
      'src-dark': {
        type: 'raster',
        tiles: [
          'https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}',
        ],
        tileSize: 256,
        maxzoom: 16,
        attribution: 'Tiles © Esri — Dark Gray Canvas',
      },
      'src-dark-labels': {
        type: 'raster',
        tiles: [
          'https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Reference/MapServer/tile/{z}/{y}/{x}',
        ],
        tileSize: 256,
        maxzoom: 16,
      },
      'src-satellite': {
        type: 'raster',
        tiles: [
          'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
        ],
        tileSize: 256,
        maxzoom: 17,
        attribution: 'Tiles © Esri — World Imagery',
      },
      'src-topo': {
        type: 'raster',
        tiles: [
          'https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/{z}/{y}/{x}',
        ],
        tileSize: 256,
        maxzoom: 17,
        attribution: 'Tiles © Esri — World Topographic Map',
      },
      'src-light': {
        type: 'raster',
        tiles: [
          'https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}',
        ],
        tileSize: 256,
        maxzoom: 17,
        attribution: 'Tiles © Esri — World Street Map',
      },
    },
    layers: [
      {
        id: 'base-dark',
        type: 'raster',
        source: 'src-dark',
        layout: { visibility: initialBase === 'dark' ? 'visible' : 'none' },
      },
      {
        id: 'base-dark-labels',
        type: 'raster',
        source: 'src-dark-labels',
        layout: { visibility: initialBase === 'dark' ? 'visible' : 'none' },
        paint: { 'raster-opacity': 0.78 },
      },
      {
        id: 'base-satellite',
        type: 'raster',
        source: 'src-satellite',
        layout: { visibility: initialBase === 'satellite' ? 'visible' : 'none' },
      },
      {
        id: 'base-topo',
        type: 'raster',
        source: 'src-topo',
        layout: { visibility: initialBase === 'topo' ? 'visible' : 'none' },
      },
      {
        id: 'base-light',
        type: 'raster',
        source: 'src-light',
        layout: { visibility: initialBase === 'light' ? 'visible' : 'none' },
      },
      {
        id: 'terrain-hillshade',
        type: 'hillshade',
        source: 'terrain-dem',
        layout: { visibility: 'visible' },
        paint: {
          'hillshade-exaggeration': 0.26,
          'hillshade-shadow-color': '#05070c',
          'hillshade-highlight-color': '#f2be42',
          'hillshade-accent-color': '#1f2937',
        },
      },
    ],
  };
}

export const TacticalMap: React.FC = () => {
  const containerRef = useRef<HTMLDivElement>(null);
  const mapRef = useRef<MapLibreMap | null>(null);
  const popupRef = useRef<maplibregl.Popup | null>(null);
  const mapLoadedRef = useRef(false);
  const threeLayerRef = useRef<ThreeModelsLayer | null>(null);

  const theme = useIntelStore((s) => s.theme);
  const baseMap = useIntelStore((s) => s.baseMap);
  const layers = useIntelStore((s) => s.layers);
  const mapPitch = useIntelStore((s) => s.mapPitch);
  const terrainExaggeration = useIntelStore((s) => s.terrainExaggeration);
  const streetViewPickMode = useIntelStore((s) => s.streetViewPickMode);
  const setStreetViewPickMode = useIntelStore((s) => s.setStreetViewPickMode);
  const streetViewFov = useIntelStore((s) => s.streetViewFov);
  const openStreetView = useIntelStore((s) => s.openStreetView);
  const flyToLocation = useIntelStore((s) => s.flyToLocation);
  const receivers = useIntelStore((s) => s.receivers);
  const satnogsStations = useIntelStore((s) => s.satnogsStations);
  const repeaters = useIntelStore((s) => s.repeaters);
  const bandFilter = useIntelStore((s) => s.bandFilter);
  const activeStreamReceiver = useIntelStore((s) => s.activeStreamReceiver);
  const selectedReceiver = useIntelStore((s) => s.selectedReceiver);
  const tunedFreqHz = useIntelStore((s) => s.tunedFreqHz);
  const targetPin = useIntelStore((s) => s.targetPin);
  const matchedReceivers = useIntelStore((s) => s.matchedReceivers);
  const mapFlyTarget = useIntelStore((s) => s.mapFlyTarget);

  const aircraftGeo = useIntelStore((s) => s.aircraftGeo);
  const vesselsGeo = useIntelStore((s) => s.vesselsGeo);
  const eventsGeo = useIntelStore((s) => s.eventsGeo);
  const satellitesGeo = useIntelStore((s) => s.satellitesGeo);
  const satelliteTrackGeo = useIntelStore((s) => s.satelliteTrackGeo);
  const activeSatelliteTrackMeta = useIntelStore((s) => s.activeSatelliteTrackMeta);
  const cablesGeo = useIntelStore((s) => s.cablesGeo);
  const intelPointsGeo = useIntelStore((s) => s.intelPointsGeo);
  const intelArcsGeo = useIntelStore((s) => s.intelArcsGeo);

  const tuneToReceiver = useIntelStore((s) => s.tuneToReceiver);
  const selectReceiver = useIntelStore((s) => s.selectReceiver);
  const clearTargetPin = useIntelStore((s) => s.clearTargetPin);
  const clearSatelliteTrack = useIntelStore((s) => s.clearSatelliteTrack);
  const setTunedFreq = useIntelStore((s) => s.setTunedFreq);
  const setDemodMode = useIntelStore((s) => s.setDemodMode);

  const [cursorInfo, setCursorInfo] = useState<{
    lat: number;
    lon: number;
    zoom: number;
  }>({ lat: 25, lon: 10, zoom: 2.2 });
  const [terminatorGeo, setTerminatorGeo] = useState<GeoJSONFeatureCollection>(EMPTY_FC);
  const [rangeRingsGeo, setRangeRingsGeo] = useState<GeoJSONFeatureCollection>(EMPTY_FC);

  const receiverByIdRef = useRef<Map<string, SdrReceiver>>(new Map());
  useEffect(() => {
    const m = new Map<string, SdrReceiver>();
    for (const r of receivers) m.set(r.id, r);
    receiverByIdRef.current = m;
  }, [receivers]);

  // Auto-refresh live aircraft every 20s when layer is visible
  useEffect(() => {
    if (!layers.aircraft.visible) return;
    const id = window.setInterval(() => {
      const map = mapRef.current;
      const center = map?.getCenter();
      void useIntelStore.getState().refreshAircraft(
        center ? { lat: center.lat, lon: center.lng } : undefined,
      );
    }, 20_000);
    return () => window.clearInterval(id);
  }, [layers.aircraft.visible]);

  const receiversGeo = useMemo<GeoJSONFeatureCollection>(() => {
    const features = [];
    for (const r of receivers) {
      if (r.lat === null || r.lon === null) continue;
      if (!receiverMatchesBand(r.freq_min_hz, r.freq_max_hz, bandFilter)) continue;
      const isActive = activeStreamReceiver?.id === r.id;
      const freeSlots =
        r.users !== null && r.users !== undefined && r.users_max
          ? r.users < r.users_max
          : true;
      const statusCat = isActive
        ? 'active'
        : !r.online
          ? 'offline'
          : r.streamable && freeSlots
            ? 'stream_ready'
            : r.streamable
              ? 'stream_busy'
              : 'web_only';
      features.push({
        type: 'Feature' as const,
        geometry: {
          type: 'Point',
          coordinates: [r.lon, r.lat],
        },
        properties: {
          id: r.id,
          name: r.name,
          status_cat: statusCat,
          snr: r.snr_all ?? r.snr_hf ?? 0,
        },
      });
    }
    return { type: 'FeatureCollection', features };
  }, [receivers, bandFilter, activeStreamReceiver]);

  const satnogsGeo = useMemo<GeoJSONFeatureCollection>(() => {
    const features = satnogsStations
      .filter((s) => Number.isFinite(s.lat) && Number.isFinite(s.lon))
      .map((s) => ({
        type: 'Feature' as const,
        geometry: { type: 'Point', coordinates: [s.lon, s.lat] },
        properties: {
          id: String(s.id),
          name: s.name,
          qthlocator: s.qthlocator ?? '',
          status: s.status ?? 'Online',
          altitude: s.altitude ?? 0,
          observations: s.observations ?? 0,
          bands: (s.bands ?? []).join(', '),
        },
      }));
    return { type: 'FeatureCollection', features };
  }, [satnogsStations]);

  const repeatersGeo = useMemo<GeoJSONFeatureCollection>(() => {
    const features = repeaters
      .filter((r) => r.lat !== null && r.lon !== null)
      .map((r) => ({
        type: 'Feature' as const,
        geometry: { type: 'Point', coordinates: [r.lon as number, r.lat as number] },
        properties: {
          id: String(r.id),
          callsign: r.callsign ?? '',
          name: r.name ?? '',
          freq_hz: r.freq_hz,
          offset_hz: r.offset_hz ?? 0,
          tone: r.tone ?? '',
          mode: r.mode ?? '',
          location: r.location ?? '',
          country: r.country ?? '',
          notes: r.notes ?? '',
          lat: r.lat,
          lon: r.lon,
        },
      }));
    return { type: 'FeatureCollection', features };
  }, [repeaters]);

  const bearingLinesGeo = useMemo(
    () => buildBearingLinesGeoJson(targetPin, matchedReceivers),
    [targetPin, matchedReceivers],
  );

  const streetViewFovGeo = useMemo(
    () => buildCameraFovConeGeoJson(streetViewFov),
    [streetViewFov],
  );

  const targetPinGeo = useMemo<GeoJSONFeatureCollection>(() => {
    if (!targetPin) return EMPTY_FC;
    return {
      type: 'FeatureCollection',
      features: [
        {
          type: 'Feature',
          geometry: { type: 'Point', coordinates: [targetPin.lon, targetPin.lat] },
          properties: { lat: targetPin.lat, lon: targetPin.lon },
        },
      ],
    };
  }, [targetPin]);

  // Fetch Solar Terminator on mount & every 5 min
  useEffect(() => {
    let cancelled = false;
    const loadTerminator = async () => {
      try {
        const fc = await api.getTerminator();
        if (!cancelled && fc && fc.type === 'FeatureCollection') {
          setTerminatorGeo(fc);
        }
      } catch {
        // leave previous terminator intact
      }
    };
    void loadTerminator();
    const id = window.setInterval(loadTerminator, 300_000);
    return () => {
      cancelled = true;
      window.clearInterval(id);
    };
  }, []);

  const rangeAnchor = useMemo(() => {
    if (targetPin) return { lat: targetPin.lat, lon: targetPin.lon };
    if (
      activeStreamReceiver &&
      activeStreamReceiver.lat !== null &&
      activeStreamReceiver.lon !== null
    ) {
      return { lat: activeStreamReceiver.lat, lon: activeStreamReceiver.lon };
    }
    if (
      selectedReceiver &&
      selectedReceiver.lat !== null &&
      selectedReceiver.lon !== null
    ) {
      return { lat: selectedReceiver.lat, lon: selectedReceiver.lon };
    }
    return null;
  }, [targetPin, activeStreamReceiver, selectedReceiver]);

  const propagationRegime = tunedFreqHz <= 30_000_000 ? 'hf' : 'vhf';
  const lastRangeAnchorKeyRef = useRef<string | null>(null);
  const lastRangeFullKeyRef = useRef<string | null>(null);

  useEffect(() => {
    if (!rangeAnchor) {
      lastRangeAnchorKeyRef.current = null;
      lastRangeFullKeyRef.current = null;
      setRangeRingsGeo(EMPTY_FC);
      return;
    }

    const anchorKey = `${rangeAnchor.lat.toFixed(4)},${rangeAnchor.lon.toFixed(4)}`;
    const fullKey = `${anchorKey}|${propagationRegime}`;
    if (lastRangeFullKeyRef.current === fullKey) {
      return;
    }

    const anchorChanged = lastRangeAnchorKeyRef.current !== anchorKey;
    const delayMs = anchorChanged ? 0 : 450;
    let cancelled = false;

    const runFetch = () => {
      const currentFreqHz = useIntelStore.getState().tunedFreqHz;
      api
        .getRangeRings(rangeAnchor.lat, rangeAnchor.lon, currentFreqHz)
        .then((fc) => {
          if (!cancelled && fc && fc.type === 'FeatureCollection') {
            lastRangeAnchorKeyRef.current = anchorKey;
            lastRangeFullKeyRef.current = fullKey;
            setRangeRingsGeo(fc);
          }
        })
        .catch(() => {
          if (!cancelled) setRangeRingsGeo(EMPTY_FC);
        });
    };

    if (delayMs === 0) {
      runFetch();
      return () => {
        cancelled = true;
      };
    }

    const timer = window.setTimeout(runFetch, delayMs);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [rangeAnchor?.lat, rangeAnchor?.lon, propagationRegime]);

  // Initialize MapLibre once
  useEffect(() => {
    if (!containerRef.current || mapRef.current) return;

    const map = new maplibregl.Map({
      container: containerRef.current,
      style: buildInitialStyle(useIntelStore.getState().baseMap),
      center: [10, 26],
      zoom: 2.1,
      minZoom: 1.2,
      maxZoom: 18,
      maxPitch: 82,
      attributionControl: { compact: true },
    });

    map.addControl(new maplibregl.NavigationControl({ showCompass: true }), 'top-right');
    mapRef.current = map;

    const openEntityPopup = (
      titleText: string,
      badgeText: string,
      accentColor: string,
      rows: [string, string][],
      lngLat: [number, number],
      actions?: {
        label: string;
        primary?: boolean;
        instant?: boolean;
        testId?: string;
        onClick?: () => void | boolean | Promise<void | boolean>;
        href?: string;
      }[],
    ) => {
      if (popupRef.current) popupRef.current.remove();
      const root = document.createElement('div');
      root.style.minWidth = '230px';
      root.style.maxWidth = '310px';

      const header = document.createElement('div');
      header.style.display = 'flex';
      header.style.alignItems = 'center';
      header.style.justifyContent = 'space-between';
      header.style.gap = '8px';
      header.style.paddingRight = '22px';
      header.style.marginBottom = '5px';

      const title = document.createElement('div');
      title.textContent = titleText;
      title.style.fontWeight = '700';
      title.style.fontSize = '12.5px';
      title.style.color = 'var(--ink)';
      header.appendChild(title);

      const badge = document.createElement('span');
      badge.textContent = badgeText;
      badge.style.fontSize = '9.5px';
      badge.style.fontWeight = '700';
      badge.style.padding = '1px 6px';
      badge.style.borderRadius = '3px';
      badge.style.fontFamily = 'var(--mono)';
      badge.style.background = 'var(--paper-alt)';
      badge.style.color = accentColor;
      badge.style.border = `1px solid ${accentColor}`;
      header.appendChild(badge);
      root.appendChild(header);

      const meta = document.createElement('div');
      meta.style.fontSize = '10.5px';
      meta.style.color = 'var(--ink-2)';
      meta.style.display = 'grid';
      meta.style.gridTemplateColumns = 'auto 1fr';
      meta.style.gap = '2px 8px';
      meta.style.marginBottom = actions && actions.length > 0 ? '8px' : '0';

      for (const [k, v] of rows) {
        if (!v) continue;
        const kEl = document.createElement('span');
        kEl.textContent = k;
        kEl.style.color = 'var(--muted)';
        const vEl = document.createElement('span');
        vEl.textContent = v;
        vEl.style.fontFamily = 'var(--mono)';
        vEl.style.overflow = 'hidden';
        vEl.style.textOverflow = 'ellipsis';
        vEl.style.whiteSpace = 'nowrap';
        meta.appendChild(kEl);
        meta.appendChild(vEl);
      }
      root.appendChild(meta);

      const statusNote = document.createElement('div');
      statusNote.style.display = 'none';
      statusNote.style.fontSize = '10px';
      statusNote.style.fontFamily = 'var(--mono)';
      statusNote.style.marginTop = '5px';

      if (actions && actions.length > 0) {
        const bar = document.createElement('div');
        bar.style.display = 'flex';
        bar.style.gap = '6px';
        bar.style.flexWrap = 'wrap';
        for (const act of actions) {
          if (act.href) {
            const a = document.createElement('a');
            a.href = act.href;
            a.target = '_blank';
            a.rel = 'noopener noreferrer';
            a.textContent = act.label;
            a.style.flex = '1';
            a.style.textAlign = 'center';
            a.style.background = 'var(--paper-alt)';
            a.style.color = 'var(--gold)';
            a.style.border = '1px solid var(--gold)';
            a.style.fontWeight = '600';
            a.style.fontSize = '10.5px';
            a.style.padding = '4px 8px';
            a.style.borderRadius = '4px';
            a.style.textDecoration = 'none';
            a.addEventListener('click', (ev) => ev.stopPropagation());
            bar.appendChild(a);
          } else if (act.onClick) {
            const btn = document.createElement('button');
            btn.type = 'button';
            if (act.testId) btn.setAttribute('data-testid', act.testId);
            btn.textContent = act.label;
            btn.style.flex = act.primary ? '1' : '0 0 auto';
            btn.style.background = act.primary ? 'var(--gold)' : 'var(--paper-alt)';
            btn.style.color = act.primary ? 'var(--gold-fg)' : 'var(--ink-2)';
            btn.style.border = act.primary ? 'none' : '1px solid var(--rule)';
            btn.style.fontWeight = '700';
            btn.style.fontSize = '10.5px';
            btn.style.padding = '5px 8px';
            btn.style.borderRadius = '4px';
            btn.style.cursor = 'pointer';
            btn.addEventListener('click', async (ev) => {
              ev.preventDefault();
              ev.stopPropagation();
              if (act.instant) {
                try {
                  await act.onClick?.();
                } finally {
                  popupRef.current?.remove();
                }
                return;
              }
              const orig = act.label;
              btn.disabled = true;
              btn.textContent = 'Connecting…';
              try {
                const res = await act.onClick?.();
                if (res === false) {
                  btn.disabled = false;
                  btn.textContent = orig;
                  statusNote.style.display = 'block';
                  statusNote.style.color = 'var(--crimson)';
                  statusNote.textContent = 'No live public SDR covers this frequency right now.';
                  return;
                }
                popupRef.current?.remove();
              } catch {
                btn.disabled = false;
                btn.textContent = orig;
                statusNote.style.display = 'block';
                statusNote.style.color = 'var(--crimson)';
                statusNote.textContent = 'Action failed — check backend connection.';
              }
            });
            bar.appendChild(btn);
          }
        }
        root.appendChild(bar);
        root.appendChild(statusNote);
      }

      popupRef.current = new maplibregl.Popup({ closeButton: true, maxWidth: '330px' })
        .setLngLat(lngLat)
        .setDOMContent(root)
        .addTo(map);
    };

    const openAircraftAtcPopup = (
      p: Record<string, unknown>,
      coords: [number, number],
    ) => {
      if (popupRef.current) popupRef.current.remove();

      const isMil = Boolean(p.is_military);
      const callsign = String(p.callsign || p.registration || p.hex || 'Aircraft');
      const altNum =
        p.on_ground
          ? 0
          : p.altitude_ft !== undefined && p.altitude_ft !== null
            ? Number(p.altitude_ft)
            : null;
      const altLabel = p.on_ground
        ? 'GROUND'
        : altNum !== null && Number.isFinite(altNum)
          ? altNum >= 18_000
            ? `FL${Math.round(altNum / 100)} (${altNum.toLocaleString()} ft)`
            : `${altNum.toLocaleString()} ft`
          : '';

      const mapH = map.getContainer().clientHeight || 480;
      const maxPopupH = Math.min(315, Math.max(200, mapH - 54));

      const root = document.createElement('div');
      root.setAttribute('data-testid', 'aircraft-popup');
      root.style.minWidth = '278px';
      root.style.maxWidth = '335px';
      root.style.maxHeight = `${maxPopupH}px`;
      root.style.overflowY = 'auto';
      root.style.paddingRight = '2px';

      // Header (padded right so MIL/CIVIL badge never touches MapLibre's × close button)
      const header = document.createElement('div');
      header.style.display = 'flex';
      header.style.alignItems = 'center';
      header.style.justifyContent = 'space-between';
      header.style.gap = '8px';
      header.style.paddingRight = '22px';
      header.style.marginBottom = '4px';

      const title = document.createElement('div');
      title.textContent = callsign;
      title.style.fontWeight = '700';
      title.style.fontSize = '12.5px';
      title.style.color = 'var(--ink)';
      title.style.fontFamily = 'var(--mono)';
      header.appendChild(title);

      const badge = document.createElement('span');
      badge.textContent = isMil ? 'MIL ADS-B' : 'CIVIL ADS-B';
      badge.style.fontSize = '9px';
      badge.style.fontWeight = '700';
      badge.style.padding = '1px 5px';
      badge.style.borderRadius = '3px';
      badge.style.fontFamily = 'var(--mono)';
      badge.style.flexShrink = '0';
      badge.style.background = 'var(--paper-alt)';
      badge.style.color = isMil ? '#f06e67' : '#7dd3fc';
      badge.style.border = `1px solid ${isMil ? '#f06e67' : '#7dd3fc'}`;
      header.appendChild(badge);
      root.appendChild(header);

      // Compact 2-row aircraft telemetry strip (saves vertical room in Split View)
      const meta = document.createElement('div');
      meta.style.fontSize = '9.5px';
      meta.style.color = 'var(--ink-2)';
      meta.style.fontFamily = 'var(--mono)';
      meta.style.display = 'flex';
      meta.style.flexDirection = 'column';
      meta.style.gap = '1px';
      meta.style.marginBottom = '5px';

      const line1Parts = [
        p.aircraft_type ? String(p.aircraft_type) : '',
        p.desc ? String(p.desc) : '',
        p.registration && String(p.registration) !== callsign ? String(p.registration) : '',
        p.hex ? String(p.hex).toUpperCase() : '',
      ].filter(Boolean);
      if (line1Parts.length > 0) {
        const l1 = document.createElement('div');
        l1.textContent = line1Parts.join(' · ');
        l1.style.color = 'var(--muted)';
        l1.style.overflow = 'hidden';
        l1.style.textOverflow = 'ellipsis';
        l1.style.whiteSpace = 'nowrap';
        meta.appendChild(l1);
      }

      const line2Parts = [
        altLabel,
        p.speed_kt !== undefined && p.speed_kt !== null ? `${p.speed_kt} kt` : '',
        p.heading_deg !== undefined && p.heading_deg !== null
          ? `${Math.round(Number(p.heading_deg))}°`
          : '',
        p.squawk ? `SQK ${p.squawk}` : '',
        p.emergency && String(p.emergency) !== 'none' ? `ALERT: ${String(p.emergency)}` : '',
      ].filter(Boolean);
      if (line2Parts.length > 0) {
        const l2 = document.createElement('div');
        l2.textContent = line2Parts.join(' · ');
        l2.style.color = 'var(--ink-2)';
        meta.appendChild(l2);
      }
      root.appendChild(meta);

      // Compact 3D View + Street View tactical action bar
      const acHeading =
        p.heading_deg !== undefined && p.heading_deg !== null
          ? Number(p.heading_deg)
          : p.track !== undefined && p.track !== null
            ? Number(p.track)
            : 0;
      const viewRow = document.createElement('div');
      viewRow.style.display = 'flex';
      viewRow.style.gap = '5px';
      viewRow.style.marginBottom = '5px';

      const btn3d = document.createElement('button');
      btn3d.type = 'button';
      btn3d.setAttribute('data-testid', 'popup-3d-view-btn');
      btn3d.textContent = '◱ 3D View';
      btn3d.style.flex = '1';
      btn3d.style.background = 'var(--paper-alt)';
      btn3d.style.color = 'var(--gold)';
      btn3d.style.border = '1px solid var(--rule-hi)';
      btn3d.style.borderRadius = '4px';
      btn3d.style.padding = '3px 6px';
      btn3d.style.fontSize = '10px';
      btn3d.style.fontWeight = '700';
      btn3d.style.fontFamily = 'var(--mono)';
      btn3d.style.cursor = 'pointer';
      btn3d.addEventListener('click', (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        useIntelStore.getState().flyToLocation(coords[1], coords[0], 15.2, {
          pitch: 66,
          bearing: Number.isFinite(acHeading) ? acHeading : 0,
          enable3d: true,
        });
      });

      const btnSv = document.createElement('button');
      btnSv.type = 'button';
      btnSv.setAttribute('data-testid', 'popup-streetview-btn');
      btnSv.textContent = '📷 Street View';
      btnSv.style.flex = '1';
      btnSv.style.background = 'var(--paper-alt)';
      btnSv.style.color = 'var(--ink)';
      btnSv.style.border = '1px solid var(--rule-hi)';
      btnSv.style.borderRadius = '4px';
      btnSv.style.padding = '3px 6px';
      btnSv.style.fontSize = '10px';
      btnSv.style.fontWeight = '700';
      btnSv.style.fontFamily = 'var(--mono)';
      btnSv.style.cursor = 'pointer';
      btnSv.addEventListener('click', (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        useIntelStore.getState().openStreetView({
          lat: coords[1],
          lon: coords[0],
          heading: Number.isFinite(acHeading) ? acHeading : null,
          label: `${callsign} Ground Track`,
          entityType: 'aircraft',
        });
      });

      viewRow.appendChild(btn3d);
      viewRow.appendChild(btnSv);
      root.appendChild(viewRow);

      // Dynamic ATC Sector container (hydrated live via /api/osint/aircraft/atc)
      const atcBox = document.createElement('div');
      atcBox.setAttribute('data-testid', 'aircraft-atc-panel');
      atcBox.style.borderTop = '1px solid var(--rule)';
      atcBox.style.paddingTop = '5px';
      atcBox.style.display = 'flex';
      atcBox.style.flexDirection = 'column';
      atcBox.style.gap = '4px';

      const loadingEl = document.createElement('div');
      loadingEl.textContent = 'Detecting active ATC sector & VHF LOS coverage…';
      loadingEl.style.fontSize = '10px';
      loadingEl.style.fontFamily = 'var(--mono)';
      loadingEl.style.color = 'var(--gold)';
      loadingEl.style.padding = '3px 0';
      atcBox.appendChild(loadingEl);
      root.appendChild(atcBox);

      const statusBanner = document.createElement('div');
      statusBanner.setAttribute('data-testid', 'aircraft-atc-status');
      statusBanner.style.display = 'none';
      statusBanner.style.fontSize = '9.5px';
      statusBanner.style.fontFamily = 'var(--mono)';
      statusBanner.style.padding = '3px 6px';
      statusBanner.style.borderRadius = '4px';
      statusBanner.style.marginTop = '4px';
      root.appendChild(statusBanner);

      const keepPopupInViewport = () => {
        window.requestAnimationFrame(() => {
          if (aborted) return;
          const popEl = popup.getElement();
          const mapEl = map.getContainer();
          if (!popEl || !mapEl) return;
          const pRect = popEl.getBoundingClientRect();
          const mRect = mapEl.getBoundingClientRect();
          let dx = 0;
          let dy = 0;
          const pad = 10;
          if (pRect.bottom > mRect.bottom - pad) {
            dy = pRect.bottom - (mRect.bottom - pad);
          } else if (pRect.top < mRect.top + pad) {
            dy = pRect.top - (mRect.top + pad);
          }
          if (pRect.right > mRect.right - pad) {
            dx = pRect.right - (mRect.right - pad);
          } else if (pRect.left < mRect.left + pad) {
            dx = pRect.left - (mRect.left + pad);
          }
          if (Math.abs(dx) > 2 || Math.abs(dy) > 2) {
            map.panBy([dx, dy], { duration: 120 });
          }
        });
      };

      const showStatus = (text: string, kind: 'info' | 'ok' | 'err') => {
        statusBanner.style.display = 'block';
        statusBanner.textContent = text;
        if (kind === 'ok') {
          statusBanner.style.background = 'var(--forest-bg)';
          statusBanner.style.color = 'var(--forest)';
          statusBanner.style.border = '1px solid var(--forest)';
        } else if (kind === 'err') {
          statusBanner.style.background = 'var(--crimson-bg)';
          statusBanner.style.color = 'var(--crimson)';
          statusBanner.style.border = '1px solid var(--crimson)';
        } else {
          statusBanner.style.background = 'var(--paper-alt)';
          statusBanner.style.color = 'var(--gold)';
          statusBanner.style.border = '1px solid var(--rule)';
        }
        root.scrollTop = root.scrollHeight;
      };

      const popup = new maplibregl.Popup({
        closeButton: true,
        focusAfterOpen: false,
        maxWidth: '355px',
      })
        .setLngLat(coords)
        .setDOMContent(root)
        .addTo(map);
      popupRef.current = popup;

      let aborted = false;
      popup.on('close', () => {
        aborted = true;
      });

      const tuneVhfChannel = (
        atc: AircraftAtcResponse,
        freqHz: number,
        label: string,
        passband?: Passband,
      ) => {
        const st = useIntelStore.getState();
        const vhfReceivers = atc.vhf_sdrs.map((item) => item.receiver);
        if (vhfReceivers.length === 0) {
          showStatus('No live VHF SDR in line-of-sight range.', 'err');
          return;
        }
        const pb = passband ?? { low: -4000, high: 4000 };
        void st.setTargetPin(coords[1], coords[0]);
        if (vhfReceivers.length === 1) {
          st.tuneToReceiver(vhfReceivers[0], freqHz, 'am', pb);
        } else {
          st.startAutoConnect(vhfReceivers, freqHz, 'am', pb);
        }
        st.requestQuickDecode('auto', { autoTranslate: true });
        showStatus(
          `✓ Live VHF ATC: ${label} via ${vhfReceivers[0].name} (AUTO decode ON)`,
          'ok',
        );
      };

      const tuneHfChannel = async (
        freqHz: number,
        modeRaw: string,
        label: string,
        passband: Passband | undefined,
        btn: HTMLButtonElement,
      ) => {
        const origText = btn.textContent ?? label;
        btn.disabled = true;
        btn.textContent = 'Connecting nearest drop-free HF SDR…';
        showStatus(`Matching nearest drop-free Web-888 for ${label}…`, 'info');
        const mode = normalizeOsintDemodMode(modeRaw || 'usb');
        const pb = passband ?? { low: 150, high: 2850 };
        try {
          const st = useIntelStore.getState();
          const ok = await st.pinAndAutoConnect(coords[1], coords[0], freqHz, mode, pb);
          if (aborted) return;
          if (ok) {
            st.requestQuickDecode('voice_stt', { autoTranslate: true });
            btn.textContent = `✓ ${origText}`;
            btn.style.background = 'var(--forest-bg)';
            btn.style.color = 'var(--forest)';
            btn.style.border = '1px solid var(--forest)';
            btn.disabled = false;
            showStatus(
              `✓ Connected HF ATC: ${(freqHz / 1e6).toFixed(3)} MHz ${mode.toUpperCase()} (Voice STT ON)`,
              'ok',
            );
          } else {
            btn.disabled = false;
            btn.textContent = origText;
            showStatus('No online HF SDR currently available for this channel.', 'err');
          }
        } catch {
          if (aborted) return;
          btn.disabled = false;
          btn.textContent = origText;
          showStatus('Failed to start HF ATC connection.', 'err');
        }
      };

      const renderAtc = (atc: AircraftAtcResponse) => {
        atcBox.innerHTML = '';

        // 1. Sector Phase & Facility Header
        const sectorCard = document.createElement('div');
        sectorCard.style.background = 'var(--paper-alt)';
        sectorCard.style.border = '1px solid var(--rule)';
        sectorCard.style.borderRadius = '4px';
        sectorCard.style.padding = '5px 7px';

        const tagRow = document.createElement('div');
        tagRow.style.display = 'flex';
        tagRow.style.alignItems = 'center';
        tagRow.style.justifyContent = 'space-between';
        tagRow.style.gap = '4px';
        tagRow.style.flexWrap = 'wrap';

        const phaseBadge = document.createElement('span');
        phaseBadge.setAttribute('data-testid', 'atc-phase-badge');
        const shortPhaseMap: Record<string, string> = {
          terminal_tower: 'TERMINAL TOWER',
          terminal_approach: 'TERMINAL APPROACH',
          enroute_artcc: 'EN-ROUTE ARTCC',
          oceanic_hf: 'OCEANIC HF',
        };
        phaseBadge.textContent =
          shortPhaseMap[atc.phase] ?? atc.phase.replace(/_/g, ' ').toUpperCase();
        phaseBadge.style.fontSize = '9px';
        phaseBadge.style.fontWeight = '700';
        phaseBadge.style.fontFamily = 'var(--mono)';
        phaseBadge.style.color = 'var(--gold)';
        tagRow.appendChild(phaseBadge);

        const physMeta = document.createElement('span');
        physMeta.textContent = `LOS ${Math.round(atc.los_km)} km · ${atc.is_daylight ? 'DAY HF' : 'NIGHT HF'}`;
        physMeta.style.fontSize = '9px';
        physMeta.style.fontFamily = 'var(--mono)';
        physMeta.style.color = 'var(--muted)';
        tagRow.appendChild(physMeta);
        sectorCard.appendChild(tagRow);

        const facilityEl = document.createElement('div');
        facilityEl.setAttribute('data-testid', 'atc-facility');
        facilityEl.textContent = atc.phase_label || atc.facility;
        facilityEl.style.fontSize = '11px';
        facilityEl.style.fontWeight = '700';
        facilityEl.style.color = 'var(--ink)';
        facilityEl.style.marginTop = '2px';
        sectorCard.appendChild(facilityEl);

        if (
          atc.nearest_airport &&
          !(atc.phase_label || '').includes(atc.nearest_airport.ident)
        ) {
          const apSub = document.createElement('div');
          apSub.textContent = `Nearest: ${atc.nearest_airport.ident} · ${atc.nearest_airport.name} (${Math.round(atc.nearest_airport.distance_km)} km)`;
          apSub.style.fontSize = '9.5px';
          apSub.style.color = 'var(--muted)';
          apSub.style.marginTop = '1px';
          sectorCard.appendChild(apSub);
        }
        atcBox.appendChild(sectorCard);

        // 2. Detected VHF ATC Frequencies (OurAirports / ARTCC)
        const vhfChannels: { freq_hz: number; freq_mhz: number; type: string; desc?: string }[] = [];
        const seenMhz = new Set<string>();
        const pushVhf = (f: { freq_hz: number; freq_mhz: number; type: string; description?: string }) => {
          const key = f.freq_mhz.toFixed(3);
          if (seenMhz.has(key)) return;
          seenMhz.add(key);
          vhfChannels.push({
            freq_hz: f.freq_hz,
            freq_mhz: f.freq_mhz,
            type: f.type,
            desc: f.description,
          });
        };
        if (atc.primary_vhf) pushVhf(atc.primary_vhf);
        if (atc.nearest_airport?.frequencies) {
          for (const f of atc.nearest_airport.frequencies) {
            if (vhfChannels.length >= 6) break;
            pushVhf(f);
          }
        }

        if (vhfChannels.length > 0) {
          const pillWrap = document.createElement('div');
          pillWrap.setAttribute('data-testid', 'atc-vhf-pills');
          pillWrap.style.display = 'flex';
          pillWrap.style.flexWrap = 'wrap';
          pillWrap.style.gap = '4px';

          for (const ch of vhfChannels) {
            if (atc.vhf_sdr_in_range && atc.vhf_sdrs.length > 0) {
              const pillBtn = document.createElement('button');
              pillBtn.type = 'button';
              pillBtn.textContent = `${ch.type} ${ch.freq_mhz.toFixed(3)}`;
              pillBtn.title = `Tune live VHF SDR (${atc.vhf_sdrs[0].receiver.name}) to ${ch.type} ${ch.freq_mhz.toFixed(3)} MHz AM`;
              pillBtn.style.fontSize = '9.5px';
              pillBtn.style.fontFamily = 'var(--mono)';
              pillBtn.style.fontWeight = '600';
              pillBtn.style.padding = '2px 5px';
              pillBtn.style.borderRadius = '3px';
              pillBtn.style.background = 'var(--forest-bg)';
              pillBtn.style.color = 'var(--forest)';
              pillBtn.style.border = '1px solid var(--forest)';
              pillBtn.style.cursor = 'pointer';
              pillBtn.addEventListener('click', (ev) => {
                ev.preventDefault();
                ev.stopPropagation();
                tuneVhfChannel(
                  atc,
                  ch.freq_hz,
                  `${ch.type} ${ch.freq_mhz.toFixed(3)} MHz AM`,
                  atc.vhf_sdrs[0].passband,
                );
              });
              pillWrap.appendChild(pillBtn);
            } else {
              const pill = document.createElement('span');
              pill.textContent = `${ch.type} ${ch.freq_mhz.toFixed(3)}`;
              pill.title = ch.desc || `${ch.type} ${ch.freq_mhz.toFixed(3)} MHz VHF Airband`;
              pill.style.fontSize = '9.5px';
              pill.style.fontFamily = 'var(--mono)';
              pill.style.padding = '2px 5px';
              pill.style.borderRadius = '3px';
              pill.style.background = 'var(--desk)';
              pill.style.color = 'var(--ink-2)';
              pill.style.border = '1px solid var(--rule)';
              pillWrap.appendChild(pill);
            }
          }
          atcBox.appendChild(pillWrap);
        }

        // 3. Live VHF SDR CTA (only if in LOS) OR Honest LOS Note + LiveATC Link
        if (atc.vhf_sdr_in_range && atc.vhf_sdrs.length > 0) {
          const topVhf = atc.vhf_sdrs[0];
          const targetVhfHz = atc.primary_vhf?.freq_hz ?? topVhf.freq_hz;
          const targetVhfMhz = (targetVhfHz / 1e6).toFixed(3);
          const vhfBtn = document.createElement('button');
          vhfBtn.type = 'button';
          vhfBtn.setAttribute('data-testid', 'atc-tune-vhf-btn');
          vhfBtn.textContent = `▶ Tune Live VHF ATC (${targetVhfMhz} MHz AM · ${topVhf.receiver.name})`;
          vhfBtn.style.width = '100%';
          vhfBtn.style.background = 'var(--gold)';
          vhfBtn.style.color = 'var(--gold-fg)';
          vhfBtn.style.border = 'none';
          vhfBtn.style.borderRadius = '4px';
          vhfBtn.style.padding = '6px 8px';
          vhfBtn.style.fontSize = '10.5px';
          vhfBtn.style.fontWeight = '700';
          vhfBtn.style.cursor = 'pointer';
          vhfBtn.addEventListener('click', (ev) => {
            ev.preventDefault();
            ev.stopPropagation();
            tuneVhfChannel(
              atc,
              targetVhfHz,
              `${targetVhfMhz} MHz AM`,
              topVhf.passband,
            );
          });
          atcBox.appendChild(vhfBtn);
        } else {
          const losNote = document.createElement('div');
          losNote.setAttribute('data-testid', 'atc-vhf-los-note');
          losNote.textContent =
            atc.vhf_coverage_note ||
            `No live VHF SDR within ${Math.round(atc.los_km)} km LOS — use LiveATC or Regional HF ATC below.`;
          losNote.style.fontSize = '9.5px';
          losNote.style.lineHeight = '1.35';
          losNote.style.color = 'var(--muted)';
          atcBox.appendChild(losNote);

          if (atc.nearest_airport?.liveatc_url) {
            const liveAtcLink = document.createElement('a');
            liveAtcLink.setAttribute('data-testid', 'atc-liveatc-link');
            liveAtcLink.href = atc.nearest_airport.liveatc_url;
            liveAtcLink.target = '_blank';
            liveAtcLink.rel = 'noopener noreferrer';
            liveAtcLink.textContent = `🎧 Open LiveATC (${atc.nearest_airport.ident}) ↗`;
            liveAtcLink.style.display = 'block';
            liveAtcLink.style.textAlign = 'center';
            liveAtcLink.style.background = 'var(--paper-alt)';
            liveAtcLink.style.color = 'var(--gold)';
            liveAtcLink.style.border = '1px solid var(--gold)';
            liveAtcLink.style.borderRadius = '4px';
            liveAtcLink.style.padding = '5px 8px';
            liveAtcLink.style.fontSize = '10.5px';
            liveAtcLink.style.fontWeight = '700';
            liveAtcLink.style.textDecoration = 'none';
            liveAtcLink.addEventListener('click', (ev) => ev.stopPropagation());
            atcBox.appendChild(liveAtcLink);
          }
        }

        // 4. Always-Live Active Regional HF ATC / VOLMET Channels
        if (atc.hf_channels.length > 0) {
          const hfHeader = document.createElement('div');
          hfHeader.textContent = `LIVE REGIONAL HF ATC / VOLMET (${atc.is_daylight ? 'DAY' : 'NIGHT'} BAND)`;
          hfHeader.style.fontSize = '9px';
          hfHeader.style.fontWeight = '700';
          hfHeader.style.letterSpacing = '0.05em';
          hfHeader.style.color = 'var(--muted)';
          hfHeader.style.marginTop = '2px';
          atcBox.appendChild(hfHeader);

          const hfWrap = document.createElement('div');
          hfWrap.setAttribute('data-testid', 'atc-hf-channels');
          hfWrap.style.display = 'flex';
          hfWrap.style.flexDirection = 'column';
          hfWrap.style.gap = '4px';

          atc.hf_channels.forEach((ch, idx) => {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.setAttribute('data-testid', `atc-hf-btn-${idx}`);
            const modeStr = (ch.mode || 'usb').toUpperCase();
            const mhzStr = (ch.freq_hz / 1e6).toFixed(3);
            btn.textContent = `📻 ${ch.label} · ${mhzStr} MHz ${modeStr}`;
            btn.title = ch.note || `Tune nearest drop-free HF SDR to ${ch.label}`;
            const isPrimary = idx === 0 && !atc.vhf_sdr_in_range;
            btn.style.width = '100%';
            btn.style.textAlign = 'left';
            btn.style.background = isPrimary ? 'var(--gold)' : 'var(--paper-alt)';
            btn.style.color = isPrimary ? 'var(--gold-fg)' : 'var(--ink)';
            btn.style.border = isPrimary ? 'none' : '1px solid var(--rule-hi)';
            btn.style.borderRadius = '4px';
            btn.style.padding = '5px 8px';
            btn.style.fontSize = '10.5px';
            btn.style.fontWeight = '700';
            btn.style.fontFamily = 'var(--mono)';
            btn.style.cursor = 'pointer';
            btn.addEventListener('click', (ev) => {
              ev.preventDefault();
              ev.stopPropagation();
              void tuneHfChannel(ch.freq_hz, ch.mode || 'usb', ch.label, ch.passband, btn);
            });
            hfWrap.appendChild(btn);
          });
          atcBox.appendChild(hfWrap);
        }

        // Re-evaluate MapLibre anchor after async hydration and nudge into map pane if needed
        popup.setLngLat(coords);
        keepPopupInViewport();
      };

      void api
        .getAircraftAtc({
          lat: coords[1],
          lon: coords[0],
          altitude_ft: altNum,
          is_military: isMil,
          callsign,
        })
        .then((atc) => {
          if (aborted) return;
          renderAtc(atc);
        })
        .catch(() => {
          if (aborted) return;
          atcBox.innerHTML = '';
          const errMsg = document.createElement('div');
          errMsg.textContent = 'ATC sector lookup unavailable — quick regional HF ATC fallback:';
          errMsg.style.fontSize = '10px';
          errMsg.style.color = 'var(--muted)';
          atcBox.appendChild(errMsg);

          const fbFreq = isMil ? 11_175_000 : 8_906_000;
          const fbLabel = isMil ? 'USAF HFGCS · 11.175 MHz USB' : 'HF Air Traffic · 8.906 MHz USB';
          const fbBtn = document.createElement('button');
          fbBtn.type = 'button';
          fbBtn.setAttribute('data-testid', 'atc-hf-btn-0');
          fbBtn.textContent = `📻 ${fbLabel}`;
          fbBtn.style.width = '100%';
          fbBtn.style.background = 'var(--gold)';
          fbBtn.style.color = 'var(--gold-fg)';
          fbBtn.style.border = 'none';
          fbBtn.style.borderRadius = '4px';
          fbBtn.style.padding = '5px 8px';
          fbBtn.style.fontSize = '10.5px';
          fbBtn.style.fontWeight = '700';
          fbBtn.style.cursor = 'pointer';
          fbBtn.addEventListener('click', (ev) => {
            ev.preventDefault();
            ev.stopPropagation();
            void tuneHfChannel(fbFreq, 'usb', fbLabel, { low: 150, high: 2850 }, fbBtn);
          });
          atcBox.appendChild(fbBtn);
        });
    };

    map.on('load', () => {
      mapLoadedRef.current = true;
      map.addImage('repeater-diamond', createDiamondIcon(), { pixelRatio: 2 });
      map.addImage('target-reticle', createTargetIcon(), { pixelRatio: 2 });
      map.addImage('aircraft-mil', createAircraftIcon('#f06e67'), { pixelRatio: 2 });
      map.addImage('aircraft-civ', createAircraftIcon('#7dd3fc'), { pixelRatio: 2 });
      map.addImage('vessel-arrow', createVesselIcon(), { pixelRatio: 2 });
      map.addImage('sat-icon', createSatelliteIcon(), { pixelRatio: 2 });

      // Sources
      const empty = EMPTY_FC as never;
      map.addSource('terminator', { type: 'geojson', data: empty });
      map.addSource('cables', { type: 'geojson', data: empty });
      map.addSource('range-rings', { type: 'geojson', data: empty });
      map.addSource('bearing-lines', { type: 'geojson', data: empty });
      map.addSource('intel-arcs', { type: 'geojson', data: empty });
      map.addSource('satellite-track', { type: 'geojson', data: empty });
      map.addSource('satnogs', { type: 'geojson', data: empty });
      map.addSource('repeaters', { type: 'geojson', data: empty });
      map.addSource('receivers', { type: 'geojson', data: empty });
      map.addSource('vessels', { type: 'geojson', data: empty });
      map.addSource('events', { type: 'geojson', data: empty });
      map.addSource('aircraft', { type: 'geojson', data: empty });
      map.addSource('satellites', { type: 'geojson', data: empty });
      map.addSource('intel-points', { type: 'geojson', data: empty });
      map.addSource('target-pin', { type: 'geojson', data: empty });
      map.addSource('streetview-fov', { type: 'geojson', data: empty });

      // 0. OpenFreeMap Real Airport Runways, Taxiways, Aprons & Labels (Z >= 10.5)
      map.addLayer({
        id: 'aeroway-apron-layer',
        type: 'fill',
        source: 'openfreemap',
        'source-layer': 'aeroway',
        minzoom: 10.5,
        filter: ['==', ['get', 'class'], 'apron'],
        paint: {
          'fill-color': '#252b36',
          'fill-opacity': 0.58,
        },
      });
      map.addLayer({
        id: 'aeroway-taxiway-layer',
        type: 'line',
        source: 'openfreemap',
        'source-layer': 'aeroway',
        minzoom: 11,
        filter: ['==', ['get', 'class'], 'taxiway'],
        paint: {
          'line-color': '#4b5563',
          'line-width': ['interpolate', ['linear'], ['zoom'], 11, 1.2, 16, 6.5],
          'line-opacity': 0.85,
        },
      });
      map.addLayer({
        id: 'aeroway-runway-fill',
        type: 'fill',
        source: 'openfreemap',
        'source-layer': 'aeroway',
        minzoom: 10.5,
        filter: [
          'all',
          ['==', ['geometry-type'], 'Polygon'],
          ['==', ['get', 'class'], 'runway'],
        ],
        paint: {
          'fill-color': '#1a1f29',
          'fill-outline-color': '#e0a82e',
          'fill-opacity': 0.9,
        },
      });
      map.addLayer({
        id: 'aeroway-runway-line',
        type: 'line',
        source: 'openfreemap',
        'source-layer': 'aeroway',
        minzoom: 10.5,
        filter: [
          'all',
          ['==', ['geometry-type'], 'LineString'],
          ['==', ['get', 'class'], 'runway'],
        ],
        paint: {
          'line-color': '#232a36',
          'line-width': ['interpolate', ['linear'], ['zoom'], 10.5, 3, 15.5, 16],
          'line-opacity': 0.92,
        },
      });
      map.addLayer({
        id: 'aeroway-runway-labels',
        type: 'symbol',
        source: 'openfreemap',
        'source-layer': 'aeroway',
        minzoom: 12,
        filter: [
          'all',
          ['==', ['geometry-type'], 'LineString'],
          ['==', ['get', 'class'], 'runway'],
          ['has', 'ref'],
        ],
        layout: {
          'text-field': ['get', 'ref'],
          'text-font': ['Noto Sans Bold'],
          'text-size': ['interpolate', ['linear'], ['zoom'], 12, 10, 16, 13],
          'symbol-placement': 'line-center',
        },
        paint: {
          'text-color': '#f2be42',
          'text-halo-color': '#0c0e12',
          'text-halo-width': 1.4,
        },
      });

      // 0b. 3D Extruded Buildings (OpenFreeMap planet vector tiles, Z >= 13)
      map.addLayer({
        id: 'buildings-3d-layer',
        type: 'fill-extrusion',
        source: 'openfreemap',
        'source-layer': 'building',
        minzoom: 13,
        filter: ['!=', ['get', 'hide_3d'], true],
        paint: {
          'fill-extrusion-color': [
            'interpolate',
            ['linear'],
            ['coalesce', ['get', 'render_height'], 12],
            0,
            '#232834',
            25,
            '#313847',
            80,
            '#464a56',
            180,
            '#7b6738',
            320,
            '#c89832',
          ],
          'fill-extrusion-height': [
            'interpolate',
            ['linear'],
            ['zoom'],
            13,
            0,
            13.7,
            ['coalesce', ['get', 'render_height'], 12],
          ],
          'fill-extrusion-base': ['coalesce', ['get', 'render_min_height'], 0],
          'fill-extrusion-opacity': 0.88,
          'fill-extrusion-vertical-gradient': true,
        },
      });

      // 1. Solar Terminator Overlay (Polygon fill + LineString greyline only!)
      map.addLayer({
        id: 'terminator-fill',
        type: 'fill',
        source: 'terminator',
        filter: ['==', ['geometry-type'], 'Polygon'],
        paint: {
          'fill-color': '#05070c',
          'fill-opacity': 0.42,
        },
      });
      map.addLayer({
        id: 'terminator-line',
        type: 'line',
        source: 'terminator',
        filter: ['==', ['geometry-type'], 'LineString'],
        paint: {
          'line-color': '#f2be42',
          'line-width': 1.5,
          'line-opacity': 0.78,
          'line-dasharray': [4, 2],
        },
      });

      // 2. Submarine Fiber-Optic Cables (true TeleGeography colors w/ teal fallback)
      map.addLayer({
        id: 'cables-layer',
        type: 'line',
        source: 'cables',
        layout: { visibility: 'none' },
        paint: {
          'line-color': ['coalesce', ['get', 'color'], '#2dd4bf'],
          'line-width': ['interpolate', ['linear'], ['zoom'], 1.5, 1.0, 6, 1.8],
          'line-opacity': 0.65,
        },
      });

      // 3. RF Propagation Range Rings
      map.addLayer({
        id: 'range-rings-fill',
        type: 'fill',
        source: 'range-rings',
        paint: {
          'fill-color': '#7dd3fc',
          'fill-opacity': 0.06,
        },
      });
      map.addLayer({
        id: 'range-rings-line',
        type: 'line',
        source: 'range-rings',
        paint: {
          'line-color': '#7dd3fc',
          'line-width': 1.4,
          'line-opacity': 0.75,
          'line-dasharray': [5, 3],
        },
      });

      // 4. Great-Circle Bearing Lines (Target Pin -> Top 5 Matched SDRs)
      map.addLayer({
        id: 'bearing-lines-layer',
        type: 'line',
        source: 'bearing-lines',
        paint: {
          'line-color': [
            'case',
            ['boolean', ['get', 'in_band'], true],
            '#f2be42',
            '#8f897e',
          ],
          'line-width': ['case', ['==', ['get', 'rank'], 1], 2.2, 1.4],
          'line-opacity': 0.85,
          'line-dasharray': [3, 2],
        },
      });

      // 5. Public Intelligence Origin -> Theater Arcs
      map.addLayer({
        id: 'intel-arcs-layer',
        type: 'line',
        source: 'intel-arcs',
        layout: { visibility: 'none' },
        paint: {
          'line-color': '#f2be42',
          'line-width': 1.4,
          'line-opacity': 0.72,
          'line-dasharray': [4, 2],
        },
      });

      // 6. Selected Satellite 90-min Ground Track (LineString) & Visibility Horizon Footprint (Polygon)
      map.addLayer({
        id: 'satellite-footprint-fill',
        type: 'fill',
        source: 'satellite-track',
        filter: ['==', ['geometry-type'], 'Polygon'],
        layout: { visibility: 'none' },
        paint: {
          'fill-color': '#c084fc',
          'fill-opacity': 0.08,
        },
      });
      map.addLayer({
        id: 'satellite-footprint-line',
        type: 'line',
        source: 'satellite-track',
        filter: ['==', ['geometry-type'], 'Polygon'],
        layout: { visibility: 'none' },
        paint: {
          'line-color': '#c084fc',
          'line-width': 1.2,
          'line-opacity': 0.45,
          'line-dasharray': [3, 3],
        },
      });
      map.addLayer({
        id: 'satellite-track-layer',
        type: 'line',
        source: 'satellite-track',
        filter: ['==', ['geometry-type'], 'LineString'],
        layout: { visibility: 'none' },
        paint: {
          'line-color': '#c084fc',
          'line-width': 2.2,
          'line-opacity': 0.88,
          'line-dasharray': [6, 3],
        },
      });

      // 7. SatNOGS Ground Stations
      map.addLayer({
        id: 'satnogs-layer',
        type: 'circle',
        source: 'satnogs',
        paint: {
          'circle-radius': ['interpolate', ['linear'], ['zoom'], 2, 3, 7, 5.5],
          'circle-color': '#a78bfa',
          'circle-stroke-color': '#111317',
          'circle-stroke-width': 1,
          'circle-opacity': 0.85,
        },
      });

      // 8. Repeaters & Transmitters (Crisp Diamonds)
      map.addLayer({
        id: 'repeaters-layer',
        type: 'symbol',
        source: 'repeaters',
        layout: {
          'icon-image': 'repeater-diamond',
          'icon-size': ['interpolate', ['linear'], ['zoom'], 2, 0.75, 8, 1.05],
          'icon-allow-overlap': true,
        },
        paint: { 'icon-opacity': 0.9 },
      });

      // 9. Global SDR Receivers (top-level zoom interpolate per MapLibre spec!)
      map.addLayer({
        id: 'receivers-layer',
        type: 'circle',
        source: 'receivers',
        paint: {
          'circle-radius': [
            'interpolate',
            ['linear'],
            ['zoom'],
            1.5,
            ['case', ['==', ['get', 'status_cat'], 'active'], 8, 3.4],
            6,
            ['case', ['==', ['get', 'status_cat'], 'active'], 9, 5.5],
            10,
            ['case', ['==', ['get', 'status_cat'], 'active'], 10.5, 7.5],
          ],
          'circle-color': [
            'match',
            ['get', 'status_cat'],
            'active',
            '#f2be42',
            'stream_ready',
            '#5dc98a',
            'stream_busy',
            '#e0a82e',
            'web_only',
            '#7dd3fc',
            '#64748b',
          ],
          'circle-stroke-color': [
            'case',
            ['==', ['get', 'status_cat'], 'active'],
            '#ffffff',
            '#111317',
          ],
          'circle-stroke-width': ['case', ['==', ['get', 'status_cat'], 'active'], 2.2, 1],
          'circle-opacity': 0.95,
        },
      });

      // 10. AIS Vessels
      map.addLayer({
        id: 'vessels-layer',
        type: 'symbol',
        source: 'vessels',
        layout: {
          visibility: 'none',
          'icon-image': 'vessel-arrow',
          'icon-size': ['interpolate', ['linear'], ['zoom'], 2, 0.6, 8, 0.95],
          'icon-rotate': ['coalesce', ['get', 'heading_deg'], ['get', 'cog_deg'], 0],
          'icon-rotation-alignment': 'map',
          'icon-allow-overlap': true,
        },
        paint: { 'icon-opacity': 0.9 },
      });

      // 11. Conflict / Thermal / Seismic Events
      map.addLayer({
        id: 'events-layer',
        type: 'circle',
        source: 'events',
        layout: { visibility: 'none' },
        paint: {
          'circle-radius': ['interpolate', ['linear'], ['zoom'], 2, 4.5, 7, 7.5],
          'circle-color': [
            'match',
            ['get', 'category'],
            'military',
            '#f06e67',
            'thermal',
            '#fb923c',
            'seismic',
            '#a78bfa',
            '#f2be42',
          ],
          'circle-stroke-color': '#111317',
          'circle-stroke-width': 1.4,
          'circle-opacity': 0.9,
        },
      });

      // 12. ADS-B Aircraft
      map.addLayer({
        id: 'aircraft-layer',
        type: 'symbol',
        source: 'aircraft',
        layout: {
          visibility: 'none',
          'icon-image': [
            'case',
            ['boolean', ['get', 'is_military'], true],
            'aircraft-mil',
            'aircraft-civ',
          ],
          'icon-size': ['interpolate', ['linear'], ['zoom'], 2, 0.65, 8, 1.0],
          'icon-rotate': ['coalesce', ['get', 'heading_deg'], ['get', 'track'], 0],
          'icon-rotation-alignment': 'map',
          'icon-allow-overlap': true,
        },
        paint: { 'icon-opacity': 0.95 },
      });

      // 13. Orbital Satellites
      map.addLayer({
        id: 'satellites-layer',
        type: 'symbol',
        source: 'satellites',
        layout: {
          visibility: 'none',
          'icon-image': 'sat-icon',
          'icon-size': ['interpolate', ['linear'], ['zoom'], 2, 0.72, 7, 1.05],
          'icon-allow-overlap': true,
        },
        paint: { 'icon-opacity': 0.95 },
      });

      // 14. Public Intelligence Points
      map.addLayer({
        id: 'intel-points-layer',
        type: 'circle',
        source: 'intel-points',
        layout: { visibility: 'none' },
        paint: {
          'circle-radius': ['interpolate', ['linear'], ['zoom'], 2, 5, 7, 7.5],
          'circle-color': '#f2be42',
          'circle-stroke-color': '#0c0e12',
          'circle-stroke-width': 1.5,
          'circle-opacity': 0.9,
        },
      });

      // 15. Target Pin Reticle
      map.addLayer({
        id: 'target-pin-layer',
        type: 'symbol',
        source: 'target-pin',
        layout: {
          'icon-image': 'target-reticle',
          'icon-size': 1.05,
          'icon-allow-overlap': true,
        },
      });

      // 16. Active Street View Camera FOV Cone (live gold wedge + camera origin)
      map.addLayer({
        id: 'streetview-fov-fill',
        type: 'fill',
        source: 'streetview-fov',
        filter: ['==', ['geometry-type'], 'Polygon'],
        paint: {
          'fill-color': '#f2be42',
          'fill-opacity': 0.28,
        },
      });
      map.addLayer({
        id: 'streetview-fov-line',
        type: 'line',
        source: 'streetview-fov',
        filter: ['==', ['geometry-type'], 'Polygon'],
        paint: {
          'line-color': '#f2be42',
          'line-width': 1.8,
          'line-opacity': 0.9,
        },
      });
      map.addLayer({
        id: 'streetview-fov-origin',
        type: 'circle',
        source: 'streetview-fov',
        filter: ['==', ['geometry-type'], 'Point'],
        paint: {
          'circle-radius': 5.5,
          'circle-color': '#f2be42',
          'circle-stroke-color': '#0c0e12',
          'circle-stroke-width': 2,
        },
      });

      // 17. True WebGL Three.js 3D Aircraft & Ship Models Layer (Z >= 10.5)
      try {
        const threeLayer = new ThreeModelsLayer();
        threeLayerRef.current = threeLayer;
        map.addLayer(threeLayer);
      } catch {
        threeLayerRef.current = null;
      }

      const interactiveLayers = [
        'aircraft-layer',
        'satellites-layer',
        'intel-points-layer',
        'events-layer',
        'vessels-layer',
        'receivers-layer',
        'repeaters-layer',
        'satnogs-layer',
        'cables-layer',
      ];

      for (const lid of interactiveLayers) {
        map.on('mouseenter', lid, () => {
          if (!useIntelStore.getState().streetViewPickMode) {
            map.getCanvas().style.cursor = 'pointer';
          }
        });
        map.on('mouseleave', lid, () => {
          map.getCanvas().style.cursor = useIntelStore.getState().streetViewPickMode
            ? 'crosshair'
            : '';
        });
      }

      // Unified priority-ordered click dispatcher (Street View pick mode first; top-most layer wins; empty map drops target pin)
      map.on('click', (e) => {
        const stClick = useIntelStore.getState();
        if (stClick.streetViewPickMode) {
          stClick.openStreetView({
            lat: e.lngLat.lat,
            lon: e.lngLat.lng,
            label: 'Ground Location',
          });
          return;
        }

        const existingLayers = interactiveLayers.filter((id) => Boolean(map.getLayer(id)));
        const hits = map.queryRenderedFeatures(e.point, { layers: existingLayers });

        if (hits.length === 0) {
          void useIntelStore.getState().setTargetPin(e.lngLat.lat, e.lngLat.lng);
          return;
        }

        // Pick highest-priority layer feature so aircraft/satellites/events are never shadowed by cables/receivers below
        let chosen = hits[0];
        let bestRank = interactiveLayers.indexOf(chosen.layer.id);
        for (const f of hits) {
          const r = interactiveLayers.indexOf(f.layer.id);
          if (r !== -1 && (bestRank === -1 || r < bestRank)) {
            chosen = f;
            bestRank = r;
          }
        }

        const layerId = chosen.layer.id;
        const p = (chosen.properties ?? {}) as Record<string, unknown>;
        const coords: [number, number] =
          chosen.geometry.type === 'Point'
            ? (chosen.geometry.coordinates as [number, number])
            : [e.lngLat.lng, e.lngLat.lat];

        if (layerId === 'aircraft-layer') {
          openAircraftAtcPopup(p, coords);
          return;
        }

        if (layerId === 'receivers-layer') {
          const id = String(p.id ?? '');
          const rx = receiverByIdRef.current.get(id);
          if (!rx) return;
          selectReceiver(rx);
          const typeLabel = formatReceiverTypeLabel(rx.type);
          const rows: [string, string][] = [
            ['Type:', typeLabel],
            ['Loc:', rx.location ?? rx.grid ?? `${rx.lat?.toFixed(2)}, ${rx.lon?.toFixed(2)}`],
            [
              'Range:',
              `${formatFrequency(rx.freq_min_hz, 2)} – ${formatFrequency(rx.freq_max_hz, 2)}`,
            ],
            ...(rx.freq_offset_hz
              ? ([['Offset:', `+${formatFrequency(rx.freq_offset_hz, 2)}`]] as [string, string][])
              : []),
            ...(rx.users !== null && rx.users !== undefined && rx.users_max
              ? ([['Users:', `${rx.users} / ${rx.users_max} ch`]] as [string, string][])
              : []),
            ...(rx.snr_all !== null && rx.snr_all !== undefined
              ? ([['SNR:', `${rx.snr_all} dB${rx.snr_hf ? ` / ${rx.snr_hf} dB HF` : ''}`]] as [
                  string,
                  string,
                ][])
              : []),
            ...(rx.antenna ? ([['Ant:', rx.antenna]] as [string, string][]) : []),
            ...(rx.sdr_hw ? ([['HW:', rx.sdr_hw]] as [string, string][]) : []),
          ];

          const actions: {
            label: string;
            primary?: boolean;
            instant?: boolean;
            testId?: string;
            onClick?: () => void | boolean | Promise<void | boolean>;
            href?: string;
          }[] = [];
          if (rx.streamable) {
            actions.push({
              label: '▶ TUNE LIVE',
              primary: true,
              onClick: () => useIntelStore.getState().tuneToReceiver(rx),
            });
          } else if (rx.url) {
            actions.push({ label: 'OPEN WEB UI ↗', href: rx.url });
          }
          if (rx.lat !== null && rx.lon !== null) {
            const rxLat = rx.lat;
            const rxLon = rx.lon;
            actions.push({
              label: 'PIN',
              instant: true,
              onClick: () => {
                void useIntelStore.getState().setTargetPin(rxLat, rxLon);
              },
            });
            actions.push({
              label: '◱ 3D',
              instant: true,
              testId: 'popup-3d-view-btn',
              onClick: () => {
                useIntelStore.getState().flyToLocation(rxLat, rxLon, 16.0, {
                  pitch: 65,
                  enable3d: true,
                });
              },
            });
            actions.push({
              label: '📷 SV',
              instant: true,
              testId: 'popup-streetview-btn',
              onClick: () => {
                useIntelStore.getState().openStreetView({
                  lat: rxLat,
                  lon: rxLon,
                  label: rx.name,
                  entityType: 'receiver',
                });
              },
            });
          }

          const rxBadge = !rx.online
            ? 'OFFLINE'
            : rx.type === 'web888'
              ? rx.streamable
                ? 'WEB-888 · LIVE'
                : 'WEB-888'
              : rx.streamable
                ? 'LIVE STREAM'
                : typeLabel;

          openEntityPopup(
            rx.name,
            rxBadge,
            rx.streamable ? 'var(--forest)' : rx.online ? 'var(--gold)' : 'var(--crimson)',
            rows,
            coords,
            actions,
          );
          return;
        }

        if (layerId === 'repeaters-layer') {
          const freqHz = Number(p.freq_hz ?? 0);
          openEntityPopup(
            String(p.callsign || p.name || 'Transmitter'),
            String(p.mode || 'RF TX'),
            'var(--gold)',
            [
              ['Name:', String(p.name ?? '')],
              ['Freq:', formatFrequency(freqHz)],
              ['Tone:', String(p.tone ?? '')],
              ['QTH:', [p.location, p.country].filter(Boolean).join(', ')],
              ['Notes:', String(p.notes ?? '')],
            ],
            coords,
            [
              {
                label: '▶ TUNE FREQ + AUTO-SDR',
                primary: true,
                onClick: () => {
                  const st = useIntelStore.getState();
                  const mode = normalizeOsintDemodMode(String(p.mode ?? ''));
                  return st.pinAndAutoConnect(
                    coords[1],
                    coords[0],
                    freqHz > 0 ? freqHz : undefined,
                    p.mode ? mode : undefined,
                  );
                },
              },
            ],
          );
          return;
        }

        if (layerId === 'satnogs-layer') {
          openEntityPopup(
            `SatNOGS #${p.id}: ${p.name}`,
            String(p.status ?? 'ONLINE'),
            'var(--satnogs)',
            [
              ['Grid:', String(p.qthlocator ?? '')],
              ['Alt:', p.altitude ? `${p.altitude} m` : ''],
              ['Obs:', String(p.observations ?? '')],
              ['Bands:', String(p.bands ?? '')],
            ],
            coords,
          );
          return;
        }

        if (layerId === 'vessels-layer') {
          const suggestedHz = Number(p.suggested_rf_hz ?? 156_800_000);
          const suggestedMode = normalizeOsintDemodMode(String(p.suggested_rf_mode ?? 'fm'));
          const vHeading = Number(p.true_heading_deg ?? p.heading_deg ?? p.cog_deg ?? 0) || 0;
          const vName = String(p.name || `MMSI ${p.mmsi}`);
          openEntityPopup(
            vName,
            String(p.ship_category ?? 'AIS').toUpperCase(),
            '#38bdf8',
            [
              ['MMSI / CS:', [p.mmsi, p.callsign].filter(Boolean).join(' · ')],
              ['Type:', String(p.ship_type ?? '')],
              ['Status:', String(p.nav_status_text ?? '')],
              ['Dest:', String(p.destination ?? '')],
              [
                'SOG / COG:',
                [
                  p.sog_kt !== undefined ? `${p.sog_kt} kt` : '',
                  p.cog_deg !== undefined && p.cog_deg !== null
                    ? `${Math.round(Number(p.cog_deg))}°`
                    : '',
                ]
                  .filter(Boolean)
                  .join(' · '),
              ],
              ['RF Cue:', String(p.suggested_rf_label ?? formatFrequency(suggestedHz, 3))],
            ],
            coords,
            [
              {
                label: `▶ TUNE ${formatFrequency(suggestedHz, 3)} + AUTO-SDR`,
                primary: true,
                onClick: () =>
                  useIntelStore
                    .getState()
                    .pinAndAutoConnect(coords[1], coords[0], suggestedHz, suggestedMode),
              },
              ...(suggestedHz > 30_000_000
                ? [
                    {
                      label: '2.182 MHz USB (GMDSS)',
                      onClick: () =>
                        useIntelStore
                          .getState()
                          .pinAndAutoConnect(coords[1], coords[0], 2_182_000, 'usb', {
                            low: 150,
                            high: 2850,
                          }),
                    },
                  ]
                : []),
              {
                label: '◱ 3D View',
                instant: true,
                testId: 'popup-3d-view-btn',
                onClick: () => {
                  useIntelStore.getState().flyToLocation(coords[1], coords[0], 15.5, {
                    pitch: 66,
                    bearing: vHeading,
                    enable3d: true,
                  });
                },
              },
              {
                label: '📷 Street View',
                instant: true,
                testId: 'popup-streetview-btn',
                onClick: () => {
                  useIntelStore.getState().openStreetView({
                    lat: coords[1],
                    lon: coords[0],
                    heading: vHeading,
                    label: vName,
                    entityType: 'vessel',
                  });
                },
              },
            ],
          );
          return;
        }

        if (layerId === 'satellites-layer') {
          const norad = p.norad_id ?? p.norad_cat_id;
          const suggestedHz = Number(p.suggested_rf_hz ?? 145_800_000);
          const suggestedMode = normalizeOsintDemodMode(String(p.suggested_rf_mode ?? 'fm'));
          const actions: {
            label: string;
            primary?: boolean;
            onClick?: () => void | boolean | Promise<void | boolean>;
            href?: string;
          }[] = [];
          if (norad) {
            actions.push({
              label: '90m ORBIT',
              primary: true,
              onClick: () => useIntelStore.getState().loadSatelliteTrack(String(norad)),
            });
          }
          actions.push({
            label: `▶ TUNE ${formatFrequency(suggestedHz, 2)}`,
            onClick: () =>
              useIntelStore
                .getState()
                .pinAndAutoConnect(coords[1], coords[0], suggestedHz, suggestedMode),
          });
          if (p.satnogs_db_url) {
            actions.push({ label: 'SatNOGS ↗', href: String(p.satnogs_db_url) });
          }
          openEntityPopup(
            String(p.name || `NORAD ${norad}`),
            `${String(p.orbit_regime ?? 'ORBIT')} · ${String(p.group ?? '').toUpperCase()}`,
            '#c084fc',
            [
              ['NORAD:', String(norad ?? '')],
              [
                'Alt / Vel:',
                [
                  p.altitude_km !== undefined ? `${Math.round(Number(p.altitude_km))} km` : '',
                  p.velocity_kms !== undefined
                    ? `${Number(p.velocity_kms).toFixed(2)} km/s`
                    : '',
                ]
                  .filter(Boolean)
                  .join(' · '),
              ],
              [
                'Footprint:',
                p.footprint_radius_km !== undefined
                  ? `${Math.round(Number(p.footprint_radius_km))} km horizon`
                  : '',
              ],
              ['RF Band:', String(p.rf_band ?? formatFrequency(suggestedHz, 2))],
            ],
            coords,
            actions,
          );
          return;
        }

        if (layerId === 'events-layer') {
          const suggestedHz = Number(p.suggested_rf_hz ?? 11_175_000);
          const suggestedMode = normalizeOsintDemodMode(String(p.suggested_rf_mode ?? 'usb'));
          openEntityPopup(
            String(p.title || 'OSINT Event'),
            `${String(p.category ?? 'EVENT').toUpperCase()} · ${String(p.severity ?? '').toUpperCase()}`,
            p.category === 'military'
              ? '#f06e67'
              : p.category === 'seismic'
                ? '#a78bfa'
                : '#fb923c',
            [
              ['Source:', String(p.source ?? '')],
              ...(p.place ? ([['Place:', String(p.place)]] as [string, string][]) : []),
              ...(p.magnitude !== undefined && p.magnitude !== null
                ? ([
                    [
                      'Magnitude:',
                      `${p.magnitude}${p.magnitude_unit ? ` ${p.magnitude_unit}` : ''}${p.depth_km ? ` · ${p.depth_km} km depth` : ''}`,
                    ],
                  ] as [string, string][])
                : []),
              ['Time:', String(p.timestamp ?? '')],
              ['RF Cue:', String(p.suggested_rf_label ?? formatFrequency(suggestedHz, 2))],
            ],
            coords,
            [
              {
                label: `▶ TUNE ${formatFrequency(suggestedHz, 2)} + AUTO-SDR`,
                primary: true,
                onClick: () =>
                  useIntelStore
                    .getState()
                    .pinAndAutoConnect(coords[1], coords[0], suggestedHz, suggestedMode),
              },
              ...(p.url ? [{ label: 'SOURCE ↗', href: String(p.url) }] : []),
            ],
          );
          return;
        }

        if (layerId === 'cables-layer') {
          const suggestedHz = Number(p.suggested_rf_hz ?? 156_800_000);
          const suggestedMode = normalizeOsintDemodMode(String(p.suggested_rf_mode ?? 'fm'));
          openEntityPopup(
            String(p.name || 'Submarine Fiber Cable'),
            'SUBSEA CABLE',
            '#2dd4bf',
            [
              ['Source:', 'TeleGeography Submarine Cable Map'],
              ['RF Cue:', String(p.suggested_rf_label ?? 'Marine VHF Ch16 (156.8 MHz)')],
            ],
            coords,
            [
              {
                label: '▶ TUNE Ch16 + AUTO-SDR',
                primary: true,
                onClick: () =>
                  useIntelStore
                    .getState()
                    .pinAndAutoConnect(coords[1], coords[0], suggestedHz, suggestedMode),
              },
              {
                label: '2.182 MHz GMDSS',
                onClick: () =>
                  useIntelStore
                    .getState()
                    .pinAndAutoConnect(coords[1], coords[0], 2_182_000, 'usb', {
                      low: 150,
                      high: 2850,
                    }),
              },
              ...(p.url ? [{ label: 'CABLE MAP ↗', href: String(p.url) }] : []),
            ],
          );
          return;
        }

        if (layerId === 'intel-points-layer') {
          openEntityPopup(
            String(p.title || 'Public Intelligence Release'),
            `${String(p.category ?? 'INTEL').toUpperCase()}${p.severity ? ` · ${String(p.severity).toUpperCase()}` : ''}`,
            '#f2be42',
            [
              ['Origin:', String(p.origin_name ?? p.source_label ?? p.source ?? '')],
              ['Theater:', String(p.target_name ?? p.target_scope ?? '')],
              ...(p.distance_km
                ? ([['Arc Dist:', `${Math.round(Number(p.distance_km))} km`]] as [string, string][])
                : []),
              ['Published:', String(p.published_at ?? p.date ?? '')],
            ],
            coords,
            [
              {
                label: '▶ PIN THEATER + AUTO-SDR',
                primary: true,
                onClick: () =>
                  useIntelStore.getState().pinAndAutoConnect(coords[1], coords[0]),
              },
              ...(p.url ? [{ label: 'OFFICIAL RELEASE ↗', href: String(p.url) }] : []),
            ],
          );
        }
      });

      // Right-click anywhere -> drop target pin
      map.on('contextmenu', (e) => {
        e.preventDefault();
        void useIntelStore.getState().setTargetPin(e.lngLat.lat, e.lngLat.lng);
      });

      map.on('mousemove', (e) => {
        setCursorInfo({ lat: e.lngLat.lat, lon: e.lngLat.lng, zoom: map.getZoom() });
      });

      map.on('zoomend', () => {
        setCursorInfo((prev) => ({ ...prev, zoom: map.getZoom() }));
      });

      map.on('moveend', () => {
        const c = map.getCenter();
        const st = useIntelStore.getState();
        st.setMapCenter(c.lat, c.lng);
        st.setMapPitch(map.getPitch());
      });

      map.on('pitchend', () => {
        useIntelStore.getState().setMapPitch(map.getPitch());
      });

      // Apply latest store baseMap, 3D terrain/sky/models & layer visibility/opacity immediately on load
      // so changes toggled before map.on('load') completes are never dropped.
      const latest = useIntelStore.getState();
      applyBaseMapToMap(map, latest.baseMap);
      applySkyToMap(map, latest.theme, latest.baseMap);
      applyTerrainToMap(map, latest.layers.terrain3d.visible, latest.terrainExaggeration);
      applyLayersToMap(map, latest.layers);
      if (threeLayerRef.current) {
        threeLayerRef.current.setEnabled(latest.layers.models3d.visible);
        threeLayerRef.current.setData(
          latest.aircraftGeo,
          latest.layers.aircraft.visible,
          latest.vesselsGeo,
          latest.layers.vessels.visible,
        );
      }
    });

    const ro = new ResizeObserver(() => {
      map.resize();
    });
    ro.observe(containerRef.current);

    return () => {
      ro.disconnect();
      popupRef.current?.remove();
      mapLoadedRef.current = false;
      threeLayerRef.current = null;
      map.remove();
      mapRef.current = null;
    };
  }, [selectReceiver]);

  // Base map zero-flicker switch + sky adaptation
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapLoadedRef.current) return;
    applyBaseMapToMap(map, baseMap);
    applySkyToMap(map, theme, baseMap);
  }, [baseMap, theme]);

  // 3D Terrain DEM & exaggeration sync
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapLoadedRef.current) return;
    applyTerrainToMap(map, layers.terrain3d.visible, terrainExaggeration);
  }, [layers.terrain3d.visible, terrainExaggeration]);

  // 3D WebGL Aircraft & Vessel models sync
  useEffect(() => {
    const layer = threeLayerRef.current;
    if (!layer) return;
    layer.setEnabled(layers.models3d.visible);
    layer.setData(
      aircraftGeo,
      layers.aircraft.visible,
      vesselsGeo,
      layers.vessels.visible,
    );
  }, [
    layers.models3d.visible,
    layers.aircraft.visible,
    layers.vessels.visible,
    aircraftGeo,
    vesselsGeo,
  ]);

  // Street View pick mode cursor hint
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    map.getCanvas().style.cursor = streetViewPickMode ? 'crosshair' : '';
  }, [streetViewPickMode]);

  const syncSource = (sourceId: string, data: GeoJSONFeatureCollection) => {
    const map = mapRef.current;
    if (!map || !mapLoadedRef.current) return;
    const src = map.getSource(sourceId) as GeoJSONSource | undefined;
    if (src) src.setData(data as never);
  };

  useEffect(() => {
    const pushAll = () => {
      syncSource('receivers', receiversGeo);
      syncSource('satnogs', satnogsGeo);
      syncSource('repeaters', repeatersGeo);
      syncSource('terminator', terminatorGeo);
      syncSource('range-rings', rangeRingsGeo);
      syncSource('bearing-lines', bearingLinesGeo);
      syncSource('target-pin', targetPinGeo);
      syncSource('aircraft', aircraftGeo);
      syncSource('vessels', vesselsGeo);
      syncSource('events', eventsGeo);
      syncSource('satellites', satellitesGeo);
      syncSource('satellite-track', satelliteTrackGeo);
      syncSource('cables', cablesGeo);
      syncSource('intel-points', intelPointsGeo);
      syncSource('intel-arcs', intelArcsGeo);
      syncSource('streetview-fov', streetViewFovGeo);
    };
    const map = mapRef.current;
    if (!map) return;
    if (mapLoadedRef.current) {
      pushAll();
      return;
    }
    map.once('load', pushAll);
    return () => {
      map.off('load', pushAll);
    };
  }, [
    receiversGeo,
    satnogsGeo,
    repeatersGeo,
    terminatorGeo,
    rangeRingsGeo,
    bearingLinesGeo,
    targetPinGeo,
    aircraftGeo,
    vesselsGeo,
    eventsGeo,
    satellitesGeo,
    satelliteTrackGeo,
    cablesGeo,
    intelPointsGeo,
    intelArcsGeo,
    streetViewFovGeo,
  ]);

  // Sync visibility & opacity across all map layers
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapLoadedRef.current) return;
    applyLayersToMap(map, layers);
  }, [layers]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapFlyTarget) return;
    map.flyTo({
      center: [mapFlyTarget.lon, mapFlyTarget.lat],
      zoom: mapFlyTarget.zoom ?? 6,
      ...(mapFlyTarget.pitch !== undefined ? { pitch: mapFlyTarget.pitch } : {}),
      ...(mapFlyTarget.bearing !== undefined ? { bearing: mapFlyTarget.bearing } : {}),
      duration: 950,
    });
  }, [mapFlyTarget]);

  const handleToggle3dPitch = () => {
    const map = mapRef.current;
    if (!map) return;
    const isTilted = map.getPitch() >= 15;
    if (isTilted) {
      map.easeTo({ pitch: 0, bearing: 0, duration: 550 });
      useIntelStore.getState().setMapPitch(0);
    } else {
      const st = useIntelStore.getState();
      if (!st.layers.terrain3d.visible) st.toggleLayer('terrain3d');
      if (!st.layers.buildings3d.visible) st.toggleLayer('buildings3d');
      map.easeTo({ pitch: 62, duration: 600 });
      st.setMapPitch(62);
    }
  };

  const handleResetNorth2d = () => {
    const map = mapRef.current;
    if (!map) return;
    map.easeTo({ pitch: 0, bearing: 0, duration: 450 });
    useIntelStore.getState().setMapPitch(0);
  };

  const isTilted3d = mapPitch >= 15;
  const topMatches = matchedReceivers.slice(0, 5);

  return (
    <div className="relative h-full w-full overflow-hidden" style={{ background: 'var(--desk)' }}>
      <div ref={containerRef} className="h-full w-full" />

      {/* Right-Edge 3D Camera & Street View Control Dock (aligned directly below MapLibre NavigationControl) */}
      <div
        className="pointer-events-auto absolute right-2.5 top-[106px] z-20 flex flex-col gap-1"
        data-testid="map-3d-toolbar"
      >
        <button
          type="button"
          data-testid="map-3d-toggle"
          onClick={handleToggle3dPitch}
          title={
            isTilted3d
              ? `Switch to 2D Top-Down (current tilt ${Math.round(mapPitch)}°)`
              : 'Tilt into 3D Terrain & Extruded Buildings (62°)'
          }
          className="flex h-[34px] w-[34px] flex-col items-center justify-center rounded border text-[9px] font-bold font-mono-num shadow-panel backdrop-blur-md transition-colors"
          style={{
            background: isTilted3d
              ? 'var(--gold)'
              : 'color-mix(in srgb, var(--paper) 94%, transparent)',
            borderColor: isTilted3d ? 'var(--gold)' : 'var(--rule)',
            color: isTilted3d ? 'var(--gold-fg)' : 'var(--ink)',
          }}
        >
          <Box className="h-3 w-3" />
          <span className="leading-none">{isTilted3d ? '2D' : '3D'}</span>
        </button>

        {isTilted3d && (
          <button
            type="button"
            data-testid="map-reset-tilt-btn"
            onClick={handleResetNorth2d}
            title={`Reset pitch (${Math.round(mapPitch)}°) & face North`}
            className="flex h-[28px] w-[34px] flex-col items-center justify-center rounded border text-[8.5px] font-bold font-mono-num shadow-panel backdrop-blur-md transition-colors hover:border-gold hover:text-gold"
            style={{
              background: 'color-mix(in srgb, var(--paper) 94%, transparent)',
              borderColor: 'var(--rule)',
              color: 'var(--ink-2)',
            }}
          >
            <Compass className="h-3 w-3" />
            <span className="leading-none">{Math.round(mapPitch)}°</span>
          </button>
        )}

        <button
          type="button"
          data-testid="map-streetview-btn"
          onClick={() => setStreetViewPickMode(!streetViewPickMode)}
          title={
            streetViewPickMode
              ? 'Cancel Street View click mode (Esc)'
              : 'Street View & 360° Ground Imagery — click anywhere on map'
          }
          className="flex h-[34px] w-[34px] flex-col items-center justify-center rounded border text-[8.5px] font-bold font-mono-num shadow-panel backdrop-blur-md transition-colors"
          style={{
            background: streetViewPickMode
              ? 'var(--gold)'
              : 'color-mix(in srgb, var(--paper) 94%, transparent)',
            borderColor: streetViewPickMode ? 'var(--gold)' : 'var(--rule)',
            color: streetViewPickMode ? 'var(--gold-fg)' : 'var(--ink)',
          }}
        >
          <Camera className="h-3 w-3" />
          <span className="leading-none">SV</span>
        </button>
      </div>

      {/* Street View Pick Mode Banner */}
      {streetViewPickMode && (
        <div
          data-testid="streetview-pick-banner"
          className="pointer-events-auto absolute bottom-2.5 left-[264px] z-30 flex items-center gap-2 rounded border px-2.5 py-1 text-[10.5px] font-semibold font-mono-num shadow-panel backdrop-blur-md"
          style={{
            background: 'color-mix(in srgb, var(--header-bg) 95%, transparent)',
            borderColor: 'var(--gold)',
            color: 'var(--gold)',
          }}
        >
          <Camera className="h-3.5 w-3.5 shrink-0" />
          <span>Click anywhere on map for Street View &amp; 360° ground imagery</span>
          <button
            type="button"
            onClick={() => setStreetViewPickMode(false)}
            className="rounded border px-1.5 py-0.5 text-[9.5px] text-ink-2 hover:border-gold hover:text-gold"
            style={{ borderColor: 'var(--rule)' }}
          >
            Cancel
          </button>
        </div>
      )}

      {/* Target Pin & Matched Nearest SDRs HUD Card (anchored bottom-right, clear of LayerControl & 3D control dock) */}
      {targetPin && (
        <div
          data-testid="target-pin-hud"
          className="pointer-events-auto absolute bottom-14 right-14 z-20 flex max-h-[calc(100%-68px)] w-[304px] max-w-[calc(100%-72px)] flex-col overflow-hidden rounded-md border shadow-panel backdrop-blur-md"
          style={{
            background: 'color-mix(in srgb, var(--paper) 94%, transparent)',
            borderColor: 'var(--gold)',
          }}
        >
          <div
            className="flex shrink-0 items-center justify-between gap-1 border-b px-2.5 py-1.5"
            style={{ background: 'var(--header-bg)', borderColor: 'var(--rule)' }}
          >
            <div className="flex min-w-0 items-center gap-1.5">
              <Crosshair className="h-3.5 w-3.5 shrink-0 text-crimson" />
              <span className="truncate text-[10px] font-bold tracking-wider text-gold font-mono-num">
                PIN · {targetPin.lat.toFixed(3)}, {targetPin.lon.toFixed(3)}
              </span>
            </div>
            <div className="flex shrink-0 items-center gap-1">
              <button
                type="button"
                data-testid="pin-3d-view-btn"
                onClick={() =>
                  flyToLocation(targetPin.lat, targetPin.lon, 16.0, {
                    pitch: 66,
                    enable3d: true,
                  })
                }
                className="rounded border px-1.5 py-0.5 text-[9px] font-bold font-mono-num text-gold hover:border-gold"
                style={{ borderColor: 'var(--rule)', background: 'var(--paper-alt)' }}
                title="Fly to 3D Terrain & Buildings view at target pin"
              >
                3D
              </button>
              <button
                type="button"
                data-testid="pin-streetview-btn"
                onClick={() =>
                  openStreetView({
                    lat: targetPin.lat,
                    lon: targetPin.lon,
                    label: `Pin ${targetPin.lat.toFixed(3)}, ${targetPin.lon.toFixed(3)}`,
                    entityType: 'pin',
                  })
                }
                className="rounded border px-1.5 py-0.5 text-[9px] font-bold font-mono-num text-ink-2 hover:border-gold hover:text-gold"
                style={{ borderColor: 'var(--rule)', background: 'var(--paper-alt)' }}
                title="Open Street View & 360° ground imagery at target pin"
              >
                SV
              </button>
              <button
                type="button"
                onClick={clearTargetPin}
                className="rounded p-0.5 text-muted hover:text-ink"
                title="Clear target pin"
                aria-label="Clear target pin"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>

          <div className="min-h-0 flex-1 overflow-y-auto p-2">
            <div className="mb-1.5 flex items-center justify-between gap-2 text-[10px] text-muted font-mono-num">
              <span>FREQ: {formatFrequency(tunedFreqHz)}</span>
              <button
                type="button"
                onClick={() => {
                  const st = useIntelStore.getState();
                  const ranked = rankStreamableCandidates(
                    st.receivers,
                    st.matchedReceivers,
                    st.tunedFreqHz,
                    8,
                    st.targetPin ?? st.mapCenter,
                  );
                  if (ranked.length > 0) {
                    st.startAutoConnect(ranked, st.tunedFreqHz, st.demodMode);
                  }
                }}
                className="rounded border px-1.5 py-0.5 text-[9.5px] font-bold text-gold transition-colors hover:bg-gold hover:text-desk"
                style={{ borderColor: 'var(--gold)' }}
                title="Auto-connect best in-band SDR with automatic multi-candidate failover"
              >
                ▶ AUTO-SCAN TOP SDRs
              </button>
            </div>

            {topMatches.length === 0 ? (
              <div className="py-2 text-center text-[11px] text-muted">
                Searching global SDR coverage for {formatFrequency(tunedFreqHz)}…
              </div>
            ) : (
              <div className="space-y-1">
                {topMatches.map((m, idx) => (
                  <div
                    key={`${m.receiver.id}-${idx}`}
                    className="flex items-center justify-between gap-2 rounded border px-2 py-1"
                    style={{
                      background: 'var(--paper-alt)',
                      borderColor: 'var(--rule)',
                    }}
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-1.5">
                        <span className="text-[10px] font-bold text-gold font-mono-num">
                          #{idx + 1}
                        </span>
                        <span className="truncate text-[11px] font-semibold text-ink">
                          {m.receiver.name}
                        </span>
                        {m.receiver.type === 'web888' && (
                          <span
                            className="shrink-0 rounded px-1 py-0 text-[8.5px] font-bold font-mono-num"
                            style={{
                              background: 'var(--forest-bg)',
                              color: 'var(--forest)',
                            }}
                          >
                            WEB-888
                          </span>
                        )}
                      </div>
                      <div className="flex items-center gap-2 text-[9.5px] text-muted font-mono-num">
                        <span>{Math.round(m.distance_km)} km</span>
                        <span>BRG {Math.round(m.bearing_deg)}°</span>
                        <span
                          style={{
                            color: m.in_band ? 'var(--forest)' : 'var(--crimson)',
                          }}
                        >
                          {m.in_band ? 'IN BAND' : 'OUT OF BAND'}
                        </span>
                      </div>
                    </div>

                    {m.receiver.streamable ? (
                      <button
                        type="button"
                        onClick={() => tuneToReceiver(m.receiver, tunedFreqHz)}
                        className="inline-flex shrink-0 items-center gap-1 rounded px-2 py-1 text-[10px] font-bold transition-opacity hover:opacity-90"
                        style={{ background: 'var(--gold)', color: 'var(--gold-fg)' }}
                      >
                        <Radio className="h-2.5 w-2.5" />
                        TUNE
                      </button>
                    ) : (
                      <a
                        href={m.receiver.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex shrink-0 items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] font-semibold text-gold"
                        style={{ borderColor: 'var(--rule)' }}
                      >
                        WEB <ExternalLink className="h-2.5 w-2.5" />
                      </a>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}

      {/* Active Satellite 90m Orbit Track & SatNOGS Transponders HUD (top-right clear of Target Pin & right-edge controls) */}
      {activeSatelliteTrackMeta && (
        <div
          className="pointer-events-auto absolute right-14 top-2.5 z-20 w-[285px] max-w-[calc(100%-72px)] overflow-hidden rounded-md border shadow-panel backdrop-blur-md"
          style={{
            background: 'color-mix(in srgb, var(--paper) 94%, transparent)',
            borderColor: '#c084fc',
          }}
        >
          <div
            className="flex items-center justify-between border-b px-2.5 py-1.5"
            style={{ background: 'var(--header-bg)', borderColor: 'var(--rule)' }}
          >
            <span className="truncate text-[10.5px] font-bold font-mono-num" style={{ color: '#c084fc' }}>
              ORBIT · {activeSatelliteTrackMeta.name} (#{activeSatelliteTrackMeta.norad_id})
            </span>
            <button
              type="button"
              onClick={clearSatelliteTrack}
              className="rounded p-0.5 text-muted hover:text-ink"
              title="Clear satellite orbit track"
              aria-label="Clear satellite orbit track"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
          <div className="space-y-1.5 p-2">
            <div className="flex items-center justify-between text-[9.5px] text-muted font-mono-num">
              <span>{activeSatelliteTrackMeta.duration_min ?? 90}m SGP4 Track + Horizon</span>
              {activeSatelliteTrackMeta.satnogs_db_url && (
                <a
                  href={activeSatelliteTrackMeta.satnogs_db_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-gold hover:underline"
                >
                  SatNOGS ↗
                </a>
              )}
            </div>
            {activeSatelliteTrackMeta.satnogs_transmitters &&
              activeSatelliteTrackMeta.satnogs_transmitters.length > 0 && (
                <div className="flex flex-wrap gap-1">
                  {activeSatelliteTrackMeta.satnogs_transmitters.slice(0, 4).map((tx, i) => (
                    <button
                      key={`${tx.uuid ?? i}`}
                      type="button"
                      onClick={() => {
                        setDemodMode(normalizeOsintDemodMode(tx.mode));
                        setTunedFreq(tx.downlink_hz);
                      }}
                      className="rounded border px-1.5 py-0.5 text-[9.5px] font-mono-num text-ink-2 hover:border-gold hover:text-gold"
                      style={{ background: 'var(--paper-alt)', borderColor: 'var(--rule)' }}
                      title={tx.description ?? tx.mode ?? 'Tune downlink'}
                    >
                      {formatFrequency(tx.downlink_hz, 3)} {tx.mode ? `· ${tx.mode}` : ''}
                    </button>
                  ))}
                </div>
              )}
          </div>
        </div>
      )}

      {/* Bottom-Right Coordinate / Grid / Pin Hint Micro-HUD */}
      <div
        className="pointer-events-none absolute bottom-7 right-2.5 z-10 hidden items-center gap-2.5 rounded border px-2 py-0.5 text-[10px] font-mono-num backdrop-blur-sm sm:flex"
        style={{
          background: 'color-mix(in srgb, var(--paper) 88%, transparent)',
          borderColor: 'var(--rule)',
          color: 'var(--ink-2)',
        }}
      >
        <span>
          {cursorInfo.lat.toFixed(3)}°, {cursorInfo.lon.toFixed(3)}°
        </span>
        <span className="text-gold">
          {latLonToMaidenhead(cursorInfo.lat, cursorInfo.lon)}
        </span>
        <span className="text-muted">Z{cursorInfo.zoom.toFixed(1)}</span>
        <span className="border-l pl-2 text-muted" style={{ borderColor: 'var(--rule)' }}>
          Click / Right-Click: Target Pin
        </span>
      </div>
    </div>
  );
};

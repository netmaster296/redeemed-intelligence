import React, { useEffect, useMemo, useRef, useState } from 'react';
import maplibregl, { type GeoJSONSource, type Map as MapLibreMap } from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';
import { Crosshair, ExternalLink, Radio, X } from 'lucide-react';
import { api } from '../../api/client';
import { rankStreamableCandidates, useIntelStore } from '../../store/useIntelStore';
import {
  formatFrequency,
  formatReceiverTypeLabel,
  normalizeOsintDemodMode,
  type BaseMapStyle,
  type GeoJSONFeatureCollection,
  type MapLayerId,
  type MapLayerState,
  type SdrReceiver,
} from '../../types/rf';
import {
  buildBearingLinesGeoJson,
  EMPTY_FC,
  latLonToMaidenhead,
  receiverMatchesBand,
} from './geoUtils';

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

function applyLayersToMap(
  map: MapLibreMap,
  layers: Record<MapLayerId, MapLayerState>,
): void {
  const setVis = (id: string, visible: boolean) => {
    if (map.getLayer(id)) {
      map.setLayoutProperty(id, 'visibility', visible ? 'visible' : 'none');
    }
  };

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

  setVis('aircraft-layer', layers.aircraft.visible);
  if (map.getLayer('aircraft-layer')) {
    map.setPaintProperty('aircraft-layer', 'icon-opacity', layers.aircraft.opacity);
  }

  setVis('vessels-layer', layers.vessels.visible);
  if (map.getLayer('vessels-layer')) {
    map.setPaintProperty('vessels-layer', 'icon-opacity', layers.vessels.opacity);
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
    sources: {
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
    ],
  };
}

export const TacticalMap: React.FC = () => {
  const containerRef = useRef<HTMLDivElement>(null);
  const mapRef = useRef<MapLibreMap | null>(null);
  const popupRef = useRef<maplibregl.Popup | null>(null);
  const mapLoadedRef = useRef(false);

  const baseMap = useIntelStore((s) => s.baseMap);
  const layers = useIntelStore((s) => s.layers);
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
      maxZoom: 17,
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
      actions?: { label: string; primary?: boolean; onClick?: () => void; href?: string }[],
    ) => {
      if (popupRef.current) popupRef.current.remove();
      const root = document.createElement('div');
      root.style.minWidth = '230px';
      root.style.maxWidth = '300px';

      const header = document.createElement('div');
      header.style.display = 'flex';
      header.style.alignItems = 'center';
      header.style.justifyContent = 'space-between';
      header.style.gap = '8px';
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
            bar.appendChild(a);
          } else if (act.onClick) {
            const btn = document.createElement('button');
            btn.type = 'button';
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
            btn.addEventListener('click', () => {
              act.onClick?.();
              popupRef.current?.remove();
            });
            bar.appendChild(btn);
          }
        }
        root.appendChild(bar);
      }

      popupRef.current = new maplibregl.Popup({ closeButton: true, maxWidth: '320px' })
        .setLngLat(lngLat)
        .setDOMContent(root)
        .addTo(map);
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

      const interactiveLayers = [
        'receivers-layer',
        'satnogs-layer',
        'repeaters-layer',
        'aircraft-layer',
        'vessels-layer',
        'events-layer',
        'satellites-layer',
        'intel-points-layer',
        'cables-layer',
      ];

      for (const lid of interactiveLayers) {
        map.on('mouseenter', lid, () => {
          map.getCanvas().style.cursor = 'pointer';
        });
        map.on('mouseleave', lid, () => {
          map.getCanvas().style.cursor = '';
        });
      }

      // Receiver Popup
      map.on('click', 'receivers-layer', (e) => {
        const feat = e.features?.[0];
        if (!feat) return;
        const id = String(feat.properties?.id ?? '');
        const rx = receiverByIdRef.current.get(id);
        if (!rx) return;
        selectReceiver(rx);
        const coords =
          feat.geometry.type === 'Point'
            ? (feat.geometry.coordinates as [number, number])
            : ([e.lngLat.lng, e.lngLat.lat] as [number, number]);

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

        const actions: { label: string; primary?: boolean; onClick?: () => void; href?: string }[] =
          [];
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
          actions.push({
            label: 'PIN',
            onClick: () => {
              if (rx.lat !== null && rx.lon !== null) {
                void useIntelStore.getState().setTargetPin(rx.lat, rx.lon);
              }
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
      });

      // Repeater Popup
      map.on('click', 'repeaters-layer', (e) => {
        const feat = e.features?.[0];
        if (!feat) return;
        const p = (feat.properties ?? {}) as Record<string, unknown>;
        const freqHz = Number(p.freq_hz ?? 0);
        const coords =
          feat.geometry.type === 'Point'
            ? (feat.geometry.coordinates as [number, number])
            : ([e.lngLat.lng, e.lngLat.lat] as [number, number]);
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
                void st.pinAndAutoConnect(
                  coords[1],
                  coords[0],
                  freqHz > 0 ? freqHz : undefined,
                  p.mode ? mode : undefined,
                );
              },
            },
          ],
        );
      });

      // SatNOGS Ground Station Popup
      map.on('click', 'satnogs-layer', (e) => {
        const feat = e.features?.[0];
        if (!feat) return;
        const p = (feat.properties ?? {}) as Record<string, unknown>;
        const coords =
          feat.geometry.type === 'Point'
            ? (feat.geometry.coordinates as [number, number])
            : ([e.lngLat.lng, e.lngLat.lat] as [number, number]);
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
      });

      // ADS-B Aircraft Popup
      map.on('click', 'aircraft-layer', (e) => {
        const feat = e.features?.[0];
        if (!feat) return;
        const p = (feat.properties ?? {}) as Record<string, unknown>;
        const coords =
          feat.geometry.type === 'Point'
            ? (feat.geometry.coordinates as [number, number])
            : ([e.lngLat.lng, e.lngLat.lat] as [number, number]);
        const isMil = Boolean(p.is_military);
        const suggestedHz = Number(p.suggested_rf_hz ?? (isMil ? 11_175_000 : 121_500_000));
        const suggestedMode = normalizeOsintDemodMode(String(p.suggested_rf_mode ?? ''));
        const altLabel = p.on_ground
          ? 'GROUND'
          : p.altitude_ft !== undefined && p.altitude_ft !== null
            ? `${p.altitude_ft} ft`
            : '';

        const acActions: { label: string; primary?: boolean; onClick?: () => void }[] = isMil
          ? [
              {
                label: '▶ 11.175 MHz USB (HFGCS)',
                primary: true,
                onClick: () => {
                  void useIntelStore
                    .getState()
                    .pinAndAutoConnect(coords[1], coords[0], 11_175_000, 'usb');
                },
              },
              {
                label: '121.5 MHz AM',
                onClick: () => {
                  void useIntelStore
                    .getState()
                    .pinAndAutoConnect(coords[1], coords[0], 121_500_000, 'am');
                },
              },
            ]
          : suggestedHz === 1_090_000_000
            ? [
                {
                  label: '▶ 121.5 MHz AM (Guard)',
                  primary: true,
                  onClick: () => {
                    void useIntelStore
                      .getState()
                      .pinAndAutoConnect(coords[1], coords[0], 121_500_000, 'am');
                  },
                },
                {
                  label: '8.918 MHz USB (HF ATC)',
                  onClick: () => {
                    void useIntelStore
                      .getState()
                      .pinAndAutoConnect(coords[1], coords[0], 8_918_000, 'usb');
                  },
                },
              ]
            : [
                {
                  label: `▶ ${formatFrequency(suggestedHz, 2)} (${suggestedMode.toUpperCase()})`,
                  primary: true,
                  onClick: () => {
                    void useIntelStore
                      .getState()
                      .pinAndAutoConnect(coords[1], coords[0], suggestedHz, suggestedMode);
                  },
                },
                {
                  label: '8.918 MHz USB (HF ATC)',
                  onClick: () => {
                    void useIntelStore
                      .getState()
                      .pinAndAutoConnect(coords[1], coords[0], 8_918_000, 'usb');
                  },
                },
              ];

        openEntityPopup(
          String(p.callsign || p.registration || p.hex || 'Aircraft'),
          isMil ? 'MIL ADS-B' : 'CIVIL ADS-B',
          isMil ? '#f06e67' : '#7dd3fc',
          [
            ['Hex / Reg:', [p.hex, p.registration].filter(Boolean).join(' · ')],
            ['Aircraft:', [p.aircraft_type, p.desc].filter(Boolean).join(' — ')],
            ['Alt / Spd:', [altLabel, p.speed_kt !== undefined && p.speed_kt !== null ? `${p.speed_kt} kt` : ''].filter(Boolean).join(' · ')],
            ['Hdg / Sqk:', [p.heading_deg !== undefined && p.heading_deg !== null ? `${Math.round(Number(p.heading_deg))}°` : '', p.squawk ? `SQK ${p.squawk}` : ''].filter(Boolean).join(' · ')],
            ...(p.emergency && String(p.emergency) !== 'none'
              ? ([['Alert:', String(p.emergency)]] as [string, string][])
              : []),
            ['RF Cue:', String(p.suggested_rf_label ?? formatFrequency(suggestedHz, 2))],
          ],
          coords,
          acActions,
        );
      });

      // AIS Vessel Popup
      map.on('click', 'vessels-layer', (e) => {
        const feat = e.features?.[0];
        if (!feat) return;
        const p = (feat.properties ?? {}) as Record<string, unknown>;
        const coords =
          feat.geometry.type === 'Point'
            ? (feat.geometry.coordinates as [number, number])
            : ([e.lngLat.lng, e.lngLat.lat] as [number, number]);
        const suggestedHz = Number(p.suggested_rf_hz ?? 156_800_000);
        const suggestedMode = normalizeOsintDemodMode(String(p.suggested_rf_mode ?? 'fm'));
        openEntityPopup(
          String(p.name || `MMSI ${p.mmsi}`),
          String(p.ship_category ?? 'AIS').toUpperCase(),
          '#38bdf8',
          [
            ['MMSI / CS:', [p.mmsi, p.callsign].filter(Boolean).join(' · ')],
            ['Type:', String(p.ship_type ?? '')],
            ['Status:', String(p.nav_status_text ?? '')],
            ['Dest:', String(p.destination ?? '')],
            ['SOG / COG:', [p.sog_kt !== undefined ? `${p.sog_kt} kt` : '', p.cog_deg !== undefined && p.cog_deg !== null ? `${Math.round(Number(p.cog_deg))}°` : ''].filter(Boolean).join(' · ')],
            ['RF Cue:', String(p.suggested_rf_label ?? formatFrequency(suggestedHz, 3))],
          ],
          coords,
          [
            {
              label: `▶ TUNE ${formatFrequency(suggestedHz, 3)} + AUTO-SDR`,
              primary: true,
              onClick: () => {
                void useIntelStore
                  .getState()
                  .pinAndAutoConnect(coords[1], coords[0], suggestedHz, suggestedMode);
              },
            },
            ...(suggestedHz > 30_000_000
              ? [
                  {
                    label: '2.182 MHz USB (GMDSS)',
                    onClick: () => {
                      void useIntelStore
                        .getState()
                        .pinAndAutoConnect(coords[1], coords[0], 2_182_000, 'usb');
                    },
                  },
                ]
              : []),
          ],
        );
      });

      // Satellite Popup
      map.on('click', 'satellites-layer', (e) => {
        const feat = e.features?.[0];
        if (!feat) return;
        const p = (feat.properties ?? {}) as Record<string, unknown>;
        const coords =
          feat.geometry.type === 'Point'
            ? (feat.geometry.coordinates as [number, number])
            : ([e.lngLat.lng, e.lngLat.lat] as [number, number]);
        const norad = p.norad_id ?? p.norad_cat_id;
        const suggestedHz = Number(p.suggested_rf_hz ?? 145_800_000);
        const suggestedMode = normalizeOsintDemodMode(String(p.suggested_rf_mode ?? 'fm'));
        const actions: { label: string; primary?: boolean; onClick?: () => void; href?: string }[] = [];
        if (norad) {
          actions.push({
            label: '90m ORBIT',
            primary: true,
            onClick: () => {
              void useIntelStore.getState().loadSatelliteTrack(String(norad));
            },
          });
        }
        actions.push({
          label: `▶ TUNE ${formatFrequency(suggestedHz, 2)}`,
          onClick: () => {
            void useIntelStore
              .getState()
              .pinAndAutoConnect(coords[1], coords[0], suggestedHz, suggestedMode);
          },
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
            ['Alt / Vel:', [p.altitude_km !== undefined ? `${Math.round(Number(p.altitude_km))} km` : '', p.velocity_kms !== undefined ? `${Number(p.velocity_kms).toFixed(2)} km/s` : ''].filter(Boolean).join(' · ')],
            ['Footprint:', p.footprint_radius_km !== undefined ? `${Math.round(Number(p.footprint_radius_km))} km horizon` : ''],
            ['RF Band:', String(p.rf_band ?? formatFrequency(suggestedHz, 2))],
          ],
          coords,
          actions,
        );
      });

      // Conflict / Thermal / Seismic Event Popup
      map.on('click', 'events-layer', (e) => {
        const feat = e.features?.[0];
        if (!feat) return;
        const p = (feat.properties ?? {}) as Record<string, unknown>;
        const coords =
          feat.geometry.type === 'Point'
            ? (feat.geometry.coordinates as [number, number])
            : ([e.lngLat.lng, e.lngLat.lat] as [number, number]);
        const suggestedHz = Number(p.suggested_rf_hz ?? 11_175_000);
        const suggestedMode = normalizeOsintDemodMode(String(p.suggested_rf_mode ?? 'usb'));
        openEntityPopup(
          String(p.title || 'OSINT Event'),
          `${String(p.category ?? 'EVENT').toUpperCase()} · ${String(p.severity ?? '').toUpperCase()}`,
          p.category === 'military' ? '#f06e67' : p.category === 'seismic' ? '#a78bfa' : '#fb923c',
          [
            ['Source:', String(p.source ?? '')],
            ...(p.place ? ([['Place:', String(p.place)]] as [string, string][]) : []),
            ...(p.magnitude !== undefined && p.magnitude !== null
              ? ([['Magnitude:', `${p.magnitude}${p.magnitude_unit ? ` ${p.magnitude_unit}` : ''}${p.depth_km ? ` · ${p.depth_km} km depth` : ''}`]] as [string, string][])
              : []),
            ['Time:', String(p.timestamp ?? '')],
            ['RF Cue:', String(p.suggested_rf_label ?? formatFrequency(suggestedHz, 2))],
          ],
          coords,
          [
            {
              label: `▶ TUNE ${formatFrequency(suggestedHz, 2)} + AUTO-SDR`,
              primary: true,
              onClick: () => {
                void useIntelStore
                  .getState()
                  .pinAndAutoConnect(coords[1], coords[0], suggestedHz, suggestedMode);
              },
            },
            ...(p.url ? [{ label: 'SOURCE ↗', href: String(p.url) }] : []),
          ],
        );
      });

      // Submarine Cable Popup
      map.on('click', 'cables-layer', (e) => {
        const feat = e.features?.[0];
        if (!feat) return;
        const p = (feat.properties ?? {}) as Record<string, unknown>;
        const coords: [number, number] = [e.lngLat.lng, e.lngLat.lat];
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
              onClick: () => {
                void useIntelStore
                  .getState()
                  .pinAndAutoConnect(coords[1], coords[0], suggestedHz, suggestedMode);
              },
            },
            {
              label: '2.182 MHz GMDSS',
              onClick: () => {
                void useIntelStore
                  .getState()
                  .pinAndAutoConnect(coords[1], coords[0], 2_182_000, 'usb');
              },
            },
            ...(p.url ? [{ label: 'CABLE MAP ↗', href: String(p.url) }] : []),
          ],
        );
      });

      // Public Intelligence Release Popup
      map.on('click', 'intel-points-layer', (e) => {
        const feat = e.features?.[0];
        if (!feat) return;
        const p = (feat.properties ?? {}) as Record<string, unknown>;
        const coords =
          feat.geometry.type === 'Point'
            ? (feat.geometry.coordinates as [number, number])
            : ([e.lngLat.lng, e.lngLat.lat] as [number, number]);
        openEntityPopup(
          String(p.title || 'Public Intelligence Release'),
          `${String(p.category ?? 'INTEL').toUpperCase()}${p.severity ? ` · ${String(p.severity).toUpperCase()}` : ''}`,
          '#f2be42',
          [
            ['Origin:', String(p.origin_name ?? p.source_label ?? p.source ?? '')],
            ['Theater:', String(p.target_name ?? p.target_scope ?? '')],
            ...(p.distance_km ? ([['Arc Dist:', `${Math.round(Number(p.distance_km))} km`]] as [string, string][]) : []),
            ['Published:', String(p.published_at ?? p.date ?? '')],
          ],
          coords,
          [
            {
              label: '▶ PIN THEATER + AUTO-SDR',
              primary: true,
              onClick: () => {
                void useIntelStore.getState().pinAndAutoConnect(coords[1], coords[0]);
              },
            },
            ...(p.url ? [{ label: 'OFFICIAL RELEASE ↗', href: String(p.url) }] : []),
          ],
        );
      });

      // Left-click empty map -> drop target pin
      map.on('click', (e) => {
        const existingLayers = interactiveLayers.filter((id) => Boolean(map.getLayer(id)));
        const hit = map.queryRenderedFeatures(e.point, { layers: existingLayers });
        if (hit.length > 0) return;
        void useIntelStore.getState().setTargetPin(e.lngLat.lat, e.lngLat.lng);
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
        useIntelStore.getState().setMapCenter(c.lat, c.lng);
      });

      // Apply latest store baseMap & layer visibility/opacity immediately on load
      // so changes toggled before map.on('load') completes are never dropped.
      const latest = useIntelStore.getState();
      applyBaseMapToMap(map, latest.baseMap);
      applyLayersToMap(map, latest.layers);
    });

    const ro = new ResizeObserver(() => {
      map.resize();
    });
    ro.observe(containerRef.current);

    return () => {
      ro.disconnect();
      popupRef.current?.remove();
      mapLoadedRef.current = false;
      map.remove();
      mapRef.current = null;
    };
  }, [selectReceiver]);

  // Base map zero-flicker switch
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapLoadedRef.current) return;
    applyBaseMapToMap(map, baseMap);
  }, [baseMap]);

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
  ]);

  // Sync visibility & opacity across all 11 layers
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
      duration: 900,
    });
  }, [mapFlyTarget]);

  const topMatches = matchedReceivers.slice(0, 5);

  return (
    <div className="relative h-full w-full overflow-hidden" style={{ background: 'var(--desk)' }}>
      <div ref={containerRef} className="h-full w-full" />

      {/* Target Pin & Matched Nearest SDRs HUD Card */}
      {targetPin && (
        <div
          className="pointer-events-auto absolute bottom-3 left-3 z-20 w-[320px] max-w-[calc(100%-24px)] overflow-hidden rounded-md border shadow-panel backdrop-blur-md"
          style={{
            background: 'color-mix(in srgb, var(--paper) 94%, transparent)',
            borderColor: 'var(--gold)',
          }}
        >
          <div
            className="flex items-center justify-between border-b px-2.5 py-1.5"
            style={{ background: 'var(--header-bg)', borderColor: 'var(--rule)' }}
          >
            <div className="flex items-center gap-1.5">
              <Crosshair className="h-3.5 w-3.5 text-crimson" />
              <span className="text-[11px] font-bold tracking-wider text-gold font-mono-num">
                TARGET PIN · {targetPin.lat.toFixed(3)}, {targetPin.lon.toFixed(3)}
              </span>
            </div>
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

          <div className="p-2">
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

      {/* Active Satellite 90m Orbit Track & SatNOGS Transponders HUD */}
      {activeSatelliteTrackMeta && (
        <div
          className="pointer-events-auto absolute bottom-14 right-2.5 z-20 w-[285px] max-w-[calc(100%-24px)] overflow-hidden rounded-md border shadow-panel backdrop-blur-md"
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

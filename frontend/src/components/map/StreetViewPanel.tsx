import React, { useEffect, useRef, useState } from 'react';
import * as THREE from 'three';
import {
  Camera,
  Compass,
  ExternalLink,
  Eye,
  Loader2,
  MapPin,
  Maximize2,
  Minimize2,
  RefreshCw,
  X,
} from 'lucide-react';
import { api } from '../../api/client';
import { useIntelStore } from '../../store/useIntelStore';
import type { StreetViewPhoto, StreetViewResponse } from '../../types/rf';

function cardinalFromDeg(deg: number): string {
  const dirs = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'];
  const norm = ((deg % 360) + 360) % 360;
  return dirs[Math.round(norm / 45) % 8];
}

interface Pano360ViewerProps {
  imageUrl: string;
  initialHeadingDeg: number;
  baseAzimuthDeg: number | null;
  onViewChange: (worldHeadingDeg: number, fovDeg: number) => void;
}

/**
 * Interactive 360° equirectangular panorama viewer using a Three.js inside-out sphere,
 * with automatic CORS-safe draggable <img> panoramic fallback if an upstream host lacks CORS headers.
 */
const Pano360Viewer: React.FC<Pano360ViewerProps> = ({
  imageUrl,
  initialHeadingDeg,
  baseAzimuthDeg,
  onViewChange,
}) => {
  const mountRef = useRef<HTMLDivElement>(null);
  const [fallbackImg, setFallbackImg] = useState(false);
  const [loading, setLoading] = useState(true);
  const [yawDeg, setYawDeg] = useState<number>(initialHeadingDeg);
  const [fovDeg, setFovDeg] = useState<number>(75);

  const yawRef = useRef<number>(initialHeadingDeg);
  const pitchRef = useRef<number>(0);
  const fovRef = useRef<number>(75);
  const onViewChangeRef = useRef(onViewChange);
  onViewChangeRef.current = onViewChange;
  const dragRef = useRef<{ active: boolean; x: number; y: number; yaw: number; pitch: number }>({
    active: false,
    x: 0,
    y: 0,
    yaw: initialHeadingDeg,
    pitch: 0,
  });

  // Fallback CSS horizontal pan offset (when CORS blocks WebGL texture upload)
  const [fallbackOffsetPct, setFallbackOffsetPct] = useState<number>(50);

  useEffect(() => {
    setFallbackImg(false);
    setLoading(true);
    const startYaw = initialHeadingDeg;
    yawRef.current = startYaw;
    pitchRef.current = 0;
    fovRef.current = 75;
    setYawDeg(startYaw);
    setFovDeg(75);
    onViewChangeRef.current(((startYaw % 360) + 360) % 360, 75);
  }, [imageUrl, initialHeadingDeg]);

  useEffect(() => {
    if (fallbackImg) return;
    const container = mountRef.current;
    if (!container) return;

    let renderer: THREE.WebGLRenderer | null = null;
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false });
    } catch {
      setFallbackImg(true);
      setLoading(false);
      return;
    }

    const width = Math.max(200, container.clientWidth);
    const height = Math.max(140, container.clientHeight);
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setSize(width, height);
    container.innerHTML = '';
    container.appendChild(renderer.domElement);

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(fovRef.current, width / height, 0.1, 100);
    const geometry = new THREE.SphereGeometry(20, 42, 24);
    geometry.scale(-1, 1, 1);

    const material = new THREE.MeshBasicMaterial({ color: 0xffffff });
    const sphere = new THREE.Mesh(geometry, material);
    scene.add(sphere);

    let disposed = false;
    let rafId = 0;
    let loadedTex: THREE.Texture | null = null;

    const renderFrame = () => {
      if (disposed || !renderer) return;
      camera.fov = fovRef.current;
      camera.updateProjectionMatrix();

      const azOffset = baseAzimuthDeg ?? 0;
      const relYawRad = ((yawRef.current - azOffset) * Math.PI) / 180;
      const phi = ((90 - pitchRef.current) * Math.PI) / 180;
      const tx = Math.sin(phi) * Math.cos(relYawRad);
      const ty = Math.cos(phi);
      const tz = Math.sin(phi) * Math.sin(relYawRad);
      camera.lookAt(tx, ty, tz);
      renderer.render(scene, camera);
    };

    const img = new Image();
    img.crossOrigin = 'anonymous';
    img.onload = () => {
      if (disposed) return;
      try {
        const tex = new THREE.Texture(img);
        tex.colorSpace = THREE.SRGBColorSpace;
        tex.needsUpdate = true;
        loadedTex = tex;
        material.map = tex;
        material.needsUpdate = true;
        setLoading(false);
        renderFrame();
      } catch {
        setFallbackImg(true);
        setLoading(false);
      }
    };
    img.onerror = () => {
      if (disposed) return;
      setFallbackImg(true);
      setLoading(false);
    };
    img.src = imageUrl;

    const scheduleRender = () => {
      if (rafId) cancelAnimationFrame(rafId);
      rafId = requestAnimationFrame(renderFrame);
    };

    const onPointerDown = (e: PointerEvent) => {
      dragRef.current = {
        active: true,
        x: e.clientX,
        y: e.clientY,
        yaw: yawRef.current,
        pitch: pitchRef.current,
      };
      (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    };

    const onPointerMove = (e: PointerEvent) => {
      if (!dragRef.current.active) return;
      const dx = e.clientX - dragRef.current.x;
      const dy = e.clientY - dragRef.current.y;
      const nextYaw = (((dragRef.current.yaw - dx * 0.32) % 360) + 360) % 360;
      const nextPitch = Math.max(-50, Math.min(50, dragRef.current.pitch + dy * 0.25));
      yawRef.current = nextYaw;
      pitchRef.current = nextPitch;
      setYawDeg(nextYaw);
      onViewChangeRef.current(nextYaw, fovRef.current);
      scheduleRender();
    };

    const onPointerUp = () => {
      dragRef.current.active = false;
    };

    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const nextFov = Math.max(38, Math.min(100, fovRef.current + e.deltaY * 0.04));
      fovRef.current = nextFov;
      setFovDeg(nextFov);
      onViewChangeRef.current(yawRef.current, nextFov);
      scheduleRender();
    };

    const el = renderer.domElement;
    el.style.cursor = 'grab';
    el.addEventListener('pointerdown', onPointerDown);
    el.addEventListener('pointermove', onPointerMove);
    el.addEventListener('pointerup', onPointerUp);
    el.addEventListener('pointercancel', onPointerUp);
    el.addEventListener('wheel', onWheel, { passive: false });

    const ro = new ResizeObserver(() => {
      if (disposed || !renderer || !container) return;
      const w = Math.max(200, container.clientWidth);
      const h = Math.max(140, container.clientHeight);
      camera.aspect = w / h;
      renderer.setSize(w, h);
      scheduleRender();
    });
    ro.observe(container);

    return () => {
      disposed = true;
      ro.disconnect();
      if (rafId) cancelAnimationFrame(rafId);
      el.removeEventListener('pointerdown', onPointerDown);
      el.removeEventListener('pointermove', onPointerMove);
      el.removeEventListener('pointerup', onPointerUp);
      el.removeEventListener('pointercancel', onPointerUp);
      el.removeEventListener('wheel', onWheel);
      loadedTex?.dispose();
      geometry.dispose();
      material.dispose();
      renderer?.dispose();
    };
  }, [imageUrl, baseAzimuthDeg, fallbackImg]);

  return (
    <div className="relative h-full w-full overflow-hidden bg-black">
      {!fallbackImg ? (
        <div ref={mountRef} className="h-full w-full" />
      ) : (
        <div
          className="relative h-full w-full cursor-grab overflow-hidden"
          onPointerDown={(e) => {
            dragRef.current = {
              active: true,
              x: e.clientX,
              y: e.clientY,
              yaw: yawRef.current,
              pitch: fallbackOffsetPct,
            };
            (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
          }}
          onPointerMove={(e) => {
            if (!dragRef.current.active) return;
            const dx = e.clientX - dragRef.current.x;
            const nextYaw = (((dragRef.current.yaw - dx * 0.35) % 360) + 360) % 360;
            const nextPct = Math.max(0, Math.min(100, dragRef.current.pitch - dx * 0.18));
            yawRef.current = nextYaw;
            setYawDeg(nextYaw);
            setFallbackOffsetPct(nextPct);
            onViewChangeRef.current(nextYaw, fovRef.current);
          }}
          onPointerUp={() => {
            dragRef.current.active = false;
          }}
        >
          <img
            src={imageUrl}
            alt="360 Street View"
            draggable={false}
            className="h-full w-full object-cover"
            style={{ objectPosition: `${fallbackOffsetPct}% 50%` }}
          />
        </div>
      )}

      {loading && (
        <div className="pointer-events-none absolute inset-0 flex items-center justify-center bg-black/55 text-[11px] text-gold font-mono-num">
          <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />
          Loading 360° sphere…
        </div>
      )}

      {/* Compass & Drag Hint Overlay */}
      <div
        className="pointer-events-none absolute left-2 top-2 flex items-center gap-1.5 rounded border px-1.5 py-0.5 text-[9.5px] font-bold font-mono-num backdrop-blur-sm"
        style={{
          background: 'rgba(12, 14, 18, 0.82)',
          borderColor: 'var(--gold)',
          color: 'var(--gold)',
        }}
      >
        <Compass className="h-3 w-3" />
        <span>
          {Math.round(yawDeg)}° {cardinalFromDeg(yawDeg)}
        </span>
        <span className="text-muted">FOV {Math.round(fovDeg)}°</span>
      </div>

      <div
        className="pointer-events-none absolute bottom-1.5 right-2 rounded px-1.5 py-0.5 text-[9px] font-mono-num"
        style={{ background: 'rgba(12, 14, 18, 0.72)', color: 'var(--ink-2)' }}
      >
        Drag to pan 360° · Scroll to zoom
      </div>
    </div>
  );
};

export const StreetViewPanel: React.FC = () => {
  const target = useIntelStore((s) => s.streetViewTarget);
  const closeStreetView = useIntelStore((s) => s.closeStreetView);
  const setStreetViewFov = useIntelStore((s) => s.setStreetViewFov);
  const flyToLocation = useIntelStore((s) => s.flyToLocation);

  const [data, setData] = useState<StreetViewResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selectedIdx, setSelectedIdx] = useState(0);
  const [zoomed2x, setZoomed2x] = useState(false);
  const [activeHeading, setActiveHeading] = useState<number>(0);

  const fetchPhotos = (lat: number, lon: number, heading?: number | null) => {
    setLoading(true);
    setError(null);
    setSelectedIdx(0);
    setZoomed2x(false);
    return api
      .getStreetView(lat, lon, heading, 1500, 12)
      .then((res) => {
        setData(res);
        setLoading(false);
        const first = res.photos[0];
        if (first) {
          const hdg = first.heading_deg ?? heading ?? 0;
          setActiveHeading(hdg);
          setStreetViewFov({
            lat: first.lat,
            lon: first.lon,
            heading: hdg,
            fovDeg: first.is_360 ? 75 : 60,
          });
        } else {
          setStreetViewFov({
            lat,
            lon,
            heading: heading ?? 0,
            fovDeg: 65,
          });
        }
      })
      .catch((err) => {
        setLoading(false);
        setError(err instanceof Error ? err.message : 'Street imagery lookup failed');
      });
  };

  useEffect(() => {
    if (!target) {
      setData(null);
      return;
    }
    setActiveHeading(target.heading ?? 0);
    void fetchPhotos(target.lat, target.lon, target.heading);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [target?.lat, target?.lon, target?.heading]);

  if (!target) return null;

  const photos = data?.photos ?? [];
  const selectedPhoto: StreetViewPhoto | null = photos[selectedIdx] ?? null;

  const handleSelectPhoto = (idx: number) => {
    setSelectedIdx(idx);
    setZoomed2x(false);
    const p = photos[idx];
    if (p) {
      const hdg = p.heading_deg ?? target.heading ?? 0;
      setActiveHeading(hdg);
      setStreetViewFov({
        lat: p.lat,
        lon: p.lon,
        heading: hdg,
        fovDeg: p.is_360 ? 75 : 60,
      });
    }
  };

  const handle3dGroundCam = () => {
    const lat = selectedPhoto?.lat ?? target.lat;
    const lon = selectedPhoto?.lon ?? target.lon;
    const bearing = activeHeading || target.heading || 0;
    flyToLocation(lat, lon, 17.2, {
      pitch: 78,
      bearing,
      enable3d: true,
    });
  };

  const googleUrl =
    data?.external_links?.google_street_view ??
    `https://www.google.com/maps/@?api=1&map_action=pano&viewpoint=${target.lat.toFixed(6)},${target.lon.toFixed(6)}&heading=${Math.round(activeHeading)}`;
  const mapillaryUrl =
    data?.external_links?.mapillary ??
    `https://www.mapillary.com/app/?lat=${target.lat.toFixed(6)}&lng=${target.lon.toFixed(6)}&z=17`;

  const providerBadge = selectedPhoto
    ? selectedPhoto.provider === 'panoramax'
      ? selectedPhoto.is_360
        ? 'PANORAMAX 360°'
        : 'PANORAMAX'
      : selectedPhoto.provider === 'wikimedia'
        ? 'WIKIMEDIA'
        : selectedPhoto.provider.toUpperCase()
    : 'STREET VIEW';

  return (
    <div
      data-testid="streetview-panel"
      className="pointer-events-auto absolute bottom-2.5 left-[264px] z-30 flex max-h-[calc(100%-56px)] w-[348px] max-w-[calc(100%-276px)] flex-col overflow-hidden rounded-md border shadow-panel backdrop-blur-md"
      style={{
        background: 'color-mix(in srgb, var(--paper) 96%, transparent)',
        borderColor: 'var(--gold)',
      }}
    >
      {/* Header */}
      <div
        className="flex shrink-0 items-center justify-between border-b px-2.5 py-1.5"
        style={{ background: 'var(--header-bg)', borderColor: 'var(--rule)' }}
      >
        <div className="flex min-w-0 items-center gap-1.5">
          <Camera className="h-3.5 w-3.5 shrink-0 text-gold" />
          <div className="min-w-0">
            <div className="truncate text-[11px] font-bold text-ink">
              {target.label || 'Street View & Ground Imagery'}
            </div>
            <div className="text-[9.5px] text-muted font-mono-num">
              {target.lat.toFixed(5)}, {target.lon.toFixed(5)}
              {data?.nearest_airport
                ? ` · ${data.nearest_airport.icao ?? data.nearest_airport.ident ?? data.nearest_airport.name} (${data.nearest_airport.distance_km} km)`
                : ''}
            </div>
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          <button
            type="button"
            onClick={() => void fetchPhotos(target.lat, target.lon, target.heading)}
            disabled={loading}
            className="rounded p-1 text-muted hover:text-gold"
            title="Refresh ground imagery"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin text-gold' : ''}`} />
          </button>
          <button
            type="button"
            onClick={closeStreetView}
            data-testid="streetview-close-btn"
            className="rounded p-1 text-muted hover:text-ink"
            aria-label="Close Street View panel"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {/* Main Viewport */}
      <div className="relative h-[185px] w-full shrink-0 bg-black">
        {loading ? (
          <div className="flex h-full flex-col items-center justify-center gap-1.5 text-[11px] text-gold font-mono-num">
            <Loader2 className="h-5 w-5 animate-spin" />
            <span>Querying Panoramax 360° &amp; Wikimedia Commons…</span>
          </div>
        ) : error ? (
          <div className="flex h-full flex-col items-center justify-center gap-2 px-4 text-center">
            <span className="text-[11px] text-crimson">{error}</span>
            <span className="text-[10px] text-muted">
              Use 3D Ground Cam or external Street View links below.
            </span>
          </div>
        ) : selectedPhoto ? (
          selectedPhoto.is_360 ? (
            <Pano360Viewer
              imageUrl={selectedPhoto.image_url}
              initialHeadingDeg={selectedPhoto.heading_deg ?? target.heading ?? 0}
              baseAzimuthDeg={selectedPhoto.heading_deg}
              onViewChange={(hdg, fov) => {
                setActiveHeading(hdg);
                setStreetViewFov({
                  lat: selectedPhoto.lat,
                  lon: selectedPhoto.lon,
                  heading: hdg,
                  fovDeg: fov,
                });
              }}
            />
          ) : (
            <div className="relative h-full w-full overflow-hidden">
              <img
                src={selectedPhoto.image_url}
                alt={selectedPhoto.title || 'Ground-level imagery'}
                className={`h-full w-full transition-transform duration-200 ${
                  zoomed2x ? 'scale-[1.85] cursor-zoom-out object-cover' : 'cursor-zoom-in object-cover'
                }`}
                onClick={() => setZoomed2x((v) => !v)}
              />
              <button
                type="button"
                onClick={() => setZoomed2x((v) => !v)}
                className="absolute right-2 top-2 rounded border p-1 text-ink-2 hover:border-gold hover:text-gold"
                style={{ background: 'rgba(12,14,18,0.78)', borderColor: 'var(--rule)' }}
                title={zoomed2x ? 'Reset zoom' : 'Zoom 2x'}
              >
                {zoomed2x ? <Minimize2 className="h-3 w-3" /> : <Maximize2 className="h-3 w-3" />}
              </button>
            </div>
          )
        ) : (
          <div className="flex h-full flex-col items-center justify-center gap-1.5 px-4 text-center">
            <MapPin className="h-5 w-5 text-muted" />
            <div className="text-[11px] font-semibold text-ink-2">
              No open Panoramax / Wikimedia street photos within 1.5 km
            </div>
            <div className="text-[10px] text-muted">
              Drop straight into 3D Ground Cam or launch Google Street View / Mapillary below.
            </div>
          </div>
        )}

        {/* Provider & Distance Badge */}
        {selectedPhoto && !loading && (
          <div
            className="pointer-events-none absolute bottom-1.5 left-2 flex items-center gap-1.5 rounded border px-1.5 py-0.5 text-[9px] font-bold font-mono-num"
            style={{
              background: 'rgba(12, 14, 18, 0.82)',
              borderColor: selectedPhoto.is_360 ? 'var(--gold)' : 'var(--rule)',
              color: selectedPhoto.is_360 ? 'var(--gold)' : 'var(--ink-2)',
            }}
          >
            <span>{providerBadge}</span>
            <span className="text-muted">{Math.round(selectedPhoto.distance_m)} m</span>
            {selectedPhoto.captured_at && (
              <span className="text-muted">{selectedPhoto.captured_at.slice(0, 10)}</span>
            )}
          </div>
        )}
      </div>

      {/* Metadata & Filmstrip */}
      <div className="min-h-0 flex-1 space-y-1.5 overflow-y-auto p-2">
        {selectedPhoto && (
          <div className="flex items-center justify-between gap-2 text-[10px]">
            <span className="truncate font-medium text-ink">
              {selectedPhoto.title || 'Ground-level capture'}
            </span>
            {selectedPhoto.attribution && (
              <span className="shrink-0 truncate text-[9px] text-muted max-w-[140px]">
                {selectedPhoto.attribution}
              </span>
            )}
          </div>
        )}

        {photos.length > 1 && (
          <div
            className="flex gap-1.5 overflow-x-auto pb-1"
            data-testid="streetview-filmstrip"
          >
            {photos.map((p, idx) => {
              const active = idx === selectedIdx;
              return (
                <button
                  key={p.id}
                  type="button"
                  onClick={() => handleSelectPhoto(idx)}
                  className="relative h-10 w-14 shrink-0 overflow-hidden rounded border transition-colors"
                  style={{
                    borderColor: active ? 'var(--gold)' : 'var(--rule)',
                    borderWidth: active ? '2px' : '1px',
                  }}
                  title={`${p.provider} · ${Math.round(p.distance_m)} m${p.is_360 ? ' (360°)' : ''}`}
                >
                  <img
                    src={p.thumb_url || p.image_url}
                    alt={p.title || `Shot ${idx + 1}`}
                    className="h-full w-full object-cover"
                    loading="lazy"
                  />
                  {p.is_360 && (
                    <span
                      className="absolute bottom-0 right-0 px-0.5 text-[7.5px] font-bold font-mono-num"
                      style={{ background: 'var(--gold)', color: 'var(--gold-fg)' }}
                    >
                      360
                    </span>
                  )}
                </button>
              );
            })}
          </div>
        )}

        {/* Action Bar */}
        <div
          className="flex flex-wrap items-center gap-1.5 border-t pt-1.5"
          style={{ borderColor: 'var(--rule)' }}
        >
          <button
            type="button"
            onClick={handle3dGroundCam}
            data-testid="sv-ground-cam-btn"
            className="inline-flex flex-1 items-center justify-center gap-1 rounded px-2 py-1 text-[10px] font-bold transition-opacity hover:opacity-90"
            style={{ background: 'var(--gold)', color: 'var(--gold-fg)' }}
          >
            <Eye className="h-3 w-3" />
            3D Ground Cam
          </button>
          <a
            href={googleUrl}
            target="_blank"
            rel="noopener noreferrer"
            data-testid="sv-google-link"
            className="inline-flex items-center gap-1 rounded border px-2 py-1 text-[10px] font-semibold text-ink-2 hover:border-gold hover:text-gold"
            style={{ borderColor: 'var(--rule)', background: 'var(--paper-alt)' }}
          >
            Google SV
            <ExternalLink className="h-2.5 w-2.5" />
          </a>
          <a
            href={mapillaryUrl}
            target="_blank"
            rel="noopener noreferrer"
            data-testid="sv-mapillary-link"
            className="inline-flex items-center gap-1 rounded border px-2 py-1 text-[10px] font-semibold text-ink-2 hover:border-gold hover:text-gold"
            style={{ borderColor: 'var(--rule)', background: 'var(--paper-alt)' }}
          >
            Mapillary
            <ExternalLink className="h-2.5 w-2.5" />
          </a>
        </div>
      </div>
    </div>
  );
};

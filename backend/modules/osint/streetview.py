"""Zero-API-Key Street View & 360° Ground-Level Imagery Aggregator (Panoramax, Wikimedia Commons, optional Mapillary)."""

from __future__ import annotations

import asyncio
import html
import logging
import math
import os
import re
import time
from typing import Any

import httpx

from backend.core.geo import haversine_km
from backend.database import get_setting
from backend.modules.osint import is_valid_coord, safe_float, utc_now_iso
from backend.modules.osint.atc import find_cached_nearest_airport

logger = logging.getLogger("redeemed.osint.streetview")

PANORAMAX_SEARCH_URL = "https://api.panoramax.xyz/api/search"
WIKIMEDIA_API_URL = "https://commons.wikimedia.org/w/api.php"
MAPILLARY_API_URL = "https://graph.mapillary.com/images"

STREETVIEW_HEADERS: dict[str, str] = {
    "User-Agent": "RedeemedIntelligence/1.0 (+https://localhost/redeemed-intelligence)",
    "Accept": "application/json, */*",
}

STREETVIEW_CACHE_TTL_SECONDS = 300.0  # 5 minutes in-memory TTL
_MAX_CACHE_ENTRIES = 256
_MEM_CACHE: dict[tuple[int, int, int, int], tuple[float, dict[str, Any]]] = {}

_ALLOWED_PHOTO_MIMES = {"image/jpeg", "image/jpg", "image/webp"}
_ALLOWED_PHOTO_EXTS = (".jpg", ".jpeg", ".webp")
_REJECTED_EXTS = (".svg", ".png", ".pdf", ".ogg", ".ogv", ".oga", ".tif", ".tiff", ".gif", ".webm", ".djvu")
_NON_PHOTO_TITLE_RE = re.compile(
    r"\b(?:map|maps|flag|flags|logo|logos|icon|icons|diagram|diagrams|chart|charts|coat\s+of\s+arms|seal|seals|locator)\b",
    re.IGNORECASE,
)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _strip_html(raw: Any) -> str:
    if not raw:
        return ""
    text = _HTML_TAG_RE.sub(" ", str(raw))
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _parse_rational_or_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val) if math.isfinite(float(val)) else None
    s = str(val).strip()
    if not s:
        return None
    if "/" in s:
        parts = s.split("/", 1)
        num = safe_float(parts[0])
        den = safe_float(parts[1])
        if num is not None and den is not None and abs(den) > 1e-9:
            return num / den
        return None
    return safe_float(s)


def _bbox_for_radius_m(lat: float, lon: float, radius_m: float) -> str:
    dlat = radius_m / 111_320.0
    cos_lat = max(0.15, math.cos(math.radians(lat)))
    dlon = radius_m / (111_320.0 * cos_lat)
    min_lat = max(-89.99, lat - dlat)
    max_lat = min(89.99, lat + dlat)
    min_lon = max(-180.0, lon - dlon)
    max_lon = min(180.0, lon + dlon)
    return f"{min_lon:.6f},{min_lat:.6f},{max_lon:.6f},{max_lat:.6f}"


def build_external_links(
    lat: float,
    lon: float,
    heading_deg: float | None = None,
) -> dict[str, str]:
    """Construct exact external ground-imagery & map links for any coordinate."""
    lat_s = f"{lat:.6f}".rstrip("0").rstrip(".") or "0"
    lon_s = f"{lon:.6f}".rstrip("0").rstrip(".") or "0"
    gsv = f"https://www.google.com/maps/@?api=1&map_action=pano&viewpoint={lat_s},{lon_s}"
    if heading_deg is not None and math.isfinite(heading_deg):
        hdg_norm = round(heading_deg % 360.0, 1)
        hdg_s = str(int(hdg_norm)) if hdg_norm.is_integer() else str(hdg_norm)
        gsv += f"&heading={hdg_s}"
    return {
        "google_street_view": gsv,
        "mapillary": f"https://www.mapillary.com/app/?lat={lat_s}&lng={lon_s}&z=17",
        "panoramax": f"https://api.panoramax.xyz/?focus=map&map=17/{lat_s}/{lon_s}",
        "osm": f"https://www.openstreetmap.org/?mlat={lat_s}&mlon={lon_s}#map=17/{lat_s}/{lon_s}",
    }


def parse_panoramax_feature(
    feat: dict[str, Any],
    query_lat: float,
    query_lon: float,
) -> dict[str, Any] | None:
    """Parse a single Panoramax STAC GeoJSON feature into normalized StreetViewPhoto format."""
    if not isinstance(feat, dict):
        return None
    geom = feat.get("geometry") or {}
    coords = geom.get("coordinates")
    if geom.get("type") != "Point" or not isinstance(coords, list) or len(coords) < 2:
        return None
    lon = safe_float(coords[0])
    lat = safe_float(coords[1])
    if lat is None or lon is None or not is_valid_coord(lat, lon):
        return None

    props = feat.get("properties") or {}
    assets = feat.get("assets") or {}
    exif = props.get("exif") if isinstance(props.get("exif"), dict) else {}

    def _asset_href(key: str) -> str:
        node = assets.get(key)
        return str(node.get("href") or "").strip() if isinstance(node, dict) else ""

    image_url = (
        _asset_href("hd")
        or _asset_href("sd")
        or _asset_href("thumb")
        or str(props.get("geovisio:image") or "").strip()
    )
    thumb_url = (
        _asset_href("thumb")
        or _asset_href("sd")
        or str(props.get("geovisio:thumbnail") or "").strip()
        or image_url
    )
    if not image_url:
        return None

    # Heading / compass azimuth
    az = _parse_rational_or_float(props.get("view:azimuth"))
    if az is None:
        az = _parse_rational_or_float(exif.get("Exif.GPSInfo.GPSImgDirection"))
    if az is None:
        az = _parse_rational_or_float(exif.get("GPSImgDirection"))
    heading_deg = round(az % 360.0, 1) if az is not None else None

    # Field of view & 360° equirectangular detection
    pio = props.get("pers:interior_orientation")
    pio = pio if isinstance(pio, dict) else {}
    fov_deg = safe_float(pio.get("field_of_view"))

    width: float | None = None
    height: float | None = None
    dims = pio.get("sensor_array_dimensions")
    if isinstance(dims, list) and len(dims) >= 2:
        width = safe_float(dims[0])
        height = safe_float(dims[1])
    if width is None or height is None:
        width = safe_float(exif.get("Exif.Image.ImageWidth") or exif.get("Exif.Photo.PixelXDimension"))
        height = safe_float(exif.get("Exif.Image.ImageLength") or exif.get("Exif.Photo.PixelYDimension"))

    aspect = (width / height) if (width and height and height > 0) else None

    proj_type = str(exif.get("Xmp.GPano.ProjectionType") or "").strip().lower()
    use_pano = str(exif.get("Xmp.GPano.UsePanoramaViewer") or "").strip().lower()
    semantics = props.get("semantics") if isinstance(props.get("semantics"), list) else []
    semantic_360 = any(
        isinstance(s, dict)
        and any(
            tok in f"{s.get('key', '')} {s.get('value', '')}".lower()
            for tok in ("equirectangular", "360", "spherical", "panorama")
        )
        for s in semantics
    )

    # If camera explicitly reports a non-360 field_of_view (<300°), trust it over aspect heuristics
    explicit_non_360 = fov_deg is not None and fov_deg < 300.0
    is_360 = bool(
        (fov_deg is not None and fov_deg >= 300.0)
        or proj_type == "equirectangular"
        or use_pano == "true"
        or semantic_360
        or (
            not explicit_non_360
            and aspect is not None
            and 1.95 <= aspect <= 2.08
            and (width or 0) >= 1000
        )
    )
    if is_360 and fov_deg is None:
        fov_deg = 360.0

    # Provider / attribution
    raw_providers = feat.get("providers") or props.get("providers") or []
    prov_names: list[str] = []
    if isinstance(raw_providers, list):
        for p in raw_providers:
            if isinstance(p, dict) and p.get("name"):
                name = str(p["name"]).strip()
                if name and name not in prov_names:
                    prov_names.append(name)
    producer = str(props.get("geovisio:producer") or "").strip()
    if producer and producer not in prov_names:
        prov_names.append(producer)
    license_str = str(props.get("license") or "").strip()
    who = ", ".join(prov_names) if prov_names else "Panoramax"
    attribution = f"{who} ({license_str})" if license_str else who

    # Title
    cam_make = str(pio.get("camera_manufacturer") or exif.get("Exif.Image.Make") or "").strip()
    cam_model = str(pio.get("camera_model") or exif.get("Exif.Image.Model") or "").strip()
    cam_str = " ".join(part for part in (cam_make, cam_model) if part and part.lower() not in ("none", "unknown"))
    if is_360:
        title = f"{cam_str} 360° Street View".strip() if cam_str else "Panoramax 360° Street View"
    else:
        title = f"{cam_str} Street View".strip() if cam_str else "Panoramax Street View"

    raw_id = str(feat.get("id") or f"{lat:.5f}_{lon:.5f}").strip()
    dist_m = round(haversine_km(query_lat, query_lon, lat, lon) * 1000.0, 1)

    return {
        "id": f"panoramax:{raw_id}",
        "provider": "panoramax",
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "distance_m": dist_m,
        "heading_deg": heading_deg,
        "is_360": is_360,
        "fov_deg": round(fov_deg, 1) if fov_deg is not None else None,
        "image_url": image_url,
        "thumb_url": thumb_url,
        "captured_at": str(props.get("datetime") or props.get("created") or "").strip() or None,
        "title": title,
        "attribution": attribution,
    }


def is_valid_wikimedia_photo(title: str, mime: str) -> bool:
    """Strictly filter Wikimedia Commons files to real photographs (reject SVGs, maps, logos, diagrams)."""
    raw_title = (title or "").strip()
    lower_title = raw_title.lower()
    lower_mime = (mime or "").strip().lower()

    if any(lower_title.endswith(ext) for ext in _REJECTED_EXTS):
        return False
    if lower_mime and lower_mime not in _ALLOWED_PHOTO_MIMES:
        # Allow fallback ONLY if mime missing; explicit image/png, image/svg+xml, application/pdf rejected
        return False
    if not lower_mime and not any(lower_title.endswith(ext) for ext in _ALLOWED_PHOTO_EXTS):
        return False

    # Normalize separators so 'NYC_locator_map.jpg' or 'City-Seal.jpg' match cleanly
    clean_for_check = re.sub(r"^file:", "", lower_title)
    clean_for_check = re.sub(r"\.[a-z0-9]{2,5}$", "", clean_for_check)
    clean_for_check = re.sub(r"[_\-\./]+", " ", clean_for_check)
    if _NON_PHOTO_TITLE_RE.search(clean_for_check):
        return False
    return True


def parse_wikimedia_page(
    page: dict[str, Any],
    query_lat: float,
    query_lon: float,
) -> dict[str, Any] | None:
    """Parse a Wikimedia Commons geosearch page into normalized StreetViewPhoto format."""
    if not isinstance(page, dict):
        return None
    raw_title = str(page.get("title") or "").strip()
    imageinfo = page.get("imageinfo")
    if not isinstance(imageinfo, list) or not imageinfo or not isinstance(imageinfo[0], dict):
        return None
    ii = imageinfo[0]
    mime = str(ii.get("mime") or "").strip().lower()
    if not is_valid_wikimedia_photo(raw_title, mime):
        return None

    coords_list = page.get("coordinates")
    if not isinstance(coords_list, list) or not coords_list or not isinstance(coords_list[0], dict):
        return None
    lat = safe_float(coords_list[0].get("lat"))
    lon = safe_float(coords_list[0].get("lon"))
    if lat is None or lon is None or not is_valid_coord(lat, lon):
        return None

    thumb_url = str(ii.get("thumburl") or "").strip()
    orig_url = str(ii.get("url") or "").strip()
    image_url = thumb_url or orig_url
    if not image_url:
        return None

    # Clean human title without "File:" prefix and file extension
    clean_title = re.sub(r"^File:", "", raw_title, flags=re.IGNORECASE)
    clean_title = re.sub(r"\.[A-Za-z0-9]{2,5}$", "", clean_title)
    clean_title = clean_title.replace("_", " ").strip() or "Wikimedia Ground Photo"

    ext = ii.get("extmetadata") if isinstance(ii.get("extmetadata"), dict) else {}
    artist = _strip_html((ext.get("Artist") or {}).get("value") if isinstance(ext.get("Artist"), dict) else "")
    license_name = _strip_html(
        (ext.get("LicenseShortName") or {}).get("value")
        if isinstance(ext.get("LicenseShortName"), dict)
        else ""
    )
    dt_raw = _strip_html(
        (ext.get("DateTimeOriginal") or {}).get("value")
        if isinstance(ext.get("DateTimeOriginal"), dict)
        else ""
    )
    if len(artist) > 70:
        artist = artist[:67].rstrip() + "..."
    parts = [p for p in (artist or "Wikimedia Commons", license_name) if p]
    attribution = " — ".join(parts)

    page_id = page.get("pageid") or clean_title
    dist_m = round(haversine_km(query_lat, query_lon, lat, lon) * 1000.0, 1)

    return {
        "id": f"wikimedia:{page_id}",
        "provider": "wikimedia",
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "distance_m": dist_m,
        "heading_deg": None,
        "is_360": False,
        "fov_deg": None,
        "image_url": image_url,
        "thumb_url": thumb_url or orig_url,
        "captured_at": dt_raw or None,
        "title": clean_title,
        "attribution": attribution,
    }


async def _fetch_panoramax(
    lat: float,
    lon: float,
    radius_m: int,
    limit: int,
) -> tuple[list[dict[str, Any]], str]:
    """Fetch Panoramax street imagery starting at ~250m and auto-widening once up to min(radius_m, 5000)."""
    req_limit = max(limit, 12)
    initial_r = min(250, radius_m)
    widened_r = min(max(radius_m, 250), 5000)

    try:
        async with httpx.AsyncClient(
            timeout=7.5,
            follow_redirects=True,
            headers=STREETVIEW_HEADERS,
        ) as client:
            bbox = _bbox_for_radius_m(lat, lon, float(initial_r))
            resp = await client.get(PANORAMAX_SEARCH_URL, params={"bbox": bbox, "limit": req_limit})
            resp.raise_for_status()
            feats = resp.json().get("features") or []
            parsed = [
                p
                for p in (parse_panoramax_feature(f, lat, lon) for f in feats)
                if p is not None
            ]

            if len(parsed) < 2 and widened_r > initial_r:
                bbox_wide = _bbox_for_radius_m(lat, lon, float(widened_r))
                resp2 = await client.get(
                    PANORAMAX_SEARCH_URL,
                    params={"bbox": bbox_wide, "limit": req_limit},
                )
                resp2.raise_for_status()
                feats2 = resp2.json().get("features") or []
                seen_ids = {p["id"] for p in parsed}
                for f in feats2:
                    item = parse_panoramax_feature(f, lat, lon)
                    if item is not None and item["id"] not in seen_ids:
                        seen_ids.add(item["id"])
                        parsed.append(item)

            return parsed, "ok"
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        logger.warning("Panoramax streetview search failed: %s", err)
        return [], f"error:{type(exc).__name__}"


async def _fetch_wikimedia(
    lat: float,
    lon: float,
    radius_m: int,
    limit: int,
) -> tuple[list[dict[str, Any]], str]:
    """Fetch geotagged photographs from Wikimedia Commons Geosearch API."""
    params = {
        "action": "query",
        "generator": "geosearch",
        "ggsnamespace": "6",
        "ggscoord": f"{lat:.6f}|{lon:.6f}",
        "ggsradius": str(max(100, min(int(radius_m), 10_000))),
        "ggslimit": str(min(max(limit * 2, 16), 30)),
        "prop": "imageinfo|coordinates",
        "colimit": "max",
        "iiprop": "url|mime|size|extmetadata",
        "iiurlwidth": "1280",
        "format": "json",
    }
    try:
        async with httpx.AsyncClient(
            timeout=7.5,
            follow_redirects=True,
            headers=STREETVIEW_HEADERS,
        ) as client:
            resp = await client.get(WIKIMEDIA_API_URL, params=params)
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        logger.warning("Wikimedia Commons geosearch failed: %s", err)
        return [], f"error:{type(exc).__name__}"

    pages_obj = (data.get("query") or {}).get("pages") if isinstance(data, dict) else None
    if not isinstance(pages_obj, dict):
        return [], "ok"

    photos: list[dict[str, Any]] = []
    for page in pages_obj.values():
        parsed = parse_wikimedia_page(page, lat, lon)
        if parsed is not None:
            photos.append(parsed)
    return photos, "ok"


async def _fetch_mapillary_optional(
    lat: float,
    lon: float,
    radius_m: int,
    limit: int,
) -> tuple[list[dict[str, Any]], str]:
    """Optional Mapillary Graph API imagery if MAPILLARY_TOKEN env or setting is configured."""
    token = (os.getenv("MAPILLARY_TOKEN") or "").strip()
    if not token:
        token = (await get_setting("mapillary_token") or "").strip()
    if not token:
        return [], "no_token"

    bbox = _bbox_for_radius_m(lat, lon, float(min(radius_m, 2000)))
    params = {
        "access_token": token,
        "bbox": bbox,
        "fields": "id,thumb_1024_url,thumb_256_url,computed_geometry,compass_angle,is_pano,captured_at",
        "limit": str(limit),
    }
    try:
        async with httpx.AsyncClient(
            timeout=7.0,
            follow_redirects=True,
            headers=STREETVIEW_HEADERS,
        ) as client:
            resp = await client.get(MAPILLARY_API_URL, params=params)
            resp.raise_for_status()
            rows = resp.json().get("data") or []
    except Exception as exc:
        logger.warning("Mapillary search failed: %s", exc)
        return [], f"error:{type(exc).__name__}"

    photos: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        geom = row.get("computed_geometry") or {}
        coords = geom.get("coordinates")
        if not isinstance(coords, list) or len(coords) < 2:
            continue
        p_lon = safe_float(coords[0])
        p_lat = safe_float(coords[1])
        if p_lat is None or p_lon is None or not is_valid_coord(p_lat, p_lon):
            continue
        img_url = str(row.get("thumb_1024_url") or row.get("thumb_256_url") or "").strip()
        thumb_url = str(row.get("thumb_256_url") or img_url).strip()
        if not img_url:
            continue
        is_pano = bool(row.get("is_pano"))
        angle = safe_float(row.get("compass_angle"))
        dist_m = round(haversine_km(lat, lon, p_lat, p_lon) * 1000.0, 1)
        photos.append(
            {
                "id": f"mapillary:{row.get('id')}",
                "provider": "mapillary",
                "lat": round(p_lat, 6),
                "lon": round(p_lon, 6),
                "distance_m": dist_m,
                "heading_deg": round(angle % 360.0, 1) if angle is not None else None,
                "is_360": is_pano,
                "fov_deg": 360.0 if is_pano else None,
                "image_url": img_url,
                "thumb_url": thumb_url,
                "captured_at": str(row.get("captured_at") or "") or None,
                "title": "Mapillary 360° Street View" if is_pano else "Mapillary Street View",
                "attribution": "Mapillary (CC-BY-SA-4.0)",
            }
        )
    return photos, "ok"


def _prune_cache(now: float) -> None:
    expired = [k for k, (ts, _) in _MEM_CACHE.items() if now - ts > STREETVIEW_CACHE_TTL_SECONDS]
    for k in expired:
        _MEM_CACHE.pop(k, None)
    if len(_MEM_CACHE) > _MAX_CACHE_ENTRIES:
        oldest = sorted(_MEM_CACHE.items(), key=lambda kv: kv[1][0])[: len(_MEM_CACHE) - _MAX_CACHE_ENTRIES]
        for k, _ in oldest:
            _MEM_CACHE.pop(k, None)


async def fetch_streetview(
    *,
    lat: float,
    lon: float,
    heading: float | None = None,
    radius_m: int = 1500,
    limit: int = 12,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """
    Aggregate live zero-key 360° & street-level ground imagery around (lat, lon)
    from Panoramax, Wikimedia Commons Geosearch, and optional Mapillary.
    """
    if not is_valid_coord(lat, lon, reject_null_island=False):
        raise ValueError("Valid 'lat' [-90, 90] and 'lon' [-180, 180] are required.")

    clamped_radius = max(100, min(10_000, int(radius_m)))
    clamped_limit = max(1, min(30, int(limit)))
    norm_heading = round(float(heading) % 360.0, 1) if heading is not None and math.isfinite(heading) else None

    cache_key = (
        int(round(lat / 0.002)),
        int(round(lon / 0.002)),
        clamped_radius,
        clamped_limit,
    )
    now = time.monotonic()

    if not force_refresh and cache_key in _MEM_CACHE:
        ts, cached_payload = _MEM_CACHE[cache_key]
        if now - ts <= STREETVIEW_CACHE_TTL_SECONDS:
            out = dict(cached_payload)
            out["lat"] = round(lat, 6)
            out["lon"] = round(lon, 6)
            out["heading_deg"] = norm_heading
            out["external_links"] = build_external_links(lat, lon, norm_heading)
            out["cached"] = True
            return out

    (pano_photos, pano_status), (wiki_photos, wiki_status), (mapi_photos, mapi_status), nearest_ap = (
        await asyncio.gather(
            _fetch_panoramax(lat, lon, clamped_radius, clamped_limit),
            _fetch_wikimedia(lat, lon, clamped_radius, clamped_limit),
            _fetch_mapillary_optional(lat, lon, clamped_radius, clamped_limit),
            find_cached_nearest_airport(lat, lon, max_km=15.0),
        )
    )

    combined = [*pano_photos, *mapi_photos, *wiki_photos]

    # Deduplicate by id
    deduped: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for p in combined:
        pid = p["id"]
        if pid not in seen_ids:
            seen_ids.add(pid)
            deduped.append(p)

    # Prioritize nearby 360° panoramas -> nearby Panoramax/Mapillary -> any 360° -> standard Panoramax -> Wikimedia
    def _rank_photo(p: dict[str, Any]) -> tuple[int, float]:
        is_pano = bool(p.get("is_360"))
        prov = p.get("provider", "")
        d = float(p.get("distance_m") or 0.0)
        if is_pano and d <= 800.0:
            tier = 0
        elif prov in ("panoramax", "mapillary") and d <= 500.0:
            tier = 1
        elif is_pano:
            tier = 2
        elif prov in ("panoramax", "mapillary"):
            tier = 3
        else:
            tier = 4
        return (tier, d)

    deduped.sort(key=_rank_photo)
    selected = deduped[:clamped_limit]

    payload = {
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "heading_deg": norm_heading,
        "radius_m": clamped_radius,
        "total": len(selected),
        "photos": selected,
        "nearest_airport": nearest_ap,
        "external_links": build_external_links(lat, lon, norm_heading),
        "sources": {
            "panoramax": pano_status,
            "wikimedia": wiki_status,
            "mapillary": mapi_status,
        },
        "cached": False,
        "utc": utc_now_iso(),
    }

    _prune_cache(now)
    _MEM_CACHE[cache_key] = (now, payload)
    return payload

"""Live Public Intelligence Releases & Origin-to-Theater Geolocation Aggregator.

Pulls exclusively from real, live, zero-key official public intelligence, defense,
sanctions, cyber threat, diplomatic advisory, and crisis APIs/feeds:
  1. U.S. Federal Register API (OFAC Sanctions, BIS Export Controls, DoD, State, IC/ISOO)
  2. U.S. State Department Travel & Security Advisories JSON API (cadataapi.state.gov)
  3. U.S. CISA Known Exploited Vulnerabilities (KEV) JSON Feed
  4. European Union Sanctions Map API (sanctionsmap.eu)
  5. U.S. Department of Defense (Pentagon) Official News Releases RSS
  6. UK Ministry of Defence & UK FCDO Official Atom Feeds (gov.uk)
  7. United Nations Peace & Security Official RSS (news.un.org)
  8. IAEA Nuclear Safeguards & Safety Top News RSS (iaea.org)
  9. GDELT 2.0 Real-Time 15-Minute Global Events Geolocation Stream (data.gdeltproject.org)
 10. UN OCHA ReliefWeb API v2 (optional; honestly reports HTTP 403 unless user configures
     an approved `reliefweb_appname` setting such as `redeemed-intelligence` in SQLite settings)

Zero fabricated or synthetic intelligence items. Every item carries its exact live
official URL, publication timestamp, issuing agency HQ origin, extracted target theater,
and spherical great-circle Origin -> Theater GeoJSON arc when distinct (> 100 km).
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import html
import io
import logging
import os
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Awaitable, Callable, Literal

import httpx

from backend.config import USER_AGENT
from backend.database import get_cache_entry, get_setting, set_cache
from backend.modules.intel.gazetteer import (
    AGENCY_HQS,
    build_great_circle_arc,
    extract_target_location,
    resolve_agency_hq,
    resolve_country,
    resolve_domain_origin,
)

logger = logging.getLogger("redeemed.intel.releases")

IntelCategory = Literal[
    "defense",
    "sanctions",
    "cyber",
    "advisory",
    "crisis",
    "declassified",
    "geoint",
]

VALID_CATEGORIES: frozenset[str] = frozenset(
    {"defense", "sanctions", "cyber", "advisory", "crisis", "declassified", "geoint"}
)

_SEVERITY_RANK: dict[str, int] = {
    "critical": 4,
    "high": 3,
    "medium": 2,
    "low": 1,
    "info": 0,
}

# ---------------------------------------------------------------------------
# Feed Registry Metadata
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class IntelSourceSpec:
    id: str
    name: str
    agency: str
    origin_hq_id: str
    categories: tuple[str, ...]
    url: str
    ttl_seconds: float
    requires_registration: bool = False
    description: str = ""


SOURCE_SPECS: dict[str, IntelSourceSpec] = {
    "federal_register": IntelSourceSpec(
        id="federal_register",
        name="U.S. Federal Register (DoD / OFAC / BIS / State / IC)",
        agency="Office of the Federal Register / U.S. Government",
        origin_hq_id="us_nara",
        categories=("sanctions", "defense", "declassified", "cyber"),
        url="https://www.federalregister.gov/api/v1/documents.json",
        ttl_seconds=1800.0,
        description=(
            "Official U.S. Government releases from OFAC (Sanctions), BIS (Export Controls), "
            "DoD, State Dept, CIA, ODNI, DIA, NSA, ONCD, and ISOO."
        ),
    ),
    "state_advisories": IntelSourceSpec(
        id="state_advisories",
        name="U.S. State Dept Travel & Security Advisories",
        agency="U.S. Department of State",
        origin_hq_id="us_state",
        categories=("advisory",),
        url="https://cadataapi.state.gov/api/TravelAdvisories",
        ttl_seconds=3600.0,
        description=(
            "Official country-by-country U.S. security threat levels (Level 1–4) "
            "with structured ISO-2 geolocation."
        ),
    ),
    "cisa_kev": IntelSourceSpec(
        id="cisa_kev",
        name="U.S. CISA Known Exploited Vulnerabilities (KEV)",
        agency="U.S. CISA",
        origin_hq_id="us_cisa",
        categories=("cyber",),
        url="https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json",
        ttl_seconds=1800.0,
        description=(
            "Official U.S. CISA catalog of actively exploited cyber vulnerabilities "
            "with ransomware campaign indicators and remediation deadlines."
        ),
    ),
    "eu_sanctions": IntelSourceSpec(
        id="eu_sanctions",
        name="EU Sanctions Map Restrictive Measures",
        agency="Council of the European Union / EEAS",
        origin_hq_id="eu_brussels",
        categories=("sanctions",),
        url="https://www.sanctionsmap.eu/api/v1/regime",
        ttl_seconds=3600.0,
        description=(
            "Official European Union & UN restrictive measures regimes mapped directly "
            "from Brussels to each sanctioned target country."
        ),
    ),
    "dod_releases": IntelSourceSpec(
        id="dod_releases",
        name="U.S. Department of Defense Releases",
        agency="U.S. Department of Defense (Pentagon)",
        origin_hq_id="us_dod",
        categories=("defense",),
        url="https://www.defense.gov/DesktopModules/ArticleCS/RSS.ashx?ContentType=9&Site=945&max=25",
        ttl_seconds=1800.0,
        description="Official Pentagon defense press releases and operational announcements.",
    ),
    "uk_mod_fcdo": IntelSourceSpec(
        id="uk_mod_fcdo",
        name="UK Ministry of Defence & FCDO Releases",
        agency="UK Government (MoD / FCDO)",
        origin_hq_id="uk_mod",
        categories=("defense", "advisory", "sanctions"),
        url="https://www.gov.uk/government/organisations/ministry-of-defence.atom",
        ttl_seconds=1800.0,
        description=(
            "Official UK Ministry of Defence and Foreign, Commonwealth & Development Office "
            "security, sanctions, and UN Security Council releases."
        ),
    ),
    "un_peace_security": IntelSourceSpec(
        id="un_peace_security",
        name="UN Peace & Security Crisis Dispatches",
        agency="United Nations HQ",
        origin_hq_id="un_ny",
        categories=("crisis",),
        url="https://news.un.org/feed/subscribe/en/news/topic/peace-and-security/feed/rss.xml",
        ttl_seconds=1200.0,
        description="Official United Nations Security Council, peacekeeping, and crisis dispatches.",
    ),
    "iaea_nuclear": IntelSourceSpec(
        id="iaea_nuclear",
        name="IAEA Nuclear Safeguards & Safety Releases",
        agency="International Atomic Energy Agency (IAEA)",
        origin_hq_id="iaea_vienna",
        categories=("defense", "crisis"),
        url="https://www.iaea.org/feeds/topnews",
        ttl_seconds=1800.0,
        description="Official IAEA nuclear security, safeguards, and conflict-zone reactor updates.",
    ),
    "gdelt_geoint": IntelSourceSpec(
        id="gdelt_geoint",
        name="GDELT 2.0 Global Defense & Intel Geolocation Stream",
        agency="GDELT 2.0 Project",
        origin_hq_id="gdelt_global",
        categories=("geoint",),
        url="https://data.gdeltproject.org/gdeltv2/lastupdate.txt",
        ttl_seconds=900.0,
        description=(
            "Real-time 15-minute GDELT 2.0 global event dispatches filtered for defense, "
            "intelligence, espionage, sanctions, cyber, and security with exact coordinates."
        ),
    ),
    "reliefweb": IntelSourceSpec(
        id="reliefweb",
        name="UN OCHA ReliefWeb Crisis Reports",
        agency="UN OCHA (Geneva)",
        origin_hq_id="un_geneva",
        categories=("crisis",),
        url="https://api.reliefweb.int/v2/reports",
        ttl_seconds=1800.0,
        requires_registration=True,
        description=(
            "UN OCHA ReliefWeb humanitarian & crisis intelligence API v2 "
            "(requires free approved appname registered at apidoc.reliefweb.int/#appname)."
        ),
    ),
}

_SOURCE_LOCKS: dict[str, asyncio.Lock] = {}


def _get_source_lock(source_id: str) -> asyncio.Lock:
    lock = _SOURCE_LOCKS.get(source_id)
    if lock is None:
        lock = asyncio.Lock()
        _SOURCE_LOCKS[source_id] = lock
    return lock


# ---------------------------------------------------------------------------
# Text, Date, URL, and Record Normalization Helpers
# ---------------------------------------------------------------------------

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_URL_RE = re.compile(r"https?://[^\s;,\"'<>)\]]+")
_LEVEL_RE = re.compile(r"Level\s+([1-4])\b", re.IGNORECASE)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _strip_html(raw: str | None, max_len: int = 520) -> str:
    if not raw:
        return ""
    text = html.unescape(str(raw))
    text = _HTML_TAG_RE.sub(" ", text)
    text = _WS_RE.sub(" ", text).strip()
    if len(text) > max_len:
        text = text[: max_len - 1].rstrip() + "…"
    return text


def _normalize_timestamp(raw: Any) -> str:
    """Convert ISO, RFC-2822, GDELT YYYYMMDDHHMMSS, or Unix epoch into ISO-8601 UTC."""
    if raw is None or raw == "":
        return _utc_now_iso()

    if isinstance(raw, (int, float)):
        try:
            # Handle valid Unix timestamps (1970..2100)
            ts = float(raw)
            if 0.0 <= ts <= 4102444800.0:
                return (
                    datetime.fromtimestamp(ts, tz=timezone.utc)
                    .isoformat()
                    .replace("+00:00", "Z")
                )
        except (ValueError, OverflowError, OSError):
            pass
        return _utc_now_iso()

    s = str(raw).strip()
    if not s:
        return _utc_now_iso()

    # GDELT compact 14-digit UTC timestamp: 20261230023000
    if len(s) == 14 and s.isdigit():
        try:
            dt = datetime.strptime(s, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
            return dt.isoformat().replace("+00:00", "Z")
        except ValueError:
            pass

    # Date-only YYYY-MM-DD
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return f"{s}T00:00:00Z"

    # ISO-8601
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    except ValueError:
        pass

    # RFC-2822 (RSS pubDate) and short RSS date ("Mon, 28 Dec 2026")
    try:
        dt = parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    except (ValueError, TypeError):
        pass

    for fmt in ("%a, %d %b %Y", "%d %b %Y"):
        try:
            dt = datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
            return dt.isoformat().replace("+00:00", "Z")
        except ValueError:
            continue

    # DD.MM.YYYY embedded in EU legal acts
    m = re.search(r"\b(\d{2})\.(\d{2})\.(\d{4})\b", s)
    if m:
        try:
            dt = datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)), tzinfo=timezone.utc)
            return dt.isoformat().replace("+00:00", "Z")
        except ValueError:
            pass

    # "DD Month YYYY" embedded in EU/UN diplomatic notes (e.g. "27 June 1989")
    m2 = re.search(
        r"\b(\d{1,2})\s+(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{4})\b",
        s,
        re.IGNORECASE,
    )
    if m2:
        try:
            dt = datetime.strptime(
                f"{int(m2.group(1)):02d} {m2.group(2).title()} {m2.group(3)}",
                "%d %B %Y",
            ).replace(tzinfo=timezone.utc)
            return dt.isoformat().replace("+00:00", "Z")
        except ValueError:
            pass

    return _utc_now_iso()


def _make_release_id(source: str, unique_key: str) -> str:
    digest = hashlib.sha256(f"{source}:{unique_key}".encode("utf-8")).hexdigest()[:16]
    return f"{source}:{digest}"


def _build_release_record(
    *,
    source: str,
    source_label: str,
    unique_key: str,
    category: str,
    severity: str,
    title: str,
    summary: str,
    url: str,
    published_at: str,
    origin_name: str,
    origin_country: str,
    origin_lat: float,
    origin_lon: float,
    structured_country: str | None = None,
    structured_iso2: str | None = None,
    structured_lat: float | None = None,
    structured_lon: float | None = None,
    default_scope: Literal["domestic", "global"] = "global",
    force_scope: Literal["domestic", "global"] | None = None,
    document_id: str | None = None,
    pdf_url: str | None = None,
    advisory_level: int | None = None,
    tags: list[str] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a fully geolocated, normalized public intelligence release record."""
    target = extract_target_location(
        title=title,
        summary=summary,
        origin_lat=origin_lat,
        origin_lon=origin_lon,
        origin_country=origin_country,
        structured_country=structured_country,
        structured_iso2=structured_iso2,
        structured_lat=structured_lat,
        structured_lon=structured_lon,
        default_scope=default_scope,
        force_scope=force_scope,
    )

    clean_cat = category if category in VALID_CATEGORIES else "defense"
    clean_sev = severity if severity in _SEVERITY_RANK else "medium"

    return {
        "id": _make_release_id(source, unique_key),
        "source": source,
        "source_label": source_label,
        "category": clean_cat,
        "severity": clean_sev,
        "title": title.strip(),
        "summary": summary.strip(),
        "url": url.strip(),
        "pdf_url": pdf_url,
        "published_at": _normalize_timestamp(published_at),
        "document_id": document_id,
        "advisory_level": advisory_level,
        "origin_name": origin_name,
        "origin_country": origin_country,
        "origin_lat": round(float(origin_lat), 5),
        "origin_lon": round(float(origin_lon), 5),
        "target_name": target.target_name,
        "target_country": target.target_country,
        "target_lat": round(float(target.target_lat), 5),
        "target_lon": round(float(target.target_lon), 5),
        "target_scope": target.target_scope,
        "distance_km": target.distance_km,
        "has_origin_arc": target.has_origin_arc,
        "matched_entities": list(target.matched_entities),
        "tags": list(tags or []),
        "extra": dict(extra or {}),
    }


# ---------------------------------------------------------------------------
# Individual Live Feed Fetchers
# ---------------------------------------------------------------------------

_FR_NOISE_PATTERNS = (
    "information collection",
    "paperwork reduction",
    "sunshine act",
    "culturally significant objects",
    "medical clearance update",
    "board of visitors",
    "advisory committee meeting",
    "agency information collection",
)

_FR_IC_SLUGS = {
    "central-intelligence-agency",
    "defense-intelligence-agency",
    "national-intelligence-office-of-the-national-director",
    "national-security-agency-central-security-service",
    "national-security-council",
    "information-security-oversight-office",
}


def _classify_fr_doc(slugs: list[str], title: str, abstract: str) -> tuple[str, str]:
    """Classify a Federal Register release into (category, severity)."""
    text = f"{title} {abstract}".lower()
    slug_set = set(slugs)

    if "foreign-assets-control-office" in slug_set or "sanction" in text or "specially designated" in text:
        return ("sanctions", "high")
    if "industry-and-security-bureau" in slug_set or "entity list" in text or "export administration" in text:
        return ("sanctions", "high")
    if "office-of-the-national-cyber-director" in slug_set or "cyber" in text:
        return ("cyber", "high")
    if slug_set & _FR_IC_SLUGS or "declassif" in text or "operational files" in text or "classified national security" in text:
        return ("declassified", "medium")
    if "terrorist" in text or "munitions list" in text or "arms" in text:
        return ("defense", "high")
    if "defense-department" in slug_set or "military" in text or "defense" in text:
        return ("defense", "medium")
    return ("advisory", "medium")


async def _fetch_federal_register(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Fetch live official U.S. Federal Register releases (OFAC, BIS, DoD, State, IC/ISOO)."""
    base_url = "https://www.federalregister.gov/api/v1/documents.json"

    queries: list[list[tuple[str, str]]] = [
        # 1. OFAC Sanctions & BIS Export Controls (100% high-signal national security)
        [
            ("per_page", "25"),
            ("order", "newest"),
            ("conditions[agencies][]", "foreign-assets-control-office"),
            ("conditions[agencies][]", "industry-and-security-bureau"),
        ],
        # 2. DoD & State Department (filtered below to exclude routine OMB/PRA forms)
        [
            ("per_page", "35"),
            ("order", "newest"),
            ("conditions[agencies][]", "defense-department"),
            ("conditions[agencies][]", "state-department"),
        ],
        # 3. Intelligence Community & Classification Oversight (CIA, ODNI, DIA, NSA, NSC, ISOO, ONCD)
        [
            ("per_page", "15"),
            ("order", "newest"),
            ("conditions[agencies][]", "central-intelligence-agency"),
            ("conditions[agencies][]", "defense-intelligence-agency"),
            ("conditions[agencies][]", "national-intelligence-office-of-the-national-director"),
            ("conditions[agencies][]", "national-security-agency-central-security-service"),
            ("conditions[agencies][]", "national-security-council"),
            ("conditions[agencies][]", "information-security-oversight-office"),
            ("conditions[agencies][]", "office-of-the-national-cyber-director"),
        ],
    ]

    responses = await asyncio.gather(
        *(client.get(base_url, params=q) for q in queries),
        return_exceptions=True,
    )

    seen_doc_nums: set[str] = set()
    records: list[dict[str, Any]] = []
    errors: list[str] = []

    for idx, resp in enumerate(responses):
        if isinstance(resp, Exception):
            errors.append(f"subquery_{idx}: {resp}")
            continue
        if resp.status_code != 200:
            errors.append(f"subquery_{idx}: HTTP {resp.status_code}")
            continue

        data = resp.json()
        for doc in data.get("results", []):
            doc_num = str(doc.get("document_number") or "").strip()
            title = str(doc.get("title") or "").strip()
            html_url = str(doc.get("html_url") or "").strip()
            if not doc_num or not title or not html_url or doc_num in seen_doc_nums:
                continue

            abstract = _strip_html(doc.get("abstract") or doc.get("excerpts") or "")
            raw_agencies = [a for a in (doc.get("agencies") or []) if isinstance(a, dict)]
            agency_slugs = [str(a.get("slug") or "").strip() for a in raw_agencies if a.get("slug")]
            agency_names = [str(a.get("name") or "").strip() for a in raw_agencies if a.get("name")]

            # Filter out routine paperwork notices on the broad DoD/State query
            low_title = title.lower()
            if idx == 1 and any(pat in low_title for pat in _FR_NOISE_PATTERNS):
                continue

            seen_doc_nums.add(doc_num)

            # Pick the most specific issuing agency HQ
            primary_slug = next(
                (
                    s
                    for s in agency_slugs
                    if s
                    in {
                        "foreign-assets-control-office",
                        "industry-and-security-bureau",
                        "central-intelligence-agency",
                        "defense-intelligence-agency",
                        "national-intelligence-office-of-the-national-director",
                        "national-security-agency-central-security-service",
                        "information-security-oversight-office",
                        "office-of-the-national-cyber-director",
                        "state-department",
                        "defense-department",
                    }
                ),
                agency_slugs[0] if agency_slugs else (agency_names[0] if agency_names else ""),
            )
            hq = resolve_agency_hq(primary_slug or (agency_names[0] if agency_names else None), default_id="us_nara")
            category, severity = _classify_fr_doc(agency_slugs, title, abstract)

            tags = list(dict.fromkeys([doc.get("type") or "Federal Register", *agency_names[:2]]))
            records.append(
                _build_release_record(
                    source="federal_register",
                    source_label="U.S. Federal Register",
                    unique_key=doc_num,
                    category=category,
                    severity=severity,
                    title=title,
                    summary=abstract or f"Official U.S. Federal Register {doc.get('type', 'Document')} ({doc_num}).",
                    url=html_url,
                    pdf_url=doc.get("pdf_url"),
                    published_at=doc.get("publication_date") or "",
                    document_id=doc_num,
                    origin_name=hq.name,
                    origin_country=hq.country_code,
                    origin_lat=hq.lat,
                    origin_lon=hq.lon,
                    default_scope="domestic",
                    tags=[str(t) for t in tags if t],
                    extra={
                        "doc_type": doc.get("type"),
                        "agencies": agency_names,
                        "agency_slugs": agency_slugs,
                    },
                )
            )

    if not records and errors:
        raise RuntimeError("; ".join(errors))

    return records


async def _fetch_state_advisories(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """
    Fetch official U.S. State Department Travel & Security Advisories.
    Primary: official CADATA JSON API (`cadataapi.state.gov/api/TravelAdvisories`).
    Fallback (on HTTP 429/transient upstream error): official State Dept RSS (`travel.state.gov/_res/rss/TAsTWs.xml`).
    """
    raw_entries: list[dict[str, Any]] = []
    json_url = "https://cadataapi.state.gov/api/TravelAdvisories"
    rss_url = "https://travel.state.gov/_res/rss/TAsTWs.xml"

    try:
        resp = await client.get(json_url)
        if resp.status_code == 200:
            items = resp.json()
            if isinstance(items, list) and items:
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    cats = item.get("Category") or []
                    fips = str(cats[0]).strip().upper() if cats and isinstance(cats, list) else None
                    raw_entries.append(
                        {
                            "title": str(item.get("Title") or "").strip(),
                            "link": str(item.get("Link") or "").strip(),
                            "summary": item.get("Summary"),
                            "published": item.get("Updated") or item.get("Published") or "",
                            "id": item.get("id"),
                            "fips": fips,
                        }
                    )
        else:
            logger.info(
                "State Dept CADATA JSON returned HTTP %s; falling back to official travel.state.gov RSS.",
                resp.status_code,
            )
    except Exception as exc:
        logger.info("State Dept CADATA JSON failed (%s); falling back to official travel.state.gov RSS.", exc)

    if not raw_entries:
        rss_resp = await client.get(rss_url)
        rss_resp.raise_for_status()
        root = ET.fromstring(rss_resp.content)
        for item in root.findall(".//item"):
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            desc = (item.findtext("description") or "").strip()
            pub = (item.findtext("pubDate") or "").strip()
            guid = (item.findtext("guid") or link or title).strip()
            cat_texts = [(c.text or "").strip() for c in item.findall("category") if c.text]
            fips = next((c.upper() for c in cat_texts if len(c) == 2 and c.isalnum()), None)
            raw_entries.append(
                {
                    "title": title,
                    "link": link,
                    "summary": desc,
                    "published": pub,
                    "id": guid,
                    "fips": fips,
                }
            )

    if not raw_entries:
        raise ValueError("State Department advisories feeds returned no entries")

    hq = AGENCY_HQS["us_state"]
    records: list[dict[str, Any]] = []

    for entry in raw_entries:
        title = entry["title"]
        link = entry["link"]
        if not title or not link:
            continue

        # IMPORTANT: State Dept Category uses FIPS 10-4 codes (e.g., TD=Trinidad, MU=Oman),
        # NOT ISO-3166-1 alpha-2! Resolve strictly from the canonical country title prefix.
        fips_code = entry["fips"]
        country_hint = re.split(r"\s*[-–—:]\s*Level\s+\d", title, maxsplit=1)[0].strip()
        resolved_place = resolve_country(country_hint)
        iso2 = resolved_place.code if resolved_place else None

        lvl_match = _LEVEL_RE.search(title)
        level = int(lvl_match.group(1)) if lvl_match else 1
        severity = {4: "critical", 3: "high", 2: "medium", 1: "low"}.get(level, "low")
        level_label = {
            4: "Level 4: Do Not Travel",
            3: "Level 3: Reconsider Travel",
            2: "Level 2: Exercise Increased Caution",
            1: "Level 1: Exercise Normal Precautions",
        }.get(level, f"Level {level}")

        summary = _strip_html(entry["summary"], max_len=480)
        published = entry["published"]
        doc_id = str(entry["id"] or iso2 or fips_code or title)

        records.append(
            _build_release_record(
                source="state_advisories",
                source_label="U.S. State Dept Advisories",
                unique_key=doc_id,
                category="advisory",
                severity=severity,
                title=title,
                summary=summary or f"U.S. Department of State Security Advisory ({level_label}).",
                url=link,
                published_at=published,
                document_id=f"STATE-TA-{iso2 or fips_code or doc_id}",
                advisory_level=level,
                origin_name=hq.name,
                origin_country=hq.country_code,
                origin_lat=hq.lat,
                origin_lon=hq.lon,
                structured_iso2=iso2,
                structured_country=country_hint,
                default_scope="global",
                tags=["State Dept", level_label, *([iso2] if iso2 else [])],
                extra={
                    "threat_level": level,
                    "level_label": level_label,
                    "iso2": iso2,
                    "fips_code": fips_code,
                },
            )
        )

    # Sort highest threat levels first, then most recently updated
    records.sort(
        key=lambda r: (r.get("advisory_level") or 0, r.get("published_at") or ""),
        reverse=True,
    )
    return records


async def _fetch_cisa_kev(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Fetch latest 50 official U.S. CISA Known Exploited Vulnerabilities (KEV)."""
    url = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"
    resp = await client.get(url)
    resp.raise_for_status()
    payload = resp.json()
    vulns = payload.get("vulnerabilities", [])
    if not isinstance(vulns, list) or not vulns:
        raise ValueError("CISA KEV feed returned no vulnerabilities")

    # Sort newest dateAdded first and take latest 50
    vulns_sorted = sorted(
        (v for v in vulns if isinstance(v, dict)),
        key=lambda v: str(v.get("dateAdded") or ""),
        reverse=True,
    )[:50]

    hq = AGENCY_HQS["us_cisa"]
    catalog_version = payload.get("catalogVersion")
    records: list[dict[str, Any]] = []

    for v in vulns_sorted:
        cve_id = str(v.get("cveID") or "").strip()
        if not cve_id:
            continue
        vendor = str(v.get("vendorProject") or "Unknown Vendor").strip()
        product = str(v.get("product") or "").strip()
        vuln_name = str(v.get("vulnerabilityName") or f"{vendor} {product} Vulnerability").strip()
        short_desc = str(v.get("shortDescription") or "").strip()
        req_action = str(v.get("requiredAction") or "").strip()
        ransomware = str(v.get("knownRansomwareCampaignUse") or "Unknown").strip()
        due_date = str(v.get("dueDate") or "").strip()
        notes = str(v.get("notes") or "")

        # Extract official advisory/NVD URL from notes, or use official NVD CVE page
        note_urls = _URL_RE.findall(notes)
        advisory_url = note_urls[0] if note_urls else f"https://nvd.nist.gov/vuln/detail/{cve_id}"
        severity = "critical" if ransomware.lower() == "known" else "high"
        summary = short_desc
        if req_action:
            summary = f"{summary} Action: {req_action}" if summary else req_action
        summary = _strip_html(summary, max_len=500)

        tags = ["CISA KEV", cve_id, vendor]
        if ransomware.lower() == "known":
            tags.append("Ransomware Campaign")

        # KEVs are global cyber threat intelligence originating at CISA Arlington, VA
        records.append(
            _build_release_record(
                source="cisa_kev",
                source_label="U.S. CISA KEV",
                unique_key=cve_id,
                category="cyber",
                severity=severity,
                title=f"{cve_id}: {vuln_name}",
                summary=summary,
                url=advisory_url,
                published_at=v.get("dateAdded") or payload.get("dateReleased") or "",
                document_id=cve_id,
                origin_name=hq.name,
                origin_country=hq.country_code,
                origin_lat=hq.lat,
                origin_lon=hq.lon,
                default_scope="global",
                force_scope="global",
                tags=tags,
                extra={
                    "cve_id": cve_id,
                    "vendor": vendor,
                    "product": product,
                    "due_date": due_date,
                    "known_ransomware": ransomware,
                    "cwes": v.get("cwes") or [],
                    "catalog_version": catalog_version,
                    "cisa_catalog_url": "https://www.cisa.gov/known-exploited-vulnerabilities-catalog",
                },
            )
        )

    return records


async def _fetch_eu_sanctions(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Fetch official EU Sanctions Map restrictive measures regimes."""
    url = "https://www.sanctionsmap.eu/api/v1/regime"
    resp = await client.get(url)
    resp.raise_for_status()
    payload = resp.json()
    regimes = payload.get("data", [])
    if not isinstance(regimes, list):
        raise ValueError("Unexpected EU Sanctions Map payload")

    hq = AGENCY_HQS["eu_brussels"]
    records: list[dict[str, Any]] = []

    for reg in regimes:
        if not isinstance(reg, dict):
            continue
        reg_id = reg.get("id")
        spec = _strip_html(reg.get("specification"), max_len=240)
        if not reg_id or not spec:
            continue

        country_obj = (reg.get("country") or {}).get("data") or {}
        iso2 = str(country_obj.get("code") or "").strip().upper() or None
        country_title = str(country_obj.get("title") or "").strip() or None

        acts = (reg.get("legal_acts") or {}).get("data") or []
        act_url = None
        act_date_hint = None
        if acts and isinstance(acts[0], dict):
            act_url = acts[0].get("url")
            act_date_hint = acts[0].get("number")

        official_url = (
            str(act_url).strip()
            if act_url and str(act_url).startswith(("http://", "https://"))
            else f"https://www.sanctionsmap.eu/#/main/details/{reg_id}"
        )

        # Prefer amendment timestamp; fallback to legal act date hint or date in notes
        notes = _strip_html(reg.get("notes"), max_len=480)
        published = reg.get("amendment") or act_date_hint or notes or ""
        title = f"EU Sanctions ({country_title}): {spec}" if country_title else f"EU Sanctions: {spec}"

        measures_data = (reg.get("measures") or {}).get("data") or []
        measure_types = [
            str(((m.get("type") or {}).get("data") or {}).get("title") or "").strip()
            for m in measures_data[:6]
            if isinstance(m, dict)
        ]
        measure_types = [m for m in dict.fromkeys(measure_types) if m]

        records.append(
            _build_release_record(
                source="eu_sanctions",
                source_label="EU Sanctions Map",
                unique_key=str(reg_id),
                category="sanctions",
                severity="high",
                title=title,
                summary=notes or spec,
                url=official_url,
                published_at=published,
                document_id=f"EU-SANCTIONS-{reg_id}",
                origin_name=hq.name,
                origin_country=hq.country_code,
                origin_lat=hq.lat,
                origin_lon=hq.lon,
                structured_iso2=iso2,
                structured_country=country_title,
                default_scope="global",
                tags=["EU Sanctions", *( [country_title] if country_title else [] ), *measure_types[:3]],
                extra={
                    "regime_id": reg_id,
                    "sanctionsmap_url": f"https://www.sanctionsmap.eu/#/main/details/{reg_id}",
                    "adopted_by": reg.get("adopted_by"),
                    "measures": measure_types,
                    "legal_acts_count": len(acts),
                },
            )
        )

    records.sort(key=lambda r: r.get("published_at") or "", reverse=True)
    return records


def _parse_rss_items(xml_bytes: bytes) -> list[dict[str, str]]:
    """Parse standard RSS 2.0 XML into list of {title, link, description, pubDate, guid}."""
    root = ET.fromstring(xml_bytes)
    items: list[dict[str, str]] = []
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        desc = (item.findtext("description") or "").strip()
        pub = (item.findtext("pubDate") or "").strip()
        guid = (item.findtext("guid") or link or title).strip()
        if title and link:
            items.append(
                {
                    "title": title,
                    "link": link,
                    "description": desc,
                    "pubDate": pub,
                    "guid": guid,
                }
            )
    return items


def _parse_atom_entries(xml_bytes: bytes) -> list[dict[str, str]]:
    """Parse Atom 1.0 XML feed into list of {title, link, summary, updated, id}."""
    root = ET.fromstring(xml_bytes)
    ns = {"a": "http://www.w3.org/2005/Atom"}
    entries: list[dict[str, str]] = []
    for entry in root.findall("a:entry", ns):
        title = (entry.findtext("a:title", "", ns) or "").strip()
        updated = (
            entry.findtext("a:updated", "", ns)
            or entry.findtext("a:published", "", ns)
            or ""
        ).strip()
        summary = (
            entry.findtext("a:summary", "", ns)
            or entry.findtext("a:content", "", ns)
            or ""
        ).strip()
        entry_id = (entry.findtext("a:id", "", ns) or "").strip()
        link = ""
        for l_el in entry.findall("a:link", ns):
            rel = l_el.attrib.get("rel", "alternate")
            href = l_el.attrib.get("href", "").strip()
            if href and (rel == "alternate" or not link):
                link = href
        if title and link:
            entries.append(
                {
                    "title": title,
                    "link": link,
                    "summary": summary,
                    "updated": updated,
                    "id": entry_id or link,
                }
            )
    return entries


async def _fetch_dod_releases(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Fetch official U.S. Department of Defense (Pentagon) press releases RSS."""
    url = "https://www.defense.gov/DesktopModules/ArticleCS/RSS.ashx?ContentType=9&Site=945&max=25"
    resp = await client.get(url)
    resp.raise_for_status()
    items = _parse_rss_items(resp.content)

    hq = AGENCY_HQS["us_dod"]
    records: list[dict[str, Any]] = []
    for it in items:
        summary = _strip_html(it["description"])
        records.append(
            _build_release_record(
                source="dod_releases",
                source_label="U.S. DoD / Pentagon",
                unique_key=it["guid"],
                category="defense",
                severity="medium",
                title=_strip_html(it["title"], max_len=240),
                summary=summary or "Official U.S. Department of Defense press release.",
                url=it["link"],
                published_at=it["pubDate"],
                origin_name=hq.name,
                origin_country=hq.country_code,
                origin_lat=hq.lat,
                origin_lon=hq.lon,
                default_scope="domestic",
                tags=["Pentagon", "U.S. DoD", "Defense"],
            )
        )
    return records


async def _fetch_uk_mod_fcdo(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Fetch official UK Ministry of Defence and UK FCDO Atom feeds from gov.uk."""
    feeds = [
        (
            "https://www.gov.uk/government/organisations/ministry-of-defence.atom",
            AGENCY_HQS["uk_mod"],
            "defense",
            "UK MoD",
        ),
        (
            "https://www.gov.uk/government/organisations/foreign-commonwealth-development-office.atom",
            AGENCY_HQS["uk_fcdo"],
            "advisory",
            "UK FCDO",
        ),
    ]

    responses = await asyncio.gather(
        *(client.get(f[0]) for f in feeds),
        return_exceptions=True,
    )

    records: list[dict[str, Any]] = []
    errors: list[str] = []
    seen_links: set[str] = set()

    for (feed_url, hq, default_cat, tag_label), resp in zip(feeds, responses):
        if isinstance(resp, Exception):
            errors.append(f"{tag_label}: {resp}")
            continue
        if resp.status_code != 200:
            errors.append(f"{tag_label}: HTTP {resp.status_code}")
            continue

        entries = _parse_atom_entries(resp.content)
        for ent in entries[:20]:
            link = ent["link"]
            if link in seen_links:
                continue
            seen_links.add(link)

            title = _strip_html(ent["title"], max_len=240)
            summary = _strip_html(ent["summary"])
            low = f"{title} {summary}".lower()

            cat = default_cat
            sev = "medium"
            if "sanction" in low:
                cat = "sanctions"
                sev = "high"
            elif any(k in low for k in ("strike", "missile", "attack", "security council", "nuclear", "conflict")):
                sev = "high"
                if default_cat == "advisory":
                    cat = "crisis"

            records.append(
                _build_release_record(
                    source="uk_mod_fcdo",
                    source_label="UK MoD & FCDO",
                    unique_key=ent["id"],
                    category=cat,
                    severity=sev,
                    title=title,
                    summary=summary or f"Official {hq.name} release.",
                    url=link,
                    published_at=ent["updated"],
                    origin_name=hq.name,
                    origin_country=hq.country_code,
                    origin_lat=hq.lat,
                    origin_lon=hq.lon,
                    default_scope="domestic" if hq.id == "uk_mod" else "global",
                    tags=[tag_label, "UK Government"],
                )
            )

    if not records and errors:
        raise RuntimeError("; ".join(errors))

    records.sort(key=lambda r: r.get("published_at") or "", reverse=True)
    return records


async def _fetch_un_peace_security(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Fetch official United Nations Peace & Security RSS dispatches."""
    url = "https://news.un.org/feed/subscribe/en/news/topic/peace-and-security/feed/rss.xml"
    resp = await client.get(url)
    resp.raise_for_status()
    items = _parse_rss_items(resp.content)

    hq = AGENCY_HQS["un_ny"]
    records: list[dict[str, Any]] = []
    for it in items[:30]:
        title = _strip_html(it["title"], max_len=240)
        summary = _strip_html(it["description"])
        low = f"{title} {summary}".lower()
        sev = (
            "high"
            if any(k in low for k in ("security council", "attack", "strike", "war", "killed", "famine", "ceasefire"))
            else "medium"
        )
        records.append(
            _build_release_record(
                source="un_peace_security",
                source_label="UN Peace & Security",
                unique_key=it["guid"],
                category="crisis",
                severity=sev,
                title=title,
                summary=summary or "Official United Nations Peace & Security dispatch.",
                url=it["link"],
                published_at=it["pubDate"],
                origin_name=hq.name,
                origin_country=hq.country_code,
                origin_lat=hq.lat,
                origin_lon=hq.lon,
                default_scope="global",
                tags=["United Nations", "Peace & Security", "Crisis"],
            )
        )
    return records


async def _fetch_iaea_nuclear(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Fetch official IAEA nuclear safeguards, safety, and security releases."""
    url = "https://www.iaea.org/feeds/topnews"
    resp = await client.get(url)
    resp.raise_for_status()
    items = _parse_rss_items(resp.content)

    hq = AGENCY_HQS["iaea_vienna"]
    records: list[dict[str, Any]] = []
    for it in items[:20]:
        title = _strip_html(it["title"], max_len=240)
        summary = _strip_html(it["description"])
        low = f"{title} {summary}".lower()
        is_crisis = any(k in low for k in ("ukraine", "zaporizhzhia", "iran", "military", "attack", "strike", "emergency"))
        records.append(
            _build_release_record(
                source="iaea_nuclear",
                source_label="IAEA Nuclear Security",
                unique_key=it["guid"],
                category="crisis" if is_crisis else "defense",
                severity="high" if is_crisis else "medium",
                title=title,
                summary=summary or "Official International Atomic Energy Agency release.",
                url=it["link"],
                published_at=it["pubDate"],
                origin_name=hq.name,
                origin_country=hq.country_code,
                origin_lat=hq.lat,
                origin_lon=hq.lon,
                default_scope="global",
                tags=["IAEA", "Nuclear", "Safeguards"],
            )
        )
    return records


_GDELT_INTEL_KEYWORDS: tuple[str, ...] = (
    "intelligence",
    "espionage",
    "sanction",
    "declassif",
    "cyber",
    "pentagon",
    "defense",
    "defence",
    "military",
    "missile",
    "nuclear",
    "nato",
    "cia",
    "nsa",
    "kremlin",
    "strike",
    "security-council",
    "foreign-ministry",
    "ministry-of-defense",
    "airstrike",
    "drone",
    "spy",
    "diplomat",
)

_GDELT_CAMEO_ROOT_LABELS: dict[str, str] = {
    "01": "Public Statement",
    "02": "Diplomatic Appeal",
    "03": "Intent to Cooperate",
    "04": "Diplomatic Consultation",
    "05": "Diplomatic Cooperation",
    "06": "Material Cooperation",
    "07": "Aid / Security Support",
    "08": "Policy Yield",
    "09": "Investigation",
    "10": "Formal Demand",
    "11": "Disapproval / Denunciation",
    "12": "Rejection",
    "13": "Threat / Warning",
    "14": "Protest",
    "15": "Force Posture / Military Alert",
    "16": "Sanctions / Reduced Relations",
    "17": "Coercion / Enforcement",
    "18": "Assault / Strike",
    "19": "Military Engagement",
    "20": "Unconventional Mass Violence",
}


def _slug_to_headline(url: str, fallback: str) -> str:
    """Derive a clean readable headline from a real GDELT SOURCEURL path slug."""
    parsed = urllib.parse.urlparse(url)
    segments = [seg for seg in parsed.path.split("/") if seg]
    # Pick the longest descriptive slug segment
    best = ""
    for seg in reversed(segments):
        cleaned = re.sub(r"\.(html?|php|aspx?|jsp)$", "", seg, flags=re.IGNORECASE)
        cleaned = urllib.parse.unquote(cleaned)
        if len(cleaned) > len(best) and ("-" in cleaned or "_" in cleaned):
            best = cleaned
    if not best:
        return fallback
    # Strip trailing numeric article IDs
    best = re.sub(r"[-_]\d{4,}$", "", best)
    best = re.sub(r"^\d{4,}[-_]", "", best)
    words = [w for w in re.split(r"[-_]+", best) if w]
    if len(words) < 3:
        return fallback
    headline = " ".join(words[:18])
    return headline[0].upper() + headline[1:]


async def _fetch_gdelt_geoint(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Fetch latest 15-minute GDELT 2.0 Events export CSV with exact target coordinates."""
    lu_resp = await client.get("https://data.gdeltproject.org/gdeltv2/lastupdate.txt")
    lu_resp.raise_for_status()

    export_url = None
    for line in lu_resp.text.strip().splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[2].endswith(".export.CSV.zip"):
            export_url = parts[2].replace("http://", "https://")
            break
    if not export_url:
        raise ValueError("GDELT lastupdate.txt did not contain an export.CSV.zip URL")

    zip_resp = await client.get(export_url)
    zip_resp.raise_for_status()

    with zipfile.ZipFile(io.BytesIO(zip_resp.content)) as zf:
        names = zf.namelist()
        if not names:
            raise ValueError("Empty GDELT export zip archive")
        raw_text = zf.read(names[0]).decode("utf-8", errors="replace")

    reader = csv.reader(io.StringIO(raw_text), delimiter="\t")
    seen_urls: set[str] = set()
    records: list[dict[str, Any]] = []

    for row in reader:
        if len(row) < 61:
            continue
        source_url = row[60].strip()
        if not source_url or not source_url.startswith(("http://", "https://")):
            continue
        if source_url in seen_urls:
            continue

        lat_s = row[56].strip()
        lon_s = row[57].strip()
        action_geo_name = row[52].strip()
        if not lat_s or not lon_s or not action_geo_name:
            continue

        try:
            target_lat = float(lat_s)
            target_lon = float(lon_s)
        except ValueError:
            continue
        if not (-90.0 <= target_lat <= 90.0 and -180.0 <= target_lon <= 180.0):
            continue

        low_url = source_url.lower()
        root_code = row[28].strip()
        matched_kw = [kw for kw in _GDELT_INTEL_KEYWORDS if kw in low_url]
        if not matched_kw:
            continue

        seen_urls.add(source_url)
        domain = urllib.parse.urlparse(source_url).netloc.lower().removeprefix("www.")
        origin_name, origin_iso2, origin_lat, origin_lon = resolve_domain_origin(domain)

        # Extract country name from the last comma segment of ActionGeo_FullName
        # (avoids FIPS-10-4 vs ISO-3166-1 alpha-2 collisions in column 53!)
        geo_parts = [p.strip() for p in action_geo_name.split(",") if p.strip()]
        country_segment = geo_parts[-1] if geo_parts else action_geo_name
        resolved_place = resolve_country(country_segment)

        actor1 = row[6].strip()
        actor2 = row[16].strip()
        event_label = _GDELT_CAMEO_ROOT_LABELS.get(root_code, "Geopolitical Dispatch")
        fallback_title = f"{event_label}: {action_geo_name}"
        headline = _slug_to_headline(source_url, fallback_title)

        actors_str = " / ".join(a for a in (actor1, actor2) if a)
        summary = f"GDELT 2.0 geolocated dispatch ({event_label}) at {action_geo_name}."
        if actors_str:
            summary += f" Actors: {actors_str}."
        summary += f" Source domain: {domain}."

        sev = "high" if root_code in {"15", "16", "17", "18", "19", "20"} else "medium"
        tags = ["GDELT 2.0", event_label, domain] + matched_kw[:2]

        records.append(
            _build_release_record(
                source="gdelt_geoint",
                source_label="GDELT 2.0 GEOINT",
                unique_key=row[0].strip() or source_url,
                category="geoint",
                severity=sev,
                title=headline,
                summary=summary,
                url=source_url,
                published_at=row[59].strip() or row[1].strip(),
                document_id=f"GDELT-{row[0].strip()}",
                origin_name=origin_name,
                origin_country=origin_iso2,
                origin_lat=origin_lat,
                origin_lon=origin_lon,
                structured_country=resolved_place.name if resolved_place else action_geo_name,
                structured_iso2=resolved_place.code if resolved_place else None,
                structured_lat=target_lat,
                structured_lon=target_lon,
                default_scope="global",
                tags=tags,
                extra={
                    "global_event_id": row[0].strip(),
                    "cameo_code": row[26].strip(),
                    "cameo_root": root_code,
                    "actor1": actor1,
                    "actor2": actor2,
                    "action_geo_fullname": action_geo_name,
                    "source_domain": domain,
                },
            )
        )
        if len(records) >= 45:
            break

    return records


async def _fetch_reliefweb(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Fetch UN OCHA ReliefWeb v2 crisis reports if user has registered an approved appname."""
    appname = (
        await get_setting("reliefweb_appname")
        or os.environ.get("REDEEMED_RELIEFWEB_APPNAME", "").strip()
    )
    if not appname:
        raise RuntimeError(
            "ReliefWeb API v2 requires an approved appname (HTTP 403 without registration). "
            "Register 'redeemed-intelligence' at https://apidoc.reliefweb.int/#appname and save "
            "'reliefweb_appname' in settings. Live UN crisis dispatches are active via un_peace_security."
        )

    url = "https://api.reliefweb.int/v2/reports"
    params = {
        "appname": appname,
        "limit": "40",
        "preset": "latest",
        "fields[include][]": ["title", "url", "date.created", "primary_country", "source", "theme"],
    }
    resp = await client.get(url, params=params)
    if resp.status_code == 403:
        raise RuntimeError(
            f"ReliefWeb API v2 rejected appname '{appname}' (HTTP 403: not an approved appname)."
        )
    resp.raise_for_status()
    payload = resp.json()

    hq = AGENCY_HQS["un_geneva"]
    records: list[dict[str, Any]] = []
    for item in payload.get("data", []):
        fields = item.get("fields") or {}
        title = str(fields.get("title") or "").strip()
        item_url = str(fields.get("url") or "").strip()
        if not title or not item_url:
            continue

        primary_country = fields.get("primary_country") or {}
        c_name = primary_country.get("name")
        c_iso3 = primary_country.get("iso3")
        sources_list = [s.get("name") for s in (fields.get("source") or []) if isinstance(s, dict) and s.get("name")]
        themes = [t.get("name") for t in (fields.get("theme") or []) if isinstance(t, dict) and t.get("name")]
        created = (fields.get("date") or {}).get("created") or ""

        records.append(
            _build_release_record(
                source="reliefweb",
                source_label="UN OCHA ReliefWeb",
                unique_key=str(item.get("id") or item_url),
                category="crisis",
                severity="medium",
                title=title,
                summary=f"UN OCHA ReliefWeb report by {', '.join(sources_list[:2]) or 'ReliefWeb'}.",
                url=item_url,
                published_at=created,
                document_id=f"RW-{item.get('id')}",
                origin_name=hq.name,
                origin_country=hq.country_code,
                origin_lat=hq.lat,
                origin_lon=hq.lon,
                structured_country=c_name,
                structured_iso2=c_iso3,
                default_scope="global",
                tags=["ReliefWeb", "UN OCHA", *themes[:3]],
                extra={"sources": sources_list, "themes": themes},
            )
        )
    return records


_FETCHERS: dict[str, Callable[[httpx.AsyncClient], Awaitable[list[dict[str, Any]]]]] = {
    "federal_register": _fetch_federal_register,
    "state_advisories": _fetch_state_advisories,
    "cisa_kev": _fetch_cisa_kev,
    "eu_sanctions": _fetch_eu_sanctions,
    "dod_releases": _fetch_dod_releases,
    "uk_mod_fcdo": _fetch_uk_mod_fcdo,
    "un_peace_security": _fetch_un_peace_security,
    "iaea_nuclear": _fetch_iaea_nuclear,
    "gdelt_geoint": _fetch_gdelt_geoint,
    "reliefweb": _fetch_reliefweb,
}


# ---------------------------------------------------------------------------
# Cached Multi-Source Orchestrator & GeoJSON Builder
# ---------------------------------------------------------------------------


async def _load_source(
    source_id: str,
    client: httpx.AsyncClient,
    *,
    force_refresh: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Load one intelligence feed via SQLite TTL cache, refreshing live if stale/forced."""
    spec = SOURCE_SPECS[source_id]
    cache_key = f"intel:source:{source_id}"
    lock = _get_source_lock(source_id)

    async with lock:
        entry = await get_cache_entry(cache_key)
        if not force_refresh and entry is not None and not entry["expired"]:
            cached_payload = entry["payload"]
            items = cached_payload.get("items", []) if isinstance(cached_payload, dict) else []
            status = {
                "ok": bool(cached_payload.get("ok", True)),
                "count": len(items),
                "error": cached_payload.get("error"),
                "cached": True,
                "updated_at": entry["updated_at_iso"],
                "age_seconds": round(entry["age_seconds"], 1),
            }
            return items, status

        fetcher = _FETCHERS[source_id]
        try:
            items = await fetcher(client)
            now_iso = _utc_now_iso()
            await set_cache(
                cache_key,
                {"ok": True, "error": None, "items": items},
                ttl_seconds=spec.ttl_seconds,
            )
            return items, {
                "ok": True,
                "count": len(items),
                "error": None,
                "cached": False,
                "updated_at": now_iso,
                "age_seconds": 0.0,
            }
        except Exception as exc:
            err_msg = str(exc) or type(exc).__name__
            logger.warning("Intel source '%s' fetch failed: %s", source_id, err_msg)

            # For unconfigured registration-gated sources (e.g. ReliefWeb without appname),
            # cache the honest status briefly so repeated calls stay fast.
            if spec.requires_registration:
                await set_cache(
                    cache_key,
                    {"ok": False, "error": err_msg, "items": []},
                    ttl_seconds=300.0,
                )
                return [], {
                    "ok": False,
                    "count": 0,
                    "error": err_msg,
                    "cached": False,
                    "updated_at": _utc_now_iso(),
                    "age_seconds": 0.0,
                }

            # Fallback to expired real cached items if we have them, while honestly reporting error
            if entry is not None and isinstance(entry.get("payload"), dict):
                stale_items = entry["payload"].get("items", [])
                if stale_items:
                    return stale_items, {
                        "ok": False,
                        "count": len(stale_items),
                        "error": f"Live refresh failed ({err_msg}); serving cached real items.",
                        "cached": True,
                        "updated_at": entry["updated_at_iso"],
                        "age_seconds": round(entry["age_seconds"], 1),
                    }

            return [], {
                "ok": False,
                "count": 0,
                "error": err_msg,
                "cached": False,
                "updated_at": _utc_now_iso(),
                "age_seconds": 0.0,
            }


async def fetch_all_intel(
    *,
    sources: list[str] | None = None,
    force_refresh: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], str]:
    """Fetch all (or selected) configured live intelligence feeds concurrently."""
    target_ids = [s for s in (sources or list(SOURCE_SPECS.keys())) if s in SOURCE_SPECS]
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json, application/atom+xml, application/rss+xml, text/xml;q=0.9, */*;q=0.8",
    }

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(18.0, connect=10.0),
        headers=headers,
        follow_redirects=True,
    ) as client:
        results = await asyncio.gather(
            *(_load_source(sid, client, force_refresh=force_refresh) for sid in target_ids),
            return_exceptions=False,
        )

    all_items: list[dict[str, Any]] = []
    source_health: dict[str, dict[str, Any]] = {}
    latest_updated = ""

    for sid, (items, status) in zip(target_ids, results):
        all_items.extend(items)
        source_health[sid] = status
        u = str(status.get("updated_at") or "")
        if u > latest_updated:
            latest_updated = u

    return all_items, source_health, latest_updated or _utc_now_iso()


def _select_balanced(items: list[dict[str, Any]], limit: int, single_source: bool) -> list[dict[str, Any]]:
    """
    When returning a multi-source feed capped at `limit`, interleave across sources
    so high-volume feeds (e.g., 218 State Dept advisories) do not crowd out DoD,
    OFAC, CISA KEV, EU Sanctions, IAEA, UN, or GDELT dispatches.
    """
    if len(items) <= limit:
        return sorted(items, key=lambda r: r.get("published_at") or "", reverse=True)

    if single_source:
        ranked = sorted(
            items,
            key=lambda r: (
                _SEVERITY_RANK.get(str(r.get("severity")), 0),
                r.get("published_at") or "",
            ),
            reverse=True,
        )
        return ranked[:limit]

    # Group by source; prioritize arcs & high severity & newest inside each source
    buckets: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        buckets.setdefault(str(item["source"]), []).append(item)

    for src, bucket in buckets.items():
        bucket.sort(
            key=lambda r: (
                1 if r.get("advisory_level", 0) and r["advisory_level"] >= 3 else 0,
                _SEVERITY_RANK.get(str(r.get("severity")), 0),
                r.get("published_at") or "",
            ),
            reverse=True,
        )

    selected: list[dict[str, Any]] = []
    source_order = list(buckets.keys())
    idx = 0
    while len(selected) < limit:
        added_any = False
        for src in source_order:
            bucket = buckets[src]
            if idx < len(bucket):
                selected.append(bucket[idx])
                added_any = True
                if len(selected) >= limit:
                    break
        if not added_any:
            break
        idx += 1

    selected.sort(key=lambda r: r.get("published_at") or "", reverse=True)
    return selected


def build_geojson_response(
    items: list[dict[str, Any]],
    source_health: dict[str, dict[str, Any]],
    updated_at: str,
    *,
    total_available: int | None = None,
) -> dict[str, Any]:
    """Assemble RFC 7946 GeoJSON Point FeatureCollection + Origin->Theater Arc LineString FeatureCollection."""
    point_features: list[dict[str, Any]] = []
    arc_features: list[dict[str, Any]] = []

    for rec in items:
        point_features.append(
            {
                "type": "Feature",
                "id": rec["id"],
                "geometry": {
                    "type": "Point",
                    "coordinates": [rec["target_lon"], rec["target_lat"]],
                },
                "properties": {
                    "id": rec["id"],
                    "source": rec["source"],
                    "source_label": rec["source_label"],
                    "category": rec["category"],
                    "severity": rec["severity"],
                    "title": rec["title"],
                    "summary": rec["summary"],
                    "url": rec["url"],
                    "pdf_url": rec.get("pdf_url"),
                    "published_at": rec["published_at"],
                    "document_id": rec.get("document_id"),
                    "advisory_level": rec.get("advisory_level"),
                    "origin_name": rec["origin_name"],
                    "origin_country": rec["origin_country"],
                    "origin_lat": rec["origin_lat"],
                    "origin_lon": rec["origin_lon"],
                    "target_name": rec["target_name"],
                    "target_country": rec["target_country"],
                    "target_lat": rec["target_lat"],
                    "target_lon": rec["target_lon"],
                    "target_scope": rec["target_scope"],
                    "distance_km": rec["distance_km"],
                    "has_origin_arc": rec["has_origin_arc"],
                    "matched_entities": rec.get("matched_entities", []),
                    "tags": rec.get("tags", []),
                    "extra": rec.get("extra", {}),
                },
            }
        )

        if rec.get("has_origin_arc"):
            arc_coords = build_great_circle_arc(
                origin_lon=rec["origin_lon"],
                origin_lat=rec["origin_lat"],
                target_lon=rec["target_lon"],
                target_lat=rec["target_lat"],
                num_segments=24,
            )
            arc_features.append(
                {
                    "type": "Feature",
                    "id": f"arc:{rec['id']}",
                    "geometry": {
                        "type": "LineString",
                        "coordinates": arc_coords,
                    },
                    "properties": {
                        "release_id": rec["id"],
                        "source": rec["source"],
                        "source_label": rec["source_label"],
                        "category": rec["category"],
                        "severity": rec["severity"],
                        "title": rec["title"],
                        "url": rec["url"],
                        "published_at": rec["published_at"],
                        "origin_name": rec["origin_name"],
                        "origin_country": rec["origin_country"],
                        "origin_lat": rec["origin_lat"],
                        "origin_lon": rec["origin_lon"],
                        "target_name": rec["target_name"],
                        "target_country": rec["target_country"],
                        "target_lat": rec["target_lat"],
                        "target_lon": rec["target_lon"],
                        "target_scope": rec["target_scope"],
                        "distance_km": rec["distance_km"],
                    },
                }
            )

    compact_sources = {
        sid: {
            "ok": bool(st.get("ok", False)),
            "count": int(st.get("count", 0)),
            "error": st.get("error"),
        }
        for sid, st in source_health.items()
    }

    return {
        "total": len(point_features),
        "total_available": total_available if total_available is not None else len(point_features),
        "arcs_count": len(arc_features),
        "updated_at": updated_at,
        "sources": compact_sources,
        "features": {
            "type": "FeatureCollection",
            "features": point_features,
        },
        "arcs": {
            "type": "FeatureCollection",
            "features": arc_features,
        },
    }


async def query_intel_releases(
    *,
    source: str | None = None,
    category: str | None = None,
    country: str | None = None,
    q: str | None = None,
    limit: int = 150,
    arcs_only: bool = False,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Query, filter, and format live public intelligence releases as GeoJSON + Origin-to-Theater arcs."""
    requested_sources: list[str] | None = None
    if source and source.strip():
        requested_sources = [s.strip().lower() for s in source.split(",") if s.strip()]
        invalid = [s for s in requested_sources if s not in SOURCE_SPECS]
        if invalid:
            raise ValueError(
                f"Unknown intel source(s): {', '.join(invalid)}. "
                f"Valid sources: {', '.join(SOURCE_SPECS.keys())}"
            )

    requested_categories: set[str] | None = None
    if category and category.strip():
        requested_categories = {c.strip().lower() for c in category.split(",") if c.strip()}
        invalid_cats = requested_categories - VALID_CATEGORIES
        if invalid_cats:
            raise ValueError(
                f"Unknown intel category(ies): {', '.join(sorted(invalid_cats))}. "
                f"Valid categories: {', '.join(sorted(VALID_CATEGORIES))}"
            )

    all_items, source_health, updated_at = await fetch_all_intel(
        sources=requested_sources,
        force_refresh=force_refresh,
    )

    filtered = all_items

    if requested_categories:
        filtered = [r for r in filtered if r.get("category") in requested_categories]

    if country and country.strip():
        c_raw = country.strip()
        c_low = c_raw.lower()
        resolved = resolve_country(c_raw)
        resolved_code = resolved.code.upper() if resolved else c_raw.upper()
        resolved_name = resolved.name.lower() if resolved else c_low

        def _matches_country(rec: dict[str, Any]) -> bool:
            t_code = str(rec.get("target_country") or "").upper()
            t_name = str(rec.get("target_name") or "").lower()
            o_code = str(rec.get("origin_country") or "").upper()
            matched = [m.lower() for m in (rec.get("matched_entities") or [])]
            return (
                t_code == resolved_code
                or resolved_name in t_name
                or c_low in t_name
                or any(resolved_name == m or c_low in m for m in matched)
                or (o_code == resolved_code and rec.get("target_scope") == "domestic")
            )

        filtered = [r for r in filtered if _matches_country(r)]

    if q and q.strip():
        needle = q.strip().lower()

        def _matches_q(rec: dict[str, Any]) -> bool:
            haystack = " ".join(
                [
                    str(rec.get("title") or ""),
                    str(rec.get("summary") or ""),
                    str(rec.get("origin_name") or ""),
                    str(rec.get("target_name") or ""),
                    str(rec.get("source_label") or ""),
                    str(rec.get("document_id") or ""),
                    " ".join(str(t) for t in (rec.get("tags") or [])),
                ]
            ).lower()
            return needle in haystack

        filtered = [r for r in filtered if _matches_q(r)]

    if arcs_only:
        filtered = [r for r in filtered if r.get("has_origin_arc")]

    total_available = len(filtered)
    single_source = bool(requested_sources and len(requested_sources) == 1)
    selected = _select_balanced(filtered, max(1, limit), single_source=single_source)

    return build_geojson_response(
        selected,
        source_health,
        updated_at,
        total_available=total_available,
    )


async def get_intel_sources_status(*, probe_if_empty: bool = False) -> dict[str, Any]:
    """Return metadata and cache/live health summary for all configured public intel feeds."""
    sources_out: list[dict[str, Any]] = []
    any_missing = False

    for sid, spec in SOURCE_SPECS.items():
        entry = await get_cache_entry(f"intel:source:{sid}")
        if entry is None:
            any_missing = True
            break

    if probe_if_empty and any_missing:
        await fetch_all_intel(force_refresh=False)

    active_count = 0
    total_cached_items = 0

    for sid, spec in SOURCE_SPECS.items():
        hq = AGENCY_HQS.get(spec.origin_hq_id, AGENCY_HQS["us_nara"])
        entry = await get_cache_entry(f"intel:source:{sid}")
        if entry is not None and isinstance(entry.get("payload"), dict):
            payload = entry["payload"]
            items = payload.get("items", [])
            ok = bool(payload.get("ok", False))
            if ok:
                active_count += 1
            total_cached_items += len(items)
            health = {
                "ok": ok,
                "count": len(items),
                "error": payload.get("error"),
                "cached": True,
                "expired": entry["expired"],
                "updated_at": entry["updated_at_iso"],
                "age_seconds": round(entry["age_seconds"], 1),
            }
        else:
            health = {
                "ok": False,
                "count": 0,
                "error": "Not fetched yet; call GET /api/intel/releases or POST /api/intel/refresh.",
                "cached": False,
                "expired": True,
                "updated_at": None,
                "age_seconds": None,
            }

        sources_out.append(
            {
                "id": spec.id,
                "name": spec.name,
                "agency": spec.agency,
                "description": spec.description,
                "url": spec.url,
                "categories": list(spec.categories),
                "ttl_seconds": spec.ttl_seconds,
                "requires_registration": spec.requires_registration,
                "origin": {
                    "name": hq.name,
                    "country": hq.country_code,
                    "city": hq.city,
                    "lat": hq.lat,
                    "lon": hq.lon,
                },
                "health": health,
            }
        )

    return {
        "total_sources": len(sources_out),
        "active_sources": active_count,
        "total_cached_items": total_cached_items,
        "categories": sorted(VALID_CATEGORIES),
        "updated_at": _utc_now_iso(),
        "sources": sources_out,
    }

"""Global Repeaters, Reference Beacons/Utilities, CSV Importer, RepeaterBook API,
and Spatial Nearest-SDR Matcher for Redeemed Intelligence.
"""

from __future__ import annotations

import csv
import io
import logging
import math
import re
from typing import Any

import httpx

from backend.core.geo import haversine_km, initial_bearing_deg
from backend.database import (
    bulk_create_custom_repeaters,
    create_custom_repeater,
    delete_custom_repeater,
    get_cache_entry,
    get_setting,
    list_custom_repeaters,
    set_cache,
)
from backend.modules.rf.catalog import (
    HTTP_HEADERS,
    fetch_all_receivers,
    receiver_covers_frequency,
)
from backend.modules.rf.spectrum_db import get_itu_band

logger = logging.getLogger("redeemed_intelligence.rf.repeaters")

REPEATERBOOK_NA_URL = "https://www.repeaterbook.com/api/export.php"
REPEATERBOOK_ROW_URL = "https://www.repeaterbook.com/api/exportROW.php"
REPEATERBOOK_CACHE_TTL = 3600.0  # 60 minutes

_NA_COUNTRIES = {"united states", "us", "usa", "canada", "ca", "mexico", "mx"}


# ---------------------------------------------------------------------------
# Curated Global Reference Repeaters, Beacons, Time Stations & Utilities
# (~45 real, verified worldwide stations spanning VLF through SHF)
# ---------------------------------------------------------------------------

BUILTIN_REPEATERS: list[dict[str, Any]] = [
    # --- VLF / LF Naval, Time & Historical Beacons ---
    {
        "id": "ref:saq-17200",
        "callsign": "SAQ",
        "name": "Grimeton VLF Alexanderson Alternator",
        "freq_hz": 17_200.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "CW",
        "lat": 57.1140,
        "lon": 12.3990,
        "location": "Varberg, Halland",
        "country": "Sweden",
        "band": "VLF",
        "category": "beacon",
        "source": "curated_global",
        "notes": "UNESCO World Heritage 200 kW electromechanical VLF transmitter.",
    },
    {
        "id": "ref:dho38-23400",
        "callsign": "DHO38",
        "name": "German Navy VLF Submarine Broadcast",
        "freq_hz": 23_400.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "MSK",
        "lat": 53.0789,
        "lon": 7.6150,
        "location": "Rhauderfehn",
        "country": "Germany",
        "band": "VLF",
        "category": "military",
        "source": "curated_global",
        "notes": "800 kW NATO/German Navy 200-baud MSK VLF station.",
    },
    {
        "id": "ref:naa-24000",
        "callsign": "NAA",
        "name": "US Navy VLF Cutler Submarine Broadcast",
        "freq_hz": 24_000.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "MSK",
        "lat": 44.6449,
        "lon": -67.2816,
        "location": "Cutler, Maine",
        "country": "United States",
        "band": "VLF",
        "category": "military",
        "source": "curated_global",
        "notes": "1.8 MW US Navy North Atlantic VLF fleet broadcast.",
    },
    {
        "id": "ref:nlk-24800",
        "callsign": "NLK",
        "name": "US Navy VLF Jim Creek Pacific Broadcast",
        "freq_hz": 24_800.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "MSK",
        "lat": 48.2036,
        "lon": -121.9168,
        "location": "Oso, Washington",
        "country": "United States",
        "band": "VLF",
        "category": "military",
        "source": "curated_global",
        "notes": "1.2 MW US Navy Pacific VLF submarine transmitter.",
    },
    {
        "id": "ref:nwc-19800",
        "callsign": "NWC",
        "name": "Harold E. Holt Naval VLF Station",
        "freq_hz": 19_800.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "MSK",
        "lat": -21.8163,
        "lon": 114.1656,
        "location": "Exmouth, WA",
        "country": "Australia",
        "band": "VLF",
        "category": "military",
        "source": "curated_global",
        "notes": "1 MW Indian/Pacific Ocean joint RAN/USN VLF transmitter.",
    },
    {
        "id": "ref:jjy-40000",
        "callsign": "JJY",
        "name": "NICT Japan LF Time Signal (Mt. Otakadoya)",
        "freq_hz": 40_000.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "CW",
        "lat": 37.3725,
        "lon": 140.8489,
        "location": "Tamura, Fukushima",
        "country": "Japan",
        "band": "LF",
        "category": "time",
        "source": "curated_global",
        "notes": "50 kW Japanese atomic time/frequency standard.",
    },
    {
        "id": "ref:wwvb-60000",
        "callsign": "WWVB",
        "name": "NIST Atomic Time Standard (60 kHz)",
        "freq_hz": 60_000.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "CW",
        "lat": 40.6781,
        "lon": -105.0467,
        "location": "Fort Collins, Colorado",
        "country": "United States",
        "band": "LF",
        "category": "time",
        "source": "curated_global",
        "notes": "70 kW North American atomic clock time code transmitter.",
    },
    {
        "id": "ref:msf-60000",
        "callsign": "MSF",
        "name": "NPL UK Atomic Time Signal (Anthorn)",
        "freq_hz": 60_000.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "CW",
        "lat": 54.9116,
        "lon": -3.2784,
        "location": "Anthorn, Cumbria",
        "country": "United Kingdom",
        "band": "LF",
        "category": "time",
        "source": "curated_global",
        "notes": "17 kW UK national time and frequency standard.",
    },
    {
        "id": "ref:dcf77-77500",
        "callsign": "DCF77",
        "name": "PTB Germany Atomic Time Signal (77.5 kHz)",
        "freq_hz": 77_500.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "CW",
        "lat": 50.0156,
        "lon": 9.0108,
        "location": "Mainflingen, Hesse",
        "country": "Germany",
        "band": "LF",
        "category": "time",
        "source": "curated_global",
        "notes": "50 kW Central European standard time signal covering 2,000 km.",
    },
    # --- MF Maritime / NAVTEX ---
    {
        "id": "ref:navtex-nmf-518",
        "callsign": "NMF",
        "name": "USCG Boston NAVTEX Maritime Safety (ID 'F')",
        "freq_hz": 518_000.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "NAVTEX",
        "lat": 41.7128,
        "lon": -70.5042,
        "location": "Cape Cod, Massachusetts",
        "country": "United States",
        "band": "MF",
        "category": "maritime",
        "source": "curated_global",
        "notes": "North Atlantic USCG SITOR-B 100-baud NAVTEX broadcast.",
    },
    {
        "id": "ref:navtex-gni-518",
        "callsign": "GNI",
        "name": "Niton Coastguard NAVTEX (ID 'E'/'S')",
        "freq_hz": 518_000.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "NAVTEX",
        "lat": 50.5858,
        "lon": -1.2533,
        "location": "Isle of Wight",
        "country": "United Kingdom",
        "band": "MF",
        "category": "maritime",
        "source": "curated_global",
        "notes": "English Channel & Western Approaches maritime safety NAVTEX.",
    },
    # --- HF Global Time, Military, Utility, Aviation & IARU Beacons ---
    {
        "id": "ref:uvb76-4625",
        "callsign": "UVB-76",
        "name": "MDZhB / NZhTI 'The Buzzer' Channel Marker",
        "freq_hz": 4_625_000.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "USB",
        "lat": 60.3125,
        "lon": 30.2781,
        "location": "Kerro / Leningrad Oblast",
        "country": "Russia",
        "band": "HF",
        "category": "military",
        "source": "curated_global",
        "notes": "Continuous 4625 kHz USB Russian military channel marker and voice net.",
    },
    {
        "id": "ref:shannon-volmet-5505",
        "callsign": "EICK",
        "name": "Shannon VOLMET North Atlantic Aviation Weather",
        "freq_hz": 5_505_000.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "USB",
        "lat": 52.7019,
        "lon": -8.9248,
        "location": "Ballygirreen, Clare",
        "country": "Ireland",
        "band": "HF",
        "category": "aviation",
        "source": "curated_global",
        "notes": "24/7 European/North Atlantic METAR voice broadcast (also 3413, 8957, 13264 kHz).",
    },
    {
        "id": "ref:ny-volmet-6604",
        "callsign": "KNYC",
        "name": "New York VOLMET Atlantic Aviation Weather",
        "freq_hz": 6_604_000.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "USB",
        "lat": 40.8292,
        "lon": -72.8614,
        "location": "Long Island, New York",
        "country": "United States",
        "band": "HF",
        "category": "aviation",
        "source": "curated_global",
        "notes": "US FAA North Atlantic oceanic aviation weather broadcast (also 3485, 10051, 13270 kHz).",
    },
    {
        "id": "ref:chu-7850",
        "callsign": "CHU",
        "name": "NRC Canada Standard Time Signal (7.85 MHz)",
        "freq_hz": 7_850_000.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "USB",
        "lat": 45.2950,
        "lon": -75.7540,
        "location": "Ottawa, Ontario",
        "country": "Canada",
        "band": "HF",
        "category": "time",
        "source": "curated_global",
        "notes": "10 kW NRC bilingual voice + FSK time code (also 3330 & 14670 kHz).",
    },
    {
        "id": "ref:hfgcs-8992-andrews",
        "callsign": "HFGCS",
        "name": "USAF HFGCS Strategic Net (Andrews / Global)",
        "freq_hz": 8_992_000.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "USB",
        "lat": 38.8108,
        "lon": -76.8670,
        "location": "Joint Base Andrews, Maryland",
        "country": "United States",
        "band": "HF",
        "category": "military",
        "source": "curated_global",
        "notes": "Global USAF HFGCS EAM/Skyking strategic HF voice net (4724/8992/11175/15016 kHz).",
    },
    {
        "id": "ref:hfgcs-11175-sigonella",
        "callsign": "HFGCS-EU",
        "name": "USAF HFGCS Mediterranean Relay (Sigonella)",
        "freq_hz": 11_175_000.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "USB",
        "lat": 37.4017,
        "lon": 14.9224,
        "location": "Sigonella, Sicily",
        "country": "Italy",
        "band": "HF",
        "category": "military",
        "source": "curated_global",
        "notes": "Primary European/MED USAF HFGCS 11175 kHz USB transmitter site.",
    },
    {
        "id": "ref:hfgcs-11175-yokota",
        "callsign": "HFGCS-PAC",
        "name": "USAF HFGCS Pacific Relay (Yokota AB)",
        "freq_hz": 11_175_000.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "USB",
        "lat": 35.7485,
        "lon": 139.3485,
        "location": "Fussa, Tokyo",
        "country": "Japan",
        "band": "HF",
        "category": "military",
        "source": "curated_global",
        "notes": "Western Pacific USAF HFGCS high-power transmitter site.",
    },
    {
        "id": "ref:rwm-9996",
        "callsign": "RWM",
        "name": "VNIIFTRI Moscow Standard Time & Frequency",
        "freq_hz": 9_996_000.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "CW",
        "lat": 55.7333,
        "lon": 38.2000,
        "location": "Moscow Oblast",
        "country": "Russia",
        "band": "HF",
        "category": "time",
        "source": "curated_global",
        "notes": "8 kW Russian time ticks and carrier reference (4996, 9996, 14996 kHz).",
    },
    {
        "id": "ref:wwv-10000",
        "callsign": "WWV",
        "name": "NIST Fort Collins Standard Time (10 MHz)",
        "freq_hz": 10_000_000.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "AM",
        "lat": 40.6781,
        "lon": -105.0467,
        "location": "Fort Collins, Colorado",
        "country": "United States",
        "band": "HF",
        "category": "time",
        "source": "curated_global",
        "notes": "10 kW NIST standard time, geophysical alerts, and solar flux broadcast (2.5/5/10/15/20 MHz).",
    },
    {
        "id": "ref:wwvh-10000",
        "callsign": "WWVH",
        "name": "NIST Kekaha Hawaii Standard Time (10 MHz)",
        "freq_hz": 10_000_000.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "AM",
        "lat": 21.9883,
        "lon": -159.7639,
        "location": "Kauai, Hawaii",
        "country": "United States",
        "band": "HF",
        "category": "time",
        "source": "curated_global",
        "notes": "10 kW Pacific NIST time signal (female voice announcements).",
    },
    {
        "id": "ref:bpm-10000",
        "callsign": "BPM",
        "name": "NTSC China Standard Time Signal (10 MHz)",
        "freq_hz": 10_000_000.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "AM",
        "lat": 34.9481,
        "lon": 109.5433,
        "location": "Pucheng, Shaanxi",
        "country": "China",
        "band": "HF",
        "category": "time",
        "source": "curated_global",
        "notes": "National Time Service Center HF reference (2.5/5/10/15 MHz).",
    },
    {
        "id": "ref:ddh47-10100",
        "callsign": "DDH47",
        "name": "DWD Pinneberg Meteorological RTTY",
        "freq_hz": 10_100_800.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "RTTY",
        "lat": 53.6714,
        "lon": 9.8117,
        "location": "Pinneberg, Schleswig-Holstein",
        "country": "Germany",
        "band": "HF",
        "category": "utility",
        "source": "curated_global",
        "notes": "German Weather Service 50-baud 450 Hz shift SYNOP/marine RTTY (also 147.3 kHz, 4583 kHz).",
    },
    {
        "id": "ref:ibp-4u1un-14100",
        "callsign": "4U1UN",
        "name": "NCDXF/IARU HF Propagation Beacon (UN HQ)",
        "freq_hz": 14_100_000.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "CW",
        "lat": 40.7489,
        "lon": -73.9680,
        "location": "New York, NY",
        "country": "United States",
        "band": "HF",
        "category": "beacon",
        "source": "curated_global",
        "notes": "Global 18-beacon synchronized 100/10/1/0.1W propagation network (14.100/18.110/21.150/24.930/28.200 MHz).",
    },
    {
        "id": "ref:ibp-oh2b-14100",
        "callsign": "OH2B",
        "name": "NCDXF/IARU HF Propagation Beacon (Espoo)",
        "freq_hz": 14_100_000.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "CW",
        "lat": 60.1841,
        "lon": 24.8301,
        "location": "Espoo, Helsinki",
        "country": "Finland",
        "band": "HF",
        "category": "beacon",
        "source": "curated_global",
        "notes": "Northern European IBP propagation reference beacon.",
    },
    {
        "id": "ref:ibp-ja2igy-14100",
        "callsign": "JA2IGY",
        "name": "NCDXF/IARU HF Propagation Beacon (Mt. Asama)",
        "freq_hz": 14_100_000.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "CW",
        "lat": 34.4583,
        "lon": 136.7833,
        "location": "Ise, Mie",
        "country": "Japan",
        "band": "HF",
        "category": "beacon",
        "source": "curated_global",
        "notes": "East Asia NCDXF/IARU HF propagation beacon.",
    },
    {
        "id": "ref:ibp-vk6rbp-14100",
        "callsign": "VK6RBP",
        "name": "NCDXF/IARU HF Propagation Beacon (Rolystone)",
        "freq_hz": 14_100_000.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "CW",
        "lat": -32.1167,
        "lon": 116.0667,
        "location": "Perth, Western Australia",
        "country": "Australia",
        "band": "HF",
        "category": "beacon",
        "source": "curated_global",
        "notes": "Southern Hemisphere IBP propagation reference beacon.",
    },
    {
        "id": "ref:ibp-zs6dn-14100",
        "callsign": "ZS6DN",
        "name": "NCDXF/IARU HF Propagation Beacon (Johannesburg)",
        "freq_hz": 14_100_000.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "CW",
        "lat": -26.2041,
        "lon": 28.0473,
        "location": "Johannesburg",
        "country": "South Africa",
        "band": "HF",
        "category": "beacon",
        "source": "curated_global",
        "notes": "Southern Africa NCDXF/IARU HF propagation beacon.",
    },
    {
        "id": "ref:kph-12808",
        "callsign": "KPH",
        "name": "Maritime Radio Historical Society Coastal CW",
        "freq_hz": 12_808_500.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "CW",
        "lat": 38.0964,
        "lon": -122.9522,
        "location": "Point Reyes, California",
        "country": "United States",
        "band": "HF",
        "category": "maritime",
        "source": "curated_global",
        "notes": "Historic Pacific coast commercial CW/SITOR maritime station (Saturdays).",
    },
    # --- VHF Repeaters, Aviation, Satellites & Weather ---
    {
        "id": "ref:noaa19-137100",
        "callsign": "NOAA-19",
        "name": "NOAA-19 Polar Weather Satellite APT",
        "freq_hz": 137_100_000.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "APT",
        "lat": 38.8400,
        "lon": -76.9300,
        "location": "LEO Sun-Synchronous (NOAA Suitland)",
        "country": "Global",
        "band": "VHF",
        "category": "satellite",
        "source": "curated_global",
        "notes": "34 kHz WFM APT weather imagery downlink (global passes).",
    },
    {
        "id": "ref:iss-145800",
        "callsign": "NA1SS",
        "name": "International Space Station ARISS Voice / SSTV",
        "freq_hz": 145_800_000.0,
        "offset_hz": 0.0,
        "tone": "67.0",
        "mode": "NFM",
        "lat": 29.5593,
        "lon": -95.0900,
        "location": "LEO 420 km (Houston Control Ref)",
        "country": "Global",
        "band": "VHF",
        "category": "satellite",
        "source": "curated_global",
        "notes": "ISS 2m voice/SSTV downlink (145.800 MHz); APRS digipeater at 145.825 MHz.",
    },
    {
        "id": "ref:w2njr-146940",
        "callsign": "W2NJR",
        "name": "New York Metro Wide-Area 2m Repeater",
        "freq_hz": 146_940_000.0,
        "offset_hz": -600_000.0,
        "tone": "141.3",
        "mode": "NFM",
        "lat": 40.7484,
        "lon": -73.9857,
        "location": "New York, NY",
        "country": "United States",
        "band": "VHF",
        "category": "repeater",
        "source": "curated_global",
        "notes": "High-profile NYC metropolitan 2m FM repeater.",
    },
    {
        "id": "ref:w6nut-147435",
        "callsign": "W6NUT",
        "name": "Los Angeles Mt. Wilson 2m Repeater",
        "freq_hz": 147_435_000.0,
        "offset_hz": -1_000_000.0,
        "tone": "103.5",
        "mode": "NFM",
        "lat": 34.2259,
        "lon": -118.0572,
        "location": "Mt. Wilson, California",
        "country": "United States",
        "band": "VHF",
        "category": "repeater",
        "source": "curated_global",
        "notes": "Southern California 5,700 ft mountain-top 2m coverage.",
    },
    {
        "id": "ref:w0tx-146940",
        "callsign": "W0TX",
        "name": "Denver Radio Club 2m Repeater",
        "freq_hz": 146_940_000.0,
        "offset_hz": -600_000.0,
        "tone": "103.5",
        "mode": "NFM",
        "lat": 39.7392,
        "lon": -105.2397,
        "location": "Lookout Mountain, Colorado",
        "country": "United States",
        "band": "VHF",
        "category": "repeater",
        "source": "curated_global",
        "notes": "Front Range wide-coverage VHF amateur repeater.",
    },
    {
        "id": "ref:gb3lo-145625",
        "callsign": "GB3LO",
        "name": "London Central 2m Repeater (RV50)",
        "freq_hz": 145_625_000.0,
        "offset_hz": -600_000.0,
        "tone": "82.5",
        "mode": "NFM",
        "lat": 51.5205,
        "lon": -0.1389,
        "location": "London",
        "country": "United Kingdom",
        "band": "VHF",
        "category": "repeater",
        "source": "curated_global",
        "notes": "Central London VHF FM amateur repeater.",
    },
    {
        "id": "ref:hb9z-145600",
        "callsign": "HB9Z",
        "name": "Swiss Alpine Rigi / Zurich 2m Repeater",
        "freq_hz": 145_600_000.0,
        "offset_hz": -600_000.0,
        "tone": "71.9",
        "mode": "NFM",
        "lat": 47.0567,
        "lon": 8.4853,
        "location": "Mt. Rigi, Lucerne",
        "country": "Switzerland",
        "band": "VHF",
        "category": "repeater",
        "source": "curated_global",
        "notes": "High-elevation Central Switzerland 2m Alpine repeater.",
    },
    {
        "id": "ref:db0sp-145750",
        "callsign": "DB0SP",
        "name": "Berlin-Wannsee 2m Repeater",
        "freq_hz": 145_750_000.0,
        "offset_hz": -600_000.0,
        "tone": "67.0",
        "mode": "NFM",
        "lat": 52.4219,
        "lon": 13.1492,
        "location": "Berlin",
        "country": "Germany",
        "band": "VHF",
        "category": "repeater",
        "source": "curated_global",
        "notes": "Berlin metro 2m FM repeater.",
    },
    {
        "id": "ref:f5zgl-145700",
        "callsign": "F5ZGL",
        "name": "Paris Ile-de-France 2m Repeater",
        "freq_hz": 145_700_000.0,
        "offset_hz": -600_000.0,
        "tone": "71.9",
        "mode": "NFM",
        "lat": 48.8566,
        "lon": 2.3522,
        "location": "Paris",
        "country": "France",
        "band": "VHF",
        "category": "repeater",
        "source": "curated_global",
        "notes": "Greater Paris VHF amateur repeater.",
    },
    {
        "id": "ref:vk2rbm-146850",
        "callsign": "VK2RBM",
        "name": "Sydney Blue Mountains 2m Repeater",
        "freq_hz": 146_850_000.0,
        "offset_hz": -600_000.0,
        "tone": "91.5",
        "mode": "NFM",
        "lat": -33.7124,
        "lon": 150.3119,
        "location": "Katoomba, NSW",
        "country": "Australia",
        "band": "VHF",
        "category": "repeater",
        "source": "curated_global",
        "notes": "Wide-area Sydney Basin VHF FM repeater.",
    },
    {
        "id": "ref:kwo35-162550",
        "callsign": "KWO35",
        "name": "NOAA Weather Radio New York City",
        "freq_hz": 162_550_000.0,
        "offset_hz": 0.0,
        "tone": "",
        "mode": "NFM",
        "lat": 40.7580,
        "lon": -73.9855,
        "location": "Manhattan, NY",
        "country": "United States",
        "band": "VHF",
        "category": "utility",
        "source": "curated_global",
        "notes": "Continuous NWS weather/hazards broadcast on 162.550 MHz.",
    },
    # --- UHF Repeaters & Digital Networks ---
    {
        "id": "ref:hb9g-438600",
        "callsign": "HB9G",
        "name": "Switzerland Lucerne/Pilatus 70cm Repeater",
        "freq_hz": 438_600_000.0,
        "offset_hz": -7_600_000.0,
        "tone": "71.9",
        "mode": "NFM",
        "lat": 46.9794,
        "lon": 8.2564,
        "location": "Mt. Pilatus, Lucerne",
        "country": "Switzerland",
        "band": "UHF",
        "category": "repeater",
        "source": "curated_global",
        "notes": "70cm Alpine repeater within direct LOS of Lucerne 70cm WebSDR.",
    },
    {
        "id": "ref:k2sat-442950",
        "callsign": "N2ROW",
        "name": "New York Tri-State 70cm DMR/FM Repeater",
        "freq_hz": 442_950_000.0,
        "offset_hz": 5_000_000.0,
        "tone": "141.3",
        "mode": "DMR",
        "lat": 40.7128,
        "lon": -74.0060,
        "location": "New York, NY",
        "country": "United States",
        "band": "UHF",
        "category": "repeater",
        "source": "curated_global",
        "notes": "70cm UHF BrandMeister DMR / FM metro repeater.",
    },
    {
        "id": "ref:jr1wa-439700",
        "callsign": "JR1WA",
        "name": "Tokyo Metropolitan 70cm Repeater",
        "freq_hz": 439_700_000.0,
        "offset_hz": -5_000_000.0,
        "tone": "88.5",
        "mode": "NFM",
        "lat": 35.6895,
        "lon": 139.6917,
        "location": "Shinjuku, Tokyo",
        "country": "Japan",
        "band": "UHF",
        "category": "repeater",
        "source": "curated_global",
        "notes": "Kanto plain 430 MHz amateur repeater.",
    },
    {
        "id": "ref:9v1rt-439250",
        "callsign": "9V1RT",
        "name": "Singapore Island-Wide 70cm Repeater",
        "freq_hz": 439_250_000.0,
        "offset_hz": -5_000_000.0,
        "tone": "88.5",
        "mode": "NFM",
        "lat": 1.3521,
        "lon": 103.8198,
        "location": "Bukit Timah",
        "country": "Singapore",
        "band": "UHF",
        "category": "repeater",
        "source": "curated_global",
        "notes": "SARTS Singapore 70cm linked repeater.",
    },
    {
        "id": "ref:zs6jhb-438825",
        "callsign": "ZS6JHB",
        "name": "Johannesburg Highveld 70cm Repeater",
        "freq_hz": 438_825_000.0,
        "offset_hz": -7_600_000.0,
        "tone": "88.5",
        "mode": "NFM",
        "lat": -26.1952,
        "lon": 28.0341,
        "location": "Johannesburg",
        "country": "South Africa",
        "band": "UHF",
        "category": "repeater",
        "source": "curated_global",
        "notes": "Gauteng metropolitan UHF repeater.",
    },
    # --- SHF Geostationary Transponder ---
    {
        "id": "ref:qo100-10489750",
        "callsign": "QO-100",
        "name": "Es'hail-2 Geostationary Amateur Narrowband Beacon",
        "freq_hz": 10_489_750_000.0,
        "offset_hz": -8_089_500_000.0,
        "tone": "",
        "mode": "USB",
        "lat": 0.0,
        "lon": 25.9,
        "location": "GEO 25.9 deg E (Sub-satellite Equator)",
        "country": "Global",
        "band": "SHF",
        "category": "satellite",
        "source": "curated_global",
        "notes": "10.4895–10.4900 GHz NB transponder (2.400 GHz uplink); covers Brazil to Thailand.",
    },
]


def _normalize_custom_repeater_row(row: dict[str, Any]) -> dict[str, Any]:
    freq_hz = float(row["freq_hz"])
    itu = get_itu_band(freq_hz)
    return {
        "id": f"custom:{row['id']}",
        "db_id": row["id"],
        "callsign": row.get("callsign") or "",
        "name": row.get("name") or row.get("callsign") or "Custom Repeater",
        "freq_hz": freq_hz,
        "offset_hz": float(row.get("offset_hz") or 0.0),
        "tone": row.get("tone") or "",
        "mode": row.get("mode") or "FM",
        "lat": float(row["lat"]) if row.get("lat") is not None else None,
        "lon": float(row["lon"]) if row.get("lon") is not None else None,
        "location": row.get("location") or "",
        "country": row.get("country") or "",
        "band": itu["code"] if itu else None,
        "category": "repeater",
        "source": row.get("source") or "custom",
        "notes": row.get("notes") or "",
        "is_custom": True,
        "created_at": row.get("created_at"),
    }


async def list_all_repeaters(
    *,
    band: str | None = None,
    freq_hz: float | None = None,
    tolerance_hz: float = 50_000.0,
    q: str | None = None,
    lat: float | None = None,
    lon: float | None = None,
    limit: int = 250,
    db_path: str | None = None,
) -> list[dict[str, Any]]:
    """Return merged built-in global reference stations + SQLite custom repeaters."""
    custom_rows = await list_custom_repeaters(db_path=db_path)
    custom_items = [_normalize_custom_repeater_row(r) for r in custom_rows]
    builtin_items = [{**r, "is_custom": False} for r in BUILTIN_REPEATERS]
    items = custom_items + builtin_items

    if band and band.strip():
        b_upper = band.strip().upper()
        items = [r for r in items if str(r.get("band") or "").upper() == b_upper]

    if freq_hz is not None:
        tol = max(1_000.0, float(tolerance_hz))
        items = [r for r in items if abs(float(r["freq_hz"]) - freq_hz) <= tol]

    if q and q.strip():
        needle = q.strip().lower()
        items = [
            r
            for r in items
            if needle in str(r.get("callsign") or "").lower()
            or needle in str(r.get("name") or "").lower()
            or needle in str(r.get("location") or "").lower()
            or needle in str(r.get("country") or "").lower()
            or needle in str(r.get("mode") or "").lower()
            or needle in str(r.get("notes") or "").lower()
            or needle in str(r.get("category") or "").lower()
        ]

    if lat is not None and lon is not None:
        enriched = []
        for r in items:
            rlat, rlon = r.get("lat"), r.get("lon")
            if rlat is not None and rlon is not None:
                dist = round(haversine_km(lat, lon, float(rlat), float(rlon)), 1)
                brg = round(initial_bearing_deg(lat, lon, float(rlat), float(rlon)), 1)
                enriched.append({**r, "distance_km": dist, "bearing_deg": brg})
            else:
                enriched.append({**r, "distance_km": None, "bearing_deg": None})
        enriched.sort(
            key=lambda r: (
                float(r["distance_km"]) if r["distance_km"] is not None else 1e9,
                r["freq_hz"],
            )
        )
        items = enriched
    else:
        items.sort(key=lambda r: (0 if r.get("is_custom") else 1, float(r["freq_hz"])))

    return items[:limit] if limit > 0 else items


async def add_repeater(
    payload: dict[str, Any],
    *,
    db_path: str | None = None,
) -> dict[str, Any]:
    created = await create_custom_repeater(payload, db_path=db_path)
    return _normalize_custom_repeater_row(created)


async def remove_repeater(
    repeater_id: str,
    *,
    db_path: str | None = None,
) -> bool:
    clean_id = repeater_id.strip()
    if clean_id.startswith("custom:"):
        clean_id = clean_id[len("custom:") :]
    try:
        numeric_id = int(clean_id)
    except ValueError:
        return False
    return await delete_custom_repeater(numeric_id, db_path=db_path)


# ---------------------------------------------------------------------------
# CHIRP / RepeaterBook / Generic CSV Parser & Importer
# ---------------------------------------------------------------------------


def _parse_float_any(val: str | None) -> float | None:
    if not val:
        return None
    cleaned = re.sub(r"[^0-9eE.+\-]", "", val.strip())
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _to_hz(val: float, header_name: str) -> float:
    h = header_name.lower()
    if "khz" in h:
        return val * 1_000.0
    if "ghz" in h:
        return val * 1_000_000_000.0
    if "hz" in h and "mhz" not in h:
        return val
    # Default CHIRP/RepeaterBook CSV frequencies are in MHz (e.g. 146.940)
    if abs(val) < 100_000.0:
        return val * 1_000_000.0
    return val


def parse_repeaters_csv(csv_text: str) -> tuple[list[dict[str, Any]], int, str]:
    """Parse CHIRP, RepeaterBook, or generic repeater CSV text.

    Returns (parsed_records, skipped_count, format_detected).
    """
    text = csv_text.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        return [], 0, "empty"

    fields_lower = {f.strip().lower(): f for f in reader.fieldnames if f}
    if "duplex" in fields_lower and ("rtonefreq" in fields_lower or "ctonefreq" in fields_lower):
        fmt = "chirp"
    elif "input freq" in fields_lower or "callsign" in fields_lower or "tone up" in fields_lower:
        fmt = "repeaterbook"
    else:
        fmt = "generic"

    def get_val(row: dict[str, str], *candidates: str) -> tuple[str, str]:
        for c in candidates:
            orig = fields_lower.get(c.lower())
            if orig is not None:
                v = (row.get(orig) or "").strip()
                if v:
                    return v, orig
        return "", ""

    parsed: list[dict[str, Any]] = []
    skipped = 0

    for row in reader:
        freq_s, freq_col = get_val(
            row,
            "freq_hz",
            "frequency",
            "output freq",
            "freq_mhz",
            "freq",
            "rx freq",
            "freq_khz",
        )
        freq_num = _parse_float_any(freq_s)
        if freq_num is None or freq_num <= 0:
            skipped += 1
            continue
        freq_hz = round(_to_hz(freq_num, freq_col), 2)

        # Offset handling (CHIRP Duplex + Offset, RepeaterBook Input Freq, or explicit offset_hz)
        offset_hz = 0.0
        off_s, off_col = get_val(row, "offset_hz", "offset")
        off_num = _parse_float_any(off_s)
        duplex_s, _ = get_val(row, "duplex")
        if off_num is not None:
            offset_hz = _to_hz(off_num, off_col)
            if duplex_s == "-":
                offset_hz = -abs(offset_hz)
            elif duplex_s == "+":
                offset_hz = abs(offset_hz)
            elif duplex_s.lower() in ("off", "simplex", ""):
                if fmt == "chirp" and duplex_s == "":
                    offset_hz = 0.0
        else:
            in_s, in_col = get_val(row, "input freq", "input_freq")
            in_num = _parse_float_any(in_s)
            if in_num is not None and in_num > 0:
                offset_hz = round(_to_hz(in_num, in_col) - freq_hz, 2)

        callsign, _ = get_val(row, "callsign", "call", "name")
        name, _ = get_val(row, "name", "location", "nearest city", "comment", "callsign")
        tone, _ = get_val(row, "tone", "rtonefreq", "tone up", "uplink tone", "ctcss", "pl")
        if tone.lower() in ("none", "0", "0.0", "88.5" if fmt == "chirp" and get_val(row, "tone")[0] == "" else ""):
            if fmt == "chirp" and not get_val(row, "tone")[0]:
                tone = ""
        mode, _ = get_val(row, "mode", "modulation")
        lat_s, _ = get_val(row, "lat", "latitude")
        lon_s, _ = get_val(row, "lon", "long", "lng", "longitude")
        location, _ = get_val(row, "location", "nearest city", "city", "county", "state")
        country, _ = get_val(row, "country", "state")
        notes, _ = get_val(row, "notes", "comment", "use", "landmark")

        lat = _parse_float_any(lat_s) or 0.0
        lon = _parse_float_any(lon_s) or 0.0
        if not (-90.0 <= lat <= 90.0):
            lat = 0.0
        if not (-180.0 <= lon <= 180.0):
            lon = 0.0

        parsed.append(
            {
                "callsign": callsign[:64],
                "name": (name or callsign or f"{freq_hz / 1e6:.4f} MHz")[:160],
                "freq_hz": freq_hz,
                "offset_hz": round(offset_hz, 2),
                "tone": tone[:32],
                "mode": (mode or "NFM")[:24],
                "lat": lat,
                "lon": lon,
                "location": location[:160],
                "country": country[:80],
                "source": f"csv:{fmt}",
                "notes": notes[:300],
            }
        )

    return parsed, skipped, fmt


async def import_repeaters_from_csv(
    csv_text: str,
    *,
    db_path: str | None = None,
) -> dict[str, Any]:
    records, skipped, fmt = parse_repeaters_csv(csv_text)
    created = await bulk_create_custom_repeaters(records, db_path=db_path)
    normalized = [_normalize_custom_repeater_row(r) for r in created]
    return {
        "imported": len(normalized),
        "skipped": skipped,
        "format_detected": fmt,
        "message": f"Imported {len(normalized)} repeaters ({fmt} CSV format; {skipped} skipped).",
        "repeaters": normalized,
    }


# ---------------------------------------------------------------------------
# Live RepeaterBook API Connector (settings-backed, graceful if unconfigured)
# ---------------------------------------------------------------------------


async def query_repeaterbook_live(
    *,
    country: str | None = None,
    state: str | None = None,
    band: str | None = None,
    lat: float | None = None,
    lon: float | None = None,
    force_refresh: bool = False,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Query RepeaterBook API using `repeaterbook_token` & `repeaterbook_email` from settings.

    Returns a clean structured JSON status explaining setup instructions if unconfigured.
    """
    token = (await get_setting("repeaterbook_token", "", db_path=db_path) or "").strip()
    email = (await get_setting("repeaterbook_email", "", db_path=db_path) or "").strip()

    if not token:
        return {
            "configured": False,
            "status": "unconfigured",
            "message": (
                "RepeaterBook API token is not configured. Request a free app token at "
                "repeaterbook.com and save 'repeaterbook_token' and 'repeaterbook_email' "
                "in Settings (PUT /api/settings)."
            ),
            "docs_url": "https://www.repeaterbook.com/wiki/doku.php?id=api",
            "count": 0,
            "repeaters": [],
        }

    country_clean = (country or "United States").strip()
    use_na = country_clean.lower() in _NA_COUNTRIES
    endpoint = REPEATERBOOK_NA_URL if use_na else REPEATERBOOK_ROW_URL

    params: dict[str, str] = {"country": country_clean}
    if state and state.strip():
        params["state"] = state.strip()
    if band and band.strip():
        b_upper = band.strip().upper()
        if b_upper == "VHF":
            params["frequency"] = "14%"
        elif b_upper == "UHF":
            params["frequency"] = "44%"

    cache_key = f"rf:repeaterbook:{endpoint}:{country_clean.lower()}:{(state or '').lower()}:{(band or '').lower()}"
    if not force_refresh:
        entry = await get_cache_entry(cache_key, db_path=db_path)
        if entry and not entry["expired"]:
            return entry["payload"]

    ua_contact = email or "unconfigured@redeemed-intelligence.local"
    headers = {
        "User-Agent": f"RedeemedIntelligence/0.1 ({ua_contact})",
        "X-RB-App-Token": token,
        "Accept": "application/json",
    }

    try:
        timeout = httpx.Timeout(20.0, connect=10.0)
        async with httpx.AsyncClient(headers=headers, timeout=timeout, follow_redirects=True) as client:
            resp = await client.get(endpoint, params=params)
        if resp.status_code != 200:
            return {
                "configured": True,
                "status": "error",
                "message": f"RepeaterBook API returned HTTP {resp.status_code}. Verify token and contact email in Settings.",
                "count": 0,
                "repeaters": [],
            }
        data = resp.json()
    except Exception as exc:
        return {
            "configured": True,
            "status": "error",
            "message": f"RepeaterBook request failed: {exc}",
            "count": 0,
            "repeaters": [],
        }

    raw_results = data.get("results") if isinstance(data, dict) else data
    if not isinstance(raw_results, list):
        raw_results = []

    repeaters: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_results[:500]):
        if not isinstance(item, dict):
            continue
        freq_mhz = _parse_float_any(str(item.get("Frequency") or ""))
        if not freq_mhz or freq_mhz <= 0:
            continue
        freq_hz = round(freq_mhz * 1_000_000.0, 2)
        in_mhz = _parse_float_any(str(item.get("Input Freq") or ""))
        offset_hz = round((in_mhz - freq_mhz) * 1_000_000.0, 2) if in_mhz else 0.0
        rlat = _parse_float_any(str(item.get("Lat") or ""))
        rlon = _parse_float_any(str(item.get("Long") or ""))
        itu = get_itu_band(freq_hz)
        modes = []
        if str(item.get("FM Analog", "")).lower() == "yes":
            modes.append("NFM")
        if str(item.get("DMR", "")).lower() == "yes":
            modes.append("DMR")
        if str(item.get("D-Star", "")).lower() == "yes":
            modes.append("D-STAR")
        if str(item.get("System Fusion", "")).lower() == "yes":
            modes.append("YSF")
        if str(item.get("P-25", "")).lower() == "yes":
            modes.append("P25")

        repeaters.append(
            {
                "id": f"rb:{item.get('State ID', '')}:{item.get('Rptr ID', idx)}",
                "callsign": str(item.get("Callsign") or "").strip(),
                "name": str(item.get("Nearest City") or item.get("Callsign") or "Repeater").strip(),
                "freq_hz": freq_hz,
                "offset_hz": offset_hz,
                "tone": str(item.get("PL") or item.get("TSQ") or "").strip(),
                "mode": "/".join(modes) if modes else "NFM",
                "lat": rlat,
                "lon": rlon,
                "location": ", ".join(
                    p for p in (str(item.get("Nearest City") or "").strip(), str(item.get("State") or "").strip()) if p
                ),
                "country": str(item.get("Country") or country_clean).strip(),
                "band": itu["code"] if itu else None,
                "category": "repeater",
                "source": "repeaterbook",
                "notes": str(item.get("Notes") or item.get("Use") or "").strip(),
                "is_custom": False,
            }
        )

    if lat is not None and lon is not None:
        repeaters.sort(
            key=lambda r: (
                haversine_km(lat, lon, float(r["lat"]), float(r["lon"]))
                if r.get("lat") is not None and r.get("lon") is not None
                else 1e9
            )
        )

    payload = {
        "configured": True,
        "status": "ok",
        "message": f"Fetched {len(repeaters)} live repeaters from RepeaterBook.",
        "count": len(repeaters),
        "repeaters": repeaters,
    }
    await set_cache(cache_key, payload, ttl_seconds=REPEATERBOOK_CACHE_TTL, db_path=db_path)
    return payload


# ---------------------------------------------------------------------------
# Spatial Nearest-SDR Matcher
# ---------------------------------------------------------------------------


def score_receiver_match(
    rx: dict[str, Any],
    freq_hz: float,
    target_lat: float,
    target_lon: float,
) -> dict[str, Any] | None:
    """Compute great-circle distance, bearing, propagation regime, and suitability score."""
    rx_lat = rx.get("lat")
    rx_lon = rx.get("lon")
    if rx_lat is None or rx_lon is None:
        return None
    if not rx.get("online"):
        return None

    dist_km = haversine_km(target_lat, target_lon, float(rx_lat), float(rx_lon))
    bearing = initial_bearing_deg(target_lat, target_lon, float(rx_lat), float(rx_lon))
    in_band = receiver_covers_frequency(rx, freq_hz)

    is_hf_or_below = freq_hz <= 30_000_000.0
    propagation_mode = "skywave_hf" if is_hf_or_below else "line_of_sight"

    # Distance scoring + physical propagation assessment
    if is_hf_or_below:
        # Skywave viable out to 6,000+ km; closer still improves groundwave/single-hop reliability
        if dist_km <= 500.0:
            dist_score = 35.0 - (dist_km / 500.0) * 4.0
            prop_note = f"Groundwave / NVIS coverage ({dist_km:.0f} km)"
        elif dist_km <= 3500.0:
            dist_score = 31.0 - ((dist_km - 500.0) / 3000.0) * 10.0
            prop_note = f"Single-hop F2 skywave optimal ({dist_km:.0f} km)"
        elif dist_km <= 7000.0:
            dist_score = 21.0 - ((dist_km - 3500.0) / 3500.0) * 11.0
            prop_note = f"Multi-hop HF skywave viable ({dist_km:.0f} km)"
        else:
            dist_score = max(1.0, 10.0 * math.exp(-(dist_km - 7000.0) / 5000.0))
            prop_note = f"Long-path / multi-hop HF ({dist_km:.0f} km)"
    else:
        # VHF/UHF/SHF/EHF line-of-sight horizon (~150 km terrestrial; VHF-Low 30–54 MHz also supports Sporadic-E / space-to-Earth)
        is_vhf_low = freq_hz <= 54_000_000.0
        if dist_km <= 50.0:
            dist_score = 35.0 - (dist_km / 50.0) * 5.0
            prop_note = f"Strong direct line-of-sight ({dist_km:.1f} km)"
        elif dist_km <= 150.0:
            dist_score = 30.0 - ((dist_km - 50.0) / 100.0) * 18.0
            prop_note = f"Extended terrestrial LOS / elevated horizon ({dist_km:.0f} km)"
        elif is_vhf_low and dist_km <= 2200.0:
            dist_score = 16.0 - ((dist_km - 150.0) / 2050.0) * 10.0
            prop_note = f"VHF-Low Sporadic-E / meteor scatter / celestial radio horizon ({dist_km:.0f} km)"
        elif dist_km <= 450.0:
            dist_score = 12.0 - ((dist_km - 150.0) / 300.0) * 9.0
            prop_note = f"Beyond terrestrial LOS ({dist_km:.0f} km — aircraft/satellite/tropo only)"
        else:
            dist_score = max(0.0, 3.0 * math.exp(-(dist_km - 450.0) / 1000.0))
            prop_note = (
                f"Global wideband VHF-Low / celestial radio coverage ({dist_km:.0f} km)"
                if is_vhf_low
                else f"Far beyond LOS horizon ({dist_km:.0f} km — orbital/satellite only)"
            )

    # Exact frequency band coverage weight (dominant factor)
    if in_band:
        band_score = 42.0
    else:
        band_score = 0.0
        fmin_mhz = float(rx.get("freq_min_hz", 0.0)) / 1e6
        fmax_mhz = float(rx.get("freq_max_hz", 0.0)) / 1e6
        prop_note = (
            f"OUT OF BAND (receiver covers {fmin_mhz:.3g}–{fmax_mhz:.3g} MHz) · {prop_note}"
        )

    # Free user slots score
    users = rx.get("users")
    users_max = rx.get("users_max")
    slot_score = 5.0
    if users is not None and users_max is not None and users_max > 0:
        free_slots = max(0, int(users_max) - int(users))
        if free_slots == 0:
            slot_score = -8.0
        else:
            slot_score = 3.0 + 7.0 * (free_slots / float(users_max))
    elif users is not None and users == 0:
        slot_score = 8.0

    # SNR score (0..10)
    snr_val = rx.get("snr_hf") if is_hf_or_below and rx.get("snr_hf") is not None else rx.get("snr_all")
    snr_score = 4.0
    if snr_val is not None:
        snr_score = max(0.0, min(10.0, (float(snr_val) / 35.0) * 10.0))

    # Streamable live WebSocket capability bonus (prioritizes live KiwiSDR / Web-888 receivers)
    stream_bonus = 8.0 if rx.get("streamable") else 0.0

    raw_score = band_score + dist_score + slot_score + snr_score + stream_bonus
    final_score = round(max(0.0, min(100.0, raw_score)), 1)

    return {
        "receiver": rx,
        "distance_km": round(dist_km, 1),
        "bearing_deg": round(bearing, 1),
        "score": final_score,
        "in_band": in_band,
        "propagation_mode": propagation_mode,
        "propagation_note": prop_note,
    }


async def match_receivers(
    freq_hz: float,
    lat: float,
    lon: float,
    *,
    limit: int = 15,
    in_band_only: bool = False,
    receivers: list[dict[str, Any]] | None = None,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Rank global online SDRs for monitoring `freq_hz` near `(lat, lon)`."""
    if receivers is None:
        data = await fetch_all_receivers(db_path=db_path)
        rx_list = data["receivers"]
    else:
        rx_list = receivers

    scored: list[dict[str, Any]] = []
    for rx in rx_list:
        m = score_receiver_match(rx, freq_hz, lat, lon)
        if m is None:
            continue
        if in_band_only and not m["in_band"]:
            continue
        scored.append(m)

    # Sort strictly: in_band first, then highest score, then closest distance
    scored.sort(key=lambda m: (0 if m["in_band"] else 1, -m["score"], m["distance_km"]))

    in_band_count = sum(1 for m in scored if m["in_band"])
    propagation_mode = "skywave_hf" if freq_hz <= 30_000_000.0 else "line_of_sight"

    return {
        "freq_hz": freq_hz,
        "lat": lat,
        "lon": lon,
        "propagation_mode": propagation_mode,
        "in_band_count": in_band_count,
        "total_evaluated": len(scored),
        "matches": scored[: max(1, limit)],
    }

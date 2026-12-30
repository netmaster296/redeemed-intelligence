# Redeemed Intelligence

**Local-first, multi-domain Open-Source Intelligence (OSINT) & Full-Spectrum RF SIGINT Command Center.**

> **Strictly Open-Source Intelligence (OSINT) — Research & Educational Use Only.** All data ingested, decoded, or displayed by Redeemed Intelligence comes strictly from publicly accessible broadcasts, public telemetry feeds, volunteer public web-SDRs, and official public government/intergovernmental releases. This software is strictly receive-only, performs zero decryption of encrypted communications, and exists solely for lawful research, education, and open-source situational awareness. See [`LEGAL.md`](LEGAL.md) for full OSINT boundaries, RF/jurisdictional compliance notices, and upstream provider attributions.

Built on **Python 3.13 / FastAPI / SQLite** and **React / TypeScript / MapLibre GL JS / Three.js**, Redeemed Intelligence fuses **969+ live global SDR receivers** (including wideband **Web-888 0–64 MHz** and VHF-capable nodes), a **16-mode pure-DSP radio & acoustic decoder suite** (including ISS SSTV PD90–PD240, NOAA APT weather imagery, adaptive auto-tune RTTY, and BLDC Drone Motor acoustic detection), **live offline Whisper speech-to-text with EiBi language hinting & 58-language translation**, **3D terrain / extruded buildings / airport runways / Three.js 3D aircraft & ship models**, **zero-key in-app 360° Street View**, **live multi-domain tactical map overlays**, and **9 live official geolocated public intelligence feeds** — all running locally with zero required API keys and zero telemetry sent to third-party SaaS platforms.

---

## Command Center Preview

![Redeemed Intelligence Command Center](docs/screenshots/command_center.png)

### Mission Launcher, Compact Spectrum Strip & Contained Layer Stack
![Standby Mission Launcher and Contained Map Layer Presets](docs/screenshots/standby_missions.png)

### Decluttered 2-Row Tuner, Wideband 0–64 MHz Auto-Switch & Direct Passband Control
![Live 40 MHz Auto-Switched Web-888 Waterfall and Decluttered Tuner](docs/screenshots/wideband_42mhz_passband.png)

### Dynamic Aircraft ATC Sector Resolver & Live VHF/HF Audio Correlation
![Dynamic Aircraft ATC Sector Frequencies, Live VHF SDR LOS & HF VOLMET](docs/screenshots/aircraft_atc.png)

### 3D Terrain, Extruded Buildings, 3D Models & Zero-Key In-App 360° Street View
![3D Terrain, Extruded Buildings, 3D Controls and Panoramax 360° Street View](docs/screenshots/3d_streetview.png)

### Satellite SSTV (ISS PD90–PD240) & Built-In NOAA APT Weather Imagery
![3D Skyline with NOAA APT False-Color Imagery and ISS PD120 SSTV Gallery](docs/screenshots/satellite_sstv_noaa.png)

### Acoustic Drone Motor / Propeller Harmonic Detector & Counter-UAS Bands
![3D Terrain with Drone Motor Acoustic Harmonic Comb Detector](docs/screenshots/drone_motor_detector.png)

### Resizable Live-Caption Decoder Dock & Real-Time Multi-Language Translation
![Resizable Right Dock with Live Translated Radio Captions](docs/screenshots/live_captions_dock.png)

---

## Core Capabilities

### 1. Live Global Full-Spectrum RF Analyzer (`backend/modules/rf/`, `frontend/src/modules/rf/`)
- **Federated Global SDR Network**: Live directory of **969+ global receivers** across KiwiSDR, wideband **Web-888 (0–64 MHz)**, downconverted VHF-Low/2m nodes, PhantomSDR/WebSDR federation, and user-added SQLite custom receivers — with **4-card Mission Launcher** on standby, automatic **Web-888 / Open-API long-lived receiver prioritization**, live handshake band verification (skipping stale-directory nodes), **1-click out-of-band SDR auto-switch**, 8-SDR auto-failover, and **Auto-Hop**.
- **60 FPS Binary WebSocket Streaming (`/ws/rf/stream`)**: Direct paired `W/F` waterfall (4,120-byte float32 dBm frames) + `SND` audio (12 kHz little-endian int16 PCM + calibrated S-meter) with DPR-scaled FFT/Waterfall canvas, decluttered 2-row tuner bar featuring a **Row 1 Master Volume Capsule (`VOL %` / `MUTE`)** directly beside `Presets ▾` and `DECODE` (plus `DSP & Tools ▾` popover, smart mode hints, keyboard shortcuts `M` / `?` / `[` `]` / `Esc`), **direct click-and-drag passband skirt & VFO tuning**, **interactive audio passband STFT bar**, jitter-buffered Web Audio playback, live WAV recording, PNG snapshots, and an explicit full-spectrum simulated signal generator.
- **3 Hz – 300 GHz Full-Spectrum Intelligence**: Gapless 11-band ITU allocation database (ELF through EHF), 110+ OSINT, Counter-UAS & Radio Astronomy sub-allocations (including **433 / 868 / 915 / 1280 / 2400 / 5800 MHz Counter-UAS drone control & FPV video bands**, **ISS SSTV 145.800 MHz & NOAA APT 137 MHz**, **Jupiter Decametric Emissions / Radio JOVE 20.1 MHz & 40 MHz**, **6m 50–54 MHz**, HFGCS, VOLMET, Airband, Marine VHF, ADS-B, QO-100), live **SatNOGS** ground stations & active orbital transmitters, live **EiBi** shortwave schedule (`on_air_now` UTC tracking), curated global repeaters + CHIRP/RepeaterBook CSV import + RepeaterBook API connector, and spatial nearest-SDR matching (HF skywave vs VHF/UHF line-of-sight).

### 2. Universal Pure-DSP Radio, Satellite Imagery & Acoustic Decoder Suite + 58-Language Translator (`backend/modules/decoders/`)
Every digital, imagery, and acoustic decoder mathematically demodulates real PCM audio waveforms (with `.wav` upload support via `POST /api/decoders/decode-file` and verified synthetic-to-decoded roundtrip tests):
- **CW / Morse** — Live-HF hardened with sliding-window QSB fading AGC, QRN impulse static blanker, automatic pitch tracking (300–1300 Hz), WPM estimation, and ITU prosigns (`<AR>`, `<SK>`, `<BT>`, `<KN>`).
- **2G ALE (MIL-STD-188-141A)** — 8-FSK (750–2500 Hz, 125 sym/s), Gray demapping, de-interleaving, extended **Golay(24,12)** 3-bit FEC, and 24-bit word unpacking (`TO`/`TIS`/`TWAS`/`AMD`).
- **Adaptive Self-Tuning RTTY (ITA2 Baudot, `Auto-Tune`)** — Automatic `170 / 425 / 450 / 850 Hz` shift detection, `45.45 / 50 / 75 bd × NORM/INV` auto-lock with cross-mode `recommended_params` (also emitted for CW, PSK31, time signals, and WSPR/FT8), and honest flagging of strong synchronous or encrypted military FSK (e.g., KG-84 / STANAG 4481) without printing Baudot garbage.
- **NAVTEX / SITOR-B** — 100 baud, 170 Hz shift, CCIR-476 constant-weight DX/RX FEC.
- **PSK31 (BPSK31)** — 31.25 baud carrier tracking, differential phase demodulation, G3PLX Varicode.
- **AFSK1200 / APRS / AX.25** — Bell 202 FSK, NRZI, HDLC unstuffing, CRC-16/X.25 FCS verification.
- **Satellite SSTV (`sstv`) & NOAA APT Weather Satellite Decoder (`noaa_apt`)** — Full VIS auto-detection across **ISS PD90 / PD120 / PD180 / PD240**, **Robot 36**, **Martin M1**, and **Scottie S1** plus built-in **NOAA APT** 2400 Hz AM subcarrier demodulation (`137.1 / 137.62 / 137.9125 MHz`) with progressive live streaming scanlines, slant PPM correction, false-color thermal rendering, an 8-frame thumbnail gallery, lightbox viewer, and `.wav` file upload (`POST /api/decoders/decode-file`).
- **WEFAX / HF Radiofax** — 120 LPM FM subcarrier discriminator with start/phasing/stop lock outputting live **PNG** weather charts (`image_b64`).
- **Acoustic Drone Motor / Propeller Harmonic Detector (`drone_acoustic`)** — Live browser microphone, SDR audio, or `.wav` BLDC blade-pass harmonic comb detector & RPM estimator across consumer quad, FPV racer, heavy hexacopter, and fixed-wing pusher profiles with built-in **50/60 Hz AC mains-hum rejection**, paired with Counter-UAS RF presets (`433 / 868 / 915 / 1280 / 2400 / 5800 MHz`).
- **Atomic Time Signals** — **CHU** 300bd Bell 103 BCD, **DCF77** 77.5 kHz pulse-width BCD, and **WWV** 100 Hz BCD subcarrier detection.
- **Weak-Signal Sync** — **FT8 / JS8Call** Costas 8-FSK sync correlators and **WSPR** 4-FSK sync detector.
- **DTMF & CTCSS/PL** — ITU-T Q.23 Goertzel bank and all 50 EIA repeater tones (67.0–254.1 Hz).
- **Automated Modulation Classifier** — Welch PSD, occupied bandwidth, spectral flatness, FSK shift, and honest flagging of encrypted/proprietary digital bursts.
- **Live Offline Voice STT (`faster-whisper`)** — Radio speech pre-conditioning (250–3600 Hz bandpass, hum/heterodyne rejection, static flatness gating, dynamic range leveling), lazy-loaded multilingual Whisper (`small`/`base`/`tiny` int8 CPU), **automatic EiBi schedule language hinting**, manual source language lock, and anti-hallucination filtering.
- **Built-In 58-Language OSINT & Radio Translator (`/api/translate*`)** — Auto language detection, 7-day SQLite translation cache, zero-key web translation (Google Translate / MyMemory fallback), plus optional private offline **Ollama** LLM translation, displayed in both an expandable inline caption strip and a resizable broadcast-caption reader dock.

### 3. 3D Terrain, Street View & Live Multi-Map OSINT Overlays (`backend/modules/osint/`, `frontend/src/components/map/`)
- **3D Terrain Elevation, Extruded Buildings, Airport Runways & Three.js 3D Models**: Zero-key **AWS Terrarium DEM** terrain elevation + **OpenFreeMap** 3D extruded buildings & marked airport runways + procedural **Three.js** 3D meshes (6 aircraft types & 5 vessel classes) aligned to live heading, pitch, altitude drop-lines, and vessel wakes, paired with an interactive 3D pitch/bearing/altitude toolbar and 1-click popup **3D View**.
- **Zero-Key In-App Street View & 360° Ground Imagery (`/api/osint/streetview`)**: Interactive **Panoramax 360°** panorama viewer + **Wikimedia Commons** geotagged ground photos + optional Mapillary token support, live map camera FOV cone, **3D Ground Cam** tilt-down mode, and direct Google Street View / Mapillary deep-links.
- **Zero-Key ESRI Base Maps**: Instant switching across Dark Tactical, Satellite, Topographic, and Light Street with collapsible layer controls and opacity sliders (compatible in both 2D and 3D views).
- **Military & Civil Aviation + Dynamic ATC Sector Resolver (`/api/osint/aircraft`, `/api/osint/aircraft/atc`)**: Live `adsb.lol` global military, regional area, LADD, PIA, and emergency squawk aircraft paired with real-time **Dynamic Aircraft ATC Sector & Live Audio** — resolving nearest OurAirports tower/approach/ATIS frequencies, ARTCC/FIR en-route sectors, solar-aware HF VOLMET/MWARA & military HFGCS channels, live VHF SDR line-of-sight availability checks, and direct LiveATC links.
- **Maritime AIS Vessels (`/api/osint/vessels`)**: Live Digitraffic AIS vessel positions & metadata enrichment (plus optional `aisstream_api_key` setting) with Marine Ch16 / GMDSS RF correlation.
- **Conflict, Thermal & Seismic Events (`/api/osint/events`)**: Live GDELT 2.0 global conflict archive, NASA EONET v3 wildfires/volcanoes/storms, and USGS M2.5+ earthquakes.
- **Orbital Satellites (`/api/osint/satellites`)**: Live CelesTrak OMM GP feeds propagated in real time via **SGP4** + 90-minute antimeridian-safe ground tracks + visibility horizon footprints + SatNOGS downlink transponders.
- **Submarine Fiber-Optic Cables (`/api/osint/cables`)**: Live TeleGeography Submarine Cable Map topology.
- **Astronomical & Geodesic Core (`/api/geo/*`)**: Real-time **Day/Night Solar Terminator** greyline overlay and HF skywave (500/1500/3500 km) / VHF-UHF LOS (50/120 km) propagation rings.

### 4. Geolocated Public Intelligence Releases (`backend/modules/intel/`)
**9 active official live sources** (~517 real releases with sovereign/agency HQ gazetteer and **Origin → Theater** great-circle map arcs):
1. U.S. Federal Register (DoD, State Dept, OFAC Sanctions, BIS Export Controls, CIA/ODNI/DIA/NSA/CISA)
2. U.S. State Department Travel & Security Advisories (Levels 1–4)
3. CISA Known Exploited Vulnerabilities (KEV)
4. EU / UN Sanctions Map Regimes (`sanctionsmap.eu`)
5. U.S. Pentagon / DoD News Releases
6. UK Ministry of Defence & FCDO Dispatches (`gov.uk`)
7. UN Peace & Security News Dispatches
8. IAEA Nuclear Safety & Safeguards Releases
9. GDELT 2.0 Global Defense / Intelligence GEOINT Dispatches

*(Optional UN OCHA ReliefWeb v2 activates automatically when `reliefweb_appname` is saved in Settings.)*

### 5. Theme System & Live Session Telemetry
- **GuerrillaCite Dark** default theme with instant header switcher (`GuerrillaCite Dark`, `Tactical Cyan`, `GuerrillaCite Light`) and resizable split-view + right-dock layout.
- **Live Session Telemetry (`/api/telemetry/live`)**: Real-time inspection of active SDR streams, frequency, passband, S-meter, audio spectral peaks, decoder output, and active map overlays (with optional live ITU + EiBi enrichment).

---

## Quick Start

### Prerequisites
- **Python 3.11–3.13** (3.13 recommended)
- **Node.js 20+** and **npm**

### Clone the Repository

```bash
git clone https://github.com/netmaster296/redeemed-intelligence.git
cd redeemed-intelligence
```

### Windows (PowerShell 5.1+ One-Command Launch)

First-time backend setup:

```powershell
python -m venv backend\.venv
.\backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
```

Launch both the FastAPI backend (`http://127.0.0.1:8000`) and Vite frontend (`http://127.0.0.1:5173`):

```powershell
.\start.ps1
```

Optional flags:
- `.\start.ps1 -Reload` — enable Uvicorn hot reload
- `.\start.ps1 -NoBrowser` — launch services without opening a browser tab

*(Note: `start.ps1` automatically installs `frontend/node_modules` on first run and cleans up any stale `:8000` / `:5173` listeners from previous runs.)*

### Linux / macOS (Manual Launch)

```bash
# 1. Backend virtual environment & dependencies
python3 -m venv backend/.venv
source backend/.venv/bin/activate
pip install -r backend/requirements.txt

# 2. Start FastAPI backend (Terminal 1, from repo root)
uvicorn backend.main:app --host 127.0.0.1 --port 8000

# 3. Start Vite frontend (Terminal 2)
cd frontend
npm install
npm run dev -- --host 127.0.0.1 --port 5173
```

Open **`http://127.0.0.1:5173`** in your browser. Interactive OpenAPI documentation is available at **`http://127.0.0.1:8000/docs`**.

---

## Running Tests & Production Builds

```bash
# Backend unit, DSP roundtrip & live integration suite (from repo root)
# Windows:
.\backend\.venv\Scripts\pytest.exe -v backend\tests
# Linux / macOS:
backend/.venv/bin/pytest -v backend/tests

# Frontend typecheck & production bundle
cd frontend
npx tsc --noEmit
npm run build
```

---

## Configuration

All external feeds work out of the box with zero API keys. Optional settings can be saved in the in-app **Settings** modal (`PUT /api/settings`, persisted locally in `backend/redeemed_intelligence.db`):
- `repeaterbook_token` & `repeaterbook_email` — enable live RepeaterBook API queries
- `aisstream_api_key` — optional global AISstream.io key
- `reliefweb_appname` — optional approved UN OCHA ReliefWeb v2 appname

Optional backend environment variables:
- `REDEEMED_DB_PATH` — SQLite database path (default: `backend/redeemed_intelligence.db`)
- `REDEEMED_CORS_ORIGINS` — comma-separated allowed CORS origins (default: `http://localhost:5173,http://127.0.0.1:5173`)
- `REDEEMED_TELEMETRY_PATH` — live telemetry JSON path (default: `backend/live_telemetry.json`)
- `REDEEMED_WHISPER_MODEL` — local Whisper STT model size (`tiny`, `base`, or `small`)

---

## API Route Map

| Domain | Endpoints |
| --- | --- |
| **Platform, Geo & Telemetry** | `GET /api/health`, `GET /api/platform/modules`, `GET /api/geo/terminator`, `GET /api/geo/range-rings`, `GET/POST /api/bookmarks`, `DELETE /api/bookmarks/{id}`, `GET /api/bookmarks/export?format=json\|csv`, `GET/PUT /api/settings`, `GET /api/telemetry/live`, `POST /api/telemetry/client`, `POST /api/telemetry/clear` |
| **RF & SDR Streaming** | `GET /api/rf/receivers`, `POST/DELETE /api/rf/receivers/custom`, `POST /api/rf/receivers/refresh`, `GET /api/rf/satnogs/{stations,transmitters}`, `GET /api/rf/eibi`, `GET /api/rf/spectrum/{bands,identify}`, `GET/POST/DELETE /api/rf/repeaters`, `POST /api/rf/repeaters/import-csv`, `GET /api/rf/repeaters/repeaterbook`, `GET /api/rf/match`, `WS /ws/rf/stream` |
| **DSP Decoders & Translator** | `GET /api/decoders/modes`, `POST /api/decoders/decode`, `POST /api/decoders/decode-file`, `POST /api/decoders/test-signal`, `WS /ws/decoders/live`, `POST /api/translate`, `POST /api/translate/batch`, `GET /api/translate/languages` |
| **Multi-Domain OSINT** | `GET /api/osint/summary`, `GET /api/osint/aircraft`, `GET /api/osint/aircraft/atc`, `GET /api/osint/streetview`, `GET /api/osint/vessels`, `GET /api/osint/events`, `GET /api/osint/satellites`, `GET /api/osint/satellites/{norad_id}/track`, `GET /api/osint/cables` |
| **Public Intelligence** | `GET /api/intel/releases`, `GET /api/intel/sources`, `POST /api/intel/refresh` |

---

## Legal Notice & License

- **OSINT Scope & Research-Only Compliance Policy:** See [`LEGAL.md`](LEGAL.md) for full documentation of public-only data sources, strictly receive-only / non-decryption boundaries, jurisdictional radio monitoring compliance notices, upstream feed attributions, and contributor rules.
- **License:** Redeemed Intelligence is licensed under the **Project Redemption Strong-Copyleft License (PR-SCL v1.0, Network-Copyleft, Anti-Capture Edition)**. See the full license text in [`LICENSE`](LICENSE).

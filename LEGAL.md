# Legal Notice, OSINT Scope, and Compliance Policy — `Redeemed Intelligence`

> **Research, Education, and Lawful Open-Source Intelligence (OSINT) Only — Not Legal, Operational, Navigation, or Security Advice.**
> All information ingested, decoded, or visualized by `Redeemed Intelligence` is strictly **open-source intelligence (OSINT)** derived exclusively from publicly accessible broadcasts, public telemetry feeds, volunteer public web-SDR directories, and official public government or intergovernmental releases. This tool exists strictly for **lawful research, education, technical DSP/RF experimentation, and open-source situational awareness**.

---

## 1. Strictly Open-Source Intelligence (OSINT) & Public Sources Only

`Redeemed Intelligence` operates exclusively on **publicly available, unencrypted, and openly published information**. Every built-in data source in this repository is either an official public release, an open scientific/civic dataset, an unencrypted public radio/satellite broadcast, or a voluntarily shared public receiver directory:

| Category | Public Sources Used | Nature of Information |
| :--- | :--- | :--- |
| **Federated Public Web-SDRs** | Public KiwiSDR, Web-888, PhantomSDR/WebSDR directories, and user-configured local receivers | Publicly shared, receive-only amateur/SWL SDR receivers |
| **Spectrum & Amateur Reference Data** | ITU band allocations, public EiBi shortwave schedules, SatNOGS ground station/transmitter directories, public repeater listings (plus optional operator-configured RepeaterBook credentials) | Public frequency allocations and open schedules |
| **Public RF & Weather Broadcasts** | Unencrypted CW/Morse, amateur PSK31/APRS/FT8/WSPR, public marine NAVTEX/WEFAX weather charts, atomic time broadcasts (CHU/DCF77/WWV), ISS amateur SSTV, and NOAA APT meteorological downlinks | Unencrypted public broadcasts intended for general or amateur reception |
| **Public Aviation & Maritime Telemetry** | `adsb.lol` public ADS-B feeds, OurAirports public frequency tables, Digitraffic open marine AIS (plus optional operator-configured AISstream key) | Unencrypted public broadcast transponders and open civic datasets |
| **Geospatial, Orbital & Environmental** | CelesTrak public GP/OMM orbital elements, TeleGeography public Submarine Cable Map, NASA EONET v3, USGS Earthquake Hazards, GDELT 2.0 public event archive, AWS Terrarium DEM, OpenFreeMap, ESRI public basemaps, Panoramax 360°, and Wikimedia Commons | Open scientific, geospatial, and public-domain/openly licensed mapping datasets |
| **Official Public Intelligence Releases** | U.S. Federal Register API, U.S. Department of State Travel Advisories, CISA Known Exploited Vulnerabilities (KEV) Catalog, EU/UN Sanctions Map (`sanctionsmap.eu`), U.S. DoD News RSS, UK MoD & FCDO Atom feeds (`gov.uk`), UN Peace & Security News, IAEA News, GDELT 2.0 (plus optional operator-registered UN OCHA ReliefWeb v2) | Official public government, regulatory, and intergovernmental publications |

No private databases, leaked datasets, stolen credentials, commercial dark-web feeds, or restricted intelligence systems are accessed or supported.

---

## 2. Express Technical & Operational Boundaries

By architectural design, `Redeemed Intelligence` enforces strict legal and technical boundaries:

1. **Strictly Receive-Only (Zero RF Transmission):** The platform has no RF transmit capability, performs no active radio probing or jamming, and cannot emit signals or interfere with licensed spectrum users.
2. **No Decryption or Circumvention of Protected Communications:** Every decoder in `backend/modules/decoders/` demodulates **unencrypted, publicly specified waveforms only**. When encountering encrypted, scrambled, or proprietary military/government transmissions (such as KG-84 or STANAG 4481 FSK), the modulation classifier and RTTY decoder explicitly flag them as encrypted/non-decodable and make zero attempt to decrypt, brute-force, or bypass cryptographic protections.
3. **No Unauthorized Access or Offensive Capability:** The platform performs no vulnerability scanning, port scanning, credential stuffing, paywall/authentication bypass, or exploitation of third-party hosts.
4. **Local-First Architecture & Zero Telemetry:** All processing, caching (`backend/redeemed_intelligence.db`), offline Whisper speech-to-text, and DSP demodulation execute locally on the operator's host. No user queries, bookmarks, audio streams, or analytics are transmitted to the project maintainers or any third-party telemetry service.
5. **Local Acoustic Processing & Consent Compliance:** The BLDC drone-motor harmonic detector (`drone_acoustic`) analyzes uploaded `.wav` files, SDR audio, or optional local browser microphone input strictly on the operator's machine with zero cloud upload. If an operator enables a live microphone, the operator is solely responsible for complying with all applicable audio-recording, wiretap, and consent laws.

---

## 3. Research & Educational Purpose — Non-Operational Disclaimers

`Redeemed Intelligence` is published strictly for **academic research, RF/DSP engineering study, open-data visualization, emergency/weather monitoring education, and lawful OSINT hobbyist analysis**.

- **Not Legal, Sanctions, or Regulatory Compliance Advice:** Official feed aggregations (Federal Register, OFAC/BIS notices, EU/UN Sanctions Map, CISA KEV) are provided for informational convenience only. Always verify official primary government publications and consult qualified legal or compliance counsel before making regulatory, export-control, sanctions, or cybersecurity compliance decisions.
- **Not Safety-of-Life or Navigation Equipment:** Aviation (ADS-B/ATC), maritime (AIS/NAVTEX/WEFAX), satellite (NOAA APT/SGP4), seismic, and weather layers are uncertified public feeds subject to latency, outages, and inaccuracies. Never rely on this software for flight navigation, maritime navigation, collision avoidance, or emergency life-safety dispatch.
- **No Unlawful Surveillance, Harassment, or Targeting:** This project is not designed for, and must not be used for, stalking, doxxing, harassment, collection of private personal data, or any unlawful surveillance or targeting of individuals.

---

## 4. Jurisdictional Radio & Communications Monitoring Notice

Laws governing the passive reception, recording, decoding, and sharing of radio transmissions vary significantly by country and locality:

- **United States:** Federal law generally permits passive reception of radio communications that are "readily accessible to the general public" — including amateur, marine, aeronautical, meteorological, and public-broadcast bands (see, e.g., 18 U.S.C. § 2511(2)(g)(i)–(ii)) — while prohibiting unauthorized interception or divulgence of encrypted, scrambled, cellular/PCS, or private non-public communications (see 18 U.S.C. § 2511 and 47 U.S.C. § 605).
- **United Kingdom, European Union & Other Jurisdictions:** Several countries impose stricter statutory rules on listening to non-broadcast transmissions (such as air-traffic control or utility channels) without specific authorization — for example, Section 48 of the UK Wireless Telegraphy Act 2006 and national telecommunications statutes across EU member states.

Because `Redeemed Intelligence` connects to globally federated public SDRs across wide frequency ranges, **each operator is solely responsible for ensuring that every frequency tuned, decoded, recorded, or translated complies with the laws and spectrum regulations of their jurisdiction** and of any locally connected hardware.

---

## 5. Upstream Data Terms, Volunteer Receiver Etiquette & Non-Affiliation

- **Upstream Rights & Terms:** All upstream feeds, maps, and directories retain their respective providers' licenses, terms of use, and attribution requirements. Operators who configure optional personal API credentials (`repeaterbook_token`, `aisstream_api_key`, `reliefweb_appname`) must comply with those providers' registration terms and rate limits.
- **Respect for Volunteer SDR Operators:** Public KiwiSDR, Web-888, and WebSDR receivers are hosted by volunteers and universities at personal expense. Do not abuse auto-hop/failover features, circumvent per-receiver session limits, or run automated unattended bulk scraping against volunteer nodes.
- **Non-Affiliation:** `Redeemed Intelligence` is an independent open-source project by `netmaster296`. It is **not affiliated with, sponsored by, or endorsed by** the U.S. Government, DoD, Department of State, CISA, NOAA, NASA, USGS, the UK Ministry of Defence, the European Union, the United Nations, IAEA, SatNOGS, KiwiSDR, Web-888, `adsb.lol`, Digitraffic, CelesTrak, GDELT, TeleGeography, OpenFreeMap, ESRI, Panoramax, Wikimedia, or any other upstream provider. All trademarks belong to their respective owners and are used solely to identify public data sources.

---

## 6. License, Anti-Capture Governance, AI Transparency & Contributions

- **License (`PR-SCL v1.0`):** Copyright (c) 2026 Redeemed Intelligence Contributors. This software is licensed under the **Project Redemption Strong-Copyleft License (`PR-SCL v1.0`, Network-Copyleft, Anti-Capture Edition)** — see [`LICENSE`](LICENSE). `PR-SCL v1.0` grants broad strong-copyleft and network-copyleft freedom to all Authorized Licensees while permanently excluding companies and entities engaging in regulatory capture (and their Excluded Systems) under Section 1.
- **AI-Assisted Development Disclosure:** Substantial portions of `Redeemed Intelligence` were drafted and refactored with AI coding assistance alongside human architecture, direction, integration, and testing. Consistent with U.S. copyright law (including *Thaler v. Perlmutter* and U.S. Copyright Office guidance), copyright and license assertions apply only to copyrightable human-authored expression (including original code, edits, selection, coordination, and arrangement).
- **Contributor Attestation & DCO 1.1:** Any pull request must include a `Signed-off-by:` trailer certifying the [Developer Certificate of Origin 1.1](https://developercertificate.org/) under `PR-SCL v1.0`, use strictly public/lawful sources and compliant non-Excluded tools, and disclose substantive AI assistance.

---

## 7. Contact, Corrections & Rights-Holder Inquiries

If you operate a public SDR node, own an upstream data feed, or believe any source integration, attribution, or file in this repository requires correction or removal, please contact `netmaster296@gmail.com` or open an issue with specific details so we can review and address it promptly.

*This document states project policy, OSINT scope, and transparency notices only; it does not constitute legal advice.*

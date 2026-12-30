import React, { useEffect, useMemo, useState } from 'react';
import { ChevronDown, ChevronUp, Radio, Satellite, Sparkles, X } from 'lucide-react';
import { useIntelStore } from '../../store/useIntelStore';
import {
  classifyBandFromHz,
  formatFrequency,
  type DemodMode,
  type ItuBand,
} from '../../types/rf';

interface QuickAllocationPill {
  id: string;
  label: string;
  freqHz: number;
  mode: DemodMode;
  band: string;
  hint: string;
}

const QUICK_ALLOCATION_PILLS: readonly QuickAllocationPill[] = [
  { id: 'vlf-subs', label: 'VLF Subs', freqHz: 24_000, mode: 'cw', band: 'VLF', hint: '24.0 kHz NAA Cutler Naval VLF' },
  { id: 'mw', label: 'MW', freqHz: 1_000_000, mode: 'am', band: 'MF', hint: '1000 kHz Medium Wave AM Broadcast' },
  { id: '40m', label: '40m', freqHz: 7_150_000, mode: 'lsb', band: 'HF', hint: '7150 kHz 40m Amateur LSB' },
  { id: 'wwv-10m', label: 'WWV 10M', freqHz: 10_000_000, mode: 'am', band: 'HF', hint: '10.000 MHz NIST WWV/WWVH Time Standard' },
  { id: 'hf-aero', label: 'HF Aero', freqHz: 8_992_000, mode: 'usb', band: 'HF', hint: '8992 kHz HFGCS / Transoceanic Aero USB' },
  { id: 'jup-20m', label: 'Jupiter 20.1M', freqHz: 20_100_000, mode: 'am', band: 'HF', hint: '20.100 MHz Radio JOVE Jupiter Decametric Emissions (Io-A/B/C)' },
  { id: 'jup-40m', label: 'Jupiter 40M', freqHz: 40_000_000, mode: 'am', band: 'VHF', hint: '40.000 MHz Jupiter Upper Decametric Cyclotron Cutoff (Web-888 / Wideband)' },
  { id: '6m-50m', label: '6m 50.1M', freqHz: 50_110_000, mode: 'usb', band: 'VHF', hint: '50.110 MHz 6-Meter VHF-Low Amateur DX / Sporadic-E Calling USB' },
  { id: 'airband', label: 'Airband', freqHz: 121_500_000, mode: 'am', band: 'VHF', hint: '121.500 MHz Aviation Emergency AM' },
  { id: '2m-rep', label: '2m Repeaters', freqHz: 146_520_000, mode: 'nbfm', band: 'VHF', hint: '146.520 MHz 2m Amateur FM Calling/Repeaters' },
  { id: 'noaa-137', label: 'NOAA 137M', freqHz: 137_100_000, mode: 'nbfm', band: 'VHF', hint: '137.100 MHz NOAA Weather Satellite APT' },
  { id: '70cm', label: '70cm', freqHz: 446_000_000, mode: 'nbfm', band: 'UHF', hint: '446.000 MHz 70cm UHF Amateur FM' },
  { id: 'adsb-1090', label: 'ADS-B 1090M', freqHz: 1_090_000_000, mode: 'iq', band: 'UHF', hint: '1090 MHz Mode-S / ADS-B Aviation Transponder' },
  { id: 'gps-l1', label: 'GPS L1', freqHz: 1_575_420_000, mode: 'iq', band: 'UHF', hint: '1575.42 MHz GPS L1 C/A Navigation' },
  { id: 'qo100', label: 'QO-100 10.4G', freqHz: 10_489_750_000, mode: 'usb', band: 'SHF', hint: '10.48975 GHz Es\'hail-2 QO-100 Geostationary NB Transponder' },
];

// Structural skeleton while /api/rf/spectrum/bands loads (exact ITU decade definitions)
const ITU_BAND_SKELETON: ItuBand[] = [
  { code: 'ELF', name: 'Extremely Low', freq_min_hz: 3, freq_max_hz: 30, wavelength: '100Mm–10Mm', propagation: 'Earth-ionosphere waveguide', uses: ['Submarine comms'] },
  { code: 'SLF', name: 'Super Low', freq_min_hz: 30, freq_max_hz: 300, wavelength: '10Mm–1Mm', propagation: 'Deep seawater penetration', uses: ['Submarine ELF/SLF', 'AC Power'] },
  { code: 'ULF', name: 'Ultra Low', freq_min_hz: 300, freq_max_hz: 3_000, wavelength: '1Mm–100km', propagation: 'Through-earth', uses: ['Mine comms'] },
  { code: 'VLF', name: 'Very Low', freq_min_hz: 3_000, freq_max_hz: 30_000, wavelength: '100km–10km', propagation: 'Global waveguide', uses: ['Naval submarines', 'Alpha nav'] },
  { code: 'LF', name: 'Low Freq', freq_min_hz: 30_000, freq_max_hz: 300_000, wavelength: '10km–1km', propagation: 'Groundwave', uses: ['Time beacons (WWVB/DCF77)', 'NDB'] },
  { code: 'MF', name: 'Medium Freq', freq_min_hz: 300_000, freq_max_hz: 3_000_000, wavelength: '1km–100m', propagation: 'Groundwave + night skywave', uses: ['AM Broadcast', 'NAVTEX', '160m'] },
  { code: 'HF', name: 'High Freq', freq_min_hz: 3_000_000, freq_max_hz: 30_000_000, wavelength: '100m–10m', propagation: 'Ionospheric F2 skywave', uses: ['Shortwave', 'Utility', 'Aero', 'Amateur'] },
  { code: 'VHF', name: 'Very High', freq_min_hz: 30_000_000, freq_max_hz: 300_000_000, wavelength: '10m–1m', propagation: 'Line of sight', uses: ['FM', 'Airband', 'NOAA APT', '2m', 'Marine'] },
  { code: 'UHF', name: 'Ultra High', freq_min_hz: 300_000_000, freq_max_hz: 3_000_000_000, wavelength: '1m–10cm', propagation: 'Line of sight', uses: ['TETRA', '70cm', 'ADS-B', 'GPS', 'Satcom'] },
  { code: 'SHF', name: 'Super High', freq_min_hz: 3_000_000_000, freq_max_hz: 30_000_000_000, wavelength: '10cm–1cm', propagation: 'Directional LOS / Satellite', uses: ['Radar', 'QO-100', 'Starlink Ku'] },
  { code: 'EHF', name: 'Extremely High', freq_min_hz: 30_000_000_000, freq_max_hz: 300_000_000_000, wavelength: '1cm–1mm', propagation: 'Atmospheric absorption / LOS', uses: ['Starlink Ka', '60GHz', 'Auto Radar'] },
];

const DEFAULT_BAND_JUMP_HZ: Record<string, { hz: number; mode: DemodMode }> = {
  ELF: { hz: 7.83, mode: 'iq' },
  SLF: { hz: 82, mode: 'cw' },
  ULF: { hz: 1_000, mode: 'cw' },
  VLF: { hz: 24_000, mode: 'cw' },
  LF: { hz: 60_000, mode: 'cw' },
  MF: { hz: 1_000_000, mode: 'am' },
  HF: { hz: 10_000_000, mode: 'am' },
  VHF: { hz: 145_500_000, mode: 'nbfm' },
  UHF: { hz: 433_920_000, mode: 'nbfm' },
  SHF: { hz: 10_489_750_000, mode: 'usb' },
  EHF: { hz: 60_000_000_000, mode: 'iq' },
};

const LOG_MIN = Math.log10(3);
const LOG_MAX = Math.log10(300_000_000_000);
const LOG_SPAN = LOG_MAX - LOG_MIN; // 11.0

function freqToLogPct(hz: number): number {
  const clamped = Math.max(3, Math.min(300_000_000_000, hz));
  return ((Math.log10(clamped) - LOG_MIN) / LOG_SPAN) * 100;
}

function compactBoundLabel(hz: number): string {
  if (hz >= 1e9) return `${hz / 1e9}G`;
  if (hz >= 1e6) return `${hz / 1e6}M`;
  if (hz >= 1e3) return `${hz / 1e3}k`;
  return `${hz}Hz`;
}

export const FullSpectrumBar: React.FC = () => {
  const spectrumBands = useIntelStore((s) => s.spectrumBands);
  const refreshSpectrumBands = useIntelStore((s) => s.refreshSpectrumBands);
  const receivers = useIntelStore((s) => s.receivers);
  const satnogsTransmitters = useIntelStore((s) => s.satnogsTransmitters);
  const tunedFreqHz = useIntelStore((s) => s.tunedFreqHz);
  const bandFilter = useIntelStore((s) => s.bandFilter);
  const setBandFilter = useIntelStore((s) => s.setBandFilter);
  const smartTuneOrAutoHop = useIntelStore((s) => s.smartTuneOrAutoHop);
  const [expanded, setExpanded] = useState<boolean>(false);

  useEffect(() => {
    if (!spectrumBands) {
      refreshSpectrumBands();
    }
  }, [spectrumBands, refreshSpectrumBands]);

  const bands = useMemo<ItuBand[]>(() => {
    if (spectrumBands?.itu_bands && spectrumBands.itu_bands.length >= 11) {
      return spectrumBands.itu_bands;
    }
    return ITU_BAND_SKELETON;
  }, [spectrumBands]);

  // Compute live SDR + SatNOGS coverage per ITU band from live catalogs
  const bandCoverage = useMemo(() => {
    const map: Record<
      string,
      { streamable: number; online: number; satnogs: number }
    > = {};
    for (const b of bands) {
      map[b.code] = { streamable: 0, online: 0, satnogs: 0 };
    }
    for (const rx of receivers) {
      if (!rx.online) continue;
      for (const b of bands) {
        if (rx.freq_max_hz >= b.freq_min_hz && rx.freq_min_hz <= b.freq_max_hz) {
          map[b.code].online += 1;
          if (rx.streamable) {
            map[b.code].streamable += 1;
          }
        }
      }
    }
    for (const tx of satnogsTransmitters) {
      const f = tx.downlink_low ?? tx.uplink_low;
      if (!f) continue;
      const code = classifyBandFromHz(f);
      if (map[code]) {
        map[code].satnogs += 1;
      }
    }
    return map;
  }, [bands, receivers, satnogsTransmitters]);

  const activeBandCode = useMemo(() => classifyBandFromHz(tunedFreqHz), [tunedFreqHz]);
  const markerPct = useMemo(() => freqToLogPct(tunedFreqHz), [tunedFreqHz]);

  const handleBandClick = (band: ItuBand) => {
    const nextFilter = bandFilter === band.code ? null : band.code;
    setBandFilter(nextFilter);

    // Jump frequency into clicked band if current VFO is outside it (auto-hopping SDR if out-of-band)
    if (tunedFreqHz < band.freq_min_hz || tunedFreqHz > band.freq_max_hz) {
      const jump = DEFAULT_BAND_JUMP_HZ[band.code];
      if (jump) {
        smartTuneOrAutoHop(jump.hz, jump.mode, undefined, { reason: `${band.code} Band` });
      } else {
        smartTuneOrAutoHop(
          Math.round(Math.sqrt(band.freq_min_hz * band.freq_max_hz)),
          undefined,
          undefined,
          { reason: `${band.code} Band` },
        );
      }
    }
  };

  const handlePillClick = (pill: QuickAllocationPill) => {
    smartTuneOrAutoHop(pill.freqHz, pill.mode, undefined, { reason: pill.label });
    setBandFilter(pill.band);
  };

  return (
    <div className="shrink-0 border-b border-rule bg-paper select-none">
      {/* Row 1: Compact 3 Hz – 300 GHz Logarithmic ITU Band Strip (1-row default) */}
      <div className="flex items-center gap-1.5 px-2 py-0.5">
        <div className="flex items-center gap-1 shrink-0 pr-1 border-r border-rule">
          <span className="text-[10px] font-semibold tracking-wider uppercase text-gold font-mono-num">
            EM 3Hz–300GHz
          </span>
          {bandFilter && (
            <button
              type="button"
              onClick={() => setBandFilter(null)}
              title="Clear map band filter"
              className="inline-flex items-center gap-0.5 px-1 py-0.5 rounded text-[9px] font-mono-num bg-gold text-[var(--gold-fg)] hover:opacity-90"
            >
              {bandFilter}
              <X className="w-2.5 h-2.5" />
            </button>
          )}
        </div>

        {/* 11-decade interactive ITU strip with live frequency marker */}
        <div className="relative flex-1 min-w-0">
          <div className="grid grid-cols-11 gap-px bg-rule border border-rule rounded overflow-hidden">
            {bands.map((band) => {
              const cov = bandCoverage[band.code] ?? {
                streamable: 0,
                online: 0,
                satnogs: 0,
              };
              const isTunedBand = activeBandCode === band.code;
              const isFiltered = bandFilter === band.code;
              const hasLiveStream = cov.streamable > 0;
              const hasOnlineRx = cov.online > 0;
              const hasSatnogs = cov.satnogs > 0;

              const tooltip = [
                `${band.code} — ${band.name} (${compactBoundLabel(band.freq_min_hz)}–${compactBoundLabel(band.freq_max_hz)})`,
                band.propagation,
                hasLiveStream
                  ? `LIVE STREAMABLE: ${cov.streamable} KiwiSDRs (${cov.online} total online)`
                  : hasOnlineRx
                    ? `CATALOG SDRs: ${cov.online} online (external WebSDR/Phantom)`
                    : hasSatnogs
                      ? `SATNOGS / SYNTH: ${cov.satnogs} active orbital transmitters`
                      : 'CATALOG / SYNTHETIC TEST COVERAGE',
              ].join('\n');

              return (
                <button
                  key={band.code}
                  type="button"
                  title={tooltip}
                  onClick={() => handleBandClick(band)}
                  className={`relative flex items-center justify-center gap-1 py-0.5 px-0.5 text-center transition-colors ${
                    isFiltered
                      ? 'bg-paper-alt ring-1 ring-inset ring-gold'
                      : isTunedBand
                        ? 'bg-paper-alt'
                        : 'bg-desk hover:bg-paper-alt'
                  }`}
                >
                  {/* Top coverage indicator hairline */}
                  <span
                    className={`absolute top-0 left-0 right-0 h-[2px] ${
                      hasLiveStream
                        ? 'bg-forest'
                        : hasOnlineRx
                          ? 'bg-accent-alt'
                          : hasSatnogs
                            ? 'bg-[var(--satnogs,#a78bfa)]'
                            : 'bg-transparent'
                    }`}
                  />

                  <div className="flex items-center gap-0.5 leading-none mt-0.5">
                    {hasLiveStream && (
                      <span className="w-1.5 h-1.5 rounded-full bg-forest shrink-0" />
                    )}
                    <span
                      className={`text-[10px] font-bold font-mono-num tracking-tight ${
                        isFiltered || isTunedBand
                          ? 'text-gold'
                          : hasLiveStream
                            ? 'text-ink'
                            : 'text-muted'
                      }`}
                    >
                      {band.code}
                    </span>
                  </div>

                  <span className="hidden lg:inline text-[8px] leading-none text-muted font-mono-num mt-0.5">
                    {compactBoundLabel(band.freq_min_hz)}
                  </span>
                </button>
              );
            })}
          </div>

          {/* Live Tuned Frequency Caret Marker across entire 3 Hz – 300 GHz log scale */}
          <div
            className="pointer-events-none absolute top-0 bottom-0 z-10 flex flex-col items-center"
            style={{ left: `${markerPct}%`, transform: 'translateX(-50%)' }}
          >
            <div className="w-0 h-0 border-l-[4px] border-r-[4px] border-t-[5px] border-l-transparent border-r-transparent border-t-crimson" />
            <div className="w-[1.5px] flex-1 bg-crimson shadow-[0_0_6px_var(--crimson)]" />
          </div>
        </div>

        {/* Coverage Legend + Expand Sub-Allocations Toggle */}
        <div className="flex items-center gap-1.5 shrink-0 pl-1 border-l border-rule text-[9px] font-mono-num text-muted">
          <div className="hidden 2xl:flex items-center gap-2">
            <span className="inline-flex items-center gap-1 text-forest">
              <Radio className="w-2.5 h-2.5" />
              LIVE
            </span>
            <span className="inline-flex items-center gap-1 text-[var(--satnogs,#a78bfa)]">
              <Satellite className="w-2.5 h-2.5" />
              SAT
            </span>
            <span className="inline-flex items-center gap-1 text-gold">
              <Sparkles className="w-2.5 h-2.5" />
              {formatFrequency(tunedFreqHz, 2)}
            </span>
          </div>

          <button
            type="button"
            data-testid="expand-bands-btn"
            onClick={() => setExpanded((v) => !v)}
            className={`inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded border text-[9px] font-mono-num transition-colors ${
              expanded
                ? 'border-gold bg-gold text-[var(--gold-fg)] font-semibold'
                : 'border-rule bg-desk text-gc-slate hover:border-gold hover:text-gold'
            }`}
            title={
              expanded
                ? 'Collapse quick allocation pills to save vertical space'
                : 'Expand quick sub-allocation band pills (VLF Subs, MW, 40m, Airband, NOAA, ADS-B, QO-100...)'
            }
          >
            {expanded ? 'Hide Bands' : 'Expand Bands'}
            {expanded ? <ChevronUp className="w-2.5 h-2.5" /> : <ChevronDown className="w-2.5 h-2.5" />}
          </button>
        </div>
      </div>

      {/* Row 2 (Collapsible): Key Sub-Allocation Quick-Jump Pills */}
      {expanded && (
        <div
          data-testid="spectrum-alloc-pills"
          className="flex items-center gap-1 px-2 pb-1 pt-0.5 overflow-x-auto border-t border-rule/60"
        >
          <span className="text-[9px] uppercase tracking-wider text-muted font-mono-num shrink-0 mr-0.5">
            Alloc:
          </span>
          {QUICK_ALLOCATION_PILLS.map((pill) => {
            const isNear =
              Math.abs(tunedFreqHz - pill.freqHz) <= Math.max(5_000, pill.freqHz * 0.005);
            const cov = bandCoverage[pill.band];
            const isLiveBand = (cov?.streamable ?? 0) > 0;
            return (
              <button
                key={pill.id}
                type="button"
                title={pill.hint}
                onClick={() => handlePillClick(pill)}
                className={`shrink-0 inline-flex items-center gap-1 px-1.5 py-0.5 rounded border text-[10px] font-mono-num transition-colors ${
                  isNear
                    ? 'border-gold bg-gold text-[var(--gold-fg)] font-semibold'
                    : 'border-rule bg-desk text-ink-2 hover:border-gold hover:text-gold'
                }`}
              >
                <span
                  className={`w-1.5 h-1.5 rounded-full ${
                    isNear
                      ? 'bg-[var(--gold-fg)]'
                      : isLiveBand
                        ? 'bg-forest'
                        : 'bg-muted/60'
                  }`}
                />
                {pill.label}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
};

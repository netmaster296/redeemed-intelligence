import React, { useEffect, useState } from 'react';
import {
  CheckCircle2,
  KeyRound,
  PlusCircle,
  Radio,
  Upload,
  X,
  AlertCircle,
} from 'lucide-react';
import { api } from '../../api/client';
import { useIntelStore } from '../../store/useIntelStore';

type SettingsTab = 'credentials' | 'custom-sdr' | 'import-csv';

export const SettingsModal: React.FC = () => {
  const open = useIntelStore((s) => s.settingsOpen);
  const setOpen = useIntelStore((s) => s.setSettingsOpen);
  const refreshReceivers = useIntelStore((s) => s.refreshReceivers);
  const refreshRepeaters = useIntelStore((s) => s.refreshRepeaters);
  const flyToLocation = useIntelStore((s) => s.flyToLocation);

  const [tab, setTab] = useState<SettingsTab>('credentials');
  const [statusMsg, setStatusMsg] = useState<{ kind: 'ok' | 'err'; text: string } | null>(
    null,
  );
  const [busy, setBusy] = useState(false);

  // RepeaterBook, AISstream & ReliefWeb settings
  const [rbEmail, setRbEmail] = useState('');
  const [rbToken, setRbToken] = useState('');
  const [aisKey, setAisKey] = useState('');
  const [reliefwebApp, setReliefwebApp] = useState('');

  // Custom SDR form
  const [rxName, setRxName] = useState('');
  const [rxType, setRxType] = useState('kiwisdr');
  const [rxUrl, setRxUrl] = useState('');
  const [rxLat, setRxLat] = useState('40.7128');
  const [rxLon, setRxLon] = useState('-74.0060');
  const [rxGrid, setRxGrid] = useState('');
  const [rxLocation, setRxLocation] = useState('');
  const [rxAntenna, setRxAntenna] = useState('');
  const [rxHw, setRxHw] = useState('KiwiSDR');
  const [rxMinMhz, setRxMinMhz] = useState('0');
  const [rxMaxMhz, setRxMaxMhz] = useState('30');

  // CSV Upload
  const [csvFile, setCsvFile] = useState<File | null>(null);

  useEffect(() => {
    if (!open) return;
    setStatusMsg(null);
    api
      .getSettings()
      .then((settings) => {
        setRbEmail(settings.repeaterbook_email ?? '');
        setRbToken(settings.repeaterbook_token ?? '');
        setAisKey(settings.aisstream_api_key ?? '');
        setReliefwebApp(settings.reliefweb_appname ?? '');
      })
      .catch(() => {
        // leave blank on error
      });
  }, [open]);

  if (!open) return null;

  const handleSaveSettings = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setStatusMsg(null);
    try {
      await api.updateSettings({
        repeaterbook_email: rbEmail.trim(),
        repeaterbook_token: rbToken.trim(),
        aisstream_api_key: aisKey.trim(),
        reliefweb_appname: reliefwebApp.trim(),
      });
      setStatusMsg({ kind: 'ok', text: 'Settings saved to Redeemed Intelligence SQLite store.' });
    } catch (err) {
      setStatusMsg({
        kind: 'err',
        text: err instanceof Error ? err.message : 'Failed to save settings.',
      });
    } finally {
      setBusy(false);
    }
  };

  const handleTestRepeaterBook = async () => {
    setBusy(true);
    setStatusMsg(null);
    try {
      const res = await api.queryRepeaterBook({ country: 'United States', state: 'New York' });
      if (res.configured) {
        setStatusMsg({
          kind: 'ok',
          text: `RepeaterBook connected (${res.repeaters.length} entries returned).`,
        });
      } else {
        setStatusMsg({
          kind: 'err',
          text: res.message ?? 'RepeaterBook credentials are not configured yet.',
        });
      }
    } catch (err) {
      setStatusMsg({
        kind: 'err',
        text: err instanceof Error ? err.message : 'RepeaterBook check failed.',
      });
    } finally {
      setBusy(false);
    }
  };

  const handleAddCustomRx = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!rxName.trim() || !rxUrl.trim()) {
      setStatusMsg({ kind: 'err', text: 'Receiver name and URL are required.' });
      return;
    }
    const lat = parseFloat(rxLat);
    const lon = parseFloat(rxLon);
    const minHz = Math.max(0, Math.round(parseFloat(rxMinMhz || '0') * 1e6));
    const maxHz = Math.max(minHz + 1000, Math.round(parseFloat(rxMaxMhz || '30') * 1e6));
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) {
      setStatusMsg({ kind: 'err', text: 'Valid latitude and longitude are required.' });
      return;
    }
    setBusy(true);
    setStatusMsg(null);
    try {
      await api.addCustomReceiver({
        name: rxName.trim(),
        type: rxType,
        url: rxUrl.trim(),
        lat,
        lon,
        grid: rxGrid.trim() || undefined,
        location: rxLocation.trim() || undefined,
        antenna: rxAntenna.trim() || undefined,
        sdr_hw: rxHw.trim() || undefined,
        freq_min_hz: minHz,
        freq_max_hz: maxHz,
      });
      await refreshReceivers(false);
      flyToLocation(lat, lon, 6);
      setStatusMsg({
        kind: 'ok',
        text: `Custom SDR "${rxName.trim()}" added and plotted on the tactical map.`,
      });
      setRxName('');
      setRxUrl('');
    } catch (err) {
      setStatusMsg({
        kind: 'err',
        text: err instanceof Error ? err.message : 'Failed to add custom receiver.',
      });
    } finally {
      setBusy(false);
    }
  };

  const handleUploadCsv = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!csvFile) {
      setStatusMsg({ kind: 'err', text: 'Select a CHIRP or RepeaterBook CSV file first.' });
      return;
    }
    setBusy(true);
    setStatusMsg(null);
    try {
      const res = await api.importRepeatersCsv(csvFile);
      await refreshRepeaters();
      setStatusMsg({
        kind: 'ok',
        text: res.message ?? `Imported ${res.imported} repeaters into Redeemed Intelligence catalog.`,
      });
      setCsvFile(null);
    } catch (err) {
      setStatusMsg({
        kind: 'err',
        text: err instanceof Error ? err.message : 'CSV import failed.',
      });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm">
      <div
        className="flex w-full max-w-[620px] flex-col overflow-hidden rounded-md border shadow-panel"
        style={{ background: 'var(--paper)', borderColor: 'var(--rule)' }}
      >
        {/* Header */}
        <div
          className="flex items-center justify-between border-b px-4 py-3"
          style={{ background: 'var(--header-bg)', borderColor: 'var(--header-accent)' }}
        >
          <div>
            <h2
              className="text-[14px] font-bold tracking-wider"
              style={{ color: 'var(--header-accent)' }}
            >
              REDEEMED INTELLIGENCE // SYSTEM SETTINGS &amp; CUSTOM FEEDS
            </h2>
            <p className="text-[11px] text-muted">
              Configure API connectors, add private/local SDR nodes, or import CSV repeater lists
            </p>
          </div>
          <button
            type="button"
            onClick={() => setOpen(false)}
            className="rounded p-1 text-muted hover:bg-paper-alt hover:text-ink"
            aria-label="Close Settings"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Tabs */}
        <div
          className="flex border-b px-3 pt-2"
          style={{ background: 'var(--desk)', borderColor: 'var(--rule)' }}
        >
          {[
            { id: 'credentials' as const, label: 'RepeaterBook API', icon: <KeyRound className="h-3.5 w-3.5" /> },
            { id: 'custom-sdr' as const, label: 'Add Custom SDR', icon: <Radio className="h-3.5 w-3.5" /> },
            { id: 'import-csv' as const, label: 'Import Repeaters CSV', icon: <Upload className="h-3.5 w-3.5" /> },
          ].map((item) => {
            const active = tab === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => {
                  setTab(item.id);
                  setStatusMsg(null);
                }}
                className="flex items-center gap-1.5 border-b-2 px-3 py-2 text-[11.5px] font-semibold transition-colors"
                style={{
                  borderColor: active ? 'var(--gold)' : 'transparent',
                  color: active ? 'var(--gold)' : 'var(--muted)',
                }}
              >
                {item.icon}
                {item.label}
              </button>
            );
          })}
        </div>

        {/* Body */}
        <div className="max-h-[70vh] overflow-y-auto p-4">
          {statusMsg && (
            <div
              className="mb-3 flex items-center gap-2 rounded border px-3 py-2 text-[11.5px]"
              style={{
                background:
                  statusMsg.kind === 'ok' ? 'var(--forest-bg)' : 'var(--crimson-bg)',
                borderColor:
                  statusMsg.kind === 'ok' ? 'var(--forest)' : 'var(--crimson)',
                color: statusMsg.kind === 'ok' ? 'var(--forest)' : 'var(--crimson)',
              }}
            >
              {statusMsg.kind === 'ok' ? (
                <CheckCircle2 className="h-4 w-4 shrink-0" />
              ) : (
                <AlertCircle className="h-4 w-4 shrink-0" />
              )}
              <span>{statusMsg.text}</span>
            </div>
          )}

          {tab === 'credentials' && (
            <form onSubmit={handleSaveSettings} className="space-y-3">
              <p className="text-[11.5px] text-ink-2">
                RepeaterBook requires a free personal API token and contact email in the User-Agent header.
                Credentials are stored locally in <code className="font-mono-num text-gold">backend/redeemed_intelligence.db</code>.
              </p>

              <div className="space-y-1">
                <label className="block text-[11px] font-semibold uppercase tracking-wider text-muted">
                  RepeaterBook Contact Email
                </label>
                <input
                  type="email"
                  value={rbEmail}
                  onChange={(e) => setRbEmail(e.target.value)}
                  placeholder="operator@example.com"
                  className="w-full rounded border px-2.5 py-1.5 text-[12px] outline-none focus:border-gold"
                  style={{
                    background: 'var(--paper-alt)',
                    borderColor: 'var(--rule)',
                    color: 'var(--ink)',
                  }}
                />
              </div>

              <div className="space-y-1">
                <label className="block text-[11px] font-semibold uppercase tracking-wider text-muted">
                  RepeaterBook API Token
                </label>
                <input
                  type="password"
                  value={rbToken}
                  onChange={(e) => setRbToken(e.target.value)}
                  placeholder="Paste free RepeaterBook API token"
                  className="w-full rounded border px-2.5 py-1.5 text-[12px] font-mono-num outline-none focus:border-gold"
                  style={{
                    background: 'var(--paper-alt)',
                    borderColor: 'var(--rule)',
                    color: 'var(--ink)',
                  }}
                />
              </div>

              <div
                className="space-y-1 border-t pt-3"
                style={{ borderColor: 'var(--rule)' }}
              >
                <label className="block text-[11px] font-semibold uppercase tracking-wider text-muted">
                  AISstream.io API Key (Optional Global Maritime AIS)
                </label>
                <input
                  type="password"
                  value={aisKey}
                  onChange={(e) => setAisKey(e.target.value)}
                  placeholder="Optional free key from aisstream.io"
                  className="w-full rounded border px-2.5 py-1.5 text-[12px] font-mono-num outline-none focus:border-gold"
                  style={{
                    background: 'var(--paper-alt)',
                    borderColor: 'var(--rule)',
                    color: 'var(--ink)',
                  }}
                />
              </div>

              <div className="space-y-1">
                <label className="block text-[11px] font-semibold uppercase tracking-wider text-muted">
                  UN OCHA ReliefWeb Appname (Optional Crisis API v2)
                </label>
                <input
                  type="text"
                  value={reliefwebApp}
                  onChange={(e) => setReliefwebApp(e.target.value)}
                  placeholder="Optional approved ReliefWeb appname"
                  className="w-full rounded border px-2.5 py-1.5 text-[12px] font-mono-num outline-none focus:border-gold"
                  style={{
                    background: 'var(--paper-alt)',
                    borderColor: 'var(--rule)',
                    color: 'var(--ink)',
                  }}
                />
              </div>

              <div className="flex items-center justify-end gap-2 pt-2">
                <button
                  type="button"
                  disabled={busy}
                  onClick={handleTestRepeaterBook}
                  className="rounded border px-3 py-1.5 text-[11.5px] font-semibold text-ink-2 hover:border-gold hover:text-gold disabled:opacity-50"
                  style={{ borderColor: 'var(--rule)', background: 'var(--paper-alt)' }}
                >
                  Test Connection
                </button>
                <button
                  type="submit"
                  disabled={busy}
                  className="rounded px-3.5 py-1.5 text-[11.5px] font-bold transition-opacity hover:opacity-90 disabled:opacity-50"
                  style={{ background: 'var(--gold)', color: 'var(--gold-fg)' }}
                >
                  {busy ? 'Saving…' : 'Save Credentials'}
                </button>
              </div>
            </form>
          )}

          {tab === 'custom-sdr' && (
            <form onSubmit={handleAddCustomRx} className="space-y-3">
              <div className="grid grid-cols-2 gap-3">
                <div className="col-span-2 sm:col-span-1">
                  <label className="mb-1 block text-[10.5px] font-semibold uppercase tracking-wider text-muted">
                    Receiver Name *
                  </label>
                  <input
                    required
                    value={rxName}
                    onChange={(e) => setRxName(e.target.value)}
                    placeholder="My Rooftop KiwiSDR"
                    className="w-full rounded border px-2.5 py-1.5 text-[12px] outline-none focus:border-gold"
                    style={{
                      background: 'var(--paper-alt)',
                      borderColor: 'var(--rule)',
                      color: 'var(--ink)',
                    }}
                  />
                </div>
                <div className="col-span-2 sm:col-span-1">
                  <label className="mb-1 block text-[10.5px] font-semibold uppercase tracking-wider text-muted">
                    Receiver Type
                  </label>
                  <select
                    value={rxType}
                    onChange={(e) => setRxType(e.target.value)}
                    className="w-full rounded border px-2.5 py-1.5 text-[12px] outline-none focus:border-gold"
                    style={{
                      background: 'var(--paper-alt)',
                      borderColor: 'var(--rule)',
                      color: 'var(--ink)',
                    }}
                  >
                    <option value="kiwisdr">KiwiSDR (Live Streamable)</option>
                    <option value="web888">Web-888 (Wideband Live Streamable)</option>
                    <option value="phantomsdr">PhantomSDR</option>
                    <option value="websdr">WebSDR</option>
                    <option value="openwebrx">OpenWebRX</option>
                    <option value="custom">Custom SDR</option>
                  </select>
                </div>

                <div className="col-span-2">
                  <label className="mb-1 block text-[10.5px] font-semibold uppercase tracking-wider text-muted">
                    Receiver URL *
                  </label>
                  <input
                    required
                    value={rxUrl}
                    onChange={(e) => setRxUrl(e.target.value)}
                    placeholder="http://sdr.example.org:8073"
                    className="w-full rounded border px-2.5 py-1.5 text-[12px] font-mono-num outline-none focus:border-gold"
                    style={{
                      background: 'var(--paper-alt)',
                      borderColor: 'var(--rule)',
                      color: 'var(--ink)',
                    }}
                  />
                </div>

                <div>
                  <label className="mb-1 block text-[10.5px] font-semibold uppercase tracking-wider text-muted">
                    Latitude *
                  </label>
                  <input
                    required
                    value={rxLat}
                    onChange={(e) => setRxLat(e.target.value)}
                    className="w-full rounded border px-2.5 py-1.5 text-[12px] font-mono-num outline-none focus:border-gold"
                    style={{
                      background: 'var(--paper-alt)',
                      borderColor: 'var(--rule)',
                      color: 'var(--ink)',
                    }}
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[10.5px] font-semibold uppercase tracking-wider text-muted">
                    Longitude *
                  </label>
                  <input
                    required
                    value={rxLon}
                    onChange={(e) => setRxLon(e.target.value)}
                    className="w-full rounded border px-2.5 py-1.5 text-[12px] font-mono-num outline-none focus:border-gold"
                    style={{
                      background: 'var(--paper-alt)',
                      borderColor: 'var(--rule)',
                      color: 'var(--ink)',
                    }}
                  />
                </div>

                <div>
                  <label className="mb-1 block text-[10.5px] font-semibold uppercase tracking-wider text-muted">
                    Min Freq (MHz)
                  </label>
                  <input
                    value={rxMinMhz}
                    onChange={(e) => setRxMinMhz(e.target.value)}
                    className="w-full rounded border px-2.5 py-1.5 text-[12px] font-mono-num outline-none focus:border-gold"
                    style={{
                      background: 'var(--paper-alt)',
                      borderColor: 'var(--rule)',
                      color: 'var(--ink)',
                    }}
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[10.5px] font-semibold uppercase tracking-wider text-muted">
                    Max Freq (MHz)
                  </label>
                  <input
                    value={rxMaxMhz}
                    onChange={(e) => setRxMaxMhz(e.target.value)}
                    className="w-full rounded border px-2.5 py-1.5 text-[12px] font-mono-num outline-none focus:border-gold"
                    style={{
                      background: 'var(--paper-alt)',
                      borderColor: 'var(--rule)',
                      color: 'var(--ink)',
                    }}
                  />
                </div>

                <div>
                  <label className="mb-1 block text-[10.5px] font-semibold uppercase tracking-wider text-muted">
                    Location / City
                  </label>
                  <input
                    value={rxLocation}
                    onChange={(e) => setRxLocation(e.target.value)}
                    placeholder="New York, USA"
                    className="w-full rounded border px-2.5 py-1.5 text-[12px] outline-none focus:border-gold"
                    style={{
                      background: 'var(--paper-alt)',
                      borderColor: 'var(--rule)',
                      color: 'var(--ink)',
                    }}
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[10.5px] font-semibold uppercase tracking-wider text-muted">
                    Maidenhead Grid
                  </label>
                  <input
                    value={rxGrid}
                    onChange={(e) => setRxGrid(e.target.value)}
                    placeholder="FN20xr"
                    className="w-full rounded border px-2.5 py-1.5 text-[12px] font-mono-num outline-none focus:border-gold"
                    style={{
                      background: 'var(--paper-alt)',
                      borderColor: 'var(--rule)',
                      color: 'var(--ink)',
                    }}
                  />
                </div>

                <div>
                  <label className="mb-1 block text-[10.5px] font-semibold uppercase tracking-wider text-muted">
                    Antenna
                  </label>
                  <input
                    value={rxAntenna}
                    onChange={(e) => setRxAntenna(e.target.value)}
                    placeholder="Wellbrook ALA1530 Loop"
                    className="w-full rounded border px-2.5 py-1.5 text-[12px] outline-none focus:border-gold"
                    style={{
                      background: 'var(--paper-alt)',
                      borderColor: 'var(--rule)',
                      color: 'var(--ink)',
                    }}
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[10.5px] font-semibold uppercase tracking-wider text-muted">
                    SDR Hardware
                  </label>
                  <input
                    value={rxHw}
                    onChange={(e) => setRxHw(e.target.value)}
                    placeholder="KiwiSDR 2 / Airspy HF+"
                    className="w-full rounded border px-2.5 py-1.5 text-[12px] outline-none focus:border-gold"
                    style={{
                      background: 'var(--paper-alt)',
                      borderColor: 'var(--rule)',
                      color: 'var(--ink)',
                    }}
                  />
                </div>
              </div>

              <div className="flex justify-end pt-2">
                <button
                  type="submit"
                  disabled={busy}
                  className="inline-flex items-center gap-1.5 rounded px-3.5 py-1.5 text-[11.5px] font-bold transition-opacity hover:opacity-90 disabled:opacity-50"
                  style={{ background: 'var(--gold)', color: 'var(--gold-fg)' }}
                >
                  <PlusCircle className="h-3.5 w-3.5" />
                  {busy ? 'Adding…' : 'Register Custom SDR'}
                </button>
              </div>
            </form>
          )}

          {tab === 'import-csv' && (
            <form onSubmit={handleUploadCsv} className="space-y-3">
              <p className="text-[11.5px] text-ink-2">
                Upload a <strong>CHIRP</strong> or <strong>RepeaterBook CSV</strong> export. Imported repeaters
                and transmitters are persisted in SQLite and immediately plotted on the tactical map overlay.
              </p>

              <label
                className="flex cursor-pointer flex-col items-center justify-center gap-2 rounded-md border-2 border-dashed p-6 text-center transition-colors hover:border-gold"
                style={{
                  background: 'var(--paper-alt)',
                  borderColor: csvFile ? 'var(--gold)' : 'var(--rule)',
                }}
              >
                <Upload className="h-6 w-6 text-gold" />
                <div className="text-[12px] font-medium text-ink">
                  {csvFile ? csvFile.name : 'Click to choose a .csv repeater file'}
                </div>
                <div className="text-[10.5px] text-muted">
                  Supports standard Frequency, Offset, Tone, Callsign, Name, Lat/Lon columns
                </div>
                <input
                  type="file"
                  accept=".csv,text/csv"
                  className="hidden"
                  onChange={(e) => setCsvFile(e.target.files?.[0] ?? null)}
                />
              </label>

              <div className="flex justify-end pt-1">
                <button
                  type="submit"
                  disabled={busy || !csvFile}
                  className="inline-flex items-center gap-1.5 rounded px-3.5 py-1.5 text-[11.5px] font-bold transition-opacity hover:opacity-90 disabled:opacity-40"
                  style={{ background: 'var(--gold)', color: 'var(--gold-fg)' }}
                >
                  <Upload className="h-3.5 w-3.5" />
                  {busy ? 'Importing…' : 'Upload & Import CSV'}
                </button>
              </div>
            </form>
          )}
        </div>
      </div>
    </div>
  );
};

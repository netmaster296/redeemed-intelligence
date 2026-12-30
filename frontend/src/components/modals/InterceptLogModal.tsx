import React, { useMemo, useState } from 'react';
import {
  BookmarkPlus,
  Download,
  Radio,
  Search,
  Trash2,
  X,
} from 'lucide-react';
import { api } from '../../api/client';
import { useIntelStore } from '../../store/useIntelStore';
import { formatFrequency, type Bookmark, type DemodMode } from '../../types/rf';

export const InterceptLogModal: React.FC = () => {
  const open = useIntelStore((s) => s.interceptLogOpen);
  const setOpen = useIntelStore((s) => s.setInterceptLogOpen);
  const bookmarks = useIntelStore((s) => s.bookmarks);
  const receivers = useIntelStore((s) => s.receivers);
  const tunedFreqHz = useIntelStore((s) => s.tunedFreqHz);
  const demodMode = useIntelStore((s) => s.demodMode);
  const activeStreamReceiver = useIntelStore((s) => s.activeStreamReceiver);
  const smeterDbm = useIntelStore((s) => s.smeterDbm);
  const targetPin = useIntelStore((s) => s.targetPin);

  const addBookmark = useIntelStore((s) => s.addBookmark);
  const deleteBookmark = useIntelStore((s) => s.deleteBookmark);
  const setTunedFreq = useIntelStore((s) => s.setTunedFreq);
  const setDemodMode = useIntelStore((s) => s.setDemodMode);
  const tuneToReceiver = useIntelStore((s) => s.tuneToReceiver);
  const flyToLocation = useIntelStore((s) => s.flyToLocation);

  const [search, setSearch] = useState('');
  const [newTitle, setNewTitle] = useState('');
  const [newTags, setNewTags] = useState('');
  const [newNotes, setNewNotes] = useState('');
  const [adding, setAdding] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return bookmarks;
    return bookmarks.filter((b) => {
      const hay = [
        b.title,
        formatFrequency(b.freq_hz),
        b.mode,
        b.receiver_name ?? '',
        b.notes ?? '',
        ...(b.tags ?? []),
      ]
        .join(' ')
        .toLowerCase();
      return hay.includes(q);
    });
  }, [bookmarks, search]);

  if (!open) return null;

  const handleQuickSave = async (e: React.FormEvent) => {
    e.preventDefault();
    setAdding(true);
    setError(null);
    try {
      const tags = newTags
        .split(',')
        .map((t) => t.trim())
        .filter(Boolean);
      await addBookmark({
        title: newTitle.trim() || `Intercept ${formatFrequency(tunedFreqHz)}`,
        freq_hz: tunedFreqHz,
        mode: demodMode,
        receiver_id: activeStreamReceiver?.id ?? null,
        receiver_name: activeStreamReceiver?.name ?? null,
        lat: activeStreamReceiver?.lat ?? targetPin?.lat ?? null,
        lon: activeStreamReceiver?.lon ?? targetPin?.lon ?? null,
        smeter_dbm: smeterDbm,
        tags,
        notes: newNotes.trim() || null,
      });
      setNewTitle('');
      setNewTags('');
      setNewNotes('');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to save intercept.');
    } finally {
      setAdding(false);
    }
  };

  const handleRetune = (b: Bookmark) => {
    const validModes: DemodMode[] = ['am', 'usb', 'lsb', 'cw', 'nbfm', 'iq'];
    const mode = validModes.includes(b.mode as DemodMode)
      ? (b.mode as DemodMode)
      : 'am';
    const rx = b.receiver_id
      ? receivers.find((r) => r.id === b.receiver_id)
      : undefined;
    if (rx && rx.streamable) {
      tuneToReceiver(rx, b.freq_hz, mode);
    } else {
      setTunedFreq(b.freq_hz);
      setDemodMode(mode);
    }
    if (b.lat !== null && b.lat !== undefined && b.lon !== null && b.lon !== undefined) {
      flyToLocation(b.lat, b.lon, 6);
    }
    setOpen(false);
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm">
      <div
        className="flex max-h-[85vh] w-full max-w-[820px] flex-col overflow-hidden rounded-md border shadow-panel"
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
              REDEEMED INTELLIGENCE // RF INTERCEPT LOG ({bookmarks.length})
            </h2>
            <p className="text-[11px] text-muted">
              Saved SIGINT bookmarks, signal notes, receiver metadata &amp; JSON/CSV intelligence export
            </p>
          </div>
          <div className="flex items-center gap-2">
            <a
              href={api.getBookmarksExportUrl('json')}
              download="redeemed-intelligence-intercepts.json"
              className="inline-flex items-center gap-1 rounded border px-2.5 py-1 text-[11px] font-semibold text-ink-2 hover:border-gold hover:text-gold"
              style={{ borderColor: 'var(--rule)', background: 'var(--paper)' }}
            >
              <Download className="h-3 w-3" />
              JSON
            </a>
            <a
              href={api.getBookmarksExportUrl('csv')}
              download="redeemed-intelligence-intercepts.csv"
              className="inline-flex items-center gap-1 rounded border px-2.5 py-1 text-[11px] font-semibold text-ink-2 hover:border-gold hover:text-gold"
              style={{ borderColor: 'var(--rule)', background: 'var(--paper)' }}
            >
              <Download className="h-3 w-3" />
              CSV
            </a>
            <button
              type="button"
              onClick={() => setOpen(false)}
              className="rounded p-1 text-muted hover:bg-paper-alt hover:text-ink"
              aria-label="Close Intercept Log"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        {/* Quick Log Current VFO */}
        <form
          onSubmit={handleQuickSave}
          className="grid grid-cols-12 gap-2 border-b px-4 py-3"
          style={{ background: 'var(--desk)', borderColor: 'var(--rule)' }}
        >
          <div className="col-span-12 sm:col-span-4">
            <input
              value={newTitle}
              onChange={(e) => setNewTitle(e.target.value)}
              placeholder={`Title (default: ${formatFrequency(tunedFreqHz)})`}
              className="w-full rounded border px-2.5 py-1.5 text-[11.5px] outline-none focus:border-gold"
              style={{
                background: 'var(--paper-alt)',
                borderColor: 'var(--rule)',
                color: 'var(--ink)',
              }}
            />
          </div>
          <div className="col-span-6 sm:col-span-3">
            <input
              value={newTags}
              onChange={(e) => setNewTags(e.target.value)}
              placeholder="Tags (comma-sep)"
              className="w-full rounded border px-2.5 py-1.5 text-[11.5px] outline-none focus:border-gold"
              style={{
                background: 'var(--paper-alt)',
                borderColor: 'var(--rule)',
                color: 'var(--ink)',
              }}
            />
          </div>
          <div className="col-span-6 sm:col-span-3">
            <input
              value={newNotes}
              onChange={(e) => setNewNotes(e.target.value)}
              placeholder="Analyst notes..."
              className="w-full rounded border px-2.5 py-1.5 text-[11.5px] outline-none focus:border-gold"
              style={{
                background: 'var(--paper-alt)',
                borderColor: 'var(--rule)',
                color: 'var(--ink)',
              }}
            />
          </div>
          <div className="col-span-12 sm:col-span-2">
            <button
              type="submit"
              disabled={adding}
              className="flex w-full items-center justify-center gap-1 rounded py-1.5 text-[11.5px] font-bold transition-opacity hover:opacity-90 disabled:opacity-50"
              style={{ background: 'var(--gold)', color: 'var(--gold-fg)' }}
            >
              <BookmarkPlus className="h-3.5 w-3.5" />
              Log VFO
            </button>
          </div>
          {error && (
            <div className="col-span-12 text-[11px] text-crimson">{error}</div>
          )}
        </form>

        {/* Search Bar */}
        <div
          className="flex items-center gap-2 border-b px-4 py-2"
          style={{ borderColor: 'var(--rule)' }}
        >
          <Search className="h-3.5 w-3.5 text-muted" />
          <input
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Filter intercepts by frequency, station, tag, receiver, or notes..."
            className="w-full bg-transparent text-[12px] text-ink outline-none placeholder:text-muted"
          />
          <span className="shrink-0 text-[10.5px] text-muted font-mono-num">
            {filtered.length}/{bookmarks.length}
          </span>
        </div>

        {/* Table / List */}
        <div className="flex-1 overflow-y-auto p-3">
          {filtered.length === 0 ? (
            <div className="py-12 text-center text-[12px] text-muted">
              {bookmarks.length === 0
                ? 'No intercepts logged yet. Click "Log VFO" above or bookmark signals from the Spectrum Analyzer.'
                : 'No intercepts match your search query.'}
            </div>
          ) : (
            <div className="space-y-2">
              {filtered.map((b) => (
                <div
                  key={String(b.id)}
                  className="flex flex-wrap items-center justify-between gap-3 rounded border px-3 py-2.5 transition-colors hover:border-gold"
                  style={{
                    background: 'var(--paper-alt)',
                    borderColor: 'var(--rule)',
                  }}
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-[12.5px] font-bold text-gold font-mono-num">
                        {formatFrequency(b.freq_hz)}
                      </span>
                      <span
                        className="rounded px-1.5 py-0.5 text-[10px] font-bold uppercase font-mono-num"
                        style={{
                          background: 'var(--desk)',
                          color: 'var(--ink-2)',
                        }}
                      >
                        {b.mode}
                      </span>
                      {b.smeter_dbm !== null && b.smeter_dbm !== undefined && (
                        <span className="text-[10.5px] text-forest font-mono-num">
                          {b.smeter_dbm.toFixed(1)} dBm
                        </span>
                      )}
                      <span className="truncate text-[12px] font-semibold text-ink">
                        {b.title}
                      </span>
                    </div>

                    <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-[10.5px] text-muted">
                      <span className="font-mono-num">
                        {new Date(b.created_at).toISOString().replace('T', ' ').slice(0, 19)} UTC
                      </span>
                      {b.receiver_name && <span>RX: {b.receiver_name}</span>}
                      {b.notes && <span className="text-ink-2">— {b.notes}</span>}
                    </div>

                    {b.tags && b.tags.length > 0 && (
                      <div className="mt-1.5 flex flex-wrap gap-1">
                        {b.tags.map((tag) => (
                          <span
                            key={tag}
                            className="rounded border px-1.5 py-0.2 text-[9.5px] font-mono-num text-gc-slate"
                            style={{ borderColor: 'var(--rule)', background: 'var(--desk)' }}
                          >
                            #{tag}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>

                  <div className="flex shrink-0 items-center gap-1.5">
                    <button
                      type="button"
                      onClick={() => handleRetune(b)}
                      className="inline-flex items-center gap-1 rounded px-2.5 py-1 text-[11px] font-bold transition-opacity hover:opacity-90"
                      style={{ background: 'var(--gold)', color: 'var(--gold-fg)' }}
                    >
                      <Radio className="h-3 w-3" />
                      Retune
                    </button>
                    <button
                      type="button"
                      onClick={() => void deleteBookmark(b.id)}
                      className="rounded border p-1.5 text-muted transition-colors hover:border-crimson hover:text-crimson"
                      style={{ borderColor: 'var(--rule)', background: 'var(--desk)' }}
                      title="Delete Intercept"
                      aria-label="Delete Intercept"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
};

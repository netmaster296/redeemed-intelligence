import React from 'react';
import {
  Bookmark,
  FileText,
  Flame,
  Network,
  Plane,
  Radio,
  RefreshCw,
  Satellite,
  Settings,
  Ship,
} from 'lucide-react';
import { useIntelStore } from '../../store/useIntelStore';
import type { DomainId } from '../../types/rf';

interface DomainItem {
  id: DomainId;
  label: string;
  shortLabel: string;
  icon: React.ReactNode;
}

const DOMAINS: DomainItem[] = [
  {
    id: 'rf',
    label: 'RF Spectrum & SIGINT',
    shortLabel: 'RF',
    icon: <Radio className="h-[18px] w-[18px]" />,
  },
  {
    id: 'aviation',
    label: 'Aviation / ADS-B',
    shortLabel: 'AIR',
    icon: <Plane className="h-[18px] w-[18px]" />,
  },
  {
    id: 'maritime',
    label: 'Maritime / AIS',
    shortLabel: 'SEA',
    icon: <Ship className="h-[18px] w-[18px]" />,
  },
  {
    id: 'satellites',
    label: 'Satellites / Orbital',
    shortLabel: 'SAT',
    icon: <Satellite className="h-[18px] w-[18px]" />,
  },
  {
    id: 'events',
    label: 'Conflict & Thermal Events',
    shortLabel: 'EVT',
    icon: <Flame className="h-[18px] w-[18px]" />,
  },
  {
    id: 'cyber',
    label: 'Subsea Cables & Infra',
    shortLabel: 'CYB',
    icon: <Network className="h-[18px] w-[18px]" />,
  },
  {
    id: 'intel',
    label: 'Public Intelligence Releases',
    shortLabel: 'INT',
    icon: <FileText className="h-[18px] w-[18px]" />,
  },
];

export const DomainRail: React.FC = () => {
  const activeDomain = useIntelStore((s) => s.activeDomain);
  const setActiveDomain = useIntelStore((s) => s.setActiveDomain);
  const health = useIntelStore((s) => s.health);
  const bookmarksCount = useIntelStore((s) => s.bookmarks.length);
  const receiversLoading = useIntelStore((s) => s.receiversLoading);
  const refreshReceivers = useIntelStore((s) => s.refreshReceivers);
  const setInterceptLogOpen = useIntelStore((s) => s.setInterceptLogOpen);
  const setSettingsOpen = useIntelStore((s) => s.setSettingsOpen);

  const isDomainLive = (id: DomainId): boolean => {
    if (id === 'rf') return true;
    if (id === 'intel') return Boolean(health?.routers?.intel_http);
    return Boolean(health?.routers?.osint_http);
  };

  return (
    <aside
      className="z-30 flex w-[52px] shrink-0 flex-col items-center justify-between border-r py-2"
      style={{
        background: 'var(--paper)',
        borderColor: 'var(--rule)',
      }}
      aria-label="OSINT Domain Navigation"
    >
      {/* Top Domain Modules */}
      <div className="flex w-full flex-col items-center gap-1">
        {DOMAINS.map((domain) => {
          const isSelected = activeDomain === domain.id;
          const live = isDomainLive(domain.id);
          const tooltip = `${domain.label} (${live ? 'LIVE' : 'READY'})`;
          return (
            <button
              key={domain.id}
              type="button"
              onClick={() => setActiveDomain(domain.id)}
              title={tooltip}
              aria-label={tooltip}
              className="group relative flex h-[42px] w-full flex-col items-center justify-center gap-0.5 transition-colors"
              style={{
                background: isSelected ? 'var(--paper-alt)' : 'transparent',
                color: isSelected
                  ? 'var(--gold)'
                  : live
                    ? 'var(--ink-2)'
                    : 'var(--muted)',
              }}
            >
              {isSelected && (
                <span
                  className="absolute bottom-1.5 left-0 top-1.5 w-[3px] rounded-r"
                  style={{ background: 'var(--gold)' }}
                />
              )}

              {live && (
                <span
                  className="absolute right-1.5 top-1.5 h-1.5 w-1.5 rounded-full"
                  style={{ background: 'var(--forest)' }}
                />
              )}

              {domain.icon}
              <span className="text-[8.5px] font-semibold tracking-wider font-mono-num">
                {domain.shortLabel}
              </span>

              <span
                className="pointer-events-none absolute left-[56px] z-50 hidden whitespace-nowrap rounded border px-2 py-1 text-[11px] font-medium shadow-panel group-hover:block"
                style={{
                  background: 'var(--header-bg)',
                  borderColor: 'var(--rule)',
                  color: 'var(--header-fg)',
                }}
              >
                {tooltip}
              </span>
            </button>
          );
        })}
      </div>

      {/* Bottom Utility Actions */}
      <div
        className="flex w-full flex-col items-center gap-1 border-t pt-2"
        style={{ borderColor: 'var(--rule)' }}
      >
        <button
          type="button"
          onClick={() => void refreshReceivers(true)}
          disabled={receiversLoading}
          title="Force Refresh Global SDR Feeds"
          aria-label="Force Refresh Global SDR Feeds"
          className="group relative flex h-[38px] w-full items-center justify-center text-muted transition-colors hover:text-gold disabled:opacity-50"
        >
          <RefreshCw
            className={`h-[17px] w-[17px] ${receiversLoading ? 'animate-spin text-gold' : ''}`}
          />
          <span
            className="pointer-events-none absolute left-[56px] z-50 hidden whitespace-nowrap rounded border px-2 py-1 text-[11px] font-medium shadow-panel group-hover:block"
            style={{
              background: 'var(--header-bg)',
              borderColor: 'var(--rule)',
              color: 'var(--header-fg)',
            }}
          >
            Refresh Global SDR Feeds
          </span>
        </button>

        <button
          type="button"
          onClick={() => setInterceptLogOpen(true)}
          title="Intercept Log & Bookmarks"
          aria-label="Intercept Log"
          className="group relative flex h-[38px] w-full items-center justify-center text-ink-2 transition-colors hover:text-gold"
        >
          <Bookmark className="h-[17px] w-[17px]" />
          {bookmarksCount > 0 && (
            <span
              className="absolute right-1.5 top-1 rounded-full px-1 text-[9px] font-bold leading-tight font-mono-num"
              style={{
                background: 'var(--gold)',
                color: 'var(--gold-fg)',
              }}
            >
              {bookmarksCount > 99 ? '99+' : bookmarksCount}
            </span>
          )}
          <span
            className="pointer-events-none absolute left-[56px] z-50 hidden whitespace-nowrap rounded border px-2 py-1 text-[11px] font-medium shadow-panel group-hover:block"
            style={{
              background: 'var(--header-bg)',
              borderColor: 'var(--rule)',
              color: 'var(--header-fg)',
            }}
          >
            Intercept Log ({bookmarksCount})
          </span>
        </button>

        <button
          type="button"
          onClick={() => setSettingsOpen(true)}
          title="System Settings & Custom Feeds"
          aria-label="Settings"
          className="group relative flex h-[38px] w-full items-center justify-center text-ink-2 transition-colors hover:text-gold"
        >
          <Settings className="h-[17px] w-[17px]" />
          <span
            className="pointer-events-none absolute left-[56px] z-50 hidden whitespace-nowrap rounded border px-2 py-1 text-[11px] font-medium shadow-panel group-hover:block"
            style={{
              background: 'var(--header-bg)',
              borderColor: 'var(--rule)',
              color: 'var(--header-fg)',
            }}
          >
            Settings &amp; Feeds
          </span>
        </button>
      </div>
    </aside>
  );
};

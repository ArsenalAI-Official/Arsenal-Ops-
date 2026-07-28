import {
  CalendarClock,
  CheckCircle2,
  AlertTriangle,
  KeyRound,
  RefreshCw,
  Plug,
  PlugZap,
} from 'lucide-react';
import { useState } from 'react';
import type { CalendarStatusResponse } from '@/client';
import { Button } from '@/components/ui/button';
import type { WorkforceIntegrationSafe } from '../types';

interface IntegrationsTabProps {
  loading: boolean;
  connected: boolean;
  integration: WorkforceIntegrationSafe | null;
  isConnecting: boolean;
  isDisconnecting: boolean;
  isSyncing: boolean;
  isRefreshingClients: boolean;
  onConnect: () => void;
  onDisconnect: () => void;
  onSync: () => void;
  onRefreshClients: () => void;
  // QuickBooks Time token (Workforce visibility) — lives on the same
  // integration row, so it renders inside the QuickBooks card.
  isSavingQbTimeToken: boolean;
  isRemovingQbTimeToken: boolean;
  onSaveQbTimeToken: (token: string) => void;
  onRemoveQbTimeToken: () => void;
  // Google Calendar card — service-account integration (no connect flow).
  calendarLoading: boolean;
  calendarStatus: CalendarStatusResponse | null;
  isCalendarSyncing: boolean;
  onCalendarSync: () => void;
}

// Display timestamps in US Eastern time — the Arsenal team operates
// against an EST schedule (HR/finance live in NYC), so showing EST/EDT
// here rather than the viewer's local TZ matches the rest of the
// reporting surface. `timeZoneName: 'short'` appends "EST"/"EDT" so the
// daylight-savings flip is unambiguous to the reader.
const ISO_DATE_FMT: Intl.DateTimeFormatOptions = {
  year: 'numeric',
  month: 'short',
  day: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
  timeZone: 'America/New_York',
  timeZoneName: 'short',
};

function formatTimestamp(iso: string | null | undefined): string {
  if (!iso) return '—';
  try {
    return new Date(iso).toLocaleString('en-US', ISO_DATE_FMT);
  } catch {
    return iso;
  }
}

// Visual treatment per `last_sync_status`. The Workforce sync uses these
// strings literally so we don't add a mapping layer; instead we match
// here and fall through to a generic look for anything we don't know
// about (forward-compat with new states added server-side).
function statusBadge(status: string | null): {
  label: string;
  className: string;
  icon: typeof CheckCircle2;
} {
  switch (status) {
    case 'ok':
      return {
        label: 'Healthy',
        className: 'bg-emerald-500/10 text-emerald-400 border-emerald-500/20',
        icon: CheckCircle2,
      };
    case 'partial':
      return {
        label: 'Partial',
        className: 'bg-amber-500/10 text-amber-400 border-amber-500/20',
        icon: AlertTriangle,
      };
    case 'no_eligible':
      return {
        label: 'No entries',
        className: 'bg-[rgba(255,255,255,0.04)] text-[#737373] border-[rgba(255,255,255,0.08)]',
        icon: CheckCircle2,
      };
    case 'locked':
      return {
        label: 'In progress',
        className: 'bg-sky-500/10 text-sky-400 border-sky-500/20',
        icon: RefreshCw,
      };
    case 'error':
      return {
        label: 'Error',
        className: 'bg-red-500/10 text-red-400 border-red-500/20',
        icon: AlertTriangle,
      };
    case null:
    case undefined:
      return {
        label: 'Not yet run',
        className: 'bg-[rgba(255,255,255,0.04)] text-[#737373] border-[rgba(255,255,255,0.08)]',
        icon: RefreshCw,
      };
    default:
      return {
        label: status,
        className: 'bg-[rgba(255,255,255,0.04)] text-[#737373] border-[rgba(255,255,255,0.08)]',
        icon: AlertTriangle,
      };
  }
}

const IntegrationsTab: React.FC<IntegrationsTabProps> = ({
  loading,
  connected,
  integration,
  isConnecting,
  isDisconnecting,
  isSyncing,
  isRefreshingClients,
  onConnect,
  onDisconnect,
  onSync,
  onRefreshClients,
  isSavingQbTimeToken,
  isRemovingQbTimeToken,
  onSaveQbTimeToken,
  onRemoveQbTimeToken,
  calendarLoading,
  calendarStatus,
  isCalendarSyncing,
  onCalendarSync,
}) => {
  if (loading) {
    return <div className="text-sm text-[#737373]">Loading integration status…</div>;
  }

  return (
    <div className="space-y-6">
      <div>
        <h2 className="text-lg font-semibold text-white">Integrations</h2>
        <p className="mt-1 text-sm text-[#737373]">
          Connect external services. Each integration's connection state and credentials are managed
          here for the whole org, not per-user.
        </p>
      </div>

      {/* ─── QuickBooks / Workforce card ───────────────────────────── */}
      <div className="bg-[#0d0d0d] border border-[rgba(255,255,255,0.05)] rounded-xl overflow-hidden">
        <div className="px-5 py-4 border-b border-[rgba(255,255,255,0.05)] flex items-start justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="h-10 w-10 rounded-lg bg-[rgba(46,191,140,0.1)] border border-[rgba(46,191,140,0.2)] flex items-center justify-center">
              {connected ? (
                <PlugZap className="w-5 h-5 text-emerald-400" />
              ) : (
                <Plug className="w-5 h-5 text-[#737373]" />
              )}
            </div>
            <div>
              <h3 className="text-sm font-semibold text-white">QuickBooks</h3>
              <p className="text-xs text-[#737373] mt-0.5">
                Sync logged hours to QuickBooks under each project's tagged client.
              </p>
            </div>
          </div>
          <ConnectionPill connected={connected} />
        </div>

        <div className="px-5 py-4 space-y-4">
          {connected && integration ? (
            <>
              <DetailGrid integration={integration} />

              <div className="flex items-center gap-2 pt-2 flex-wrap">
                <Button
                  onClick={onSync}
                  disabled={isSyncing}
                  className="bg-[#E0B954] hover:bg-[#E0B954]/90 text-black"
                  title="Push Mon–Fri hours that devs haven't submitted yet via Review & Submit. Use only as a fallback."
                >
                  <RefreshCw className={`w-4 h-4 mr-2 ${isSyncing ? 'animate-spin' : ''}`} />
                  {isSyncing ? 'Syncing…' : 'Force-Sync Unsubmitted Hours'}
                </Button>
                <Button
                  variant="ghost"
                  onClick={onRefreshClients}
                  disabled={isRefreshingClients}
                  className="text-[#737373] hover:text-black"
                  title="Pull the latest QuickBooks customer list into the project picker"
                >
                  <RefreshCw
                    className={`w-4 h-4 mr-2 ${isRefreshingClients ? 'animate-spin' : ''}`}
                  />
                  {isRefreshingClients ? 'Refreshing…' : 'Refresh clients'}
                </Button>
                <Button
                  variant="ghost"
                  onClick={onDisconnect}
                  disabled={isDisconnecting}
                  className="text-[#737373] hover:text-red-400"
                >
                  Disconnect
                </Button>
              </div>

              <QbTimeSection
                integration={integration}
                isSaving={isSavingQbTimeToken}
                isRemoving={isRemovingQbTimeToken}
                onSave={onSaveQbTimeToken}
                onRemove={onRemoveQbTimeToken}
              />
            </>
          ) : (
            <>
              <p className="text-sm text-[#737373]">
                Not connected. Connecting opens an Intuit consent page in this window — your admin
                needs to sign in to QuickBooks and approve Arsenal Ops' access. Tokens are stored
                encrypted on the server.
              </p>
              <Button
                onClick={onConnect}
                disabled={isConnecting}
                className="bg-[#E0B954] hover:bg-[#E0B954]/90 text-black"
              >
                {isConnecting ? 'Redirecting…' : 'Connect QuickBooks'}
              </Button>
            </>
          )}
        </div>
      </div>

      {/* ─── Google Calendar card ──────────────────────────────────── */}
      <GoogleCalendarCard
        loading={calendarLoading}
        status={calendarStatus}
        isSyncing={isCalendarSyncing}
        onSync={onCalendarSync}
      />
    </div>
  );
};

interface GoogleCalendarCardProps {
  loading: boolean;
  status: CalendarStatusResponse | null;
  isSyncing: boolean;
  onSync: () => void;
}

// Google Calendar is a domain-wide-delegation service account (configured once
// via server env), so this card has NO connect/disconnect — just a configured
// state, a health snapshot, and a manual "Sync now" that runs in the background
// and emails the clicker the result.
function GoogleCalendarCard({ loading, status, isSyncing, onSync }: GoogleCalendarCardProps) {
  const configured = status?.configured ?? false;
  // Disable the button while our own request is in flight OR a sync is already
  // running (a prior click, or the weekly ride-along mid-run).
  const syncInProgress = status?.sync_in_progress ?? false;
  const weekLabel =
    status?.window_start && status?.window_end
      ? `${status.window_start} → ${status.window_end}`
      : '—';

  return (
    <div className="bg-[#0d0d0d] border border-[rgba(255,255,255,0.05)] rounded-xl overflow-hidden">
      <div className="px-5 py-4 border-b border-[rgba(255,255,255,0.05)] flex items-start justify-between gap-4">
        <div className="flex items-center gap-3">
          <div className="h-10 w-10 rounded-lg bg-[rgba(96,165,250,0.1)] border border-[rgba(96,165,250,0.2)] flex items-center justify-center">
            <CalendarClock className="w-5 h-5 text-sky-400" />
          </div>
          <div>
            <h3 className="text-sm font-semibold text-white">Google Calendar</h3>
            <p className="text-xs text-[#737373] mt-0.5">
              Pull each developer's meetings into their weekly capacity.
            </p>
          </div>
        </div>
        {!loading && <ConfiguredPill configured={configured} />}
      </div>

      <div className="px-5 py-4 space-y-4">
        {loading ? (
          <div className="text-sm text-[#737373]">Loading calendar status…</div>
        ) : configured ? (
          <>
            <div className="grid grid-cols-1 md:grid-cols-3 gap-3 text-xs">
              <Field label="Developers" value={String(status?.developer_count ?? 0)} />
              <Field label="Meetings this week" value={String(status?.event_count ?? 0)} />
              <Field label="Week (Sat–Fri, UTC)" value={weekLabel} />
            </div>
            <div className="flex items-center gap-3 pt-2 flex-wrap">
              <Button
                onClick={onSync}
                disabled={isSyncing || syncInProgress}
                className="bg-[#E0B954] hover:bg-[#E0B954]/90 text-black"
                title="Sync every developer's current-week meetings now. Runs in the background; you'll get an email with the results."
              >
                <RefreshCw className={`w-4 h-4 mr-2 ${isSyncing ? 'animate-spin' : ''}`} />
                {isSyncing ? 'Starting…' : syncInProgress ? 'Sync running…' : 'Sync now'}
              </Button>
              <span className="text-[11px] text-[#737373]">
                Runs in the background — you'll get an email with the results when it finishes.
              </span>
            </div>
          </>
        ) : (
          <p className="text-sm text-[#737373]">
            Not configured. Set{' '}
            <code className="text-[#a3a3a3] bg-[rgba(255,255,255,0.05)] rounded px-1 py-0.5">
              GOOGLE_CALENDAR_SA_JSON
            </code>{' '}
            (or{' '}
            <code className="text-[#a3a3a3] bg-[rgba(255,255,255,0.05)] rounded px-1 py-0.5">
              GOOGLE_CALENDAR_SA_FILE
            </code>
            ) on the server — a Google Workspace domain-wide-delegation service account. There's no
            per-user connect step.
          </p>
        )}
      </div>
    </div>
  );
}

interface QbTimeSectionProps {
  integration: WorkforceIntegrationSafe;
  isSaving: boolean;
  isRemoving: boolean;
  onSave: (token: string) => void;
  onRemove: () => void;
}

// QuickBooks Time token — the Workforce-visibility upgrade. When a token
// is configured the sync writes timesheets to QuickBooks Time (visible to
// employees in the Workforce portal) INSTEAD of QBO time tracking; QB
// Time exports approved time into QBO on its own. The token is
// write-only: we can paste a new one or remove it, never read it back.
function QbTimeSection({
  integration,
  isSaving,
  isRemoving,
  onSave,
  onRemove,
}: QbTimeSectionProps) {
  const [token, setToken] = useState('');
  const configured = integration.qbtime_configured;

  const handleSave = () => {
    const trimmed = token.trim();
    if (!trimmed) return;
    onSave(trimmed);
    setToken('');
  };

  return (
    <div className="mt-2 pt-4 border-t border-[rgba(255,255,255,0.05)] space-y-3">
      <div className="flex items-center justify-between gap-4">
        <div className="flex items-center gap-2">
          <KeyRound className="w-4 h-4 text-[#737373]" />
          <div>
            <div className="text-sm font-medium text-white">
              QuickBooks Time — Workforce visibility
            </div>
            <p className="text-xs text-[#737373] mt-0.5">
              With a QuickBooks Time API token, hours sync as timesheets employees can see in the
              Workforce portal (instead of QuickBooks Online time tracking).
            </p>
          </div>
        </div>
        <ConfiguredPill configured={configured} />
      </div>

      {configured ? (
        <div className="flex items-center justify-between gap-4 flex-wrap">
          <div className="text-xs text-[#a3a3a3]">
            Acting as <span className="text-white">{integration.qbtime_account_label ?? '—'}</span>
            {' · '}configured {formatTimestamp(integration.qbtime_connected_at)}
          </div>
          <Button
            variant="ghost"
            onClick={onRemove}
            disabled={isRemoving}
            className="text-[#737373] hover:text-red-400"
          >
            {isRemoving ? 'Removing…' : 'Remove token'}
          </Button>
        </div>
      ) : (
        <div className="space-y-2">
          <div className="flex items-center gap-2 flex-wrap">
            <input
              type="password"
              value={token}
              onChange={(e) => setToken(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') handleSave();
              }}
              placeholder="Paste QuickBooks Time API token"
              aria-label="QuickBooks Time API token"
              autoComplete="off"
              className="flex-1 min-w-[220px] bg-[rgba(255,255,255,0.03)] border border-[rgba(255,255,255,0.08)] rounded-md px-3 py-2 text-sm text-white placeholder:text-[#525252] focus:outline-none focus:border-[rgba(224,185,84,0.5)]"
            />
            <Button
              onClick={handleSave}
              disabled={isSaving || !token.trim()}
              className="bg-[#E0B954] hover:bg-[#E0B954]/90 text-black"
            >
              {isSaving ? 'Verifying…' : 'Verify & save'}
            </Button>
          </div>
          <p className="text-[11px] text-[#737373]">
            Minted by the QuickBooks admin in QuickBooks Time under Feature Add-ons → API → “Add a
            new application”. Verified live before saving; stored encrypted, never shown again.
          </p>
        </div>
      )}
    </div>
  );
}

function ConfiguredPill({ configured }: { configured: boolean }) {
  return configured ? (
    <span className="inline-flex items-center gap-1 text-[11px] px-2 py-1 rounded-full bg-emerald-500/10 text-emerald-400 border border-emerald-500/20">
      <CheckCircle2 className="w-3 h-3" />
      Configured
    </span>
  ) : (
    <span className="inline-flex items-center gap-1 text-[11px] px-2 py-1 rounded-full bg-amber-500/10 text-amber-400 border border-amber-500/20">
      <AlertTriangle className="w-3 h-3" />
      Not configured
    </span>
  );
}

function ConnectionPill({ connected }: { connected: boolean }) {
  return connected ? (
    <span className="inline-flex items-center gap-1 text-[11px] px-2 py-1 rounded-full bg-emerald-500/10 text-emerald-400 border border-emerald-500/20">
      <CheckCircle2 className="w-3 h-3" />
      Connected
    </span>
  ) : (
    <span className="inline-flex items-center gap-1 text-[11px] px-2 py-1 rounded-full bg-[rgba(255,255,255,0.04)] text-[#737373] border border-[rgba(255,255,255,0.08)]">
      Not connected
    </span>
  );
}

function DetailGrid({ integration }: { integration: WorkforceIntegrationSafe }) {
  const badge = statusBadge(integration.last_sync_status);
  const Icon = badge.icon;
  // Prefer the friendly Company name; fall back to the realm id only
  // if the name couldn't be resolved (e.g., a CompanyInfo API failure
  // mid-Connect). The realm id is opaque to non-engineers, so show it
  // only as a last resort.
  const companyLabel = integration.company_name ?? `Realm ${integration.realm_id}`;
  return (
    <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
      <Field label="QuickBooks Company" value={companyLabel} />
      <Field
        label="Service Item"
        value={integration.service_item_name ?? '— not set —'}
        warning={!integration.service_item_id}
      />
      <Field label="Connected" value={formatTimestamp(integration.connected_at)} />
      <Field
        label="Last Sync"
        value={integration.last_sync_at ? formatTimestamp(integration.last_sync_at) : 'Never'}
      />
      <div className="md:col-span-2 flex items-center gap-3 mt-2">
        <span
          className={
            'inline-flex items-center gap-1 text-[11px] px-2 py-1 rounded-full border ' +
            badge.className
          }
        >
          <Icon className="w-3 h-3" />
          {badge.label}
        </span>
        <span className="text-xs text-[#737373]">
          {integration.last_synced_count} synced
          {integration.last_failed_count > 0 ? ` • ${integration.last_failed_count} failed` : ''}
        </span>
      </div>
      {integration.last_sync_error && (
        <div className="md:col-span-2 mt-1 px-3 py-2 rounded-md bg-[rgba(255,255,255,0.02)] border border-[rgba(255,255,255,0.05)]">
          <div className="text-[11px] uppercase tracking-wide text-[#737373] mb-1">
            Last sync notes
          </div>
          <div className="text-xs text-[#a3a3a3] whitespace-pre-wrap break-words">
            {integration.last_sync_error}
          </div>
        </div>
      )}
    </div>
  );
}

function Field({ label, value, warning }: { label: string; value: string; warning?: boolean }) {
  return (
    <div>
      <div className="text-[11px] uppercase tracking-wide text-[#737373] mb-0.5">{label}</div>
      <div className={`text-sm ${warning ? 'text-amber-400' : 'text-white'}`}>{value}</div>
    </div>
  );
}

export default IntegrationsTab;

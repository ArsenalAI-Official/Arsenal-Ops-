/**
 * Presentational tests for the Google Calendar card in the Integrations tab.
 *
 * IntegrationsTab is a pure presentational component (all data + handlers come
 * in as props), so no MSW / query client is needed — we render with props and
 * assert the calendar card's configured / not-configured states and that
 * "Sync now" is wired to the handler. The QuickBooks card is covered by the
 * container flow elsewhere; these props are the minimal stub to render it.
 */
import { describe, expect, it, vi } from 'vitest';
import { screen } from '@testing-library/react';
import type { CalendarStatusResponse } from '@/client';
import { renderPlain } from '@/test-utils/render';
import IntegrationsTab from './IntegrationsTab';

const baseProps = {
  loading: false,
  connected: false,
  integration: null,
  isConnecting: false,
  isDisconnecting: false,
  isSyncing: false,
  isRefreshingClients: false,
  onConnect: () => {},
  onDisconnect: () => {},
  onSync: () => {},
  onRefreshClients: () => {},
  isSavingQbTimeToken: false,
  isRemovingQbTimeToken: false,
  onSaveQbTimeToken: () => {},
  onRemoveQbTimeToken: () => {},
  calendarLoading: false,
  calendarStatus: null as CalendarStatusResponse | null,
  isCalendarSyncing: false,
  onCalendarSync: () => {},
};

const configuredStatus: CalendarStatusResponse = {
  configured: true,
  sync_in_progress: false,
  developer_count: 4,
  event_count: 12,
  window_start: '2026-06-06',
  window_end: '2026-06-12',
};

describe('IntegrationsTab — Google Calendar card', () => {
  it('shows the not-configured state with the env-var hint and no Sync button', () => {
    renderPlain(<IntegrationsTab {...baseProps} calendarStatus={null} />);

    expect(screen.getByText('Google Calendar')).toBeInTheDocument();
    expect(screen.getByText('Not configured')).toBeInTheDocument();
    expect(screen.getByText('GOOGLE_CALENDAR_SA_JSON')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /sync now/i })).not.toBeInTheDocument();
  });

  it('shows the configured snapshot and fires onCalendarSync when Sync now is clicked', async () => {
    const onCalendarSync = vi.fn();
    const { user } = renderPlain(
      <IntegrationsTab
        {...baseProps}
        calendarStatus={configuredStatus}
        onCalendarSync={onCalendarSync}
      />,
    );

    // Configured pill + the live counts.
    expect(screen.getByText('Configured')).toBeInTheDocument();
    expect(screen.getByText('4')).toBeInTheDocument(); // developers
    expect(screen.getByText('12')).toBeInTheDocument(); // meetings this week

    await user.click(screen.getByRole('button', { name: /sync now/i }));
    expect(onCalendarSync).toHaveBeenCalledTimes(1);
  });

  it('disables the button and reads "Sync running…" when a sync is already in progress', () => {
    renderPlain(
      <IntegrationsTab
        {...baseProps}
        calendarStatus={{ ...configuredStatus, sync_in_progress: true }}
      />,
    );

    const btn = screen.getByRole('button', { name: /sync running/i });
    expect(btn).toBeDisabled();
  });
});

const connectedIntegration = {
  id: 1,
  realm_id: '1234567890',
  company_name: 'Arsenal AI',
  service_item_id: '42',
  service_item_name: 'Hours',
  connected_at: '2026-07-01T12:00:00Z',
  connected_by_user_id: 1,
  last_sync_at: null,
  last_sync_status: null,
  last_sync_error: null,
  last_synced_count: 0,
  last_failed_count: 0,
  qbtime_configured: false,
  qbtime_account_label: null,
  qbtime_connected_at: null,
  qbtime_connected_by_user_id: null,
};

describe('IntegrationsTab — QuickBooks Time token section', () => {
  it('is hidden until QuickBooks is connected', () => {
    renderPlain(<IntegrationsTab {...baseProps} />);
    expect(screen.queryByText(/QuickBooks Time — Workforce visibility/)).not.toBeInTheDocument();
  });

  it('unconfigured: save is disabled until a token is typed, then fires with the trimmed token', async () => {
    const onSaveQbTimeToken = vi.fn();
    const { user } = renderPlain(
      <IntegrationsTab
        {...baseProps}
        connected
        integration={connectedIntegration}
        onSaveQbTimeToken={onSaveQbTimeToken}
      />,
    );

    const saveBtn = screen.getByRole('button', { name: /verify & save/i });
    expect(saveBtn).toBeDisabled();

    await user.type(screen.getByLabelText('QuickBooks Time API token'), '  S.token-123  ');
    expect(saveBtn).toBeEnabled();

    await user.click(saveBtn);
    expect(onSaveQbTimeToken).toHaveBeenCalledWith('S.token-123');
    // Input clears after handing the token off.
    expect(screen.getByLabelText('QuickBooks Time API token')).toHaveValue('');
  });

  it('configured: shows the acting identity and wires Remove token', async () => {
    const onRemoveQbTimeToken = vi.fn();
    const { user } = renderPlain(
      <IntegrationsTab
        {...baseProps}
        connected
        integration={{
          ...connectedIntegration,
          qbtime_configured: true,
          qbtime_account_label: 'Sahil Fayaz (sahil.fayaz@arsenalai.com)',
          qbtime_connected_at: '2026-07-27T12:00:00Z',
        }}
        onRemoveQbTimeToken={onRemoveQbTimeToken}
      />,
    );

    expect(screen.getByText('Sahil Fayaz (sahil.fayaz@arsenalai.com)')).toBeInTheDocument();
    expect(screen.queryByLabelText('QuickBooks Time API token')).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /remove token/i }));
    expect(onRemoveQbTimeToken).toHaveBeenCalledTimes(1);
  });
});

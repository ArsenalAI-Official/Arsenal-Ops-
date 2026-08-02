// Behavior net for the Project Overview (PRD analysis) section: it renders
// COLLAPSED by default, expands on the header click, and its inline editor
// hands a converted payload to the page-level save handler.
//
// The section owns one query of its own (the saved roadmap template probe), so
// it renders through renderWithQueryClient with that route answered by MSW —
// 404 is the "no template yet" path.
import { describe, expect, it, vi } from 'vitest';
import { screen } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import type { PrdAnalysisResponse } from '@/client';
import { API_BASE } from '@/mocks/handlers/constants';
import { server } from '@/mocks/node';
import { renderWithQueryClient } from '@/test-utils/render';
import PRDAnalysisSection from './PRDAnalysisSection';

const prdAnalysis: PrdAnalysisResponse = {
  id: 1,
  project_id: 1,
  summary: 'A seeded PRD summary.',
  key_features: ['Auth', 'Reporting'],
  technical_requirements: ['Postgres'],
  recommended_tools: {},
  cost_analysis: null,
  risks: [],
  timeline: [],
};

type SaveFn = (updates: unknown) => Promise<void>;

function renderSection(overrides?: { isCurrentUserAdmin?: boolean; onSaveAnalysis?: SaveFn }) {
  // No saved roadmap template — keeps the footer on its "Generate roadmap" path.
  server.use(
    http.get(`${API_BASE}/prd/projects/:id/roadmap-template`, () =>
      HttpResponse.json({ detail: 'Not found' }, { status: 404 }),
    ),
  );

  const onSaveAnalysis = vi.fn<SaveFn>(overrides?.onSaveAnalysis ?? (() => Promise.resolve()));
  const onDeleteAnalysis = vi.fn();
  const result = renderWithQueryClient(
    <PRDAnalysisSection
      prdAnalysis={prdAnalysis}
      projectId={1}
      projectName="Test Project"
      isCurrentUserAdmin={overrides?.isCurrentUserAdmin ?? true}
      onSaveAnalysis={onSaveAnalysis}
      isSavingAnalysis={false}
      onDeleteAnalysis={onDeleteAnalysis}
    />,
  );
  return { ...result, onSaveAnalysis, onDeleteAnalysis };
}

describe('PRDAnalysisSection', () => {
  it('renders collapsed by default, showing only a counts line', () => {
    renderSection();

    expect(screen.getByRole('heading', { name: /project overview/i })).toBeInTheDocument();
    // Collapsed: the counts summary stands in for the body.
    expect(screen.getByText(/2 features · 1 requirement · 0 risks · 0 phases/)).toBeInTheDocument();
    expect(screen.queryByText('A seeded PRD summary.')).toBeNull();
  });

  it('expands and collapses on the header toggle', async () => {
    const { user } = renderSection();

    const toggle = screen.getByRole('button', { name: /project overview/i });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');

    await user.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('A seeded PRD summary.')).toBeInTheDocument();

    await user.click(toggle);
    expect(screen.queryByText('A seeded PRD summary.')).toBeNull();
  });

  it('hides the Edit and Delete affordances from non-admins', () => {
    renderSection({ isCurrentUserAdmin: false });

    expect(screen.queryByRole('button', { name: /edit/i })).toBeNull();
    expect(screen.queryByRole('button', { name: /delete/i })).toBeNull();
  });

  it('delegates Delete to the page handler (which owns the confirm prompt)', async () => {
    const { user, onDeleteAnalysis } = renderSection();

    await user.click(screen.getByRole('button', { name: /delete/i }));

    expect(onDeleteAnalysis).toHaveBeenCalledTimes(1);
  });

  it('opens the editor (expanding the section) and saves the edited summary', async () => {
    const onSaveAnalysis = () => Promise.resolve();
    const { user, onSaveAnalysis: saveSpy } = renderSection({ onSaveAnalysis });

    // Edit from the collapsed state expands the section too.
    await user.click(screen.getByRole('button', { name: /edit/i }));

    const summary = screen.getByDisplayValue('A seeded PRD summary.');
    await user.clear(summary);
    await user.type(summary, 'Edited summary');
    await user.click(screen.getByRole('button', { name: /save changes/i }));

    expect(saveSpy).toHaveBeenCalledTimes(1);
    expect(saveSpy.mock.calls[0]?.[0]).toMatchObject({
      summary: 'Edited summary',
      key_features: ['Auth', 'Reporting'],
      technical_requirements: ['Postgres'],
    });
    // A successful save leaves edit mode. The rendered value comes back from
    // the `prdAnalysis` prop (the page writes the server's copy into the query
    // cache), which is static here — so assert the editor closed, not the text.
    expect(await screen.findByRole('button', { name: /edit/i })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /save changes/i })).toBeNull();
  });

  it('keeps the editor open with the draft intact when the save fails', async () => {
    const onSaveAnalysis = () => Promise.reject(new Error('boom'));
    const { user, onSaveAnalysis: saveSpy } = renderSection({ onSaveAnalysis });

    await user.click(screen.getByRole('button', { name: /edit/i }));
    const summary = screen.getByDisplayValue('A seeded PRD summary.');
    await user.clear(summary);
    await user.type(summary, 'Draft that must survive');
    await user.click(screen.getByRole('button', { name: /save changes/i }));

    expect(saveSpy).toHaveBeenCalledTimes(1);
    expect(await screen.findByDisplayValue('Draft that must survive')).toBeInTheDocument();
  });

  it('discards the draft on Cancel', async () => {
    const { user, onSaveAnalysis } = renderSection();

    await user.click(screen.getByRole('button', { name: /edit/i }));
    const summary = screen.getByDisplayValue('A seeded PRD summary.');
    await user.clear(summary);
    await user.type(summary, 'Thrown away');
    await user.click(screen.getByRole('button', { name: /cancel/i }));

    expect(onSaveAnalysis).not.toHaveBeenCalled();
    // Back to the read-only body with the original value.
    expect(screen.getByText('A seeded PRD summary.')).toBeInTheDocument();
  });
});

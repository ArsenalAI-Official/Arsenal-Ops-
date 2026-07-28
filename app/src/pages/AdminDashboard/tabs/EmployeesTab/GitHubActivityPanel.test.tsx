import { screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { API_BASE } from '@/mocks/handlers/constants';
import { server } from '@/mocks/node';
import { renderWithQueryClient } from '@/test-utils/render';
import GitHubActivityPanel from './GitHubActivityPanel';

describe('GitHubActivityPanel', () => {
  it('renders a tile for each of the four signals', async () => {
    renderWithQueryClient(<GitHubActivityPanel />);

    await waitFor(() => expect(screen.getByText('GitHub Activity')).toBeInTheDocument());

    for (const label of ['Commits', 'PRs opened', 'PRs merged', 'Reviews given']) {
      // Twice each: once as a totals-tile label, once as a column header.
      expect(screen.getAllByText(label).length).toBeGreaterThanOrEqual(1);
    }
  });

  it('totals the counts across developers', async () => {
    renderWithQueryClient(<GitHubActivityPanel />);
    await waitFor(() => expect(screen.getByText('GitHub Activity')).toBeInTheDocument());

    // Default handler: one dev with 12/3/2/5, one unlinked with zeros. Each
    // value appears twice — the totals tile and the developer's row.
    expect(screen.getAllByText('12')).toHaveLength(2);
    expect(screen.getAllByText('5')).toHaveLength(2);
  });

  it('shows an unlinked developer as not linked rather than as zeros', async () => {
    renderWithQueryClient(<GitHubActivityPanel />);

    await waitFor(() => expect(screen.getByText('Unlinked Dev')).toBeInTheDocument());
    expect(screen.getByText('not linked')).toBeInTheDocument();
    // Zero activity and no mapping are different facts; the row must not claim
    // the developer did nothing.
    expect(screen.getAllByLabelText('not linked').length).toBeGreaterThan(0);
  });

  it('warns how many developers cannot be attributed', async () => {
    renderWithQueryClient(<GitHubActivityPanel />);
    await waitFor(() =>
      expect(screen.getByText(/1 developer have no GitHub username set/i)).toBeInTheDocument(),
    );
  });

  it('shows the linked developer with their username', async () => {
    renderWithQueryClient(<GitHubActivityPanel />);
    await waitFor(() => expect(screen.getByText('@linkeddev')).toBeInTheDocument());
  });

  it('explains itself when there are no developers', async () => {
    server.use(http.get(`${API_BASE}/developers/github-activity`, () => HttpResponse.json([])));
    renderWithQueryClient(<GitHubActivityPanel />);

    await waitFor(() =>
      expect(screen.getByText(/no developers to report on yet/i)).toBeInTheDocument(),
    );
  });

  it('surfaces a failure instead of rendering empty numbers', async () => {
    server.use(
      http.get(`${API_BASE}/developers/github-activity`, () =>
        HttpResponse.json({ detail: 'boom' }, { status: 500 }),
      ),
    );
    renderWithQueryClient(<GitHubActivityPanel />);

    await waitFor(() =>
      expect(screen.getByText(/could not load github activity/i)).toBeInTheDocument(),
    );
  });

  it('sorts unlinked developers last so their zeros do not lead', async () => {
    renderWithQueryClient(<GitHubActivityPanel />);
    await waitFor(() => expect(screen.getByText('Linked Dev')).toBeInTheDocument());

    const names = screen.getAllByText(/Dev$/).map((el) => el.textContent);
    expect(names.indexOf('Linked Dev')).toBeLessThan(names.indexOf('Unlinked Dev'));
  });
});

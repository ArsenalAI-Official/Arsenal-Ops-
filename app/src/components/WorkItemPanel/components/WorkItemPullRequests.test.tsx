import { screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { GitHubPullRequestResponse } from '@/client';
import { renderPlain } from '@/test-utils/render';
import WorkItemPullRequests from './WorkItemPullRequests';

const basePr: GitHubPullRequestResponse = {
  id: 1,
  repo_full_name: 'ArsenalAI-Official/Arsenal-Ops-',
  pr_number: 42,
  title: 'Add the thing',
  html_url: 'https://github.com/ArsenalAI-Official/Arsenal-Ops-/pull/42',
  state: 'open',
  draft: false,
  author_login: 'octodev',
  author_developer_id: 1,
  head_ref: 'feature/TP-1',
  base_ref: 'main',
  merged_at: null,
  closed_at: null,
};

const pr = (overrides: Partial<GitHubPullRequestResponse> = {}): GitHubPullRequestResponse => ({
  ...basePr,
  ...overrides,
});

describe('WorkItemPullRequests', () => {
  it('shows a loading message while fetching', () => {
    renderPlain(<WorkItemPullRequests pullRequests={[]} loading />);
    expect(screen.getByText(/loading pull requests/i)).toBeInTheDocument();
  });

  it('explains how to link a PR when there are none', () => {
    renderPlain(<WorkItemPullRequests pullRequests={[]} loading={false} />);
    // The empty state has to be actionable — a bare "none" leaves the reader
    // with no idea that the branch name is what creates the link.
    expect(screen.getByText(/include this ticket's key in a branch name/i)).toBeInTheDocument();
  });

  it('renders a PR title linking out to GitHub in a new tab', () => {
    renderPlain(<WorkItemPullRequests pullRequests={[pr()]} loading={false} />);

    const link = screen.getByRole('link', { name: /add the thing/i });
    expect(link).toHaveAttribute('href', basePr.html_url);
    expect(link).toHaveAttribute('target', '_blank');
    // Without noreferrer the target page can reach back through window.opener.
    expect(link).toHaveAttribute('rel', expect.stringContaining('noreferrer'));
  });

  it('distinguishes merged from closed rather than collapsing both', () => {
    renderPlain(
      <WorkItemPullRequests
        pullRequests={[
          pr({ id: 1, state: 'merged', merged_at: '2026-07-20T12:00:00' }),
          pr({ id: 2, pr_number: 43, state: 'closed', closed_at: '2026-07-20T12:00:00' }),
        ]}
        loading={false}
      />,
    );

    expect(screen.getByText('Merged')).toBeInTheDocument();
    expect(screen.getByText('Closed')).toBeInTheDocument();
  });

  it('falls back to the PR number when a title is missing', () => {
    renderPlain(<WorkItemPullRequests pullRequests={[pr({ title: null })]} loading={false} />);
    expect(screen.getByText(/pull request #42/i)).toBeInTheDocument();
  });

  it('flags an author with no linked Developer as unlinked', () => {
    renderPlain(
      <WorkItemPullRequests
        pullRequests={[pr({ author_login: 'stranger', author_developer_id: null })]}
        loading={false}
      />,
    );
    expect(screen.getByText(/by stranger \(unlinked\)/i)).toBeInTheDocument();
  });

  it('does not flag an author who maps to a Developer', () => {
    renderPlain(<WorkItemPullRequests pullRequests={[pr()]} loading={false} />);
    expect(screen.getByText(/by octodev/i)).toBeInTheDocument();
    expect(screen.queryByText(/unlinked/i)).not.toBeInTheDocument();
  });

  it('marks a draft PR', () => {
    renderPlain(<WorkItemPullRequests pullRequests={[pr({ draft: true })]} loading={false} />);
    expect(screen.getByText('Draft')).toBeInTheDocument();
  });

  it('renders an unrecognized state without crashing', () => {
    // The backend state column is a plain string, so an added value must
    // degrade to the default rather than blank the panel.
    renderPlain(<WorkItemPullRequests pullRequests={[pr({ state: 'queued' })]} loading={false} />);
    expect(screen.getByRole('link', { name: /add the thing/i })).toBeInTheDocument();
  });

  it('lists every PR it is given', () => {
    renderPlain(
      <WorkItemPullRequests
        pullRequests={[pr({ id: 1 }), pr({ id: 2, pr_number: 43, title: 'Second' })]}
        loading={false}
      />,
    );
    expect(screen.getAllByRole('link')).toHaveLength(2);
  });
});

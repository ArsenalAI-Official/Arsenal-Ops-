// Developer read handler. The board + reviewer panel fetch GET /api/developers/.
// Empty by default — domains that only ever need an empty list don't carry a
// store; a test that needs developers overrides with server.use(...).
import { http, HttpResponse } from 'msw';
import type { DeveloperResponse, GitHubActivityRow } from '@/client';
import { API_BASE } from './constants';

const NO_DEVELOPERS: DeveloperResponse[] = [];

// GitHub activity for the Employees tab panel. One linked developer with real
// numbers and one unlinked, so a test can assert both the counts and the
// "not linked" treatment without a per-test override.
const GITHUB_ACTIVITY: GitHubActivityRow[] = [
  {
    developer_id: 1,
    developer_name: 'Linked Dev',
    github_username: 'linkeddev',
    github_linked: true,
    commits: 12,
    prs_opened: 3,
    prs_merged: 2,
    reviews_given: 5,
  },
  {
    developer_id: 2,
    developer_name: 'Unlinked Dev',
    github_username: null,
    github_linked: false,
    commits: 0,
    prs_opened: 0,
    prs_merged: 0,
    reviews_given: 0,
  },
];

export const developerHandlers = [
  // Registered before /developers/ so the literal path is not swallowed by a
  // broader match, mirroring the ordering rule the backend router needs.
  http.get(`${API_BASE}/developers/github-activity`, () => HttpResponse.json(GITHUB_ACTIVITY)),
  http.get(`${API_BASE}/developers/`, () => HttpResponse.json(NO_DEVELOPERS)),
];

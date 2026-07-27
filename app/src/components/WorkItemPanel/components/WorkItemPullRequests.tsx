import {
  CheckCircle2,
  GitMerge,
  GitPullRequest,
  GitPullRequestClosed,
  XCircle,
} from 'lucide-react';
import type { GitHubPullRequestResponse } from '@/client';
import { formatTimeAgo } from '@/lib/relativeTime';

interface WorkItemPullRequestsProps {
  pullRequests: GitHubPullRequestResponse[];
  loading: boolean;
}

interface StateMeta {
  label: string;
  icon: typeof GitPullRequest;
  color: string;
  bg: string;
}

/**
 * State presentation. `merged` and `closed` are separate states rather than
 * GitHub's single "closed", because a landed PR and an abandoned one mean
 * opposite things to whoever is reading the ticket.
 *
 * OPEN_META is a standalone const, not just a member of the record, so it can
 * serve as a non-optional fallback under `noUncheckedIndexedAccess` — indexing
 * the record would itself be `StateMeta | undefined`.
 */
const OPEN_META: StateMeta = {
  label: 'Open',
  icon: GitPullRequest,
  color: 'text-[#34D399]',
  bg: 'bg-[rgba(52,211,153,0.1)]',
};

const STATE_META: Record<string, StateMeta> = {
  open: OPEN_META,
  merged: {
    label: 'Merged',
    icon: GitMerge,
    color: 'text-[#A78BFA]',
    bg: 'bg-[rgba(167,139,250,0.1)]',
  },
  closed: {
    label: 'Closed',
    icon: GitPullRequestClosed,
    color: 'text-[#EF4444]',
    bg: 'bg-[rgba(239,68,68,0.1)]',
  },
};

const stateMeta = (state: string): StateMeta => STATE_META[state] ?? OPEN_META;

const WorkItemPullRequests: React.FC<WorkItemPullRequestsProps> = ({ pullRequests, loading }) => {
  if (loading) {
    return <div className="py-4 text-xs text-[#737373]">Loading pull requests…</div>;
  }

  if (pullRequests.length === 0) {
    return (
      <div className="py-4 text-xs text-[#737373]">
        No pull requests linked yet. Include this ticket&apos;s key in a branch name or PR title to
        link one automatically.
      </div>
    );
  }

  return (
    <ul className="space-y-2 py-2">
      {pullRequests.map((pr) => {
        const meta = stateMeta(pr.state);
        const Icon = meta.icon;
        // Merged time is the useful timestamp once a PR lands; before that,
        // when it closed (if it did) is what a reader wants.
        const timestamp = pr.merged_at ?? pr.closed_at;

        return (
          <li key={pr.id}>
            <a
              href={pr.html_url ?? '#'}
              target="_blank"
              rel="noopener noreferrer"
              className="flex items-start gap-2.5 p-2.5 rounded-xl bg-[rgba(255,255,255,0.02)] hover:bg-[rgba(244,246,255,0.05)] border border-[rgba(255,255,255,0.05)] transition-colors group"
            >
              <span className={`mt-0.5 shrink-0 p-1 rounded-lg ${meta.bg}`}>
                <Icon className={`w-3.5 h-3.5 ${meta.color}`} aria-hidden="true" />
              </span>

              <span className="min-w-0 flex-1">
                <span className="flex items-center gap-2 flex-wrap">
                  <span className="text-xs font-medium text-[#F4F6FF] group-hover:text-white truncate">
                    {pr.title ?? `Pull request #${pr.pr_number}`}
                  </span>
                  {pr.draft && (
                    <span className="text-[10px] px-1.5 py-0.5 rounded-md bg-[rgba(255,255,255,0.06)] text-[#8A8A8A] shrink-0">
                      Draft
                    </span>
                  )}
                </span>

                <span className="mt-1 flex items-center gap-2 flex-wrap text-[10px] text-[#737373]">
                  <span className={meta.color}>{meta.label}</span>
                  <span aria-hidden="true">·</span>
                  <span className="truncate">
                    {pr.repo_full_name}#{pr.pr_number}
                  </span>
                  {pr.author_login && (
                    <>
                      <span aria-hidden="true">·</span>
                      <span>
                        by {pr.author_login}
                        {/* No linked Developer means this PR came from someone
                            outside the Arsenal roster — worth surfacing. */}
                        {pr.author_developer_id === null && ' (unlinked)'}
                      </span>
                    </>
                  )}
                  {timestamp && (
                    <>
                      <span aria-hidden="true">·</span>
                      <span>{formatTimeAgo(timestamp)}</span>
                    </>
                  )}
                </span>
              </span>

              {pr.state === 'merged' ? (
                <CheckCircle2
                  className="w-3.5 h-3.5 text-[#A78BFA] shrink-0 mt-0.5"
                  aria-hidden="true"
                />
              ) : pr.state === 'closed' ? (
                <XCircle
                  className="w-3.5 h-3.5 text-[#EF4444] shrink-0 mt-0.5"
                  aria-hidden="true"
                />
              ) : null}
            </a>
          </li>
        );
      })}
    </ul>
  );
};

export default WorkItemPullRequests;

import { useQuery } from '@tanstack/react-query';
import { GitCommitHorizontal, GitPullRequest, GitMerge, MessageSquareCode } from 'lucide-react';
import { useMemo, useState } from 'react';
import type { GitHubActivityRow } from '@/client';
import { apiFetch } from '@/lib/api';

/**
 * Per-developer GitHub activity for the current capacity week.
 *
 * The four counts are shown side by side and deliberately never summed into a
 * single score. They measure different things — authoring versus reviewing —
 * and a composite would imply an exchange rate between them that does not
 * exist, and would be gamed immediately.
 *
 * Developers with no `github_username` render as "not linked" rather than as a
 * row of zeros, because zero activity and no mapping are very different facts
 * and conflating them makes the whole panel untrustworthy.
 */

const METRICS = [
  { key: 'commits' as const, label: 'Commits', icon: GitCommitHorizontal, color: 'text-[#E0B954]' },
  {
    key: 'prs_opened' as const,
    label: 'PRs opened',
    icon: GitPullRequest,
    color: 'text-[#34D399]',
  },
  { key: 'prs_merged' as const, label: 'PRs merged', icon: GitMerge, color: 'text-[#A78BFA]' },
  {
    key: 'reviews_given' as const,
    label: 'Reviews given',
    icon: MessageSquareCode,
    color: 'text-[#06B6D4]',
  },
] as const;

type SortKey = (typeof METRICS)[number]['key'] | 'developer_name';

const GitHubActivityPanel: React.FC = () => {
  const [sortKey, setSortKey] = useState<SortKey>('commits');

  const query = useQuery({
    queryKey: ['admin', 'githubActivity'],
    queryFn: () => apiFetch<GitHubActivityRow[]>('/api/developers/github-activity'),
  });

  const rows = useMemo(() => {
    const data = query.data ?? [];
    return [...data].sort((a, b) => {
      if (sortKey === 'developer_name') return a.developer_name.localeCompare(b.developer_name);
      // Unlinked developers sort last regardless of key — their zeros are not
      // comparable to a linked developer's zeros.
      if (a.github_linked !== b.github_linked) return a.github_linked ? -1 : 1;
      return b[sortKey] - a[sortKey];
    });
  }, [query.data, sortKey]);

  const totals = useMemo(() => {
    const data = query.data ?? [];
    return METRICS.reduce(
      (acc, m) => ({ ...acc, [m.key]: data.reduce((sum, r) => sum + r[m.key], 0) }),
      {} as Record<(typeof METRICS)[number]['key'], number>,
    );
  }, [query.data]);

  const unlinkedCount = useMemo(
    () => (query.data ?? []).filter((r) => !r.github_linked).length,
    [query.data],
  );

  if (query.isLoading) {
    return (
      <div className="bg-[#0d0d0d] border border-[rgba(255,255,255,0.05)] rounded-xl p-5">
        <div className="text-xs text-[#737373]">Loading GitHub activity…</div>
      </div>
    );
  }

  if (query.isError) {
    return (
      <div className="bg-[#0d0d0d] border border-[rgba(255,255,255,0.05)] rounded-xl p-5">
        <div className="text-xs text-[#EF4444]">
          Could not load GitHub activity. The GitHub App may not be configured yet.
        </div>
      </div>
    );
  }

  return (
    <div className="bg-[#0d0d0d] border border-[rgba(255,255,255,0.05)] rounded-xl p-5 space-y-5">
      <div className="flex items-start justify-between gap-4 flex-wrap">
        <div>
          <div className="flex items-center gap-2">
            <GitPullRequest className="w-4 h-4 text-[#E0B954]" />
            <h3 className="text-sm font-semibold text-white">GitHub Activity</h3>
          </div>
          <div className="text-xs text-[#737373] mt-1">
            Current capacity week. Counts are independent signals, not a score.
          </div>
        </div>

        <label className="flex items-center gap-2 text-xs text-[#737373]">
          Sort by
          <select
            value={sortKey}
            onChange={(e) => setSortKey(e.target.value as SortKey)}
            className="bg-[rgba(255,255,255,0.025)] border border-[rgba(255,255,255,0.07)] text-[#F4F6FF] rounded-lg px-2 py-1"
          >
            <option value="developer_name">Name</option>
            {METRICS.map((m) => (
              <option key={m.key} value={m.key}>
                {m.label}
              </option>
            ))}
          </select>
        </label>
      </div>

      {/* Team totals */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
        {METRICS.map((m) => {
          const Icon = m.icon;
          return (
            <div
              key={m.key}
              className="bg-[rgba(255,255,255,0.02)] border border-[rgba(255,255,255,0.05)] rounded-xl p-3"
            >
              <div className="flex items-center gap-1.5">
                <Icon className={`w-3.5 h-3.5 ${m.color}`} aria-hidden="true" />
                <span className="text-[10px] uppercase tracking-wider text-[#737373]">
                  {m.label}
                </span>
              </div>
              <div className="text-xl font-semibold text-white mt-1">{totals[m.key]}</div>
            </div>
          );
        })}
      </div>

      {rows.length === 0 ? (
        <div className="text-xs text-[#737373]">No developers to report on yet.</div>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[520px]">
            <thead>
              <tr className="border-b border-[rgba(255,255,255,0.05)]">
                <th className="text-left text-[10px] uppercase tracking-wider text-[#737373] font-medium pb-2">
                  Developer
                </th>
                {METRICS.map((m) => (
                  <th
                    key={m.key}
                    className="text-right text-[10px] uppercase tracking-wider text-[#737373] font-medium pb-2 px-2"
                  >
                    {m.label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr
                  key={row.developer_id}
                  className="border-b border-[rgba(255,255,255,0.03)] last:border-0"
                >
                  <td className="py-2">
                    <span className="text-xs text-[#F4F6FF]">{row.developer_name}</span>
                    {row.github_username ? (
                      <span className="text-[10px] text-[#737373] ml-2 font-mono">
                        @{row.github_username}
                      </span>
                    ) : (
                      <span className="text-[10px] text-[#F59E0B] ml-2">not linked</span>
                    )}
                  </td>
                  {METRICS.map((m) => (
                    <td key={m.key} className="text-right px-2 py-2">
                      {row.github_linked ? (
                        <span
                          className={`text-xs font-mono ${
                            row[m.key] > 0 ? 'text-[#F4F6FF]' : 'text-[#525252]'
                          }`}
                        >
                          {row[m.key]}
                        </span>
                      ) : (
                        // An em dash, not a 0 — we do not know this person's
                        // activity, which is not the same as it being zero.
                        <span className="text-xs text-[#525252]" aria-label="not linked">
                          —
                        </span>
                      )}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {unlinkedCount > 0 && (
        <div className="text-[10px] text-[#F59E0B]">
          {unlinkedCount} developer{unlinkedCount === 1 ? '' : 's'} have no GitHub username set, so
          their activity cannot be attributed. Add it on the employee record.
        </div>
      )}
    </div>
  );
};

export default GitHubActivityPanel;

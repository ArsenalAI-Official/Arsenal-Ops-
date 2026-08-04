// listViewGroups drives List view → "By Sprint". The contract pinned here is
// which groups SURVIVE, which is what makes an empty sprint manageable: the
// group header is the only place the complete/edit/delete sprint actions live
// (ListView.tsx), so a dropped group means a sprint that can't be reached.
import { renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { SprintResponse } from '@/client';
import type { WorkItem } from '@/types/workItems';
import { useListGrouping } from './useListGrouping';

const sprint = (id: number, name: string, patch: Partial<SprintResponse> = {}) =>
  ({
    id,
    name,
    status: 'active',
    // Wide window around "now" so isSprintActive/isSprintCompleted treat these
    // as in-flight regardless of when the suite runs.
    start_date: '2020-01-01',
    end_date: '2099-12-31',
    ...patch,
  }) as SprintResponse;

const wi = (id: string, patch: Partial<WorkItem> = {}) =>
  ({
    id,
    key: `PROJ-${id}`,
    type: 'task',
    title: `Item ${id}`,
    status: 'todo',
    story_points: 0,
    priority: 'medium',
    assignee_id: null,
    sprint_id: null,
    tags: [],
    ...patch,
  }) as WorkItem;

function groups(params: {
  items: WorkItem[];
  sprints: SprintResponse[];
  isFiltered?: boolean;
  showCompletedSprints?: boolean;
}) {
  const { items, sprints, isFiltered = false, showCompletedSprints = false } = params;
  const { result } = renderHook(() =>
    useListGrouping({
      filteredItems: items,
      workItems: items,
      sprints,
      id: 'p1',
      showCompletedSprints,
      isFiltered,
    }),
  );
  return result.current.listViewGroups;
}

describe('listViewGroups — empty sprints stay visible', () => {
  it('lists a sprint with no items so its header actions remain reachable', () => {
    const result = groups({
      items: [wi('1', { sprint_id: 10 })],
      sprints: [sprint(10, 'Sprint 1'), sprint(20, 'Empty Sprint')],
    });

    expect(result.map((g) => g.label)).toEqual(['Sprint 1', 'Empty Sprint']);
    expect(result.find((g) => g.label === 'Empty Sprint')?.items).toEqual([]);
  });

  it('lists every sprint when the project has no items at all', () => {
    const result = groups({ items: [], sprints: [sprint(10, 'S1'), sprint(20, 'S2')] });
    expect(result.map((g) => g.label)).toEqual(['S1', 'S2']);
  });

  it('keeps the Backlog group only when it has items', () => {
    const withBacklog = groups({
      items: [wi('1', { sprint_id: null })],
      sprints: [sprint(10, 'S1')],
    });
    expect(withBacklog.map((g) => g.key)).toEqual(['10', 'backlog']);

    const withoutBacklog = groups({
      items: [wi('1', { sprint_id: 10 })],
      sprints: [sprint(10, 'S1')],
    });
    expect(withoutBacklog.map((g) => g.key)).toEqual(['10']);
  });

  it('hides empty groups while a filter is active, so hits are not crowded out', () => {
    const result = groups({
      items: [wi('1', { sprint_id: 10 })],
      sprints: [sprint(10, 'Sprint 1'), sprint(20, 'Empty Sprint')],
      isFiltered: true,
    });

    expect(result.map((g) => g.label)).toEqual(['Sprint 1']);
  });

  it('still hides an empty COMPLETED sprint until completed sprints are shown', () => {
    const completed = sprint(30, 'Done Sprint', {
      status: 'completed',
      start_date: '2020-01-01',
      end_date: '2020-02-01',
    });

    expect(groups({ items: [], sprints: [completed] }).map((g) => g.label)).toEqual([]);
    expect(
      groups({ items: [], sprints: [completed], showCompletedSprints: true }).map((g) => g.label),
    ).toEqual(['Done Sprint']);
  });
});

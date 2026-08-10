import { renderHook } from '@testing-library/react';
import { describe, it, expect } from 'vitest';
import type { WorkItem } from '@/types/workItems';
import { useBoardFilters } from './useBoardFilters';

/**
 * Pins WHAT THE BOARD DISPLAYS, which is a different question from what counts
 * toward progress metrics.
 *
 * Epics render as cards alongside stories/tasks/bugs/change orders — they're
 * items a user opens, drags and owns. A previous revision filtered the board to
 * the four TRACKED (metric-counting) types, which hid epics entirely and made a
 * backlog holding only epics read as an empty board. Epics are excluded from the
 * metrics, not from the view.
 *
 * Only `subtask` and `test_case` stay out, because each is reachable nested
 * under its parent in the WorkItemPanel and would otherwise appear twice.
 */
const wi = (p: Partial<WorkItem>): WorkItem =>
  ({
    id: '1',
    key: 'PROJ-1',
    type: 'task',
    title: 'T',
    status: 'todo',
    story_points: 0,
    priority: 'medium',
    assignee_id: null,
    sprint_id: null,
    tags: [],
    ...p,
  }) as WorkItem;

// One item of every type, all in 'todo', so a type leaking through (or being
// wrongly dropped) shows up in the todo bucket and nowhere else.
const ONE_OF_EACH: WorkItem[] = [
  wi({ id: '1', type: 'user_story' }),
  wi({ id: '2', type: 'task' }),
  wi({ id: '3', type: 'bug' }),
  wi({ id: '4', type: 'change_order' }),
  wi({ id: '5', type: 'epic' }),
  wi({ id: '6', type: 'subtask' }),
  wi({ id: '7', type: 'test_case' }),
];

const setup = (items: WorkItem[]) => renderHook(() => useBoardFilters(items, 'all')).result.current;

describe('useBoardFilters — board-visible types', () => {
  it('renders epics with the four tracked types, and drops subtask/test_case', () => {
    const { filteredItems } = setup(ONE_OF_EACH);

    expect(filteredItems.map((i) => i.type).sort()).toEqual([
      'bug',
      'change_order',
      'epic',
      'task',
      'user_story',
    ]);
  });

  it('keeps an epic in its status column — a backlog of epics is not an empty board', () => {
    // The regression this pins: PROJ-808-style epics sitting in backlog made the
    // Backlog column read exactly 0.
    const { columnItemsByStatus } = setup([
      wi({ id: '1', type: 'epic', status: 'backlog' }),
      wi({ id: '2', type: 'epic', status: 'backlog' }),
    ]);

    expect(columnItemsByStatus.backlog).toHaveLength(2);
  });

  it('buckets every visible type by status', () => {
    const { columnItemsByStatus } = setup([
      wi({ id: '1', type: 'user_story', status: 'todo' }),
      wi({ id: '2', type: 'bug', status: 'in_progress' }),
      wi({ id: '3', type: 'change_order', status: 'done' }),
      wi({ id: '4', type: 'epic', status: 'in_review' }),
      // Nested-only types never reach a column.
      wi({ id: '5', type: 'subtask', status: 'in_progress' }),
      wi({ id: '6', type: 'test_case', status: 'done' }),
    ]);

    expect(columnItemsByStatus.todo).toHaveLength(1);
    expect(columnItemsByStatus.in_progress).toHaveLength(1);
    expect(columnItemsByStatus.done).toHaveLength(1);
    expect(columnItemsByStatus.in_review).toHaveLength(1);
    expect(columnItemsByStatus.backlog).toHaveLength(0);
  });

  it('excludes subtasks/test cases even when they match every other filter', () => {
    const { filteredItems } = setup([
      wi({ id: '1', type: 'subtask', title: 'Payments', status: 'in_progress' }),
      wi({ id: '2', type: 'test_case', title: 'Payments', status: 'in_progress' }),
      wi({ id: '3', type: 'task', title: 'Payments', status: 'in_progress' }),
    ]);

    // No search/type filter is applied, so only the type gate can exclude them.
    expect(filteredItems).toHaveLength(1);
    expect(filteredItems[0]?.type).toBe('task');
  });

  it('still applies the other filters to the visible types', () => {
    const { result } = renderHook(() =>
      useBoardFilters(
        [
          wi({ id: '1', type: 'task', sprint_id: 7 }),
          wi({ id: '2', type: 'bug', sprint_id: 8 }),
          wi({ id: '3', type: 'epic', sprint_id: 8 }),
        ],
        7,
      ),
    );

    expect(result.current.filteredItems.map((i) => i.id)).toEqual(['1']);
  });
});

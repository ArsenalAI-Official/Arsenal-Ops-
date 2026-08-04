import { renderHook } from '@testing-library/react';
import { describe, it, expect } from 'vitest';
import type { WorkItem } from '@/types/workItems';
import { useBoardFilters } from './useBoardFilters';

/**
 * Pins the board's tracked-type population: only `user_story` / `task` / `bug` /
 * `change_order` are rows and therefore only they reach the per-status column
 * buckets that drive the count badges.
 *
 * An `epic` renders as an Epic-view section header (built from the RAW
 * `workItems`, not from `filteredItems`), and a `subtask` / `test_case` renders
 * nested under its parent in the WorkItemPanel — so counting any of them here
 * would double-count work already represented by the four tracked types.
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

// One item of every type, all in 'todo', so a type leaking through shows up as
// an extra entry in the todo bucket and nowhere else.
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

describe('useBoardFilters — tracked types only', () => {
  it('keeps the four tracked types as rows and drops epic/subtask/test_case', () => {
    const { filteredItems } = setup(ONE_OF_EACH);

    expect(filteredItems.map((i) => i.type).sort()).toEqual([
      'bug',
      'change_order',
      'task',
      'user_story',
    ]);
  });

  it('counts only tracked types in the per-status column buckets', () => {
    const { columnItemsByStatus } = setup([
      wi({ id: '1', type: 'user_story', status: 'todo' }),
      wi({ id: '2', type: 'bug', status: 'in_progress' }),
      wi({ id: '3', type: 'change_order', status: 'done' }),
      // None of these three may reach a column.
      wi({ id: '4', type: 'epic', status: 'todo' }),
      wi({ id: '5', type: 'subtask', status: 'in_progress' }),
      wi({ id: '6', type: 'test_case', status: 'done' }),
    ]);

    expect(columnItemsByStatus.todo).toHaveLength(1);
    expect(columnItemsByStatus.in_progress).toHaveLength(1);
    expect(columnItemsByStatus.done).toHaveLength(1);
    expect(columnItemsByStatus.backlog).toHaveLength(0);
    expect(columnItemsByStatus.in_review).toHaveLength(0);
  });

  it('excludes untracked types even when they match every other filter', () => {
    const { filteredItems } = setup([
      wi({ id: '1', type: 'epic', title: 'Payments', status: 'in_progress' }),
      wi({ id: '2', type: 'subtask', title: 'Payments', status: 'in_progress' }),
      wi({ id: '3', type: 'task', title: 'Payments', status: 'in_progress' }),
    ]);

    // No search/type filter is applied, so only the type gate can be excluding them.
    expect(filteredItems).toHaveLength(1);
    expect(filteredItems[0]?.type).toBe('task');
  });

  it('still applies the other filters to the tracked types', () => {
    const { result } = renderHook(() =>
      useBoardFilters(
        [
          wi({ id: '1', type: 'task', sprint_id: 7 }),
          wi({ id: '2', type: 'bug', sprint_id: 8 }),
          wi({ id: '3', type: 'epic', sprint_id: 7 }),
        ],
        7,
      ),
    );

    expect(result.current.filteredItems.map((i) => i.id)).toEqual(['1']);
  });
});

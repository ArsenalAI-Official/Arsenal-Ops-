import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useMemo, type RefObject } from 'react';
import { toast } from 'sonner';
import type { CommentResponse, DeveloperResponse, WorkItemDetailResponse } from '@/client';
import { useAllDevelopers } from '@/hooks/useAllDevelopers';
import { apiFetch } from '@/lib/api';
import { toastErrorHandler } from '@/lib/mutationToast';
import { applyWorkItemDetail } from '@/types/workItemMappers';
import type { AddSubtaskFormValues } from '../AddSubtaskModal';
import type { AddTestCaseFormValues } from '../AddTestCaseModal';
import type { WorkItem } from '../types';
import type { WorkItemPanelProps } from '../WorkItemPanel';

/**
 * Owns the WorkItemPanel data layer: the per-item detail/comments queries, the
 * shared developers list, the compact-variant mutations (save edit / status /
 * log hours), the subtask + comment mutations, and the derived hierarchy memos.
 * Moved verbatim from the orchestrator. Called ONCE there; the returned objects
 * are threaded into the sub-components as props.
 *
 * The compact mutations preserve the EXACT query keys and the cross-cutting
 * `['workItems']` + `['myTasks']` dual-invalidation (`invalidateWorkItems`) the
 * board contract requires — see app/CLAUDE.md.
 *
 * UI-state setters (`setIsEditing`, `setEditForm`) and the current `editForm`
 * snapshot are passed in from the orchestrator so the mutation `onSuccess`
 * callbacks behave identically to the original closures. Comment input state is
 * owned by the shared <CommentThread>, which clears itself on submit.
 */
interface UseWorkItemPanelArgs {
  props: WorkItemPanelProps;
  editForm: Partial<WorkItem>;
  setIsEditing: (v: boolean) => void;
  setEditForm: (v: Partial<WorkItem>) => void;
  setShowAddSubtaskModal: (v: boolean) => void;
  setShowAddTestCaseModal: (v: boolean) => void;
  logHoursRef: RefObject<HTMLInputElement | null>;
}

export function useWorkItemPanel({
  props,
  editForm,
  setIsEditing,
  setEditForm,
  setShowAddSubtaskModal,
  setShowAddTestCaseModal,
  logHoursRef,
}: UseWorkItemPanelArgs) {
  const { item, currentUserId } = props;
  const queryClient = useQueryClient();

  // ─── Queries ───────────────────────────────────────────────────────────────
  const itemDetailQuery = useQuery<WorkItemDetailResponse>({
    queryKey: ['workItem', item.id, 'detail'],
    queryFn: () => apiFetch<WorkItemDetailResponse>(`/api/workitems/${item.id}`),
    enabled: !!item.id,
  });
  // Overlay the fresh detail response onto the base item. The detail endpoint
  // returns raw columns (numeric id, loose enums, no display names), so the
  // mapper re-narrows the conflicting fields and keeps the base's string id /
  // assignee / sprint / epic. See applyWorkItemDetail.
  const itemDetail: WorkItem = useMemo(
    () => (itemDetailQuery.data ? applyWorkItemDetail(item, itemDetailQuery.data) : item),
    [item, itemDetailQuery.data],
  );

  const commentsQuery = useQuery<CommentResponse[]>({
    queryKey: ['workItem', item.id, 'comments'],
    queryFn: () => apiFetch(`/api/comments/workitem/${item.id}`),
    enabled: !!item.id,
  });
  const comments = useMemo(() => commentsQuery.data ?? [], [commentsQuery.data]);

  const developersQuery = useAllDevelopers<DeveloperResponse>();
  const allDevelopers = useMemo(() => developersQuery.data ?? [], [developersQuery.data]);
  const devMap = useMemo(() => new Map(allDevelopers.map((d) => [d.id, d.name])), [allDevelopers]);

  // ─── isAssignee ────────────────────────────────────────────────────────────
  const isAssignee = useMemo(
    () => !!currentUserId && !!item.assignee_id && currentUserId === item.assignee_id,
    [currentUserId, item.assignee_id],
  );

  // ─── Full-variant hierarchy helpers ────────────────────────────────────────
  // Hoist the conditional before useMemo so the dep array is stable.
  const workItemsProp = 'workItems' in props ? props.workItems : undefined;
  const fullWorkItems = useMemo(() => workItemsProp ?? [], [workItemsProp]);

  const depth1ParentExclusions = useMemo(() => {
    const ex = new Set<number>();
    for (const wi of fullWorkItems) {
      if (wi.parent_id != null) {
        const n = Number(wi.id);
        if (!Number.isNaN(n)) ex.add(n);
      }
    }
    return ex;
  }, [fullWorkItems]);

  const parentExcludeIds = useMemo(() => {
    const ex = new Set<number>(depth1ParentExclusions);
    const subjectId = Number(item.id);
    if (Number.isNaN(subjectId)) return ex;
    ex.add(subjectId);
    const childrenByParent = new Map<number, string[]>();
    for (const wi of fullWorkItems) {
      if (wi.parent_id != null) {
        const arr = childrenByParent.get(wi.parent_id) ?? [];
        arr.push(wi.id);
        childrenByParent.set(wi.parent_id, arr);
      }
    }
    const queue = [subjectId];
    while (queue.length) {
      const cur = queue.shift()!;
      for (const cid of childrenByParent.get(cur) ?? []) {
        const cn = Number(cid);
        if (!Number.isNaN(cn) && !ex.has(cn)) {
          ex.add(cn);
          queue.push(cn);
        }
      }
    }
    return ex;
  }, [depth1ParentExclusions, item, fullWorkItems]);

  const epicExcludeIds = useMemo(() => {
    const ex = new Set<number>();
    const n = Number(item.id);
    if (!Number.isNaN(n)) ex.add(n);
    return ex;
  }, [item]);

  const selectedItemHasChildren = useMemo(() => {
    const n = Number(item.id);
    if (Number.isNaN(n)) return false;
    return fullWorkItems.some((wi) => wi.parent_id === n);
  }, [item, fullWorkItems]);

  const subtasksOfCurrent = useMemo(() => {
    const subjectId = Number(item.id);
    if (Number.isNaN(subjectId)) return [];
    return fullWorkItems.filter((wi) => wi.type === 'subtask' && wi.parent_id === subjectId);
  }, [fullWorkItems, item.id]);

  const testCasesOfCurrent = useMemo(() => {
    const subjectId = Number(item.id);
    if (Number.isNaN(subjectId)) return [];
    return fullWorkItems.filter((wi) => wi.type === 'test_case' && wi.parent_id === subjectId);
  }, [fullWorkItems, item.id]);

  // ─── Compact mutations ─────────────────────────────────────────────────────
  const invalidateWorkItems = () => {
    queryClient.invalidateQueries({ queryKey: ['workItems'] });
    queryClient.invalidateQueries({ queryKey: ['myTasks'] });
  };

  const saveEditCompact = useMutation({
    mutationFn: (edits: Partial<WorkItem>) =>
      apiFetch<WorkItem>(`/api/workitems/${item.id}`, {
        method: 'PUT',
        body: JSON.stringify(edits),
      }),
    onSuccess: (updated: WorkItem) => {
      if (props.variant === 'compact') props.onItemChanged({ ...item, ...editForm, ...updated });
      invalidateWorkItems();
      queryClient.invalidateQueries({ queryKey: ['workItem', item.id, 'detail'] });
      setIsEditing(false);
      setEditForm({});
      toast.success('Task updated');
    },
    onError: toastErrorHandler('update task'),
  });

  const statusChangeCompact = useMutation({
    mutationFn: (newStatus: string) =>
      apiFetch<WorkItem>(`/api/workitems/${item.id}`, {
        method: 'PUT',
        body: JSON.stringify({ status: newStatus }),
      }),
    onSuccess: (updated: WorkItem) => {
      if (props.variant === 'compact') props.onItemChanged({ ...item, ...updated });
      invalidateWorkItems();
      queryClient.invalidateQueries({ queryKey: ['workItem', item.id, 'detail'] });
      queryClient.invalidateQueries({ queryKey: ['workItem', item.id, 'comments'] });
    },
    onError: toastErrorHandler('update status'),
  });

  const logHoursCompact = useMutation({
    mutationFn: (hours: number) =>
      apiFetch<{ logged_hours: number; remaining_hours: number }>(
        `/api/workitems/${item.id}/log-hours`,
        {
          method: 'POST',
          body: JSON.stringify({ hours }),
        },
      ),
    onSuccess: (data: { logged_hours: number; remaining_hours: number }) => {
      if (props.variant === 'compact') props.onItemChanged({ ...item, ...data });
      invalidateWorkItems();
      queryClient.invalidateQueries({ queryKey: ['workItem', item.id, 'detail'] });
      queryClient.invalidateQueries({ queryKey: ['workItem', item.id, 'comments'] });
      toast.success(`Logged hours!`);
      if (logHoursRef.current) logHoursRef.current.value = '';
    },
    onError: toastErrorHandler('log hours'),
  });

  // ─── Full-variant subtask mutation ─────────────────────────────────────────
  const createSubtask = useMutation({
    mutationFn: (form: AddSubtaskFormValues) => {
      const projectId =
        (item as WorkItem & { project_id?: number }).project_id ??
        (props.variant === 'full' ? Number(props.projectId) : undefined);
      if (!projectId) throw new Error('Missing project id');
      const estimated = (() => {
        const n = Number(form.estimated_hours.trim() || 0);
        return Number.isFinite(n) && n > 0 ? Math.trunc(n) : 0;
      })();
      return apiFetch('/api/workitems/', {
        method: 'POST',
        body: JSON.stringify({
          project_id: projectId,
          type: 'subtask',
          title: form.title,
          parent_id: Number(item.id),
          assignee_id: form.assignee_id,
          estimated_hours: estimated,
          remaining_hours: estimated,
          due_date: form.due_date || null,
        }),
      });
    },
    onSuccess: () => {
      setShowAddSubtaskModal(false);
      toast.success('Subtask added');
      queryClient.invalidateQueries({ queryKey: ['workItems'] });
      queryClient.invalidateQueries({ queryKey: ['workItem', item.id, 'detail'] });
    },
    onError: toastErrorHandler('create subtask'),
  });

  // ─── Full-variant test-case mutation ───────────────────────────────────────
  // A Test Case is a restricted child of a User Story: only title, description,
  // and status. It has no hours/assignee/priority, so nothing propagates to the
  // parent or epic on create.
  const createTestCase = useMutation({
    mutationFn: (form: AddTestCaseFormValues) => {
      const projectId =
        (item as WorkItem & { project_id?: number }).project_id ??
        (props.variant === 'full' ? Number(props.projectId) : undefined);
      if (!projectId) throw new Error('Missing project id');
      return apiFetch('/api/workitems/', {
        method: 'POST',
        body: JSON.stringify({
          project_id: projectId,
          type: 'test_case',
          title: form.title,
          // Empty string, NOT null: `WorkItemCreate.description` is a
          // non-nullable `str` (default ""), so a null here fails request
          // validation with a 422. Description is optional in the modal, so the
          // blank case is the common path.
          description: form.description,
          parent_id: Number(item.id),
        }),
      });
    },
    onSuccess: () => {
      setShowAddTestCaseModal(false);
      toast.success('Test case added');
      queryClient.invalidateQueries({ queryKey: ['workItems'] });
      queryClient.invalidateQueries({ queryKey: ['workItem', item.id, 'detail'] });
    },
    onError: toastErrorHandler('create test case'),
  });

  // Inline status change for a test case listed under the current story — lets
  // the user update status straight from the "Test Cases" list without opening
  // it. Targets an arbitrary child id (not the current item).
  const updateTestCaseStatus = useMutation({
    mutationFn: ({ id, status }: { id: string; status: string }) =>
      apiFetch(`/api/workitems/${id}`, {
        method: 'PUT',
        body: JSON.stringify({ status }),
      }),
    onSuccess: () => {
      invalidateWorkItems();
      queryClient.invalidateQueries({ queryKey: ['workItem', item.id, 'detail'] });
    },
    onError: toastErrorHandler('update test case status'),
  });

  // ─── Comment mutation (both variants) ─────────────────────────────────────
  const submitComment = useMutation({
    mutationFn: ({ content, type }: { content: string; type: CommentResponse['comment_type'] }) =>
      apiFetch('/api/comments/', {
        method: 'POST',
        body: JSON.stringify({
          work_item_id: parseInt(item.id),
          content,
          comment_type: type,
          author_id: currentUserId ?? 1,
        }),
      }),
    onSuccess: (_data, variables) => {
      queryClient.invalidateQueries({ queryKey: ['workItem', item.id, 'comments'] });
      // A blocker comment flips the ticket's server-computed `is_blocked`
      // flag from false → true. The board cache carries that flag and
      // drives the Blocked-queue count + the per-card red badge, so it
      // must refetch when one lands. Non-blocker comments don't affect
      // the board response, so we skip the wider invalidation in that
      // case to avoid a refetch on every plain comment.
      if (variables.type === 'blocker') {
        queryClient.invalidateQueries({ queryKey: ['workItems'] });
        // Cross-cutting: myTasks reads the same underlying data via a
        // different endpoint — keeps the home-page Blocked indicator
        // (when we add one) in sync. See app/CLAUDE.md.
        queryClient.invalidateQueries({ queryKey: ['myTasks'] });
      }
    },
    onError: toastErrorHandler('add comment'),
  });

  return {
    itemDetail,
    comments,
    allDevelopers,
    devMap,
    isAssignee,
    fullWorkItems,
    parentExcludeIds,
    epicExcludeIds,
    selectedItemHasChildren,
    subtasksOfCurrent,
    testCasesOfCurrent,
    saveEditCompact,
    statusChangeCompact,
    logHoursCompact,
    createSubtask,
    createTestCase,
    updateTestCaseStatus,
    submitComment,
  };
}

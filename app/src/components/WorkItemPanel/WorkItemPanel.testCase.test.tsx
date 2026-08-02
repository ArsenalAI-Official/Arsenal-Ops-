// Add-Test-Case flow on the FULL variant, driven at the wire by MSW.
//
// Regression: submitting a test case with a title and no description sent
// `description: null`, but `WorkItemCreate.description` is a non-nullable `str`
// (default ""), so the backend answered 422 with FastAPI's validation body —
// `{detail: [{loc, msg, …}]}`. That array reached `new ApiError(...)` and
// stringified as "[object Object]", which is what the toast displayed. The
// payload assertions below pin the empty-string contract; the ApiError side of
// that bug is covered in `src/lib/api.test.ts`.
import { describe, expect, it, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import type { WorkItemDetailResponse } from '@/client';
import { API_BASE } from '@/mocks/handlers/constants';
import { server } from '@/mocks/node';
import { renderWithRouter } from '@/test-utils/render';
import type { WorkItem } from '@/types/workItems';
import WorkItemPanel from './WorkItemPanel';

const { toastErrorMock, toastSuccessMock } = vi.hoisted(() => ({
  toastErrorMock: vi.fn(),
  toastSuccessMock: vi.fn(),
}));
vi.mock('sonner', () => ({
  toast: { error: toastErrorMock, success: toastSuccessMock, message: vi.fn() },
  Toaster: () => null,
}));

/** A user story — the only type that can hold test cases. */
function makeStory(): WorkItem {
  return {
    id: '42',
    key: 'TP-42',
    type: 'user_story',
    title: 'Story title',
    description: 'Story description',
    status: 'todo',
    assigned_hours: 8,
    remaining_hours: 8,
    logged_hours: 0,
    story_points: 3,
    priority: 'medium',
    assignee: 'Ada Lovelace',
    assignee_id: 7,
    sprint: '',
    sprint_id: null,
    product_id: '',
    project_id: 1,
    tags: [],
    epic: '',
  };
}

function detailFor(item: WorkItem): WorkItemDetailResponse {
  return {
    id: Number(item.id),
    key: item.key,
    title: item.title,
    description: item.description,
    type: item.type,
    status: item.status,
    priority: item.priority,
    project_id: item.project_id ?? 0,
    story_points: item.story_points,
    estimated_hours: item.assigned_hours,
    logged_hours: item.logged_hours,
    remaining_hours: item.remaining_hours,
    assignee_id: item.assignee_id,
    due_date: null,
    tags: [],
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
  };
}

function stubPanelReads(item: WorkItem) {
  server.use(
    http.get(`${API_BASE}/workitems/${item.id}`, () => HttpResponse.json(detailFor(item))),
    http.get(`${API_BASE}/comments/workitem/${item.id}`, () => HttpResponse.json([])),
    http.get(`${API_BASE}/developers/`, () => HttpResponse.json([])),
    http.get(`${API_BASE}/projects/:projectId`, () => HttpResponse.json({ developers: [] })),
    // Full variant only: the work-log tab reads time entries on mount.
    http.get(`${API_BASE}/workitems/${item.id}/time-entries`, () => HttpResponse.json([])),
  );
}

/** Captures the create-work-item POST body and answers 201-ish. */
function captureCreate(): { read: () => Record<string, unknown> | null } {
  let body: Record<string, unknown> | null = null;
  server.use(
    http.post(`${API_BASE}/workitems/`, async ({ request }) => {
      body = (await request.json()) as Record<string, unknown>;
      return HttpResponse.json({ id: 99, ...body });
    }),
  );
  return { read: () => body };
}

function renderFull(item: WorkItem) {
  return renderWithRouter(
    <WorkItemPanel
      variant="full"
      item={item}
      token="test-token"
      currentUserId={7}
      onClose={() => {}}
      workItems={[item]}
      sprints={[]}
      project={null}
      projectId="1"
      navigate={() => {}}
      isSavingEdit={false}
      onSaveEdit={() => {}}
      onStatusChange={() => {}}
      onLogHours={() => {}}
      isLoggingHours={false}
      onDeleteItem={() => {}}
      onMoveToSprint={() => {}}
      getNextSprint={() => null}
    />,
  );
}

async function openModalAndSubmit(
  user: ReturnType<typeof renderWithRouter>['user'],
  { title, description }: { title: string; description?: string },
) {
  await user.click(await screen.findByRole('button', { name: /add a test case/i }));
  await user.type(await screen.findByPlaceholderText(/test case title/i), title);
  if (description) {
    await user.type(screen.getByPlaceholderText(/steps, expected result/i), description);
  }
  await user.click(screen.getByRole('button', { name: /^add test case$/i }));
}

describe('WorkItemPanel — add test case', () => {
  it('sends an empty-string description (never null) when the field is left blank', async () => {
    const story = makeStory();
    stubPanelReads(story);
    const created = captureCreate();

    const { user } = renderFull(story);
    await openModalAndSubmit(user, { title: 'Login rejects a bad password' });

    await waitFor(() => expect(created.read()).not.toBeNull());
    expect(created.read()).toEqual({
      project_id: 1,
      type: 'test_case',
      title: 'Login rejects a bad password',
      description: '',
      parent_id: 42,
    });
    // `description: null` is what the backend rejected with a 422 → the toast
    // that read "[object Object]".
    expect(created.read()?.description).not.toBeNull();
    expect(toastErrorMock).not.toHaveBeenCalled();
    await waitFor(() => expect(toastSuccessMock).toHaveBeenCalledWith('Test case added'));
  });

  it('still sends a filled-in description', async () => {
    const story = makeStory();
    stubPanelReads(story);
    const created = captureCreate();

    const { user } = renderFull(story);
    await openModalAndSubmit(user, {
      title: 'Login accepts a good password',
      description: 'Given valid creds, expect a 200',
    });

    await waitFor(() => expect(created.read()).not.toBeNull());
    expect(created.read()?.description).toBe('Given valid creds, expect a 200');
  });

  it('shows the readable validation message (not "[object Object]") if the create 422s', async () => {
    const story = makeStory();
    stubPanelReads(story);
    server.use(
      http.post(`${API_BASE}/workitems/`, () =>
        HttpResponse.json(
          {
            detail: [
              {
                type: 'string_type',
                loc: ['body', 'description'],
                msg: 'Input should be a valid string',
                input: null,
              },
            ],
          },
          { status: 422 },
        ),
      ),
    );

    const { user } = renderFull(story);
    await openModalAndSubmit(user, { title: 'Whatever' });

    await waitFor(() => expect(toastErrorMock).toHaveBeenCalled());
    const message = toastErrorMock.mock.calls[0]?.[0];
    expect(message).toBe('description: Input should be a valid string');
    expect(message).not.toContain('object Object');
  });
});

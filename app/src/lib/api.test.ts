// `apiFetch`'s error mapping, with the network faked at the wire by MSW (never
// by mocking fetch). The case that matters most here: FastAPI's 422 body puts an
// ARRAY of `{loc, msg, type}` objects in `detail`, and passing that straight to
// `new ApiError(...)` used to stringify as "[object Object]" — which is what
// surfaced in the UI toast, since `toastErrorHandler` shows `err.message`.
import { describe, expect, it } from 'vitest';
import { http, HttpResponse } from 'msw';
import { API_BASE } from '@/mocks/handlers/constants';
import { server } from '@/mocks/node';
import { ApiError, apiFetch, formatErrorDetail } from './api';

const PATH = '/api/workitems/';

describe('formatErrorDetail', () => {
  it('passes a plain string detail through', () => {
    expect(formatErrorDetail('Not found', 'fallback')).toBe('Not found');
  });

  it('flattens a FastAPI validation array into "field: msg"', () => {
    const detail = [
      {
        type: 'string_type',
        loc: ['body', 'description'],
        msg: 'Input should be a valid string',
        input: null,
      },
    ];

    expect(formatErrorDetail(detail, 'fallback')).toBe(
      'description: Input should be a valid string',
    );
  });

  it('joins multiple validation errors', () => {
    const detail = [
      { loc: ['body', 'title'], msg: 'Field required' },
      { loc: ['body', 'project_id'], msg: 'Field required' },
    ];

    expect(formatErrorDetail(detail, 'fallback')).toBe(
      'title: Field required; project_id: Field required',
    );
  });

  it('skips the "body" prefix and array indices in loc', () => {
    const detail = [{ loc: ['body', 'tags', 0], msg: 'Input should be a valid string' }];

    expect(formatErrorDetail(detail, 'fallback')).toBe('tags: Input should be a valid string');
  });

  it('uses the bare msg when loc carries no usable field name', () => {
    expect(formatErrorDetail([{ loc: [], msg: 'Something broke' }], 'fallback')).toBe(
      'Something broke',
    );
  });

  it('reads a message out of an object-shaped detail', () => {
    expect(formatErrorDetail({ message: 'Object shaped' }, 'fallback')).toBe('Object shaped');
  });

  it('falls back for shapes it cannot read, never a coerced object', () => {
    expect(formatErrorDetail(undefined, 'fallback')).toBe('fallback');
    expect(formatErrorDetail([], 'fallback')).toBe('fallback');
    expect(formatErrorDetail([{ nothing: 'useful' }], 'fallback')).toBe('fallback');
    expect(formatErrorDetail({}, 'fallback')).toBe('fallback');
    expect(formatErrorDetail('   ', 'fallback')).toBe('fallback');
  });
});

describe('apiFetch error mapping', () => {
  it('surfaces a readable message for a 422 validation body (regression: "[object Object]")', async () => {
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

    const err = await apiFetch(PATH, { method: 'POST', body: '{}' }).catch((e: unknown) => e);

    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(422);
    expect((err as ApiError).message).toBe('description: Input should be a valid string');
    expect((err as ApiError).message).not.toContain('object Object');
  });

  it('keeps a string detail as the message', async () => {
    server.use(
      http.post(`${API_BASE}/workitems/`, () =>
        HttpResponse.json({ detail: 'Parent must be a user story' }, { status: 400 }),
      ),
    );

    const err = await apiFetch(PATH, { method: 'POST', body: '{}' }).catch((e: unknown) => e);

    expect((err as ApiError).message).toBe('Parent must be a user story');
  });

  it('falls back to statusText when the body has no usable detail', async () => {
    server.use(http.post(`${API_BASE}/workitems/`, () => HttpResponse.json({}, { status: 500 })));

    const err = await apiFetch(PATH, { method: 'POST', body: '{}' }).catch((e: unknown) => e);

    expect((err as ApiError).status).toBe(500);
    expect((err as ApiError).message).not.toContain('object Object');
  });

  it('falls back to statusText on a non-JSON error body', async () => {
    server.use(
      http.post(
        `${API_BASE}/workitems/`,
        () => new HttpResponse('gateway blew up', { status: 502 }),
      ),
    );

    const err = await apiFetch(PATH, { method: 'POST', body: '{}' }).catch((e: unknown) => e);

    expect((err as ApiError).status).toBe(502);
    expect((err as ApiError).message).not.toContain('object Object');
  });
});

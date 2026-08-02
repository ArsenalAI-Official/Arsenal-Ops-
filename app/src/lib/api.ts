/**
 * Shared authenticated-fetch helper for use inside react-query ``queryFn``
 * and ``mutationFn`` callbacks.
 *
 * Why this exists:
 *
 * - Reads the auth token from ``localStorage`` at fetch time (not from a
 *   captured ``useAuth()`` value). If the queryFn closed over the context's
 *   ``token`` value, the closure would hold the old token after rotation
 *   until react-query rebuilt the queryFn. Reading localStorage per fetch
 *   sidesteps the closure-capture problem entirely.
 * - Throws ``ApiError`` on non-2xx so react-query's ``error`` state
 *   surfaces a useful status code + detail message instead of an opaque
 *   ``Error("HTTP 401")``.
 * - Handles 204 No Content by returning ``undefined`` cast to ``T``.
 */
import { API_BASE_URL } from '@/config/api';

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
    this.name = 'ApiError';
  }
}

// Latch so a simultaneous burst of 401s from TanStack Query's on-focus
// refetch (which happens after a long idle when the JWT has expired) only
// triggers one redirect, not one per query. Reset by the full-page navigation.
let unauthorizedRedirectInFlight = false;

function handleUnauthorized(path: string): void {
  // Don't bounce while we're already on the login flow — the auth endpoints
  // legitimately return 401 (e.g. wrong password), and the login page itself
  // would loop. AuthContext.checkAuth handles /me 401 explicitly via logout(),
  // so leave that path alone too.
  if (path.startsWith('/api/auth/')) return;
  if (typeof window === 'undefined') return;
  if (window.location.pathname === '/login') return;
  if (unauthorizedRedirectInFlight) return;
  unauthorizedRedirectInFlight = true;

  // Clear stored creds so AuthContext sees a logged-out state on next mount.
  localStorage.removeItem('token');
  localStorage.removeItem('user');
  localStorage.removeItem('capabilities');

  // Full-page nav cancels every in-flight fetch and resets TanStack Query —
  // exactly what a hard refresh used to do manually, just automatic now.
  window.location.href = '/login';
}

/** One entry of FastAPI's request-validation `detail` array. */
interface ValidationErrorItem {
  loc?: unknown;
  msg?: unknown;
  type?: unknown;
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null;

/** "body" / "query" prefixes and array indices are noise to a user — the last
 *  string segment of `loc` is the field name they actually recognise. */
function fieldFromLoc(loc: unknown): string | null {
  if (!Array.isArray(loc)) return null;
  const segments = loc.filter(
    (segment): segment is string => typeof segment === 'string' && segment !== 'body',
  );
  // Index access rather than `.at(-1)`: this file compiles under the app's
  // tsconfig lib, which predates ES2022 array methods.
  return segments[segments.length - 1] ?? null;
}

/**
 * Turn a FastAPI error `detail` into a user-facing string.
 *
 * `detail` is only a plain string for `HTTPException`. Request-validation
 * failures (422) return an ARRAY of `{loc, msg, type}` objects, and handing that
 * array to `new ApiError(...)` stringifies it as `"[object Object]"` — which is
 * literally what the toast showed when a work-item payload sent `null` for a
 * non-nullable field. Flatten the known shapes instead, and fall back to the
 * caller's default rather than a coerced object.
 */
export function formatErrorDetail(detail: unknown, fallback: string): string {
  if (typeof detail === 'string') return detail.trim() || fallback;

  if (Array.isArray(detail)) {
    const messages = detail
      .map((entry: ValidationErrorItem | unknown) => {
        if (typeof entry === 'string') return entry;
        if (!isRecord(entry) || typeof entry.msg !== 'string') return null;
        const field = fieldFromLoc(entry.loc);
        return field ? `${field}: ${entry.msg}` : entry.msg;
      })
      .filter((message): message is string => !!message);
    return messages.length > 0 ? messages.join('; ') : fallback;
  }

  // Some handlers return `{detail: {message: "..."}}`-ish objects.
  if (isRecord(detail)) {
    for (const key of ['msg', 'message', 'detail', 'error'] as const) {
      const value = detail[key];
      if (typeof value === 'string' && value.trim()) return value;
    }
  }

  return fallback;
}

export async function apiFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  const token = localStorage.getItem('token');

  // Don't set Content-Type on GET/DELETE or when body is FormData/URLSearchParams.
  // For JSON-bodied mutations the caller is expected to JSON.stringify the body
  // and pass it in init.body — we default to application/json then.
  const isJsonBody =
    init.body !== undefined &&
    !(init.body instanceof FormData) &&
    !(init.body instanceof URLSearchParams);

  const headers: Record<string, string> = {
    ...(isJsonBody ? { 'Content-Type': 'application/json' } : {}),
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...((init.headers as Record<string, string>) ?? {}),
  };

  const res = await fetch(`${API_BASE_URL}${path}`, { ...init, headers });

  if (!res.ok) {
    if (res.status === 401) {
      handleUnauthorized(path);
    }
    let detail: string;
    try {
      const body: unknown = await res.json();
      const rawDetail = isRecord(body) ? body.detail : undefined;
      detail = formatErrorDetail(rawDetail, res.statusText);
    } catch {
      detail = res.statusText;
    }
    throw new ApiError(res.status, detail);
  }

  if (res.status === 204) return undefined as T;
  return res.json();
}

/**
 * Pick a user-facing error message for a mutation `onError` handler.
 *
 * - 403 → ``"Do not have permission"`` (the backend's standard cap-failure
 *   message). Users without `project.tracker_write` (PMs, viewers, custom
 *   roles that exclude write caps) hit this on any work-item mutation.
 * - Anything else → the provided fallback (e.g. ``"Failed to update item"``).
 *
 * 401s are handled separately by ``handleUnauthorized`` (full-page redirect
 * to /login), so callers don't need to special-case them here.
 */
export function permissionAwareError(err: unknown, fallback: string): string {
  if (err instanceof ApiError && err.status === 403) {
    return 'Do not have permission';
  }
  return fallback;
}

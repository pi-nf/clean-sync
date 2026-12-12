import type { CardFile } from '../types';

let cachedToken: string | null = null;
let refreshInFlight: Promise<string | null> | null = null;

/**
 * Fetches a fresh per-launch token from `/` (`no-store`) when the backend restarts
 * with a new `CFX_APP_TOKEN`, deduplicating concurrent refresh calls.
 */
export async function refreshAppToken(): Promise<string | null> {
  if (refreshInFlight) {
    return refreshInFlight;
  }

  refreshInFlight = (async () => {
    try {
      const res = await fetch('/', {
        method: 'GET',
        cache: 'no-store',
        credentials: 'same-origin',
      });
      if (!res.ok) return null;
      const html = await res.text();
      const match =
        html.match(/<meta\s+name=["']cfx-app-token["']\s+content=["']([^"']+)["']/i) ||
        html.match(/window\.__CFX_APP_TOKEN__\s*=\s*["']([^"']+)["']/);
      const nextToken = match?.[1]?.trim();
      if (nextToken) {
        cachedToken = nextToken;
        if (typeof window !== 'undefined') {
          window.__CFX_APP_TOKEN__ = nextToken;
        }
        return nextToken;
      }
      return null;
    } catch {
      return null;
    } finally {
      refreshInFlight = null;
    }
  })();

  return refreshInFlight;
}

/**
 * Resolves the per-launch secret authentication token from:
 * 1. `window.__CFX_APP_TOKEN__` (production HTML script injection)
 * 2. `<meta name="cfx-app-token" content="...">` (production HTML meta tag)
 * 3. `import.meta.env.VITE_APP_TOKEN` (development mode via `run.py --dev`)
 */
export function getAppToken(): string {
  if (cachedToken !== null) {
    return cachedToken;
  }

  if (typeof window !== 'undefined' && typeof window.__CFX_APP_TOKEN__ === 'string' && window.__CFX_APP_TOKEN__.trim()) {
    cachedToken = window.__CFX_APP_TOKEN__.trim();
    return cachedToken;
  }

  if (typeof document !== 'undefined') {
    const meta = document.querySelector('meta[name="cfx-app-token"]');
    const content = meta?.getAttribute('content')?.trim();
    if (content) {
      cachedToken = content;
      return cachedToken;
    }
  }

  const envTok = import.meta.env.VITE_APP_TOKEN?.trim();
  if (envTok) {
    cachedToken = envTok;
    return cachedToken;
  }

  return '';
}

export class ApiError extends Error {
  public readonly status: number;
  public readonly isBusy: boolean;
  public readonly isUnauthorized: boolean;

  constructor(message: string, status: number) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.isBusy = status === 409;
    this.isUnauthorized = status === 401;
  }
}

interface ErrorPayload {
  detail?: unknown;
  error?: unknown;
  message?: unknown;
}

async function parseErrorMessage(res: Response): Promise<string> {
  try {
    const body = (await res.json()) as ErrorPayload | null;
    if (body && typeof body === 'object') {
      if (typeof body.detail === 'string' && body.detail.trim()) {
        return body.detail.trim();
      }
      if (Array.isArray(body.detail) && body.detail.length > 0) {
        const first = body.detail[0] as { msg?: string } | undefined;
        if (first && typeof first.msg === 'string') {
          return first.msg;
        }
      }
      if (typeof body.error === 'string' && body.error.trim()) {
        return body.error.trim();
      }
      if (typeof body.message === 'string' && body.message.trim()) {
        return body.message.trim();
      }
    }
  } catch {
    // Ignore non-JSON error body
  }

  if (res.status === 409) {
    return 'Busy: another background job is currently in progress. Please wait for it to complete.';
  }
  if (res.status === 401) {
    return 'Authentication failed or session token expired. Please reload the page.';
  }
  return `Request failed with HTTP ${res.status}`;
}

async function isGDriveAuth401(res: Response): Promise<boolean> {
  try {
    const body = (await res.clone().json()) as ErrorPayload | null;
    const detail = typeof body?.detail === 'string' ? body.detail : '';
    return /google drive/i.test(detail);
  } catch {
    return false;
  }
}

async function parseJsonResponse<T>(res: Response): Promise<T> {
  try {
    return (await res.json()) as T;
  } catch {
    throw new ApiError('Received an invalid JSON response from server.', res.status);
  }
}

export async function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  const token = getAppToken();
  if (token) {
    headers.set('X-App-Token', token);
  }

  let res = await fetch(path, {
    ...init,
    headers,
  });

  if (res.status === 401 && !(await isGDriveAuth401(res))) {
    const freshToken = await refreshAppToken();
    if (freshToken && freshToken !== token) {
      const retryHeaders = new Headers(init.headers);
      retryHeaders.set('X-App-Token', freshToken);
      res = await fetch(path, {
        ...init,
        headers: retryHeaders,
      });
    }
  }

  if (!res.ok) {
    const msg = await parseErrorMessage(res);
    throw new ApiError(msg, res.status);
  }

  return res;
}

export async function apiGet<T>(path: string, signal?: AbortSignal): Promise<T> {
  const res = await apiFetch(path, {
    method: 'GET',
    signal,
  });
  return parseJsonResponse<T>(res);
}

export async function apiPost<T>(
  path: string,
  body?: unknown,
  signal?: AbortSignal
): Promise<T> {
  const headers: Record<string, string> = {};
  let serialized: string | undefined;

  if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
    serialized = JSON.stringify(body);
  }

  const res = await apiFetch(path, {
    method: 'POST',
    headers,
    body: serialized,
    signal,
  });

  return parseJsonResponse<T>(res);
}

export async function apiDelete<T>(path: string, signal?: AbortSignal): Promise<T> {
  const res = await apiFetch(path, {
    method: 'DELETE',
    signal,
  });
  return parseJsonResponse<T>(res);
}

export function buildWsUrl(): string {
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  const token = getAppToken();
  const base = `${protocol}//${window.location.host}/ws`;
  if (!token) return base;
  return `${base}?token=${encodeURIComponent(token)}`;
}

export function buildThumbnailUrl(file: Pick<CardFile, 'id' | 'rel_path'>): string {
  const params = new URLSearchParams();
  if (typeof file.id === 'number' && Number.isFinite(file.id)) {
    params.set('id', String(file.id));
  }
  if (file.rel_path) {
    params.set('rel_path', file.rel_path);
  }
  const token = getAppToken();
  if (token) {
    params.set('token', token);
  }
  return `/api/thumbnail?${params.toString()}`;
}

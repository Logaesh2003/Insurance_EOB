import type {
  ApiErrorPayload,
  AuthResponse,
  ChatHistoryResponse,
  ChunkCitationSnippet,
  ConfirmUploadResponse,
  DocumentDetail,
  DocumentSummary,
  InitiateUploadResponse,
  UserProfile,
} from "../types/api";

const API_BASE = (import.meta.env.VITE_API_BASE_URL ?? "/api/v1").replace(/\/$/, "");

export class ApiClientError extends Error {
  readonly status: number;
  readonly errorCode: string;
  readonly details: Record<string, unknown>;

  constructor(status: number, payload: ApiErrorPayload) {
    super(payload.message || "Request failed");
    this.status = status;
    this.errorCode = payload.error_code || "REQUEST_ERROR";
    this.details = payload.details ?? {};
  }
}

let inMemoryAccessToken: string | null = null;
let refreshPromise: Promise<AuthResponse | null> | null = null;
let tokenVersion = 0;

export function setAccessToken(token: string | null): void {
  tokenVersion += 1;
  inMemoryAccessToken = token;
}

export function getAccessToken(): string | null {
  return inMemoryAccessToken;
}

async function parseErrorResponse(res: Response): Promise<ApiErrorPayload> {
  try {
    const body = (await res.json()) as Partial<ApiErrorPayload> & { detail?: string | { msg?: string }[] };
    return {
      error_code: body.error_code ?? "HTTP_ERROR",
      message: body.message ?? (typeof body.detail === "string" ? body.detail
        : Array.isArray(body.detail) ? body.detail.map((issue) => issue.msg ?? "Invalid input").join(". ")
        : `Request failed (${res.status})`),
      details: body.details,
    };
  } catch {
    return {
      error_code: "HTTP_ERROR",
      message: `Request failed (${res.status})`,
    };
  }
}

// Some mobile browsers support AbortController but lack the static signal helpers.
function requestSignal(ms: number, parent?: AbortSignal | null): AbortSignal {
  if (parent?.aborted) return parent;
  if (typeof AbortSignal.timeout === "function") {
    if (!parent) return AbortSignal.timeout(ms);
    if (typeof AbortSignal.any === "function") {
      return AbortSignal.any([parent, AbortSignal.timeout(ms)]);
    }
  }
  const controller = new AbortController();
  const abort = () => controller.abort();
  const timer = setTimeout(abort, ms);
  parent?.addEventListener("abort", abort, { once: true });
  controller.signal.addEventListener("abort", () => {
    clearTimeout(timer);
    parent?.removeEventListener("abort", abort);
  }, { once: true });
  return controller.signal;
}

export async function refreshSessionToken(): Promise<AuthResponse | null> {
  if (refreshPromise) {
    return refreshPromise;
  }
  refreshPromise = (async () => {
    const version = tokenVersion;
    try {
      const res = await fetch(`${API_BASE}/auth/refresh`, {
        method: "POST",
        credentials: "include",
        signal: requestSignal(20_000),
      });
      if (!res.ok) {
        if (version === tokenVersion) setAccessToken(null);
        return null;
      }
      const data = (await res.json()) as AuthResponse;
      if (version !== tokenVersion) return null;
      setAccessToken(data.access_token);
      return data;
    } catch {
      return null;
    } finally {
      refreshPromise = null;
    }
  })();
  return refreshPromise;
}

export async function apiFetch<T>(
  path: string,
  options: RequestInit = {},
  retryOnAuth = true
): Promise<T> {
  const headers = new Headers(options.headers);
  if (inMemoryAccessToken) {
    headers.set("Authorization", `Bearer ${inMemoryAccessToken}`);
  }
  if (options.body && !(options.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const res = await fetch(`${API_BASE}${path}`, {
    ...options,
    signal: requestSignal(60_000, options.signal),
    headers,
    credentials: "include",
  });

  if (res.status === 401 && retryOnAuth && (!path.startsWith("/auth/") || path === "/auth/me")) {
    const refreshed = await refreshSessionToken();
    if (refreshed) {
      return apiFetch<T>(path, options, false);
    }
  }

  if (!res.ok) {
    const errPayload = await parseErrorResponse(res);
    throw new ApiClientError(res.status, errPayload);
  }

  if (res.status === 204) {
    return undefined as T;
  }
  return (await res.json()) as T;
}

export const authApi = {
  register(username: string, password: string): Promise<AuthResponse> {
    return apiFetch<AuthResponse>("/auth/register", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    });
  },
  login(username: string, password: string): Promise<AuthResponse> {
    return apiFetch<AuthResponse>("/auth/login", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    });
  },
  logout(): Promise<void> {
    return apiFetch<void>("/auth/logout", { method: "POST" });
  },
  me(): Promise<UserProfile> {
    return apiFetch<UserProfile>("/auth/me");
  },
};

export const documentsApi = {
  list(): Promise<DocumentSummary[]> {
    return apiFetch<DocumentSummary[]>("/documents");
  },
  get(docId: string, signal?: AbortSignal): Promise<DocumentDetail> {
    return apiFetch<DocumentDetail>(`/documents/${docId}`, { signal });
  },
  initiate(
    payload: { filename: string; file_size_bytes: number; sha256_hash: string },
    idempotencyKey: string
  ): Promise<InitiateUploadResponse> {
    return apiFetch<InitiateUploadResponse>("/documents/initiate", {
      method: "POST",
      headers: { "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(payload),
    });
  },
  async uploadToSasUrl(
    uploadUrl: string,
    headers: Record<string, string>,
    file: File
  ): Promise<void> {
    const res = await fetch(uploadUrl, {
      method: "PUT",
      headers,
      body: file,
    });
    if (!res.ok) {
      throw new ApiClientError(res.status, {
        error_code: "BLOB_UPLOAD_FAILED",
        message: "Direct upload to Azure storage failed. Please retry.",
      });
    }
  },
  confirm(docId: string): Promise<ConfirmUploadResponse> {
    return apiFetch<ConfirmUploadResponse>(`/documents/${docId}/confirm`, {
      method: "POST",
    });
  },
  delete(docId: string): Promise<void> {
    return apiFetch<void>(`/documents/${docId}`, { method: "DELETE" });
  },
  chunksByPage(docId: string, page: number, signal?: AbortSignal): Promise<ChunkCitationSnippet[]> {
    return apiFetch<ChunkCitationSnippet[]>(`/documents/${docId}/chunks?page=${page}`, { signal });
  },
  eventsUrl(docId: string): string {
    return `${API_BASE}/documents/${docId}/events`;
  },
};

export const chatApi = {
  history(docId: string, signal?: AbortSignal): Promise<ChatHistoryResponse> {
    return apiFetch<ChatHistoryResponse>(`/documents/${docId}/chat`, { signal });
  },
  streamUrl(docId: string): string {
    return `${API_BASE}/documents/${docId}/chat/stream`;
  },
};

export function buildApiErrorFromResponse(res: Response): Promise<ApiErrorPayload> {
  return parseErrorResponse(res);
}

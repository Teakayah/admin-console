import type {
  ActionDispatchResult,
  AuditQueryResponse,
  BrandProfile,
  EnvironmentSummary,
  MockPersona,
  OverviewResponse,
  SessionStatus,
  UserProfile,
} from "./types";

let _inMemoryCsrfToken = "";

export function setInMemoryCsrfToken(token?: string | null): void {
  _inMemoryCsrfToken = token || "";
}

function getCookie(name: string): string {
  const prefix = `${name}=`;
  const parts = document.cookie.split(";");
  for (const part of parts) {
    const trimmed = part.trim();
    if (trimmed.startsWith(prefix)) {
      return decodeURIComponent(trimmed.slice(prefix.length));
    }
  }
  return "";
}

async function requestJson<T>(
  url: string,
  options: {
    method?: string;
    body?: unknown;
    targetEnv?: string;
    idempotencyKey?: string;
  } = {}
): Promise<T> {
  const method = (options.method || "GET").toUpperCase();
  const headers: Record<string, string> = {
    Accept: "application/json",
  };
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
  }
  if (method !== "GET" && method !== "HEAD" && method !== "OPTIONS") {
    const csrf = getCookie("ac_csrf_token") || _inMemoryCsrfToken;
    if (csrf) {
      headers["X-CSRF-Token"] = csrf;
    }
    if (options.targetEnv) {
      headers["X-Target-Environment"] = options.targetEnv;
    }
    if (options.idempotencyKey) {
      headers["Idempotency-Key"] = options.idempotencyKey;
    }
  }

  const resp = await fetch(url, {
    method,
    headers,
    credentials: "same-origin",
    body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
  });

  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`;
    try {
      const errJson = await resp.json();
      if (errJson && errJson.detail !== undefined) {
        detail = typeof errJson.detail === "string" ? errJson.detail : JSON.stringify(errJson.detail);
      }
    } catch {
      // ignore parse errors
    }
    throw new Error(detail);
  }
  return resp.json() as Promise<T>;
}

export const api = {
  async getSessionStatus(): Promise<SessionStatus> {
    const res = await requestJson<SessionStatus>("/api/v1/auth/session-status");
    setInMemoryCsrfToken(res.user?.csrf_token);
    return res;
  },
  getMockPersonas(): Promise<MockPersona[]> {
    return requestJson<MockPersona[]>("/api/v1/auth/mock-personas");
  },
  async mockLogin(persona: string): Promise<UserProfile> {
    const user = await requestJson<UserProfile>("/api/v1/auth/mock-login", {
      method: "POST",
      body: { persona },
    });
    setInMemoryCsrfToken(user.csrf_token);
    return user;
  },
  async logout(): Promise<{ status: string; logout_url?: string | null }> {
    const res = await requestJson<{ status: string; logout_url?: string | null }>(
      "/api/v1/auth/logout",
      { method: "POST" }
    );
    setInMemoryCsrfToken("");
    return res;
  },
  listEnvironments(): Promise<EnvironmentSummary[]> {
    return requestJson<EnvironmentSummary[]>("/api/v1/console/environments");
  },
  getOverview(env: string): Promise<OverviewResponse> {
    return requestJson<OverviewResponse>(`/api/v1/console/overview?env=${encodeURIComponent(env)}`);
  },
  getAudit(
    env: string,
    filters: { correlation_id?: string; service?: string; actor?: string; action?: string; outcome?: string }
  ): Promise<AuditQueryResponse> {
    const q = new URLSearchParams({ env });
    if (filters.correlation_id) q.set("correlation_id", filters.correlation_id);
    if (filters.service) q.set("service", filters.service);
    if (filters.actor) q.set("actor", filters.actor);
    if (filters.action) q.set("action", filters.action);
    if (filters.outcome) q.set("outcome", filters.outcome);
    return requestJson<AuditQueryResponse>(`/api/v1/console/audit?${q.toString()}`);
  },
  getActiveBrand(env: string): Promise<BrandProfile> {
    return requestJson<BrandProfile>(`/api/v1/console/brand/active?env=${encodeURIComponent(env)}`);
  },
  dispatchOperation(
    path: string,
    env: string,
    idempotencyKey?: string,
    body?: unknown
  ): Promise<ActionDispatchResult> {
    return requestJson<ActionDispatchResult>(`${path}?env=${encodeURIComponent(env)}`, {
      method: "POST",
      targetEnv: env,
      idempotencyKey,
      body,
    });
  },
  listExports(env: string): Promise<unknown> {
    return requestJson(`/api/v1/console/table-api/exports?env=${encodeURIComponent(env)}`);
  },
  listBrandProfiles(env: string): Promise<unknown> {
    return requestJson(`/api/v1/console/brand/profiles?env=${encodeURIComponent(env)}`);
  },
  previewBrand(env: string, payload: unknown): Promise<ActionDispatchResult> {
    return requestJson<ActionDispatchResult>(`/api/v1/console/brand/preview?env=${encodeURIComponent(env)}`, {
      method: "POST",
      targetEnv: env,
      body: payload,
    });
  },
  publishBrand(env: string, payload: unknown, idempotencyKey?: string): Promise<ActionDispatchResult> {
    return requestJson<ActionDispatchResult>(`/api/v1/console/brand/publish?env=${encodeURIComponent(env)}`, {
      method: "POST",
      targetEnv: env,
      idempotencyKey,
      body: payload,
    });
  },
  restoreBrand(env: string, version: number, idempotencyKey?: string): Promise<ActionDispatchResult> {
    return requestJson<ActionDispatchResult>(
      `/api/v1/console/brand/restore/${version}?env=${encodeURIComponent(env)}`,
      { method: "POST", targetEnv: env, idempotencyKey }
    );
  },
  resetBrand(env: string, idempotencyKey?: string): Promise<ActionDispatchResult> {
    return requestJson<ActionDispatchResult>(`/api/v1/console/brand/reset?env=${encodeURIComponent(env)}`, {
      method: "POST",
      targetEnv: env,
      idempotencyKey,
    });
  },
  listAccessRequests(env: string): Promise<unknown> {
    return requestJson(`/api/v1/console/access-requests?env=${encodeURIComponent(env)}`);
  },
  decideAccessRequest(
    env: string,
    requestId: string,
    status: "approved" | "rejected",
    idempotencyKey?: string
  ): Promise<ActionDispatchResult> {
    return requestJson<ActionDispatchResult>(
      `/api/v1/console/access-requests/${encodeURIComponent(requestId)}?env=${encodeURIComponent(env)}`,
      { method: "PUT", targetEnv: env, idempotencyKey, body: { status } }
    );
  },
  listDatasets(env: string): Promise<unknown> {
    return requestJson(`/api/v1/console/table-api/datasets?env=${encodeURIComponent(env)}`);
  },
  saveDataset(env: string, payload: unknown, idempotencyKey?: string): Promise<ActionDispatchResult> {
    return requestJson<ActionDispatchResult>(`/api/v1/console/table-api/datasets?env=${encodeURIComponent(env)}`, {
      method: "POST",
      targetEnv: env,
      idempotencyKey,
      body: payload,
    });
  },
  listWorkloads(env: string): Promise<unknown> {
    return requestJson(`/api/v1/console/table-api/workloads?env=${encodeURIComponent(env)}`);
  },
  createWorkload(env: string, payload: unknown, idempotencyKey?: string): Promise<ActionDispatchResult> {
    return requestJson<ActionDispatchResult>(`/api/v1/console/table-api/workloads?env=${encodeURIComponent(env)}`, {
      method: "POST",
      targetEnv: env,
      idempotencyKey,
      body: payload,
    });
  },
  revokeWorkload(env: string, workloadId: string, idempotencyKey?: string): Promise<ActionDispatchResult> {
    return requestJson<ActionDispatchResult>(
      `/api/v1/console/table-api/workloads/${encodeURIComponent(workloadId)}?env=${encodeURIComponent(env)}`,
      { method: "DELETE", targetEnv: env, idempotencyKey }
    );
  },
  getQuotas(env: string): Promise<unknown> {
    return requestJson(`/api/v1/console/table-api/quotas?env=${encodeURIComponent(env)}`);
  },
  updateQuotas(env: string, payload: unknown, idempotencyKey?: string): Promise<ActionDispatchResult> {
    return requestJson<ActionDispatchResult>(`/api/v1/console/table-api/quotas?env=${encodeURIComponent(env)}`, {
      method: "PUT",
      targetEnv: env,
      idempotencyKey,
      body: payload,
    });
  },
  getOnboarding(env: string): Promise<Record<string, unknown>> {
    return requestJson(`/api/v1/console/table-api/onboarding?env=${encodeURIComponent(env)}`);
  },
};

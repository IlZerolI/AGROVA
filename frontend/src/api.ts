import type {
  Activity,
  Cycle,
  Farm,
  Field,
  Recommendation,
  SceneSummary,
  SoilObservation,
  SyncResult,
  WeatherResponse,
} from "./types";

const BASE = import.meta.env.VITE_API_URL ?? "";

let token: string | null = localStorage.getItem("agrova.token");

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

export function setToken(value: string | null) {
  token = value;
  if (value) localStorage.setItem("agrova.token", value);
  else localStorage.removeItem("agrova.token");
}

export function getToken() {
  return token;
}

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers || {});
  if (token) headers.set("Authorization", `Bearer ${token}`);
  if (options.body && !(options.body instanceof FormData)) {
    headers.set("Content-Type", "application/json");
  }
  const res = await fetch(`${BASE}${path}`, { ...options, headers });
  if (res.status === 401) {
    setToken(null);
    throw new ApiError("Session expired. Please log in again.", 401);
  }
  if (!res.ok) {
    let detail = "Request failed";
    try {
      const body = await res.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail ?? body);
    } catch {
      try { detail = await res.text(); } catch { /* keep default */ }
    }
    throw new ApiError(detail, res.status);
  }
  if (res.status === 204) return undefined as T;
  const text = await res.text();
  if (!text) return undefined as T;
  const ct = res.headers.get("content-type") || "";
  return (ct.includes("application/json") ? JSON.parse(text) : text) as T;
}

export type LoginResponse = {
  access_token?: string;
  token_type?: string;
  user?: any;
  mfa_required?: boolean;
  mfa_token?: string;
  requires_email_verification?: boolean;
  verification_url?: string;
  reset_url?: string;
  message?: string;
};

export const api = {
  login: (username: string, password: string) =>
    request<LoginResponse>("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    }),

  mfaVerify: (mfaToken: string, code: string) =>
    request<LoginResponse>("/api/auth/mfa/verify", {
      method: "POST",
      body: JSON.stringify({ mfa_token: mfaToken, code }),
    }),

  me: () => request<any>("/api/auth/me"),

  register: (username: string, password: string, email?: string, displayName?: string) =>
    request<LoginResponse>("/api/auth/register", {
      method: "POST",
      body: JSON.stringify({ username, password, email, display_name: displayName ?? username }),
    }),

  requestPasswordReset: (email: string) =>
    request<{ message: string; reset_url?: string }>("/api/auth/password-reset/request", {
      method: "POST",
      body: JSON.stringify({ email }),
    }),

  confirmPasswordReset: (token: string, newPassword: string) =>
    request<{ reset: boolean }>("/api/auth/password-reset/confirm", {
      method: "POST",
      body: JSON.stringify({ token, new_password: newPassword }),
    }),

  requestEmailVerification: (email: string) =>
    request<{ message: string; verification_url?: string }>("/api/auth/email-verify/request", {
      method: "POST",
      body: JSON.stringify({ email }),
    }),

  confirmEmailVerification: (token: string) =>
    request<{ verified: boolean }>("/api/auth/email-verify/confirm", {
      method: "POST",
      body: JSON.stringify({ token }),
    }),

  bootstrap: () => request<any>("/api/bootstrap"),

  farms: () => request<Farm[]>("/api/farms"),

  createFarm: (name: string, region: string) =>
    request<Farm>("/api/farms", { method: "POST", body: JSON.stringify({ name, region }) }),

  farmFields: (farmId: string) => request<Field[]>(`/api/farms/${farmId}/fields`),

  createField: (farmId: string, name: string, description: string, geometry: any) =>
    request<Field>(`/api/farms/${farmId}/fields`, {
      method: "POST",
      body: JSON.stringify({ name, description, geometry }),
    }),

  updateField: (fieldId: string, payload: Record<string, unknown>) =>
    request<Field>(`/api/fields/${fieldId}`, { method: "PATCH", body: JSON.stringify(payload) }),

  deleteField: (fieldId: string) => request<{ deleted: string }>(`/api/fields/${fieldId}`, { method: "DELETE" }),

  field: (fieldId: string) => request<any>(`/api/fields/${fieldId}`).then((d) => d.field ?? d),

  cycles: (fieldId: string) => request<Cycle[]>(`/api/fields/${fieldId}/cycles`),

  createCycle: (fieldId: string, payload: Record<string, unknown>) =>
    request<Cycle>(`/api/fields/${fieldId}/cycles`, { method: "POST", body: JSON.stringify(payload) }),

  harvest: (cycleId: string, cyclePayload: Record<string, unknown>, quantity: number, unit: string, date: string) =>
    request<Cycle>(`/api/cycles/${cycleId}/harvest`, {
      method: "POST",
      body: JSON.stringify({ ...cyclePayload, quantity, unit, harvest_date: date }),
    }),

  soil: (fieldId: string) => request<SoilObservation[]>(`/api/fields/${fieldId}/soil`),

  addSoil: (fieldId: string, payload: Record<string, unknown>) =>
    request<SoilObservation>(`/api/fields/${fieldId}/soil`, { method: "POST", body: JSON.stringify(payload) }),

  activities: (fieldId: string) => request<Activity[]>(`/api/fields/${fieldId}/activities`),

  addActivity: (fieldId: string, payload: Record<string, unknown>) =>
    request<Activity>(`/api/fields/${fieldId}/activities`, { method: "POST", body: JSON.stringify(payload) }),

  weather: (fieldId: string, days = 7, pastDays = 7) =>
    request<WeatherResponse>(`/api/fields/${fieldId}/weather?days=${days}&past_days=${pastDays}`),

  waterBalance: (fieldId: string, days = 7, kc = 1.0, taw = 100) =>
    request<any>(`/api/fields/${fieldId}/water-balance?days=${days}&kc=${kc}&taw_mm=${taw}`),

  recommendations: (fieldId: string) => request<{ recommendations: Recommendation[] }>(`/api/fields/${fieldId}/recommendations`),

  farmRecommendations: (farmId: string) => request<{ recommendations: Recommendation[] }>(`/api/farms/${farmId}/recommendations`),

  scenes: (fieldId: string) => request<SceneSummary[]>(`/api/fields/${fieldId}/satellite`),

  satelliteSearch: (fieldId: string, start: string, end: string, maxCloudCover?: number, limit = 24) => {
    const qs = new URLSearchParams({ start, end, limit: String(limit) });
    if (maxCloudCover !== undefined && maxCloudCover !== null) qs.set("max_cloud_cover", String(maxCloudCover));
    return request<any>(`/api/fields/${fieldId}/satellite/search?${qs.toString()}`);
  },

  satelliteLoad: (fieldId: string, body: Record<string, unknown>) =>
    request<any>(`/api/fields/${fieldId}/satellite/load`, { method: "POST", body: JSON.stringify(body) }),

  satelliteScenes: (fieldId: string) =>
    request<any>(`/api/fields/${fieldId}/satellite/scenes`),

  satelliteCompare: (fieldId: string, sceneA: string, sceneB: string, index = "ndvi") =>
    request<any>(`/api/fields/${fieldId}/satellite/compare?scene_a=${sceneA}&scene_b=${sceneB}&index=${index}`),

  weatherHistory: (fieldId: string, days = 90, force = false) =>
    request<any>(`/api/fields/${fieldId}/weather/history?days=${days}${force ? "&force=true" : ""}`),

  analytics: (fieldId: string) => request<any>(`/api/fields/${fieldId}/analytics`),

  recommendationRun: (fieldId: string, days = 14) =>
    request<any>(`/api/fields/${fieldId}/recommendations/run`, { method: "POST", body: JSON.stringify({ days }) }),

  recommendationRuns: (fieldId: string) => request<any>(`/api/fields/${fieldId}/recommendations/runs`),

  recommendationCompare: (fieldId: string, runId: string, previousRunId?: string) =>
    request<any>(`/api/fields/${fieldId}/recommendations/runs/${runId}/compare${previousRunId ? `?previous_run_id=${previousRunId}` : ""}`),

  createReport: (fieldId: string) => request<any>(`/api/fields/${fieldId}/reports`, { method: "POST" }),

  listReports: (fieldId: string) => request<any>(`/api/fields/${fieldId}/reports`),

  report: (fieldId: string, reportId: string) => request<any>(`/api/fields/${fieldId}/reports/${reportId}`),

  exportReport: (fieldId: string, reportId: string, format: "json" | "csv") => {
    const path = `/api/fields/${fieldId}/reports/${reportId}/export?format=${format}`;
    return fetch(`${BASE}${path}`, { headers: token ? { Authorization: `Bearer ${token}` } : {} })
      .then(async (res) => {
        if (!res.ok) throw new ApiError("Report export failed", res.status);
        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = `agrova-report-${reportId}.${format}`;
        a.click();
        URL.revokeObjectURL(url);
      });
  },

  ingestTiff: (fieldId: string, file: File, acquiredAt?: string) => {
    const form = new FormData();
    form.append("file", file);
    if (acquiredAt) form.append("acquired_at", acquiredAt);
    form.append("provider", "manual-upload");
    return request<any>(`/api/fields/${fieldId}/satellite/ingest-tif`, { method: "POST", body: form });
  },

  exportDownload: (farmId: string, entity: string, format: "json" | "csv") => {
    const path = `/api/farms/${farmId}/export?entity=${encodeURIComponent(entity)}&format=${format}`;
    return fetch(`${BASE}${path}`, { headers: token ? { Authorization: `Bearer ${token}` } : {} })
      .then(async (res) => {
        if (!res.ok) throw new ApiError("Export failed", res.status);
        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = `agrova-${farmId}-${entity}.${format}`;
        a.click();
        URL.revokeObjectURL(url);
      });
  },

  mfaSetup: () => request<any>("/api/auth/2fa/setup", { method: "POST" }),
  mfaEnable: (password: string, code: string) =>
    request<any>("/api/auth/2fa/enable", { method: "POST", body: JSON.stringify({ password, code }) }),
  mfaDisable: (password: string) =>
    request<any>("/api/auth/2fa/disable", { method: "POST", body: JSON.stringify({ password }) }),
  passwordChange: (currentPassword: string, newPassword: string) =>
    request<any>("/api/auth/password-change", { method: "POST", body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }) }),
  logout: () => request<any>("/api/auth/logout", { method: "POST" }),
  logoutAll: () => request<any>("/api/auth/logout-all", { method: "POST" }),
  audit: (limit = 100) => request<any[]>(`/api/audit?limit=${limit}`),
  exportAudit: (format: "json" | "csv", limit = 500) =>
    request<any>(`/api/audit/export?format=${format}&limit=${limit}`),
  alertRules: () => request<any[]>("/api/alert-rules"),
  createAlertRule: (payload: Record<string, unknown>) =>
    request<any>("/api/alert-rules", { method: "POST", body: JSON.stringify(payload) }),
  evaluateAlert: (ruleId: string, fieldId?: string) =>
    request<any>(`/api/alert-rules/${ruleId}/evaluate${fieldId ? `?field_id=${fieldId}` : ""}`, { method: "POST" }),
  alerts: (limit = 100) => request<any[]>(`/api/alerts?limit=${limit}`),
  feedback: (fieldId?: string) => request<any[]>(`/api/recommendations/feedback${fieldId ? `?field_id=${fieldId}` : ""}`),
  addFeedback: (payload: Record<string, unknown>) =>
    request<any>("/api/recommendations/feedback", { method: "POST", body: JSON.stringify(payload) }),
  notifications: (limit = 100) => request<any[]>(`/api/notifications?limit=${limit}`),
  readNotification: (notificationId: string) =>
    request<any>(`/api/notifications/${notificationId}/read`, { method: "POST" }),
  readAllNotifications: () => request<any>("/api/notifications/read-all", { method: "POST" }),
  jobs: (limit = 50) => request<any[]>(`/api/jobs?limit=${limit}`),
  createJob: (payload: Record<string, unknown>) =>
    request<any>("/api/jobs", { method: "POST", body: JSON.stringify(payload) }),
  job: (jobId: string) => request<any>(`/api/jobs/${jobId}`),
  compareFields: (fieldIds: string[]) =>
    request<any>("/api/fields/compare", { method: "POST", body: JSON.stringify({ field_ids: fieldIds }) }),
  compareCycles: (cycleIds: string[]) =>
    request<any>("/api/cycles/compare", { method: "POST", body: JSON.stringify({ cycle_ids: cycleIds }) }),
  fieldQuality: (fieldId: string) => request<any>(`/api/fields/${fieldId}/quality`),
  reportRevisions: (fieldId: string, reportId: string) =>
    request<any[]>(`/api/fields/${fieldId}/reports/${reportId}/revisions`),
  addReportRevision: (fieldId: string, reportId: string, payload: Record<string, unknown>) =>
    request<any>(`/api/fields/${fieldId}/reports/${reportId}/revisions`, { method: "POST", body: JSON.stringify({ payload }) }),
  revisionDiff: (fieldId: string, reportId: string, fromVersion: number, toVersion: number) =>
    request<any>(`/api/fields/${fieldId}/reports/${reportId}/revisions/diff?from_version=${fromVersion}&to_version=${toVersion}`),
  accountExport: (password: string) =>
    request<any>("/api/account/export", { method: "POST", body: JSON.stringify({ password }) }),
  accountDelete: (password: string, confirm: string) =>
    request<any>("/api/account/delete", { method: "POST", body: JSON.stringify({ password, confirm }) }),

  syncPull: (since = "1970-01-01T00:00:00Z") =>
    request<any>(`/api/sync/pull?since=${encodeURIComponent(since)}`),

  syncPush: (deviceId: string, changes: any[]) =>
    request<SyncResult>("/api/sync/push", { method: "POST", body: JSON.stringify({ device_id: deviceId, changes }) }),
};

// ---------------------------------------------------------------------------
// Offline mutation queue: if a request fails before reaching the server, the
// change is stored locally and retried on the next successful flush.
// ---------------------------------------------------------------------------
const QUEUE_KEY = "agrova.sync_queue";
const DEVICE_KEY = "agrova.device_id";

export type QueuedChange = {
  entity: string;
  record_id: string;
  payload: Record<string, unknown>;
  client_updated_at: string;
};

function deviceId(): string {
  let id = localStorage.getItem(DEVICE_KEY);
  if (!id) {
    id = (crypto.randomUUID?.() ?? String(Date.now() + Math.random())).toString();
    localStorage.setItem(DEVICE_KEY, id);
  }
  return id;
}

export function queueChange(change: QueuedChange): void {
  const q = JSON.parse(localStorage.getItem(QUEUE_KEY) || "[]");
  q.push(change);
  localStorage.setItem(QUEUE_KEY, JSON.stringify(q));
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.ready
      .then((registration) => (registration as unknown as { sync?: { register(tag: string): Promise<void> } }).sync?.register("agrova-sync"))
      .catch(() => { /* Background Sync is a progressive enhancement. */ });
  }
}

export function pendingChanges(): QueuedChange[] {
  try {
    return JSON.parse(localStorage.getItem(QUEUE_KEY) || "[]");
  } catch {
    return [];
  }
}

export function clearQueue(): void {
  localStorage.removeItem(QUEUE_KEY);
}

export async function flushQueue(): Promise<SyncResult> {
  const q = pendingChanges();
  if (!q.length) return { applied: [], conflicts: [], server_time: new Date().toISOString() };
  const res = await api.syncPush(deviceId(), q);
  const applied = new Set(res.applied);
  const remaining = q.filter((c) => !applied.has(`${c.entity}:${c.record_id}`));
  localStorage.setItem(QUEUE_KEY, JSON.stringify(remaining));
  return res;
}

export async function mutateOrQueue<T>(
  fn: () => Promise<T>,
  change: QueuedChange,
): Promise<T> {
  try {
    return await fn();
  } catch (err) {
    if (err instanceof ApiError && err.status >= 400 && err.status < 500) throw err;
    queueChange(change);
    throw new ApiError("Saved offline. It will sync when the connection returns.", 0);
  }
}
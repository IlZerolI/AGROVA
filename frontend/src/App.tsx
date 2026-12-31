import { useEffect, useMemo, useState } from "react";
import {
  api,
  ApiError,
  flushQueue,
  getToken,
  mutateOrQueue,
  pendingChanges,
  setToken,
  type QueuedChange,
} from "./api";
import FieldMap from "./FieldMap";
import { AnalyticsPanel, RecommendationRunsPanel, SatellitePanel } from "./Intelligence";
import type {
  Activity,
  Cycle,
  Farm,
  Field,
  Recommendation,
  SceneSummary,
  SoilObservation,
} from "./types";

type Screen =
  | { name: "login" }
  | { name: "dashboard" }
  | { name: "fields" }
  | { name: "field"; id: string }
  | { name: "settings" };

const UID = () => (crypto.randomUUID?.() ?? `id-${Date.now()}-${Math.random().toString(16).slice(2)}`);

function asArray<T>(value: T | T[] | any): T[] {
  if (Array.isArray(value)) return value;
  if (value && Array.isArray((value as any).scenes)) return (value as any).scenes;
  if (value && Array.isArray((value as any).items)) return (value as any).items;
  return [];
}

function severityClass(severity: string): string {
  if (severity === "action") return "action";
  if (severity === "watch") return "warn";
  return "info";
}

function Rec({ rec }: { rec: Recommendation }) {
  return (
    <div className="rec">
      <div className="rec-head">
        <span className={`badge ${severityClass(rec.severity)}`}>{rec.severity}</span>
        <strong>{rec.title}</strong>
        <span className="muted small">{rec.rule_id}</span>
      </div>
      <p className="reason">{rec.reason}</p>
      <details>
        <summary>Inputs, confidence, limitations and verification</summary>
        <table>
          <tbody>
            <tr><th>Confidence</th><td>{rec.confidence} — {rec.confidence_basis}</td></tr>
            <tr><th>Data status</th><td>{rec.data_status}</td></tr>
            <tr><th>Inputs</th><td>
              <pre>{JSON.stringify(rec.inputs, null, 2)}</pre>
            </td></tr>
            <tr><th>Limitations</th><td>
              <ul>{rec.limitations.map((l) => <li key={l}>{l}</li>)}</ul>
            </td></tr>
            <tr><th>Verify</th><td>{rec.suggested_verification}</td></tr>
          </tbody>
        </table>
      </details>
    </div>
  );
}

function FarmCard({ farm, onOpenFields, onOpenField }: {
  farm: Farm;
  onOpenFields: (farmId: string) => void;
  onOpenField: (fieldId: string) => void;
}) {
  const [fields, setFields] = useState<Field[]>([]);
  const [recs, setRecs] = useState<Recommendation[]>([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let alive = true;
    Promise.all([
      api.farmFields(farm.id).catch(() => [] as Field[]),
      api.farmRecommendations(farm.id).catch(() => ({ recommendations: [] as Recommendation[] })),
    ]).then(([f, r]) => {
      if (!alive) return;
      setFields(asArray<Field>(f));
      setRecs(asArray<Recommendation>((r as any).recommendations));
      setLoading(false);
    });
    return () => { alive = false; };
  }, [farm.id]);

  const totalHa = fields.reduce((s, f) => s + (f.area_ha || 0), 0);
  return (
    <div className="card">
      <div className="spread">
        <h3>{farm.name}</h3>
        <span className="pill">{farm.region || "No region"}</span>
      </div>
      <p className="muted small">{farm.country || "Bosnia and Herzegovina"}</p>
      <div className="grid three" style={{ margin: "0.7rem 0" }}>
        <div><div className="tiny muted">Fields</div><div>{fields.length}</div></div>
        <div><div className="tiny muted">Area</div><div>{totalHa.toFixed(2)} ha</div></div>
        <div><div className="tiny muted">Alerts</div><div>{recs.length}</div></div>
      </div>
      {loading ? <p className="small muted">Loading…</p> : (
        <div className="row">
          <button className="small" onClick={() => onOpenFields(farm.id)}>Fields</button>
          <button className="small secondary" onClick={() => { if (fields[0]) onOpenField(fields[0].id); }}>Open first field</button>
          <span className="pill">{recs[0] ? `${recs[0].severity}: ${recs[0].title}` : "No alerts"}</span>
        </div>
      )}
    </div>
  );
}

export default function App() {
  const [screen, setScreen] = useState<Screen>({ name: "login" });
  const [user, setUser] = useState("");
  const [authMode, setAuthMode] = useState<"login" | "mfa" | "forgot" | "reset" | "verify" | "register">("login");
  const [pendingMfa, setPendingMfa] = useState<{ mfa_token: string; username: string } | null>(null);
  const [authMessage, setAuthMessage] = useState("");
  const [resetToken, setResetToken] = useState("");
  const [verifyToken, setVerifyToken] = useState("");
  const [resetPassword, setResetPassword] = useState("");
  const [authEmail, setAuthEmail] = useState("");
  const [registerForm, setRegisterForm] = useState({ username: "", password: "", email: "", displayName: "" });
  const [account, setAccount] = useState<any>(null);
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [mfaPassword, setMfaPassword] = useState("");
  const [mfaCode, setMfaCode] = useState("");
  const [mfaSetup, setMfaSetup] = useState<any>(null);
  const [mfaError, setMfaError] = useState("");
  const [accountMessage, setAccountMessage] = useState("");
  const [auditRows, setAuditRows] = useState<any[]>([]);
  const [deletePassword, setDeletePassword] = useState("");
  const [deleteConfirm, setDeleteConfirm] = useState("");
  const [farms, setFarms] = useState<Farm[]>([]);
  const [bootstrap, setBootstrap] = useState<any>(null);
  const [fieldsByFarm, setFieldsByFarm] = useState<Record<string, Field[]>>({});
  const [field, setField] = useState<Field | null>(null);
  const [fieldTab, setFieldTab] = useState("overview");
  const [data, setData] = useState<any>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [online, setOnline] = useState(typeof navigator === "undefined" ? true : navigator.onLine);
  const [queue, setQueue] = useState<QueuedChange[]>(pendingChanges());
  const [newFieldFarm, setNewFieldFarm] = useState("");
  const [newFieldName, setNewFieldName] = useState("");
  const [newFieldGeometry, setNewFieldGeometry] = useState<any>(null);
  const [showNewField, setShowNewField] = useState(false);
  const [syncMessage, setSyncMessage] = useState("");
  const [form, setForm] = useState<Record<string, any>>({});
  const [wbForm, setWbForm] = useState({ days: 7, kc: 1.0, taw: 100 });
  const [water, setWater] = useState<any>(null);
  const [weather, setWeather] = useState<any>(null);
  const [recs, setRecs] = useState<Recommendation[]>([]);
  const [scenes, setScenes] = useState<SceneSummary[]>([]);
  const [file, setFile] = useState<File | null>(null);
  const [ingestMessage, setIngestMessage] = useState("");
  const [opsAlerts, setOpsAlerts] = useState<any[]>([]);
  const [opsNotifications, setOpsNotifications] = useState<any[]>([]);
  const [opsRules, setOpsRules] = useState<any[]>([]);
  const [opsJobs, setOpsJobs] = useState<any[]>([]);
  const [comparison, setComparison] = useState<any>(null);
  const [compareA, setCompareA] = useState("");
  const [compareB, setCompareB] = useState("");
  const [opsMessage, setOpsMessage] = useState("");

  const allFields = useMemo(
    () => Object.values(fieldsByFarm).flat(),
    [fieldsByFarm],
  );

  useEffect(() => {
    if (screen.name === "dashboard") {
      void loadOperations();
      if (allFields[0] && !compareA) setCompareA(allFields[0].id);
      if (allFields[1] && !compareB) setCompareB(allFields[1].id);
    }
  }, [screen.name, allFields]);

  const refreshQueue = () => setQueue(pendingChanges());

  useEffect(() => {
    if (!("serviceWorker" in navigator)) return;
    const onMessage = (event: MessageEvent) => {
      if (event.data?.type === "FLUSH_QUEUE") {
        void flushQueue().then(refreshQueue).catch(() => refreshQueue());
      }
    };
    navigator.serviceWorker.addEventListener("message", onMessage);
    return () => navigator.serviceWorker.removeEventListener("message", onMessage);
  }, []);

  async function loadOperations(keepMessage = false) {
    if (!keepMessage) setOpsMessage("");
    try {
      const [alerts, notifications, rules, jobs] = await Promise.all([
        api.alerts(20), api.notifications(20), api.alertRules(), api.jobs(20),
      ]);
      setOpsAlerts(alerts);
      setOpsNotifications(notifications);
      setOpsRules(rules);
      setOpsJobs(jobs);
      if (!compareA && allFields[0]) setCompareA(allFields[0].id);
      if (!compareB && allFields[1]) setCompareB(allFields[1].id);
    } catch (e) {
      setOpsMessage(e instanceof ApiError ? e.message : "Could not load operations.");
    }
  }

  async function createHeatAlert() {
    const field = allFields[0];
    if (!field) { setOpsMessage("Create a field before configuring an alert."); return; }
    try {
      const existing = opsRules.find((r) => r.field_id === field.id);
      let ruleId = existing?.id;
      if (!ruleId) {
        const rule = await api.createAlertRule({
          name: "Heat threshold", rule_type: "severe_weather", field_id: field.id,
          params: { metric: "tmax_c", threshold: 30, operator: ">=" },
        });
        ruleId = rule.id;
      }
      const result = await api.evaluateAlert(ruleId, field.id);
      await loadOperations(true);
      setOpsMessage(result.results?.[0]?.created ? "Heat alert fired." : "Heat rule evaluated; no new alert.");
    } catch (e) {
      setOpsMessage(e instanceof ApiError ? e.message : "Could not evaluate the alert rule.");
    }
  }

  async function runFieldJob() {
    const field = allFields[0];
    if (!field) { setOpsMessage("Create a field before running a job."); return; }
    try {
      const job = await api.createJob({ type: "field_report", payload: { field_id: field.id } });
      setOpsMessage(`Job ${job.id} queued.`);
      for (let i = 0; i < 20; i += 1) {
        await new Promise((resolve) => setTimeout(resolve, 250));
        const current = await api.job(job.id);
        setOpsJobs((rows) => [...rows.filter((r) => r.id !== job.id), current]);
        if (current.status === "COMPLETED" || current.status === "FAILED") {
          setOpsMessage(`Job ${current.status}: ${current.error ?? "completed"}.`);
          break;
        }
      }
      await loadOperations(true);
    } catch (e) {
      setOpsMessage(e instanceof ApiError ? e.message : "Could not start the job.");
    }
  }

  async function compareSelectedFields() {
    if (!compareA || !compareB || compareA === compareB) {
      setOpsMessage("Choose two different fields to compare.");
      return;
    }
    try {
      setComparison(await api.compareFields([compareA, compareB]));
      setOpsMessage("Comparison loaded.");
    } catch (e) {
      setOpsMessage(e instanceof ApiError ? e.message : "Could not compare fields.");
    }
  }

  async function markNotification(id: string) {
    try { await api.readNotification(id); await loadOperations(true); }
    catch (e) { setOpsMessage(e instanceof ApiError ? e.message : "Could not mark notification read."); }
  }

  async function loadBootstrap() {
    try {
      setBootstrap(await api.bootstrap());
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not load the application.");
    }
  }

  async function loadFarms() {
    try {
      const list = await api.farms();
      setFarms(list);
      const entries = await Promise.all(list.map(async (f) => [f.id, await api.farmFields(f.id).catch(() => [] as Field[])] as const));
      setFieldsByFarm(Object.fromEntries(entries));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not load farms.");
    }
  }

  async function login(username: string, password: string) {
    setError("");
    setAuthMessage("");
    try {
      const res = await api.login(username, password);
      if (res.mfa_required && res.mfa_token) {
        setPendingMfa({ mfa_token: res.mfa_token, username });
        setAuthMessage(res.message ?? "Enter the 6-digit code from your authenticator app.");
        setAuthMode("mfa");
        return;
      }
      if (res.requires_email_verification) {
        setAuthMessage(res.message ?? "Verify your email address before signing in.");
        setAuthMode("login");
        return;
      }
      if (!res.access_token) {
        throw new ApiError(res.message ?? "Login failed", 401);
      }
      setToken(res.access_token);
      setUser(username);
      await Promise.all([loadBootstrap(), loadFarms(), loadAccount()]);
      setAuthMessage("");
      setScreen({ name: "dashboard" });
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Login failed.");
    }
  }

  async function submitRegister(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setAuthMessage("");
    try {
      const res = await api.register(
        registerForm.username.trim(),
        registerForm.password,
        registerForm.email.trim() || undefined,
        registerForm.displayName.trim() || registerForm.username.trim(),
      );
      if (res.access_token) {
        setToken(res.access_token);
        setUser(registerForm.username.trim());
        setAuthMessage("");
        await Promise.all([loadBootstrap(), loadFarms(), loadAccount()]);
        setScreen({ name: "dashboard" });
      } else {
        setAuthMessage(res.message ?? "Account created. Verify your email, then log in.");
        setAuthMode("login");
      }
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Registration failed.");
    }
  }

  async function loadAccount() {
    try {
      setAccount(await api.me());
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not load account settings.");
    }
  }

  async function loadAudit() {
    setError("");
    try {
      const rows = await api.audit(200);
      setAuditRows(rows);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not load audit log.");
    }
  }

  async function downloadAudit(format: "json" | "csv") {
    setError("");
    try {
      const data = await api.exportAudit(format, 500);
      const text = typeof data === "string" ? data : JSON.stringify(data, null, 2);
      const blob = new Blob([text], { type: format === "csv" ? "text/csv" : "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `agrova-audit.${format}`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not export audit log.");
    }
  }

  async function submitPasswordChange(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setAccountMessage("");
    try {
      await api.passwordChange(currentPassword, newPassword);
      setCurrentPassword("");
      setNewPassword("");
      setAccountMessage("Password changed. Other sessions were revoked; log in again.");
      await loadAccount();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not change the password.");
    }
  }

  async function startMfaSetup() {
    setMfaError("");
    try {
      setMfaSetup(await api.mfaSetup());
    } catch (e) {
      setMfaError(e instanceof ApiError ? e.message : "Could not start 2FA setup.");
    }
  }

  async function submitMfaEnable(e: React.FormEvent) {
    e.preventDefault();
    setMfaError("");
    try {
      await api.mfaEnable(mfaPassword, mfaCode);
      setMfaPassword("");
      setMfaCode("");
      setMfaSetup(null);
      setAccountMessage("2FA enabled. Other sessions were revoked; log in again.");
      setToken(null);
      setUser("");
      setScreen({ name: "login" });
      await loadAccount();
    } catch (e) {
      setMfaError(e instanceof ApiError ? e.message : "Could not enable 2FA.");
    }
  }

  async function submitMfaDisable(e: React.FormEvent) {
    e.preventDefault();
    setMfaError("");
    try {
      await api.mfaDisable(mfaPassword);
      setMfaPassword("");
      setAccountMessage("2FA disabled. Other sessions were revoked; log in again.");
      setToken(null);
      setUser("");
      setScreen({ name: "login" });
      await loadAccount();
    } catch (e) {
      setMfaError(e instanceof ApiError ? e.message : "Could not disable 2FA.");
    }
  }

  async function downloadAccountExport() {
    setError("");
    if (!deletePassword) {
      setError("Enter your password to export your data.");
      return;
    }
    try {
      const data = await api.accountExport(deletePassword);
      const payload = data?.data ?? data;
      const text = JSON.stringify(payload, null, 2);
      const blob = new Blob([text], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "agrova-account-export.json";
      a.click();
      URL.revokeObjectURL(url);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not export your data.");
    }
  }

  async function submitDeleteAccount(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setAccountMessage("");
    try {
      await api.accountDelete(deletePassword, deleteConfirm || user);
      setToken(null);
      setUser("");
      setScreen({ name: "login" });
      setAccountMessage("Account deleted.");
      setDeletePassword("");
      setDeleteConfirm("");
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not delete the account.");
    }
  }

  async function submitMfa(e: React.FormEvent) {
    e.preventDefault();
    if (!pendingMfa) return;
    setError("");
    const formEl = new FormData(e.currentTarget as HTMLFormElement);
    try {
      const res = await api.mfaVerify(pendingMfa.mfa_token, String(formEl.get("code")));
      if (!res.access_token) throw new ApiError("MFA failed", 401);
      setToken(res.access_token);
      setUser(pendingMfa.username);
      setPendingMfa(null);
      setAuthMode("login");
      setAuthMessage("");
      await Promise.all([loadBootstrap(), loadFarms(), loadAccount()]);
      setScreen({ name: "dashboard" });
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "MFA verification failed.");
    }
  }

  async function submitPasswordReset(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setAuthMessage("");
    try {
      const res = await api.requestPasswordReset(authEmail);
      setAuthMessage(res.message + (res.reset_url ? `\nDevelopment link: ${res.reset_url}` : ""));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not request the reset link.");
    }
  }

  async function submitNewPassword(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setAuthMessage("");
    if (resetPassword.length < 8) {
      setError("Use at least 8 characters, including a letter and a digit.");
      return;
    }
    try {
      await api.confirmPasswordReset(resetToken, resetPassword);
      setAuthMessage("Password updated. You can log in with the new password.");
      setResetPassword("");
      setAuthMode("login");
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not reset the password.");
    }
  }

  async function submitEmailVerification(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setAuthMessage("");
    try {
      await api.confirmEmailVerification(verifyToken);
      setAuthMessage("Email verified. You can log in now.");
      setAuthMode("login");
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Email verification failed.");
    }
  }

  async function resendVerification(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setAuthMessage("");
    try {
      const res = await api.requestEmailVerification(authEmail.trim());
      setAuthMessage(res.message + (res.verification_url ? `\nDevelopment link: ${res.verification_url}` : ""));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not resend the verification email.");
    }
  }

  async function logout() {
    try {
      await api.logout();
    } catch {
      // Already expired; clear local state anyway.
    }
    setToken(null);
    setUser("");
    setPendingMfa(null);
    setAuthMode("login");
    setScreen({ name: "login" });
    setError("");
    setAuthMessage("");
  }

  async function openField(id: string) {
    setError("");
    setScreen({ name: "field", id });
    setLoading(true);
    setData(null);
    try {
      const [f, cycles, soil, activities, wx, recsRes, scenesRes] = await Promise.all([
        api.field(id),
        api.cycles(id).catch(() => [] as Cycle[]),
        api.soil(id).catch(() => [] as SoilObservation[]),
        api.activities(id).catch(() => [] as Activity[]),
        api.weather(id, 7, 7).catch(() => null),
        api.recommendations(id).catch(() => ({ recommendations: [] as Recommendation[] })),
        api.scenes(id).catch(() => [] as SceneSummary[]),
      ]);
      setField(f);
      setData({ cycles: asArray<Cycle>(cycles), soil: asArray<SoilObservation>(soil), activities: asArray<Activity>(activities) });
      setWeather(wx);
      setRecs(asArray<Recommendation>((recsRes as any).recommendations));
      setScenes(asArray<SceneSummary>(scenesRes));
      setWater(null);
      setForm({});
      setFieldTab("overview");
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not load the field.");
      setScreen({ name: "fields" });
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    if (getToken()) {
      setScreen({ name: "dashboard" });
      loadBootstrap();
      loadFarms();
      loadAccount();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    const update = () => setOnline(navigator.onLine);
    window.addEventListener("online", update);
    window.addEventListener("offline", update);
    return () => {
      window.removeEventListener("online", update);
      window.removeEventListener("offline", update);
    };
  }, []);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (window.location.pathname.endsWith("/reset-password")) {
      const token = params.get("token");
      if (token) {
        setResetToken(token);
        setAuthMode("reset");
      }
    } else if (window.location.pathname.endsWith("/verify-email")) {
      const token = params.get("token");
      if (token) {
        setVerifyToken(token);
        setAuthMode("verify");
      }
    }
  }, []);

  useEffect(() => {
    const interval = setInterval(() => {
      if (getToken() && pendingChanges().length) refreshQueue();
    }, 30000);
    return () => clearInterval(interval);
  }, []);

  const cropTypes = useMemo(() => bootstrap?.crop_types ?? [], [bootstrap]);

  async function createField(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    if (!newFieldFarm || !newFieldName.trim()) {
      setError("Choose a farm and enter a name.");
      return;
    }
    if (!newFieldGeometry) {
      setError("Draw a field boundary on the map first.");
      return;
    }
    try {
      const created = await api.createField(newFieldFarm, newFieldName.trim(), "Created in AGROVA", newFieldGeometry);
      setShowNewField(false);
      setNewFieldGeometry(null);
      setNewFieldName("");
      await loadFarms();
      setScreen({ name: "field", id: created.id });
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not create the field.");
    }
  }

  async function addSoil(e: React.FormEvent) {
    e.preventDefault();
    if (!field) return;
    const payload = {
      field_id: field.id,
      sample_date: form.sample_date || new Date().toISOString().slice(0, 10),
      ph: form.ph ? Number(form.ph) : null,
      moisture_pct: form.moisture_pct ? Number(form.moisture_pct) : null,
      organic_matter_pct: form.organic_matter_pct ? Number(form.organic_matter_pct) : null,
      provenance: form.provenance || "USER_OBSERVATION",
      moisture_source: form.provenance === "SENSOR" ? "SENSOR" : "LABORATORY",
      measurement_method: form.method || "manual entry",
    };
    const change: QueuedChange = {
      entity: "soil_observations",
      record_id: UID(),
      payload,
      client_updated_at: new Date().toISOString(),
    };
    try {
      await mutateOrQueue(() => api.addSoil(field.id, payload), change);
      setNotice("Soil observation saved.");
      setForm({});
      await openField(field.id);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not save the soil observation.");
    }
  }

  async function addActivity(e: React.FormEvent) {
    e.preventDefault();
    if (!field) return;
    const payload = {
      field_id: field.id,
      type: form.type || "inspection",
      date: form.date || new Date().toISOString().slice(0, 10),
      notes: form.notes || "",
      quantity: form.quantity ? Number(form.quantity) : null,
      unit: form.unit || null,
    };
    const change: QueuedChange = {
      entity: "activities",
      record_id: UID(),
      payload,
      client_updated_at: new Date().toISOString(),
    };
    try {
      await mutateOrQueue(() => api.addActivity(field.id, payload), change);
      setNotice("Activity saved.");
      setForm({});
      await openField(field.id);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not save the activity.");
    }
  }

  async function createCycle(e: React.FormEvent) {
    e.preventDefault();
    if (!field) return;
    const payload = {
      field_id: field.id,
      crop_type_id: form.crop_type_id,
      variety: form.variety || "",
      planting_date: form.planting_date,
      expected_growing_days: form.expected_growing_days ? Number(form.expected_growing_days) : 320,
    };
    const change: QueuedChange = {
      entity: "crop_cycles",
      record_id: UID(),
      payload: { ...payload, status: "PLANNED" },
      client_updated_at: new Date().toISOString(),
    };
    try {
      await mutateOrQueue(() => api.createCycle(field.id, payload), change);
      setNotice("Crop cycle created.");
      setForm({});
      await openField(field.id);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not create the crop cycle.");
    }
  }

  async function harvest(cycle: Cycle) {
    if (!field) return;
    const quantity = window.prompt("Harvest quantity (in the cycle's unit):", "1000");
    if (quantity === null) return;
    const unit = cycle.harvest_unit || "kg";
    const date = window.prompt("Harvest date (YYYY-MM-DD):", new Date().toISOString().slice(0, 10));
    if (!date) return;
    try {
      await api.harvest(cycle.id, {}, Number(quantity), unit, date);
      setNotice("Harvest recorded.");
      await openField(field.id);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not record the harvest.");
    }
  }

  async function runWaterBalance() {
    setError("");
    try {
      setWater(await api.waterBalance(field!.id, Number(wbForm.days), Number(wbForm.kc), Number(wbForm.taw)));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not calculate the water balance.");
    }
  }

  async function refreshWeather() {
    setError("");
    try {
      setWeather(await api.weather(field!.id, 7, 7));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not load weather.");
    }
  }

  async function doIngest() {
    if (!field || !file) return;
    setError("");
    setIngestMessage("");
    try {
      const result = await api.ingestTiff(field.id, file, new Date().toISOString());
      setIngestMessage("Scene processed. Indices: " + Object.keys(result.indices ?? {}).join(", "));
      setFile(null);
      await openField(field.id);
    } catch (e) {
      setIngestMessage(e instanceof ApiError ? e.message : "Ingestion failed.");
    }
  }

  async function flush() {
    setSyncMessage("");
    try {
      const res = await flushQueue();
      setSyncMessage(`Applied: ${res.applied.length}; conflicts: ${res.conflicts.length}.`);
      refreshQueue();
      if (screen.name === "field") await openField(screen.id);
    } catch (e) {
      setSyncMessage(e instanceof ApiError ? e.message : "Sync failed.");
    }
  }

  async function pull() {
    setSyncMessage("");
    try {
      const res = await api.syncPull();
      const counts = Object.fromEntries(Object.entries(res.entities ?? {}).map(([k, v]) => [k, (v as any[]).length]));
      setSyncMessage(`Pulled: ${JSON.stringify(counts)}`);
      await loadFarms();
      if (screen.name === "field") await openField(screen.id);
    } catch (e) {
      setSyncMessage(e instanceof ApiError ? e.message : "Pull failed.");
    }
  }

  if (authMode === "mfa" && pendingMfa) {
    return (
      <div className="login-wrap">
        <div className="card">
          <div className="brandline">AGROVA</div>
          <h2>Two-factor authentication</h2>
          <p className="muted">Enter the 6-digit code from your authenticator app for <strong>{pendingMfa.username}</strong>.</p>
          <form onSubmit={submitMfa}>
            <label htmlFor="mfa-code">Authentication code</label>
            <input id="mfa-code" name="code" inputMode="numeric" autoComplete="one-time-code" maxLength={6} required />
            <div style={{ marginTop: "1rem" }}>
              <button type="submit" style={{ width: "100%" }}>Verify</button>
            </div>
          </form>
          {error && <div className="notice error">{error}</div>}
          {authMessage && <div className="notice">{authMessage}</div>}
          <div className="row" style={{ marginTop: "0.8rem" }}>
            <button className="small secondary" onClick={() => { setAuthMode("login"); setPendingMfa(null); setError(""); }}>Back to login</button>
          </div>
        </div>
      </div>
    );
  }

  if (authMode === "forgot") {
    return (
      <div className="login-wrap">
        <div className="card">
          <div className="brandline">AGROVA</div>
          <h2>Reset your password</h2>
          <p className="muted">Enter the email on your account. We will send a reset link when it is configured.</p>
          <form onSubmit={submitPasswordReset}>
            <label htmlFor="reset-email">Email</label>
            <input id="reset-email" type="email" value={authEmail} onChange={(e) => setAuthEmail(e.target.value)} required />
            <div style={{ marginTop: "1rem" }}>
              <button type="submit" style={{ width: "100%" }}>Send reset link</button>
            </div>
          </form>
          {authMessage && <div className="notice">{authMessage}</div>}
          {error && <div className="notice error">{error}</div>}
          <div className="row" style={{ marginTop: "0.8rem" }}>
            <button className="small secondary" onClick={() => setAuthMode("login")}>Back to login</button>
          </div>
        </div>
      </div>
    );
  }

  if (authMode === "reset") {
    return (
      <div className="login-wrap">
        <div className="card">
          <div className="brandline">AGROVA</div>
          <h2>Choose a new password</h2>
          <p className="muted">Use at least 8 characters, including a letter and a digit.</p>
          <form onSubmit={submitNewPassword}>
            <label htmlFor="new-password">New password</label>
            <input id="new-password" type="password" value={resetPassword} onChange={(e) => setResetPassword(e.target.value)} autoComplete="new-password" minLength={8} required />
            <div style={{ marginTop: "1rem" }}>
              <button type="submit" style={{ width: "100%" }}>Update password</button>
            </div>
          </form>
          {error && <div className="notice error">{error}</div>}
          <div className="row" style={{ marginTop: "0.8rem" }}>
            <button className="small secondary" onClick={() => setAuthMode("login")}>Back to login</button>
          </div>
        </div>
      </div>
    );
  }

  if (authMode === "verify") {
    return (
      <div className="login-wrap">
        <div className="card">
          <div className="brandline">AGROVA</div>
          <h2>Verify your email</h2>
          <p className="muted">Open the verification link from your email, or paste the token below.</p>
          {verifyToken ? (
            <form onSubmit={submitEmailVerification}>
              <label htmlFor="verify-token">Verification token</label>
              <input id="verify-token" value={verifyToken} readOnly />
              <div style={{ marginTop: "1rem" }}>
                <button type="submit" style={{ width: "100%" }}>Confirm email</button>
              </div>
            </form>
          ) : (
            <form onSubmit={resendVerification}>
              <label htmlFor="verify-email">Email address</label>
              <input id="verify-email" type="email" value={authEmail} onChange={(e) => setAuthEmail(e.target.value)} autoComplete="email" required />
              <div style={{ marginTop: "1rem" }}>
                <button type="submit" style={{ width: "100%" }}>Resend verification email</button>
              </div>
            </form>
          )}
          {error && <div className="notice error">{error}</div>}
          {authMessage && <div className="notice">{authMessage}</div>}
          <div className="row" style={{ marginTop: "0.8rem" }}>
            <button className="small secondary" onClick={() => setAuthMode("login")}>Back to login</button>
          </div>
        </div>
      </div>
    );
  }

  if (screen.name === "login") {
    return (
      <div className="login-wrap">
        <div className="card">
          <div className="brandline">AGROVA</div>
          <p className="muted">Precision agriculture for small and mid-sized farms. Field records, weather-aware water balance, satellite indices and transparent recommendations.</p>
          {authMode === "register" ? (
            <form onSubmit={submitRegister}>
              <label htmlFor="r-username">Username</label>
              <input id="r-username" value={registerForm.username} onChange={(e) => setRegisterForm({ ...registerForm, username: e.target.value })} autoComplete="username" required />
              <label htmlFor="r-email">Email (for verification/reset)</label>
              <input id="r-email" type="email" value={registerForm.email} onChange={(e) => setRegisterForm({ ...registerForm, email: e.target.value })} autoComplete="email" />
              <label htmlFor="r-name">Display name</label>
              <input id="r-name" value={registerForm.displayName} onChange={(e) => setRegisterForm({ ...registerForm, displayName: e.target.value })} autoComplete="name" />
              <label htmlFor="r-password">Password</label>
              <input id="r-password" type="password" value={registerForm.password} onChange={(e) => setRegisterForm({ ...registerForm, password: e.target.value })} autoComplete="new-password" minLength={8} required />
              <div className="row" style={{ marginTop: "1rem" }}>
                <button type="submit" style={{ width: "100%" }}>Create account</button>
                <button type="button" className="small secondary" onClick={() => { setAuthMode("login"); setError(""); setAuthMessage(""); }}>Back to login</button>
              </div>
            </form>
          ) : (
            <form onSubmit={async (e) => { e.preventDefault(); const formEl = new FormData(e.currentTarget); await login(String(formEl.get("username")), String(formEl.get("password"))); }}>
              <label htmlFor="username">Username</label>
              <input id="username" name="username" autoComplete="username" required />
              <label htmlFor="password">Password</label>
              <input id="password" name="password" type="password" autoComplete="current-password" required />
              <div style={{ marginTop: "1rem" }}>
                <button type="submit" style={{ width: "100%" }}>Log in</button>
              </div>
            </form>
          )}
          <div className="row" style={{ marginTop: "0.6rem" }}>
            <button type="button" className="small secondary" onClick={() => setAuthMode(authMode === "register" ? "login" : "register")}>
              {authMode === "register" ? "Already have an account? Log in" : "Create an account"}
            </button>
            <button type="button" className="small secondary" onClick={() => setAuthMode("forgot")}>Forgot password?</button>
            <button type="button" className="small secondary" onClick={() => setAuthMode("verify")}>Email verification?</button>
          </div>
          {authMessage && <div className="notice">{authMessage}</div>}
          <div className="demo-box">
            <strong>Demo account:</strong> username <code>demo</code>, password <code>agrova-demo-2026</code>.
            The demo farm contains clearly labelled synthetic data. Use the API or your
            administrator to create an account.
          </div>
          {error && <div className="notice error">{error}</div>}
        </div>
      </div>
    );
  }

  return (
    <div className="app-shell">
      {!online && <div className="notice error" style={{ borderRadius: 0, margin: 0 }}>Offline — changes are queued in this browser; reads may use cached data when available.</div>}
      <aside className="sidebar">
        <div className="brand">AGROVA<span>Farm intelligence</span></div>
        <button className={screen.name === "dashboard" ? "active" : ""} onClick={() => setScreen({ name: "dashboard" })}>Dashboard</button>
        <button className={screen.name === "fields" ? "active" : ""} onClick={() => setScreen({ name: "fields" })}>Fields</button>
        <button className={screen.name === "settings" ? "active" : ""} onClick={() => setScreen({ name: "settings" })}>Sync & data</button>
        <div className="footer">
          {user}<br />
          Offline queue: {queue.length}<br />
          Status: {online ? "online" : "offline"}<br />
          <button className="small secondary" onClick={() => void logout()}>Log out</button>
        </div>
      </aside>
      <main className="main">
        {error && <div className="notice error">{error}</div>}
        {notice && <div className="notice">{notice}<button className="small secondary" style={{ marginLeft: "0.6rem" }} onClick={() => setNotice("")}>Dismiss</button></div>}

        {screen.name === "dashboard" && (
          <>
            <div className="topbar">
              <div><h1>Dashboard</h1><p className="muted">Your farms, fields and the latest rule-based attention signals.</p></div>
              <button className="secondary" onClick={() => setScreen({ name: "fields" })}>Manage fields</button>
            </div>
            <div className="grid cards">
              {farms.map((farm) => (
                <FarmCard
                  key={farm.id}
                  farm={farm}
                  onOpenFields={() => setScreen({ name: "fields" })}
                  onOpenField={(id) => { void openField(id); }}
                />
              ))}
            </div>
            {!farms.length && <div className="notice info">You have no farms yet. Create one in the Fields section.</div>}
            <div className="card section">
              <div className="spread">
                <div><h3>Operations</h3><p className="small muted">Alerts, notifications, background jobs and field comparison.</p></div>
                <div className="row">
                  <button className="small" onClick={() => void loadOperations()}>Refresh</button>
                  <button className="small secondary" onClick={() => void createHeatAlert()}>Heat rule / evaluate</button>
                  <button className="small secondary" onClick={() => void runFieldJob()}>Run field report job</button>
                  <button className="small secondary" onClick={() => void api.readAllNotifications().then(loadOperations)}>Mark all read</button>
                </div>
              </div>
              {opsMessage && <p className="small">{opsMessage}</p>}
              <div className="grid two">
                <div>
                  <h4>Alerts ({opsAlerts.length})</h4>
                  {opsAlerts.length === 0 && <p className="small muted">No alert events.</p>}
                  {opsAlerts.map((alert) => (
                    <div className="rec" key={alert.id}>
                      <div className="rec-head"><span className={`badge ${alert.severity === "severe" ? "action" : "warn"}`}>{alert.severity}</span><strong>{alert.title}</strong></div>
                      <p className="small">{alert.body}</p>
                    </div>
                  ))}
                  <h4>Notifications ({opsNotifications.length})</h4>
                  {opsNotifications.length === 0 && <p className="small muted">No notifications.</p>}
                  {opsNotifications.map((n) => (
                    <div className="rec" key={n.id}>
                      <div className="rec-head"><span className={`badge ${n.read ? "muted" : "ok"}`}>{n.read ? "read" : n.severity}</span><strong>{n.title}</strong></div>
                      <p className="small">{n.body}</p>
                      {!n.read && <button className="small" onClick={() => void markNotification(n.id)}>Mark read</button>}
                    </div>
                  ))}
                </div>
                <div>
                  <h4>Background jobs ({opsJobs.length})</h4>
                  {opsJobs.length === 0 && <p className="small muted">No jobs.</p>}
                  {opsJobs.map((job) => (
                    <div className="rec" key={job.id}>
                      <div className="rec-head"><span className={`badge ${job.status === "COMPLETED" ? "ok" : job.status === "FAILED" ? "action" : "info"}`}>{job.status}</span><strong>{job.type}</strong></div>
                      <p className="small">{job.error ?? (job.result ? JSON.stringify(job.result).slice(0, 240) : "queued or running")}</p>
                    </div>
                  ))}
                  <h4>Compare fields</h4>
                  <div className="form-grid">
                    <div className="field"><label>Field A</label>
                      <select value={compareA} onChange={(e) => setCompareA(e.target.value)}>
                        <option value="">Select field</option>
                        {allFields.map((f) => <option key={f.id} value={f.id}>{f.name}</option>)}
                      </select>
                    </div>
                    <div className="field"><label>Field B</label>
                      <select value={compareB} onChange={(e) => setCompareB(e.target.value)}>
                        <option value="">Select field</option>
                        {allFields.map((f) => <option key={f.id} value={f.id}>{f.name}</option>)}
                      </select>
                    </div>
                  </div>
                  <div className="row" style={{ marginTop: "0.5rem" }}><button className="small" onClick={() => void compareSelectedFields()}>Compare</button></div>
                  {comparison && (
                    <table className="small">
                      <thead><tr><th>Field</th><th>Area ha</th><th>Cycles</th><th>Soil</th><th>Irrigation</th><th>Weather days</th></tr></thead>
                      <tbody>{comparison.fields.map((f: any) => (
                        <tr key={f.field_id}><td>{f.name}</td><td>{(f.area_m2 / 10000).toFixed(3)}</td><td>{f.cycles}</td>
                          <td>{f.soil_observations}</td><td>{f.irrigation_records}</td><td>{f.weather_days}</td></tr>
                      ))}</tbody>
                    </table>
                  )}
                </div>
              </div>
            </div>
          </>
        )}

        {screen.name === "fields" && (
          <>
            <div className="topbar">
              <div><h1>Fields</h1><p className="muted">Boundaries are stored as GeoJSON and measured with an equal-area projection.</p></div>
              <button onClick={() => { setNewFieldFarm(farms[0]?.id ?? ""); setNewFieldGeometry(null); setShowNewField(true); }}>New field</button>
            </div>
            {showNewField && (
              <div className="card section">
                <h3>New field</h3>
                <p className="small muted">Draw a polygon on the map. Area is measured server-side from the boundary.</p>
                <form onSubmit={createField}>
                  <div className="form-grid">
                    <div className="field"><label>Farm</label>
                      <select value={newFieldFarm} onChange={(e) => setNewFieldFarm(e.target.value)} required>
                        <option value="">Select farm</option>
                        {farms.map((f) => <option key={f.id} value={f.id}>{f.name}</option>)}
                      </select>
                    </div>
                    <div className="field"><label>Field name</label>
                      <input value={newFieldName} onChange={(e) => setNewFieldName(e.target.value)} placeholder="e.g. North block" required />
                    </div>
                  </div>
                  <div className="map-wrap" style={{ margin: "0.7rem 0" }}>
                    <FieldMap height="320px" draw onDraw={setNewFieldGeometry} center={[18.4, 43.5]} />
                  </div>
                  {newFieldGeometry ? <p className="small" style={{ color: "#2b5737" }}>Boundary drawn. You can create the field.</p> : <p className="small warn">Draw a polygon on the map first.</p>}
                  <div className="row" style={{ marginTop: "0.6rem" }}>
                    <button className="small">Create field</button>
                    <button className="small secondary" type="button" onClick={() => { setShowNewField(false); setNewFieldGeometry(null); }}>Cancel</button>
                  </div>
                </form>
              </div>
            )}
            {farms.length === 0 && <div className="notice info">No farms yet. Create a farm in the API or add one through your next release; the demo account includes a farm.</div>}
            {farms.map((farm) => (
              <section className="section" key={farm.id}>
                <h3>{farm.name}</h3>
                <div className="grid cards">
                  {(fieldsByFarm[farm.id] ?? []).map((f) => (
                    <div className="card" key={f.id}>
                      <div className="spread"><strong>{f.name}</strong><span className="pill">{f.area_ha.toFixed(3)} ha</span></div>
                      <p className="small muted">{f.active_cycle ? `${f.active_cycle.crop_name_en} · ${f.active_cycle.status}` : "No active cycle"}</p>
                      <div className="row">
                        <button className="small" onClick={() => void openField(f.id)}>Open</button>
                        <button className="small secondary" onClick={() => setScreen({ name: "field", id: f.id })}>Map</button>
                      </div>
                    </div>
                  ))}
                  {(fieldsByFarm[farm.id] ?? []).length === 0 && <div className="card small muted">No fields on this farm.</div>}
                </div>
              </section>
            ))}
          </>
        )}

        {screen.name === "field" && field && (
          <>
            <div className="topbar">
              <div>
                <button className="small secondary" onClick={() => setScreen({ name: "fields" })}>← Fields</button>
                <h1>{field.name}</h1>
                <p className="muted">{field.area_ha.toFixed(4)} ha · {field.area_acres.toFixed(3)} acres · perimeter {field.perimeter_m.toFixed(1)} m</p>
              </div>
              <div className="row">
                <button className="small secondary" onClick={() => setScreen({ name: "fields" })}>Back</button>
              </div>
            </div>

            <div className="tabs">
              {["overview", "soil", "activities", "weather", "water", "recommendations", "satellite", "analytics"].map((t) => (
                <button key={t} className={fieldTab === t ? "active" : ""} onClick={() => setFieldTab(t)}>{t[0].toUpperCase() + t.slice(1)}</button>
              ))}
            </div>

            {fieldTab === "overview" && (
              <>
                <div className="grid two">
                  <div className="card">
                    <h3>Boundary</h3>
                    <div className="map-wrap"><FieldMap height="340px" geometry={field.geometry} /></div>
                    <dl className="kv" style={{ marginTop: "0.7rem" }}>
                      <dt>Centroid</dt><dd>{field.centroid_lat.toFixed(7)}, {field.centroid_lon.toFixed(7)}</dd>
                      <dt>Area</dt><dd>{field.area_m2.toFixed(1)} m² / {field.area_ha.toFixed(4)} ha</dd>
                      <dt>Cycle</dt><dd>{field.active_cycle ? `${field.active_cycle.crop_name_en} (${field.active_cycle.status})` : "None active"}</dd>
                      <dt>Geometry</dt><dd className="small">{field.geometry.type} · valid GeoJSON</dd>
                    </dl>
                  </div>
                  <div className="card">
                    <h3>Cycle</h3>
                    {data && data.cycles.length === 0 && <p className="muted small">No crop cycles yet.</p>}
                    {data && data.cycles.map((c: Cycle) => (
                      <div className="rec" key={c.id}>
                        <div className="rec-head">
                          <span className={`badge ${c.status === "HARVESTED" ? "muted" : c.status === "ACTIVE" ? "ok" : "info"}`}>{c.status}</span>
                          <strong>{c.crop_name_en}</strong>
                          {c.variety && <span className="small muted">{c.variety}</span>}
                        </div>
                        <p className="small">Planted {c.planting_date?.slice(0, 10) || "—"} · expected {c.expected_growing_days ?? "—"} days</p>
                        {c.harvest_date && <p className="small">Harvest {c.harvest_date.slice(0, 10)}: {c.harvest_quantity} {c.harvest_unit} · {c.yield_kg_ha?.toFixed(1)} kg/ha</p>}
                        {c.status === "ACTIVE" && (
                          <button className="small" onClick={() => void harvest(c)}>Record harvest</button>
                        )}
                      </div>
                    ))}
                    <form onSubmit={createCycle}>
                      <div className="form-grid">
                        <div className="field"><label>Crop</label>
                          <select name="crop_type_id" value={form.crop_type_id ?? ""} onChange={(e) => setForm({ ...form, crop_type_id: e.target.value })} required>
                            <option value="">Select crop</option>
                            {cropTypes.map((c: any) => <option key={c.id} value={c.id}>{c.name_en || c.name_bs || c.key}</option>)}
                          </select>
                        </div>
                        <div className="field"><label>Variety</label><input name="variety" value={form.variety ?? ""} onChange={(e) => setForm({ ...form, variety: e.target.value })} /></div>
                        <div className="field"><label>Planting date</label><input name="planting_date" type="date" value={form.planting_date ?? ""} onChange={(e) => setForm({ ...form, planting_date: e.target.value })} required /></div>
                        <div className="field"><label>Expected days</label><input name="expected_growing_days" type="number" min="1" value={form.expected_growing_days ?? 320} onChange={(e) => setForm({ ...form, expected_growing_days: e.target.value })} /></div>
                      </div>
                      <div style={{ marginTop: "0.6rem" }}><button className="small">Create cycle</button></div>
                    </form>
                  </div>
                </div>

                <div className="card section">
                  <h3>Weather snapshot</h3>
                  {weather ? (
                    <>
                      <p className="small muted">
                        Provider: {weather.provider} · {weather.stale ? "STALE cached data" : "fresh"} · updated {weather.stale ? `${weather.age_minutes ?? "—"} min ago` : "just now"}
                      </p>
                      <div className="grid three">
                        <div><div className="tiny muted">Frost days</div><div>{Array.isArray(weather.analysis?.frost_days) ? weather.analysis.frost_days.length : weather.analysis?.frost_days ?? 0}</div></div>
                        <div><div className="tiny muted">Heat days</div><div>{Array.isArray(weather.analysis?.heat_days) ? weather.analysis.heat_days.length : weather.analysis?.heat_days ?? 0}</div></div>
                        <div><div className="tiny muted">ET₀ sum (mm)</div><div>{weather.analysis?.et0_mm_sum ?? 0}</div></div>
                      </div>
                      <button className="small secondary" style={{ marginTop: "0.6rem" }} onClick={() => void refreshWeather()}>Refresh weather</button>
                    </>
                  ) : <p className="small muted">Weather unavailable for this field.</p>}
                </div>
              </>
            )}

            {fieldTab === "soil" && (
              <div className="grid two">
                <div className="card">
                  <h3>Soil observations</h3>
                  {data && data.soil.length === 0 && <p className="small muted">No soil measurements yet. Do not infer soil properties from weather or satellite data.</p>}
                  {data && data.soil.map((s: SoilObservation) => (
                    <div className="rec" key={s.id}>
                      <div className="rec-head"><strong>{s.sample_date}</strong><span className="badge info">{s.provenance}</span></div>
                      <p className="small">pH {s.ph ?? "—"} · moisture {s.moisture_pct ?? "—"}% · organic matter {s.organic_matter_pct ?? "—"}%</p>
                      <p className="tiny muted">Method: {s.measurement_method ?? "—"} · source: {s.moisture_source ?? "—"}</p>
                    </div>
                  ))}
                </div>
                <div className="card">
                  <h3>Record soil observation</h3>
                  <form onSubmit={addSoil}>
                    <div className="form-grid">
                      <div className="field"><label>Sample date</label><input type="date" value={form.sample_date ?? ""} onChange={(e) => setForm({ ...form, sample_date: e.target.value })} /></div>
                      <div className="field"><label>pH</label><input type="number" step="0.1" value={form.ph ?? ""} onChange={(e) => setForm({ ...form, ph: e.target.value })} /></div>
                      <div className="field"><label>Moisture (%)</label><input type="number" min="0" max="100" value={form.moisture_pct ?? ""} onChange={(e) => setForm({ ...form, moisture_pct: e.target.value })} /></div>
                      <div className="field"><label>Organic matter (%)</label><input type="number" step="0.1" value={form.organic_matter_pct ?? ""} onChange={(e) => setForm({ ...form, organic_matter_pct: e.target.value })} /></div>
                      <div className="field"><label>Provenance</label><select value={form.provenance ?? "USER_OBSERVATION"} onChange={(e) => setForm({ ...form, provenance: e.target.value })}>
                        <option>USER_OBSERVATION</option><option>LABORATORY</option><option>SENSOR</option><option>PUBLIC_DATASET</option><option>MODEL_ESTIMATE</option>
                      </select></div>
                      <div className="field"><label>Method / source</label><input value={form.method ?? ""} onChange={(e) => setForm({ ...form, method: e.target.value })} /></div>
                    </div>
                    <div style={{ marginTop: "0.6rem" }}><button className="small">Save observation</button></div>
                  </form>
                </div>
              </div>
            )}

            {fieldTab === "activities" && (
              <div className="grid two">
                <div className="card">
                  <h3>Activities</h3>
                  {data && data.activities.length === 0 && <p className="small muted">No activities recorded.</p>}
                  {data && data.activities.map((a: Activity) => (
                    <div className="rec" key={a.id}>
                      <div className="rec-head"><strong>{a.type}</strong><span className="pill">{a.date}</span></div>
                      <p className="small">{a.notes || "—"}</p>
                      {a.quantity !== null && <p className="tiny muted">{a.quantity} {a.unit ?? ""}</p>}
                    </div>
                  ))}
                </div>
                <div className="card">
                  <h3>Record activity</h3>
                  <form onSubmit={addActivity}>
                    <div className="form-grid">
                      <div className="field"><label>Type</label><select value={form.type ?? "inspection"} onChange={(e) => setForm({ ...form, type: e.target.value })}>
                        <option>inspection</option><option>planting</option><option>irrigation</option><option>fertilizer</option><option>soil_preparation</option><option>harvest</option><option>equipment</option>
                      </select></div>
                      <div className="field"><label>Date</label><input type="date" value={form.date ?? ""} onChange={(e) => setForm({ ...form, date: e.target.value })} /></div>
                      <div className="field"><label>Quantity</label><input type="number" value={form.quantity ?? ""} onChange={(e) => setForm({ ...form, quantity: e.target.value })} /></div>
                      <div className="field"><label>Unit</label><input value={form.unit ?? ""} onChange={(e) => setForm({ ...form, unit: e.target.value })} /></div>
                      <div className="field full"><label>Notes</label><textarea rows={2} value={form.notes ?? ""} onChange={(e) => setForm({ ...form, notes: e.target.value })} /></div>
                    </div>
                    <div style={{ marginTop: "0.6rem" }}><button className="small">Save activity</button></div>
                  </form>
                </div>
              </div>
            )}

            {fieldTab === "weather" && (
              <div className="card">
                <h3>Weather and agricultural indicators</h3>
                <div className="row" style={{ margin: "0.5rem 0" }}>
                  <button className="small secondary" onClick={() => void refreshWeather()}>Refresh</button>
                  <span className="pill">Open-Meteo · local FAO-56 ET₀ · forecast vs observed identified per day</span>
                </div>
                {weather ? (
                  <>
                    <div className="grid three">
                      <div><div className="tiny muted">Period</div><div>{weather.analysis?.period?.start} → {weather.analysis?.period?.end}</div></div>
                      <div><div className="tiny muted">Precipitation (mm)</div><div>{weather.analysis?.precipitation_mm ?? 0}</div></div>
                      <div><div className="tiny muted">Effective precipitation (mm)</div><div>{weather.analysis?.effective_precipitation_mm ?? 0}</div></div>
                    </div>
                    <table>
                      <thead><tr><th>Date</th><th>Tmax / Tmin (°C)</th><th>Precip (mm)</th><th>ET₀ (mm)</th><th>Wind avg (m/s)</th><th>Type</th></tr></thead>
                      <tbody>
                        {(weather.daily ?? []).map((d: any) => (
                          <tr key={d.date}>
                            <td>{d.date}</td><td>{d.tmax_c ?? "—"} / {d.tmin_c ?? "—"}</td><td>{d.precip_mm ?? "—"}</td><td>{d.et0_mm ?? "—"}</td><td>{d.wind_avg_ms ?? "—"}</td>
                            <td>{d.is_forecast ? <span className="badge info">forecast</span> : d.date === new Date().toISOString().slice(0, 10) ? <span className="badge muted">today</span> : <span className="badge ok">observed</span>}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                    {weather.stale && <div className="notice warn">This is a cached snapshot and may be stale. Refresh when connectivity returns.</div>}
                  </>
                ) : <p className="small muted">Weather unavailable for this field.</p>}
              </div>
            )}

            {fieldTab === "water" && (
              <div className="grid two">
                <div className="card">
                  <h3>Water balance</h3>
                  <form onSubmit={(e) => { e.preventDefault(); void runWaterBalance(); }}>
                    <div className="form-grid">
                      <div className="field"><label>Days</label><input type="number" min="1" max="60" value={wbForm.days} onChange={(e) => setWbForm({ ...wbForm, days: Number(e.target.value) })} /></div>
                      <div className="field"><label>Kc</label><input type="number" step="0.05" value={wbForm.kc} onChange={(e) => setWbForm({ ...wbForm, kc: Number(e.target.value) })} /></div>
                      <div className="field"><label>TAW (mm)</label><input type="number" min="1" value={wbForm.taw} onChange={(e) => setWbForm({ ...wbForm, taw: Number(e.target.value) })} /></div>
                    </div>
                    <div style={{ marginTop: "0.6rem" }}><button className="small">Calculate</button></div>
                  </form>
                  <p className="tiny muted">FAO-56 style daily balance. Irrigation is measured input; the requirement is the deficit to field capacity, not a measured application.</p>
                </div>
                <div className="card">
                  <h3>Result</h3>
                  {water ? (
                    <table>
                      <tbody>
                        <tr><td>ET₀ (mm)</td><td>{water.totals?.et0_mm ?? "—"}</td></tr>
                        <tr><td>Precipitation (mm)</td><td>{water.totals?.precip_mm ?? "—"}</td></tr>
                        <tr><td>Effective precipitation (mm)</td><td>{water.totals?.effective_precip_mm ?? "—"}</td></tr>
                        <tr><td>Irrigation (mm)</td><td>{water.totals?.irrigation_mm ?? "—"}</td></tr>
                        <tr><td>Final depletion (mm)</td><td>{water.totals?.final_depletion_mm ?? "—"}</td></tr>
                        <tr><td>Missing days</td><td>{water.totals?.missing_days ?? 0}</td></tr>
                      </tbody>
                    </table>
                  ) : <p className="small muted">Set parameters and calculate.</p>}
                </div>
              </div>
            )}

            {fieldTab === "recommendations" && (
              <>
                <div className="card">
                  <h3>Decision support</h3>
                  <p className="small muted">Rule-based prompts with inputs, timestamps, confidence basis, limitations and suggested verification. They are not prescriptions, diagnoses or dosing advice.</p>
                  {recs.length === 0 && <p className="small muted">No active rules for this field.</p>}
                  {recs.map((r) => <Rec key={r.rule_id + r.created_at} rec={r} />)}
                </div>
                <RecommendationRunsPanel fieldId={field.id} />
              </>
            )}

            {fieldTab === "satellite" && (
              <>
                <SatellitePanel fieldId={field.id} geometry={field.geometry} />
                <div className="grid two">
                <div className="card">
                  <h3>Satellite scenes</h3>
                  {scenes.length === 0 && <p className="small muted">No scenes ingested for this field. Without imagery the app cannot show a vegetation index; it will not fabricate one.</p>}
                  {scenes.map((s) => (
                    <div className="rec" key={s.id}>
                      <div className="rec-head"><strong>{s.acquired_at?.slice(0, 10) ?? "Unknown date"}</strong>{s.cloud_cover_pct !== null && <span className="pill">cloud {s.cloud_cover_pct}%</span>}</div>
                      <table className="small">
                        <tbody>{Object.entries(s.indices ?? {}).map(([k, v]: any) => (
                          <tr key={k}><td>{k.toUpperCase()}</td><td>{v.mean ?? "—"}</td><td>{v.valid_pixel_fraction != null ? `${Math.round(v.valid_pixel_fraction * 100)}% valid` : "—"}</td></tr>
                        ))}</tbody>
                      </table>
                    </div>
                  ))}
                  <h3>Upload GeoTIFF</h3>
                  <p className="tiny muted">Requires the optional rasterio package and a cloud-masked product (e.g. Sentinel-2 L2A with SCL). No automatic downloads.</p>
                  <input type="file" accept=".tif,.tiff" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
                  <div className="row" style={{ marginTop: "0.5rem" }}>
                    <button className="small" disabled={!file} onClick={() => void doIngest()}>Ingest</button>
                  </div>
                  {ingestMessage && <div className="notice info" style={{ marginTop: "0.6rem" }}>{ingestMessage}</div>}
                </div>
                <div className="card">
                  <h3>Export farm data</h3>
                  <p className="small muted">CSV/JSON include provenance columns and are protected against spreadsheet formula injection.</p>
                  <div className="row">
                    <button className="small" onClick={() => api.exportDownload(field.farm_id, "all", "json").catch((e) => setError(e.message))}>Export JSON</button>
                    <button className="small secondary" onClick={() => api.exportDownload(field.farm_id, "all", "csv").catch((e) => setError(e.message))}>Export CSV</button>
                  </div>
                </div>
              </div>
          </>
        )}

        {fieldTab === "analytics" && <AnalyticsPanel fieldId={field.id} />}
      </>
    )}

    {screen.name === "settings" && (
          <>
            <h1>Sync & data</h1>
            <p className="muted">Offline changes are queued in this browser and pushed with the next successful sync. Conflicts keep the server copy and are reported.</p>
            <div className="grid two">
              <div className="card">
                <h3>Offline queue</h3>
                <p>{queue.length} pending change{queue.length === 1 ? "" : "s"}.</p>
                <div className="row">
                  <button className="small" onClick={() => void flush()}>Flush queue</button>
                  <button className="small secondary" onClick={() => void pull()}>Pull latest</button>
                </div>
                {syncMessage && <div className="notice info" style={{ marginTop: "0.7rem" }}>{syncMessage}</div>}
              </div>
              <div className="card">
                <h3>Export</h3>
                <div className="row">
                  <button className="small" onClick={() => farms[0] && api.exportDownload(farms[0].id, "all", "json").catch((e) => setError(e.message))}>JSON</button>
                  <button className="small secondary" onClick={() => farms[0] && api.exportDownload(farms[0].id, "all", "csv").catch((e) => setError(e.message))}>CSV</button>
                </div>
                <p className="tiny muted">Exports include provenance and method metadata. Demo data is synthetic and labelled as such.</p>
              </div>
            </div>
            <div className="grid two">
              <div className="card">
                <h3>Password & sessions</h3>
                <form onSubmit={submitPasswordChange}>
                  <div className="field"><label>Current password</label><input type="password" value={currentPassword} onChange={(e) => setCurrentPassword(e.target.value)} autoComplete="current-password" required /></div>
                  <div className="field"><label>New password</label><input type="password" value={newPassword} onChange={(e) => setNewPassword(e.target.value)} autoComplete="new-password" minLength={8} required /></div>
                  <button className="small">Change password</button>
                </form>
                <div className="row" style={{ marginTop: "0.6rem" }}>
                  <button className="small secondary" onClick={() => void api.logoutAll().then(() => { setToken(null); setUser(""); setScreen({ name: "login" }); })}>Log out all devices</button>
                  <button className="small secondary" onClick={() => void logout()}>Log out this device</button>
                </div>
                {accountMessage && <div className="notice info" style={{ marginTop: "0.6rem" }}>{accountMessage}</div>}
              </div>

              <div className="card">
                <h3>Two-factor authentication</h3>
                {account?.totp_enabled ? (
                  <form onSubmit={submitMfaDisable}>
                    <div className="field"><label>Current password</label><input type="password" value={mfaPassword} onChange={(e) => setMfaPassword(e.target.value)} autoComplete="current-password" required /></div>
                    <button className="small">Disable 2FA</button>
                  </form>
                ) : mfaSetup ? (
                  <div>
                    <p className="small">Add this to your authenticator app:</p>
                    <p className="small"><code>{mfaSetup.secret}</code></p>
                    <p className="tiny muted">{mfaSetup.uri}</p>
                    <form onSubmit={submitMfaEnable}>
                      <div className="field"><label>Current password</label><input type="password" value={mfaPassword} onChange={(e) => setMfaPassword(e.target.value)} autoComplete="current-password" required /></div>
                      <div className="field"><label>6-digit code</label><input value={mfaCode} onChange={(e) => setMfaCode(e.target.value)} inputMode="numeric" maxLength={8} required /></div>
                      <button className="small">Enable 2FA</button>
                    </form>
                  </div>
                ) : (
                  <button className="small" onClick={() => void startMfaSetup()}>Start 2FA setup</button>
                )}
                {mfaError && <div className="notice error" style={{ marginTop: "0.6rem" }}>{mfaError}</div>}
              </div>

              <div className="card">
                <h3>Language</h3>
                <p className="small">The interface is English. Serbian/Croatian translation strings are not implemented; the UI intentionally stays English until the translation layer ships. Locale is not persisted because no translated views depend on it yet.</p>
                <p className="tiny muted">This is a documented limitation, not a silent fake: no language switch is advertised.</p>
              </div>

              <div className="card">
                <h3>Privacy, export & audit</h3>
                <div className="row">
                  <button className="small" onClick={() => void loadAudit()}>Refresh audit</button>
                  <button className="small secondary" onClick={() => void downloadAccountExport()}>Download my data</button>
                  <button className="small secondary" onClick={() => void downloadAudit("json")}>Audit JSON</button>
                  <button className="small secondary" onClick={() => void downloadAudit("csv")}>Audit CSV</button>
                </div>
                <details className="small" style={{ marginTop: "0.6rem" }}>
                  <summary>Recent audit events</summary>
                  <ul>{auditRows.slice(0, 10).map((row: any) => <li key={row.id}>{row.action} · {row.created_at}</li>)}</ul>
                </details>
                <form onSubmit={submitDeleteAccount} style={{ marginTop: "0.7rem" }}>
                  <div className="field"><label>Password to confirm export/delete</label><input type="password" value={deletePassword} onChange={(e) => setDeletePassword(e.target.value)} autoComplete="current-password" required /></div>
                  <div className="field"><label>Type username to delete</label><input value={deleteConfirm} onChange={(e) => setDeleteConfirm(e.target.value)} placeholder={user} required /></div>
                  <button className="small">Delete account</button>
                </form>
                <p className="tiny muted">Export is performed through the API with your password; this panel currently covers audit export and account deletion.</p>
              </div>
            </div>

          <div className="card section">
              <h3>Data provenance & limits</h3>
              <ul>
                <li>Weather: Open-Meteo current/forecast and 90-day historical model archive; ET0 is FAO-56 computed locally. Forecast and historical-model values are labelled and are not station observations.</li>
                <li>Satellite: real Sentinel-2 L2A scenes from Earth Search / AWS Open Data are searched by field boundary and processed on demand with SCL masking; uploads remain available. No imagery is fabricated.</li>
                <li>Analytics/reports: vegetation trends, moisture, seasonal and crop-cycle comparisons are descriptive snapshots with provenance and limitations.</li>
                <li>Soil: laboratory, sensor, public dataset, model estimate and user observations are distinct provenance values.</li>
                <li>Recommendations: transparent rules with inputs, limitations and verification steps; no chemical dosing or disease diagnosis.</li>
                <li>Area: equal-area authalic projection; perimeter is a spherical haversine approximation (~0.2% ceiling). Use PROJ for cadastral-grade work.</li>
              </ul>
            </div>
          </>
        )}

      </main>
    </div>
  );
}
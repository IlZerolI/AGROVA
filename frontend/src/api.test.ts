import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  api,
  clearQueue,
  mutateOrQueue,
  pendingChanges,
  queueChange,
  type QueuedChange,
} from "./api";

const change: QueuedChange = {
  entity: "field",
  record_id: "field-1",
  payload: { name: "North" },
  client_updated_at: new Date().toISOString(),
};

describe("offline mutation queue", () => {
  beforeEach(() => {
    clearQueue();
    localStorage.clear();
  });

  it("queues a network failure and flushes it on the next successful push", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("network unavailable")));
    await expect(mutateOrQueue(() => api.farms(), change)).rejects.toMatchObject({ status: 0 });
    expect(pendingChanges()).toHaveLength(1);
    expect(pendingChanges()[0].record_id).toBe("field-1");

    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      headers: new Headers({ "content-type": "application/json" }),
      text: async () => JSON.stringify({ applied: ["field:field-1"], conflicts: [], server_time: new Date().toISOString() }),
    }));
    // The queue entry is consumed by flushQueue; test the helper directly.
    const { flushQueue } = await import("./api");
    const result = await flushQueue();
    expect(result.applied).toContain("field:field-1");
    expect(pendingChanges()).toHaveLength(0);
  });

  it("does not queue deterministic 4xx validation errors", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
      ok: false,
      status: 422,
      headers: new Headers({ "content-type": "application/json" }),
      text: async () => JSON.stringify({ detail: "invalid" }),
    }));
    await expect(mutateOrQueue(() => api.farms(), change)).rejects.toMatchObject({ status: 422 });
    expect(pendingChanges()).toHaveLength(0);
  });

  it("starts MFA setup with POST", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      headers: new Headers({ "content-type": "application/json" }),
      text: async () => JSON.stringify({ enabled: false, secret: "ABCDEFGHIJKLMNOP", uri: "otpauth://test" }),
    });
    vi.stubGlobal("fetch", fetchMock);
    await api.mfaSetup();
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/auth/2fa/setup",
      expect.objectContaining({ method: "POST" }),
    );
  });

  it("registers a background sync when a change is queued", async () => {
    const register = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "serviceWorker", {
      configurable: true,
      value: { ready: Promise.resolve({ sync: { register } }) },
    });
    queueChange(change);
    await Promise.resolve();
    await Promise.resolve();
    expect(register).toHaveBeenCalledWith("agrova-sync");
  });
});
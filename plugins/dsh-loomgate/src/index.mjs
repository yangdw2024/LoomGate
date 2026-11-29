import { readFileSync } from "node:fs";

export const manifest = JSON.parse(
  readFileSync(new URL("../dsh-plugin.json", import.meta.url), "utf8"),
);

const VALID_ROUTE_MODES = new Set(["lock", "stage_aware"]);
const VALID_INSPECTOR_ACTIONS = new Set(["list", "get", "clear"]);

/**
 * Format a compact single-line capsule for DeepSeek Harness status bar rendering.
 *
 * @param {Record<string, any> | null | undefined} health - Response from GET /healthz
 * @param {Record<string, any> | null | undefined} savings - Response from GET /api/analytics/savings
 * @returns {string}
 */
export function formatSavingsCapsule(health, savings) {
  const killActive = Boolean(health?.kill_switch_active);
  const routeMode = health?.route_mode || "unknown";
  const badge = killActive
    ? "KILL-SWITCH"
    : routeMode === "lock"
      ? "LOCK"
      : routeMode === "stage_aware"
        ? "STAGE-AWARE"
        : String(routeMode).toUpperCase();

  const rawRatio = Number(savings?.avg_cache_hit_ratio ?? 0);
  const ratioPct = Number.isFinite(rawRatio)
    ? (rawRatio <= 1 ? rawRatio * 100 : rawRatio).toFixed(1)
    : "0.0";

  const cacheSaved = Number(savings?.estimated_cache_savings_usd ?? 0);
  const stopLossSaved = Number(savings?.estimated_stop_loss_savings_usd ?? 0);
  const totalSaved =
    (Number.isFinite(cacheSaved) ? cacheSaved : 0) +
    (Number.isFinite(stopLossSaved) ? stopLossSaved : 0);

  return `LoomGate [${badge}] | Cache ${ratioPct}% | Saved $${totalSaved.toFixed(2)}`;
}

/**
 * Create a DeepSeek Harness plugin instance connected to a LoomGate daemon.
 *
 * @param {{ baseUrl?: string, adminPassword?: string, fetchImpl?: typeof fetch }} [options]
 */
export function createLoomGatePlugin(options = {}) {
  const baseUrl = String(
    options.baseUrl || process.env.LOOMGATE_URL || "http://127.0.0.1:8787",
  ).replace(/\/+$/, "");
  const adminPassword =
    options.adminPassword ?? process.env.LOOMGATE_ADMIN_PASSWORD ?? "";
  const fetchImpl = options.fetchImpl || globalThis.fetch;

  if (typeof fetchImpl !== "function") {
    throw new Error(
      "Global fetch is unavailable; Node.js >= 18 is required or pass fetchImpl.",
    );
  }

  async function request(method, path, body) {
    const headers = {
      Accept: "application/json",
    };
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
    }
    if (adminPassword) {
      headers["x-admin-password"] = adminPassword;
    }

    const res = await fetchImpl(`${baseUrl}${path}`, {
      method,
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });

    const text = await res.text();
    let data = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch {
        data = { raw: text };
      }
    }

    if (!res.ok) {
      const detail =
        data && typeof data === "object"
          ? data.error || data.message || JSON.stringify(data)
          : String(text || res.statusText);
      const err = new Error(
        `LoomGate HTTP ${res.status} on ${method} ${path}: ${detail}`,
      );
      err.status = res.status;
      err.data = data;
      throw err;
    }

    return data;
  }

  function listTools() {
    return manifest.tools.map((tool) => structuredClone(tool));
  }

  async function callTool(name, args = {}) {
    const input = args && typeof args === "object" ? args : {};

    switch (name) {
      case "loomgate_status": {
        const daysNum = Number(input.days ?? 30);
        const days = Number.isFinite(daysNum) && daysNum >= 1 ? Math.floor(daysNum) : 30;
        const [health, status, savings] = await Promise.all([
          request("GET", "/healthz"),
          request("GET", "/api/status"),
          request("GET", `/api/analytics/savings?days=${encodeURIComponent(String(days))}`),
        ]);
        return {
          health,
          status,
          savings,
          capsule: formatSavingsCapsule(health, savings),
        };
      }

      case "loomgate_switch_mode": {
        const mode = input.mode;
        if (typeof mode !== "string" || !VALID_ROUTE_MODES.has(mode)) {
          throw new Error(
            `Invalid route mode "${String(mode)}". Expected "lock" or "stage_aware".`,
          );
        }
        return request("POST", "/api/route-mode", { mode });
      }

      case "loomgate_inspector": {
        const action = input.action ?? (input.request_id ? "get" : "list");
        if (!VALID_INSPECTOR_ACTIONS.has(action)) {
          throw new Error(
            `Invalid inspector action "${String(action)}". Expected "list", "get", or "clear".`,
          );
        }
        if (action === "clear") {
          return request("DELETE", "/api/inspector");
        }
        if (action === "get") {
          if (typeof input.request_id !== "string" || !input.request_id.trim()) {
            throw new Error("request_id is required when action is 'get'.");
          }
          return request(
            "GET",
            `/api/inspector/${encodeURIComponent(input.request_id.trim())}`,
          );
        }
        const limitNum = Number(input.limit ?? 20);
        const limit =
          Number.isFinite(limitNum) && limitNum >= 1 ? Math.floor(limitNum) : 20;
        return request(
          "GET",
          `/api/inspector?limit=${encodeURIComponent(String(limit))}`,
        );
      }

      case "loomgate_fork_diff": {
        const stepId = typeof input.step_id === "string" ? input.step_id.trim() : "";
        const targetModel =
          typeof input.target_model === "string" ? input.target_model.trim() : "";
        if (!stepId) {
          throw new Error("step_id is required for loomgate_fork_diff.");
        }
        if (!targetModel) {
          throw new Error("target_model is required for loomgate_fork_diff.");
        }

        const forkResult = await request(
          "POST",
          `/api/steps/${encodeURIComponent(stepId)}/fork`,
          { target_model: targetModel },
        );

        if (input.export_markdown && forkResult?.forked?.step_id) {
          const exported = await request("POST", "/api/steps/export-diff", {
            original_step_id: stepId,
            forked_step_id: forkResult.forked.step_id,
            redact_secrets: input.redact_secrets !== false,
          });
          return {
            ...forkResult,
            markdown: exported?.markdown ?? exported,
          };
        }

        return forkResult;
      }

      case "loomgate_kill_switch": {
        if (typeof input.active === "boolean") {
          return request("POST", "/api/emergency/kill-switch", {
            active: input.active,
          });
        }
        return request("GET", "/api/emergency/kill-switch");
      }

      default:
        throw new Error(`Unknown LoomGate tool: ${String(name)}`);
    }
  }

  return {
    manifest,
    listTools,
    callTool,
  };
}

export default createLoomGatePlugin;

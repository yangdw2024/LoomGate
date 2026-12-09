import { describe, it, before, after } from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import { createLoomGatePlugin, formatSavingsCapsule, manifest } from "../src/index.mjs";

const ADMIN_PASSWORD = "test-secret-password";

function readJsonBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    req.on("data", (c) => chunks.push(c));
    req.on("end", () => {
      const raw = Buffer.concat(chunks).toString("utf8");
      if (!raw) return resolve(null);
      try {
        resolve(JSON.parse(raw));
      } catch (err) {
        reject(err);
      }
    });
    req.on("error", reject);
  });
}

describe("dsh-loomgate plugin", () => {
  let server;
  let baseUrl;
  let state;

  before(async () => {
    state = {
      routeMode: "lock",
      killSwitchActive: false,
      inspectorEntries: [
        { request_id: "req-1", model: "claude-sonnet-4-20250514", status: 200, ttft_ms: 180 },
        { request_id: "req-2", model: "deepseek-reasoner", status: 200, ttft_ms: 240 },
      ],
      lastHeaders: {},
    };

    server = http.createServer(async (req, res) => {
      const url = new URL(req.url, "http://127.0.0.1");
      state.lastHeaders = req.headers;

      const sendJson = (code, payload) => {
        res.writeHead(code, { "Content-Type": "application/json" });
        res.end(JSON.stringify(payload));
      };

      if (url.pathname === "/healthz" && req.method === "GET") {
        return sendJson(200, {
          status: "ok",
          version: "2.0.0",
          kernel: "gateway-core",
          bind_addr: "127.0.0.1:8787",
          route_mode: state.routeMode,
          admin_auth_required: true,
          kill_switch_active: state.killSwitchActive,
        });
      }

      if (req.headers["x-admin-password"] !== ADMIN_PASSWORD) {
        return sendJson(401, { error: "invalid or missing admin password" });
      }

      if (url.pathname === "/api/status" && req.method === "GET") {
        return sendJson(200, {
          bind_addr: "127.0.0.1:8787",
          route_mode: state.routeMode,
          channels: [{ id: "ch-anthropic", healthy: true }],
        });
      }

      if (url.pathname === "/api/analytics/savings" && req.method === "GET") {
        const days = Number(url.searchParams.get("days") || "30");
        return sendJson(200, {
          window_days: days,
          total_requests: 120,
          completed_requests: 118,
          aborted_by_client_count: 2,
          sticky_hit_count: 102,
          avg_cache_hit_ratio: 0.842,
          estimated_actual_cost_usd: 4.15,
          estimated_cache_savings_usd: 11.2,
          estimated_stop_loss_savings_usd: 1.14,
          by_model: [],
        });
      }

      if (url.pathname === "/api/route-mode" && req.method === "POST") {
        const body = await readJsonBody(req);
        state.routeMode = body.mode;
        return sendJson(200, { ok: true, mode: state.routeMode });
      }

      if (url.pathname === "/api/inspector" && req.method === "GET") {
        const limit = Number(url.searchParams.get("limit") || "20");
        return sendJson(200, { entries: state.inspectorEntries.slice(0, limit) });
      }

      if (url.pathname === "/api/inspector" && req.method === "DELETE") {
        state.inspectorEntries = [];
        return sendJson(200, { ok: true });
      }

      if (url.pathname.startsWith("/api/inspector/") && req.method === "GET") {
        const id = decodeURIComponent(url.pathname.slice("/api/inspector/".length));
        const found = state.inspectorEntries.find((e) => e.request_id === id);
        if (!found) return sendJson(404, { error: `traffic entry '${id}' not found` });
        return sendJson(200, found);
      }

      if (url.pathname.startsWith("/api/steps/") && url.pathname.endsWith("/fork") && req.method === "POST") {
        const stepId = decodeURIComponent(
          url.pathname.slice("/api/steps/".length, -"/fork".length),
        );
        const body = await readJsonBody(req);
        return sendJson(200, {
          original: { step_id: stepId, actual_model: "claude-sonnet-4-20250514", ttft_ms: 210 },
          forked: { step_id: `${stepId}-fork-1`, actual_model: body.target_model, ttft_ms: 140 },
        });
      }

      if (url.pathname === "/api/steps/export-diff" && req.method === "POST") {
        const body = await readJsonBody(req);
        return sendJson(200, {
          markdown: `# Fork Diff ${body.original_step_id} -> ${body.forked_step_id} (redacted=${body.redact_secrets})`,
        });
      }

      if (url.pathname === "/api/emergency/kill-switch" && req.method === "GET") {
        return sendJson(200, { active: state.killSwitchActive });
      }

      if (url.pathname === "/api/emergency/kill-switch" && req.method === "POST") {
        const body = await readJsonBody(req);
        state.killSwitchActive = Boolean(body.active);
        return sendJson(200, { ok: true, active: state.killSwitchActive });
      }

      return sendJson(404, { error: "not found" });
    });

    await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
    const addr = server.address();
    baseUrl = `http://127.0.0.1:${addr.port}`;
  });

  after(async () => {
    await new Promise((resolve) => server.close(resolve));
  });

  it("exposes manifest metadata and all 5 tools", () => {
    const plugin = createLoomGatePlugin({ baseUrl, adminPassword: ADMIN_PASSWORD });
    assert.equal(manifest.id, "dsh-loomgate");
    assert.equal(manifest.version, "2.1.1");
    const names = plugin.listTools().map((t) => t.name);
    assert.deepEqual(names, [
      "loomgate_status",
      "loomgate_switch_mode",
      "loomgate_inspector",
      "loomgate_fork_diff",
      "loomgate_kill_switch",
    ]);
  });

  it("loomgate_status returns health, status, savings, and formatted capsule", async () => {
    const plugin = createLoomGatePlugin({ baseUrl, adminPassword: ADMIN_PASSWORD });
    const res = await plugin.callTool("loomgate_status", { days: 7 });
    assert.equal(res.health.status, "ok");
    assert.equal(res.status.channels.length, 1);
    assert.equal(res.savings.window_days, 7);
    assert.equal(res.capsule, "LoomGate [LOCK] | Cache 84.2% | Saved $12.34");
  });

  it("loomgate_switch_mode switches routing modes and validates input", async () => {
    const plugin = createLoomGatePlugin({ baseUrl, adminPassword: ADMIN_PASSWORD });
    const switched = await plugin.callTool("loomgate_switch_mode", { mode: "stage_aware" });
    assert.deepEqual(switched, { ok: true, mode: "stage_aware" });
    assert.equal(state.routeMode, "stage_aware");

    await assert.rejects(
      () => plugin.callTool("loomgate_switch_mode", { mode: "invalid_mode" }),
      /Invalid route mode/,
    );
  });

  it("loomgate_inspector lists, gets by request_id, and clears entries", async () => {
    const plugin = createLoomGatePlugin({ baseUrl, adminPassword: ADMIN_PASSWORD });

    const listed = await plugin.callTool("loomgate_inspector", { action: "list", limit: 1 });
    assert.equal(listed.entries.length, 1);
    assert.equal(listed.entries[0].request_id, "req-1");

    const entry = await plugin.callTool("loomgate_inspector", { action: "get", request_id: "req-2" });
    assert.equal(entry.model, "deepseek-reasoner");

    const cleared = await plugin.callTool("loomgate_inspector", { action: "clear" });
    assert.deepEqual(cleared, { ok: true });
    assert.equal(state.inspectorEntries.length, 0);
  });

  it("loomgate_fork_diff forks a step and optionally exports redacted markdown", async () => {
    const plugin = createLoomGatePlugin({ baseUrl, adminPassword: ADMIN_PASSWORD });

    const diff = await plugin.callTool("loomgate_fork_diff", {
      step_id: "step-42",
      target_model: "deepseek-chat",
      export_markdown: true,
      redact_secrets: true,
    });
    assert.equal(diff.original.step_id, "step-42");
    assert.equal(diff.forked.actual_model, "deepseek-chat");
    assert.match(diff.markdown, /step-42 -> step-42-fork-1 \(redacted=true\)/);
  });

  it("loomgate_kill_switch queries and toggles emergency kill switch", async () => {
    const plugin = createLoomGatePlugin({ baseUrl, adminPassword: ADMIN_PASSWORD });

    const initial = await plugin.callTool("loomgate_kill_switch");
    assert.deepEqual(initial, { active: false });

    const engaged = await plugin.callTool("loomgate_kill_switch", { active: true });
    assert.deepEqual(engaged, { ok: true, active: true });

    const disarmed = await plugin.callTool("loomgate_kill_switch", { active: false });
    assert.deepEqual(disarmed, { ok: true, active: false });
  });

  it("sends x-admin-password header and surfaces 401 when password is wrong", async () => {
    const badPlugin = createLoomGatePlugin({ baseUrl, adminPassword: "wrong" });
    await assert.rejects(
      () => badPlugin.callTool("loomgate_kill_switch"),
      /LoomGate HTTP 401/,
    );
  });

  it("formatSavingsCapsule renders kill-switch and stage_aware badges", () => {
    assert.equal(
      formatSavingsCapsule(
        { route_mode: "stage_aware", kill_switch_active: false },
        { avg_cache_hit_ratio: 0.75, estimated_cache_savings_usd: 2.5, estimated_stop_loss_savings_usd: 0.5 },
      ),
      "LoomGate [STAGE-AWARE] | Cache 75.0% | Saved $3.00",
    );
    assert.equal(
      formatSavingsCapsule(
        { route_mode: "lock", kill_switch_active: true },
        { avg_cache_hit_ratio: 0.5, estimated_cache_savings_usd: 1.0, estimated_stop_loss_savings_usd: 0 },
      ),
      "LoomGate [KILL-SWITCH] | Cache 50.0% | Saved $1.00",
    );
  });
});

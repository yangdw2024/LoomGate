import test from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import { execFile } from "node:child_process";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { LoomGateClient } from "../dist/index.js";

const execFileAsync = promisify(execFile);

test("LoomGateClient interacts with health, channels, 3 protocols, fork & cloud endpoints", async () => {
  const seen = [];
  const seenSessions = new Set();
  let licenseState = {
    active: false,
    tier: "community",
    license_id: null,
    holder: null,
    seats: 0,
    expires_at_unix: null,
    features: [],
    source: "none",
    error: null,
  };
  const server = http.createServer((req, res) => {
    let raw = "";
    req.on("data", (c) => (raw += c));
    req.on("end", () => {
      seen.push({ method: req.method, url: req.url, auth: req.headers["authorization"], body: raw });
      res.setHeader("Content-Type", "application/json");
      if (req.url === "/healthz") {
        res.end(JSON.stringify({ status: "ok", route_mode: "lock" }));
      } else if (req.url === "/metrics/channels") {
        res.end(JSON.stringify({ channels: [{ id: "gemini-primary", protocol: "gemini", health: "healthy", inflight: 0, ewma_ttft_ms: null, total_requests: 1 }] }));
      } else if (req.url === "/api/cloud/status") {
        res.end(JSON.stringify({ connected: true, tenant_id: "team-default", synced_channels: 1, telemetry_uploaded: 2 }));
      } else if (req.url.startsWith("/api/analytics/savings")) {
        res.end(JSON.stringify({ window_days: 30, total_requests: 12, aborted_by_client_count: 2, total_cache_read_tokens: 450000, avg_cache_hit_ratio: 0.82, estimated_cache_savings_usd: 1.215, estimated_stop_loss_savings_usd: 0.024, by_model: [] }));
      } else if (req.url.startsWith("/api/local/discover")) {
        res.end(JSON.stringify({ providers: [{ kind: "ollama", display_name: "Ollama", suggested_channel_id: "local-ollama", base_url: "http://127.0.0.1:11434", port: 11434, models: ["qwen2.5-coder:7b"], latency_ms: 4 }] }));
      } else if (req.url === "/api/steps/export-diff") {
        res.end(JSON.stringify({ original_step_id: "s1", forked_step_id: "s2", original_model: "claude-sonnet-4-20250514", forked_model: "gpt-4o", redacted: true, redactions_applied: 2, sanitized_original_text: "[REDACTED_SECRET]", sanitized_forked_text: "ok", markdown: "# LoomGate Fork & Diff Report\n[REDACTED_SECRET]" }));
      } else if (req.url === "/v1beta/models/gemini-2.5-pro:generateContent") {
        res.setHeader("X-Gateway-Actual-Model", "gemini-2.5-pro");
        res.end(JSON.stringify({ candidates: [{ content: { parts: [{ text: "ok" }] } }] }));
      } else if (req.url === "/v1/responses" && req.method === "POST") {
        res.setHeader("X-Gateway-Actual-Model", "gpt-5-codex");
        res.end(
          JSON.stringify({
            id: "resp_test_1",
            object: "response",
            status: "completed",
            model: "gpt-5-codex",
            output: [{ type: "message", role: "assistant", content: [{ type: "output_text", text: "responses ok" }] }],
          })
        );
      } else if (req.url.startsWith("/api/inspector") && req.method === "GET") {
        res.end(
          JSON.stringify({
            entries: [
              {
                request_id: "req_insp_1",
                ts_ms: 1700000000000,
                downstream_protocol: "openai_responses",
                upstream_protocol: "openai_responses",
                requested_model: "gpt-5-codex",
                actual_model: "gpt-5-codex",
                channel_id: "openai-responses-primary",
                route_mode: "lock",
                sticky_hit: false,
                stream: false,
                ttft_ms: 12,
                status: "completed",
                input_tokens: 100,
                cache_read_tokens: 0,
                output_tokens: 20,
                guardrail_redactions: 1,
                blocked_reason: null,
                inbound_preview: "[REDACTED_SECRET]",
                canonical_ir_summary: "{}",
                upstream_preview: "responses ok",
                sse_events: [],
              },
            ],
          })
        );
      } else if (req.url === "/api/inspector" && req.method === "DELETE") {
        res.end(JSON.stringify({ ok: true }));
      } else if (req.url === "/api/steps/s1/replay" && req.method === "POST") {
        const parsed = raw ? JSON.parse(raw) : {};
        res.end(
          JSON.stringify({
            original: { step_id: "s1", session_id: "sess-1", parent_step_id: null, turn_index: 0, channel_id: "anthropic-primary", actual_model: "claude-sonnet-4-20250514", route_mode: "lock", sticky_hit: false, ttft_ms: 20, input_tokens: 100, cache_read_tokens: 0, output_tokens: 15, status: "completed", response_text: "orig" },
            forked: { step_id: "s2", session_id: "sess-1", parent_step_id: "s1", turn_index: 0, channel_id: "openai-primary", actual_model: parsed.target_model || "gpt-4o", route_mode: "lock", sticky_hit: false, ttft_ms: 15, input_tokens: 110, cache_read_tokens: 0, output_tokens: 18, status: "completed", response_text: "replayed" },
            ttft_delta_ms: -5,
            output_tokens_delta: 3,
            cache_hit_ratio_delta: 0,
          })
        );
      } else if (req.url.startsWith("/api/sessions/export-eval") && req.method === "GET") {
        const urlObj = new URL(req.url, "http://127.0.0.1");
        const redact = urlObj.searchParams.get("redact") !== "false";
        const line = JSON.stringify({
          id: "s1",
          model: "gpt-4o",
          request: { prompt: redact ? "[REDACTED_SECRET]" : "sk-raw-secret" },
          response: { text: "ok" },
        });
        res.end(
          JSON.stringify({
            count: 1,
            redacted: redact,
            redactions_applied: redact ? 1 : 0,
            jsonl: line,
          })
        );
      } else if (req.url === "/v1/messages" && req.method === "POST") {
        const sid = req.headers["x-session-id"] || "";
        const hit = Boolean(sid && seenSessions.has(sid));
        if (sid) seenSessions.add(sid);
        res.setHeader("X-Gateway-Sticky-Hit", hit ? "true" : "false");
        res.end(
          JSON.stringify({
            id: "msg_bench_1",
            type: "message",
            role: "assistant",
            model: "claude-sonnet-4-20250514",
            content: [{ type: "text", text: "ok" }],
            usage: {
              input_tokens: hit ? 100 : 1000,
              cache_read_input_tokens: hit ? 900 : 0,
              output_tokens: 20,
            },
          })
        );
      } else if (req.url === "/api/license" && req.method === "GET") {
        res.end(JSON.stringify(licenseState));
      } else if (req.url === "/api/license/activate" && req.method === "POST") {
        const parsed = raw ? JSON.parse(raw) : {};
        if (!parsed.license_key || parsed.license_key.includes("invalid")) {
          res.statusCode = 400;
          res.end(JSON.stringify({ error: "invalid license signature" }));
          return;
        }
        licenseState = {
          active: true,
          tier: "team",
          license_id: "lic_test_team_1",
          holder: "LoomGate QA Team",
          seats: 5,
          expires_at_unix: 1893456000,
          features: ["team_rbac", "prometheus_metrics"],
          source: "api",
          error: null,
        };
        res.end(JSON.stringify(licenseState));
      } else if (req.url === "/api/license" && req.method === "DELETE") {
        licenseState = {
          active: false,
          tier: "community",
          license_id: null,
          holder: null,
          seats: 0,
          expires_at_unix: null,
          features: [],
          source: "none",
          error: null,
        };
        res.end(JSON.stringify(licenseState));
      } else if (req.url === "/metrics" && req.method === "GET") {
        res.setHeader("Content-Type", "text/plain; version=0.0.4; charset=utf-8");
        res.end(
          [
            '# HELP loomgate_info LoomGate edge gateway build and routing mode info.',
            '# TYPE loomgate_info gauge',
            'loomgate_info{version="2.1.1",route_mode="lock"} 1',
            '# HELP loomgate_requests_total Total inference requests recorded in local trajectory store.',
            '# TYPE loomgate_requests_total counter',
            'loomgate_requests_total 12',
            `loomgate_license_active{tier="${licenseState.tier}"} ${licenseState.active ? 1 : 0}`,
            "",
          ].join("\n")
        );
      } else {
        res.statusCode = 404;
        res.end(JSON.stringify({ error: "not found" }));
      }
    });
  });

  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address();
  const client = new LoomGateClient({ baseUrl: `http://127.0.0.1:${port}`, token: "lg_test_token" });

  try {
    const h = await client.health();
    assert.equal(h.status, "ok");

    const chs = await client.channels();
    assert.equal(chs.length, 1);
    assert.equal(chs[0].id, "gemini-primary");

    const cloud = await client.cloudStatus();
    assert.equal(cloud.connected, true);

    const sav = await client.savings(30);
    assert.equal(sav.total_requests, 12);
    assert.equal(sav.aborted_by_client_count, 2);

    const locals = await client.discoverLocal([11434]);
    assert.equal(locals.length, 1);
    assert.equal(locals[0].kind, "ollama");

    const exp = await client.exportForkDiff("s1", "s2", true);
    assert.equal(exp.redacted, true);
    assert.equal(exp.redactions_applied, 2);

    const gem = await client.generateContent("gemini-2.5-pro", {
      contents: [{ role: "user", parts: [{ text: "hi" }] }],
    }, { sessionId: "s-1" });
    assert.equal(gem.status, 200);
    assert.equal(gem.headers["x-gateway-actual-model"], "gemini-2.5-pro");

    const resp = await client.responses(
      { model: "gpt-5-codex", input: "hello responses" },
      { sessionId: "s-resp-1" }
    );
    assert.equal(resp.status, 200);
    assert.equal(resp.headers["x-gateway-actual-model"], "gpt-5-codex");
    assert.equal(resp.data.object, "response");

    const entries = await client.inspector(10);
    assert.equal(entries.length, 1);
    assert.equal(entries[0].request_id, "req_insp_1");
    assert.equal(entries[0].inbound_preview, "[REDACTED_SECRET]");
    assert.ok(seen.some((s) => s.method === "GET" && s.url === "/api/inspector?limit=10"));

    const cleared = await client.clearInspector();
    assert.equal(cleared.ok, true);
    assert.ok(seen.some((s) => s.method === "DELETE" && s.url === "/api/inspector"));

    const cliPath = fileURLToPath(new URL("../bin/loomgate.mjs", import.meta.url));
    const { stdout } = await execFileAsync(process.execPath, [cliPath, "inspector", "5"], {
      env: { ...process.env, LOOMGATE_URL: `http://127.0.0.1:${port}`, LOOMGATE_TOKEN: "lg_test_token" },
    });
    const cliEntries = JSON.parse(stdout);
    assert.equal(cliEntries.length, 1);
    assert.equal(cliEntries[0].request_id, "req_insp_1");
    assert.ok(seen.some((s) => s.method === "GET" && s.url === "/api/inspector?limit=5"));

    const replayRes = await client.editAndReplayStep("s1", {
      target_model: "gpt-4o",
      override_system: "Strict reviewer",
      override_last_user: "EDITED_PROMPT",
    });
    assert.equal(replayRes.forked.parent_step_id, "s1");
    assert.equal(replayRes.forked.actual_model, "gpt-4o");
    const replayReq = seen.find((s) => s.method === "POST" && s.url === "/api/steps/s1/replay");
    assert.ok(replayReq);
    assert.equal(JSON.parse(replayReq.body).override_last_user, "EDITED_PROMPT");

    const evalExp = await client.exportEvalJsonl({ sessionId: "sess-1", limit: 25, redact: true });
    assert.equal(evalExp.count, 1);
    assert.equal(evalExp.redacted, true);
    assert.ok(evalExp.jsonl.includes("[REDACTED_SECRET]"));
    assert.ok(seen.some((s) => s.method === "GET" && s.url === "/api/sessions/export-eval?session_id=sess-1&limit=25&redact=true"));

    const benchReport = await client.runCacheBenchmark({
      model: "claude-sonnet-4-20250514",
      turns: 4,
      protocol: "anthropic",
    });
    assert.equal(benchReport.turns, 4);
    assert.equal(benchReport.control.sticky_hits, 0);
    assert.equal(benchReport.control.cache_read_tokens, 0);
    assert.equal(benchReport.treatment.sticky_hits, 3);
    assert.ok(benchReport.treatment.cache_read_tokens > benchReport.control.cache_read_tokens);
    assert.ok(benchReport.treatment.avg_cache_hit_ratio > benchReport.control.avg_cache_hit_ratio);
    assert.ok(benchReport.cache_hit_lift_pp > 0);

    const { stdout: evalOut } = await execFileAsync(process.execPath, [cliPath, "eval-export", "sess-1"], {
      env: { ...process.env, LOOMGATE_URL: `http://127.0.0.1:${port}`, LOOMGATE_TOKEN: "lg_test_token" },
    });
    const evalParsed = JSON.parse(evalOut.trim());
    assert.equal(evalParsed.id, "s1");
    assert.equal(evalParsed.request.prompt, "[REDACTED_SECRET]");

    const { stdout: benchOut } = await execFileAsync(
      process.execPath,
      [cliPath, "bench", "--model", "claude-sonnet-4-20250514", "--turns", "4", "--protocol", "anthropic"],
      {
        env: { ...process.env, LOOMGATE_URL: `http://127.0.0.1:${port}`, LOOMGATE_TOKEN: "lg_test_token" },
      }
    );
    const cliBench = JSON.parse(benchOut);
    assert.equal(cliBench.treatment.sticky_hits, 3);
    assert.ok(cliBench.treatment.cache_read_tokens > cliBench.control.cache_read_tokens);

    const licInitial = await client.license();
    assert.equal(licInitial.active, false);
    assert.equal(licInitial.tier, "community");

    await assert.rejects(() => client.activateLicense("LG1.invalid.sig"), /HTTP 400/);

    const licActivated = await client.activateLicense("LG1.valid_payload.valid_sig");
    assert.equal(licActivated.active, true);
    assert.equal(licActivated.tier, "team");
    assert.equal(licActivated.seats, 5);

    const promText = await client.metrics();
    assert.equal(typeof promText, "string");
    assert.ok(promText.includes('loomgate_info{version="2.1.1"'));
    assert.ok(promText.includes('loomgate_license_active{tier="team"} 1'));

    const licCleared = await client.clearLicense();
    assert.equal(licCleared.active, false);
    assert.equal(licCleared.tier, "community");

    const { stdout: licCliActivateOut } = await execFileAsync(
      process.execPath,
      [cliPath, "license", "activate", "LG1.cli_payload.cli_sig"],
      {
        env: { ...process.env, LOOMGATE_URL: `http://127.0.0.1:${port}`, LOOMGATE_TOKEN: "lg_test_token" },
      }
    );
    const licCliActivated = JSON.parse(licCliActivateOut);
    assert.equal(licCliActivated.active, true);
    assert.equal(licCliActivated.tier, "team");

    const { stdout: metricsCliOut } = await execFileAsync(
      process.execPath,
      [cliPath, "metrics"],
      {
        env: { ...process.env, LOOMGATE_URL: `http://127.0.0.1:${port}`, LOOMGATE_TOKEN: "lg_test_token" },
      }
    );
    assert.ok(metricsCliOut.includes('loomgate_license_active{tier="team"} 1'));

    const { stdout: licCliClearOut } = await execFileAsync(
      process.execPath,
      [cliPath, "license", "clear"],
      {
        env: { ...process.env, LOOMGATE_URL: `http://127.0.0.1:${port}`, LOOMGATE_TOKEN: "lg_test_token" },
      }
    );
    assert.equal(JSON.parse(licCliClearOut).tier, "community");

    const { stdout: licCliStatusOut } = await execFileAsync(
      process.execPath,
      [cliPath, "license"],
      {
        env: { ...process.env, LOOMGATE_URL: `http://127.0.0.1:${port}`, LOOMGATE_TOKEN: "lg_test_token" },
      }
    );
    assert.equal(JSON.parse(licCliStatusOut).active, false);

    assert.equal(seen[0].auth, "Bearer lg_test_token");
  } finally {
    server.close();
  }
});

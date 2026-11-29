/**
 * Official Zero-Dependency SDK for LoomGate Edge-Cloud Hybrid Microkernel AI Gateway.
 */
export class LoomGateClient {
  constructor(options = {}) {
    this.baseUrl = (options.baseUrl || process.env.LOOMGATE_URL || "http://127.0.0.1:8787").replace(/\/+$/, "");
    this.token = options.token ?? process.env.LOOMGATE_TOKEN;
    this.fetchImpl = options.fetchImpl || globalThis.fetch;
    if (typeof this.fetchImpl !== "function") {
      throw new Error("Global fetch is unavailable; Node.js >= 18 is required or pass options.fetchImpl.");
    }
  }

  _buildHeaders(opts = {}) {
    const headers = {
      "Content-Type": "application/json",
      ...(opts.headers || {}),
    };
    if (this.token) {
      headers["Authorization"] = `Bearer ${this.token}`;
    }
    if (opts.sessionId) {
      headers["X-Session-Id"] = opts.sessionId;
    }
    if (opts.taskStage) {
      headers["X-Gateway-Task-Stage"] = opts.taskStage;
    }
    if (opts.routeMode) {
      headers["X-Gateway-Route-Mode"] = opts.routeMode;
    }
    return headers;
  }

  async _request(method, path, body, opts = {}) {
    const res = await this.fetchImpl(`${this.baseUrl}${path}`, {
      method,
      headers: this._buildHeaders(opts),
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
    const text = await res.text();
    let data;
    try {
      data = text ? JSON.parse(text) : null;
    } catch {
      data = { raw: text };
    }
    const headers = {};
    res.headers.forEach((v, k) => {
      headers[k.toLowerCase()] = v;
    });
    return { status: res.status, headers, data };
  }

  async _mustOk(method, path, body, opts = {}) {
    const r = await this._request(method, path, body, opts);
    if (r.status < 200 || r.status >= 300) {
      const msg = typeof r.data === "object" && r.data !== null ? JSON.stringify(r.data) : String(r.data);
      throw new Error(`LoomGate HTTP ${r.status} on ${method} ${path}: ${msg}`);
    }
    return r.data;
  }

  health() {
    return this._mustOk("GET", "/healthz");
  }

  async channels() {
    const res = await this._mustOk("GET", "/metrics/channels");
    return res.channels || [];
  }

  middleware() {
    return this._mustOk("GET", "/api/middleware");
  }

  async sessions() {
    const res = await this._mustOk("GET", "/api/sessions");
    return res.sessions || [];
  }

  async sessionSteps(sessionId) {
    const res = await this._mustOk("GET", `/api/sessions/${encodeURIComponent(sessionId)}/steps`);
    return res.steps || [];
  }

  forkStep(stepId, targetModel) {
    return this._mustOk("POST", `/api/steps/${encodeURIComponent(stepId)}/fork`, {
      target_model: targetModel,
    });
  }

  editAndReplayStep(stepId, edit) {
    return this._mustOk("POST", `/api/steps/${encodeURIComponent(stepId)}/replay`, edit);
  }

  exportEvalJsonl(opts = {}) {
    const params = new URLSearchParams();
    if (opts.sessionId) {
      params.set("session_id", String(opts.sessionId));
    }
    if (opts.limit !== undefined && opts.limit !== null) {
      params.set("limit", String(opts.limit));
    }
    if (opts.redact !== undefined) {
      params.set("redact", opts.redact ? "true" : "false");
    }
    const qs = params.toString();
    return this._mustOk("GET", `/api/sessions/export-eval${qs ? `?${qs}` : ""}`);
  }

  async runCacheBenchmark(opts = {}) {
    const protocol = opts.protocol || "anthropic";
    const defaultModel =
      protocol === "anthropic"
        ? "claude-sonnet-4-20250514"
        : protocol === "responses"
          ? "gpt-5-codex"
          : "gpt-4o";
    const model = opts.model || defaultModel;
    const turns = Math.max(2, Number(opts.turns) || 5);
    const systemPrompt =
      "You are a deterministic LoomGate cache stickiness benchmark assistant. Answer concisely in one sentence.";

    const extractUsage = (data) => {
      const usage = data && typeof data === "object" && data.usage ? data.usage : {};
      if (protocol === "anthropic") {
        const cacheRead = Number(usage.cache_read_input_tokens || 0);
        const input = Number(usage.input_tokens || 0) + cacheRead;
        return { cacheRead, input };
      }
      if (protocol === "responses") {
        const cacheRead = Number(usage.input_tokens_details?.cached_tokens || 0);
        const input = Math.max(Number(usage.input_tokens || 0), cacheRead);
        return { cacheRead, input };
      }
      const cacheRead = Number(
        usage.prompt_tokens_details?.cached_tokens ?? usage.cache_read_input_tokens ?? 0
      );
      const rawInput = Number(usage.prompt_tokens ?? usage.input_tokens ?? 0);
      const input = Math.max(rawInput, cacheRead);
      return { cacheRead, input };
    };

    const percentile = (values, p) => {
      if (values.length === 0) return 0;
      const sorted = [...values].sort((a, b) => a - b);
      const idx = Math.min(sorted.length - 1, Math.max(0, Math.ceil(sorted.length * p) - 1));
      return Number(sorted[idx].toFixed(2));
    };

    const runGroup = async (mode) => {
      const ts = Date.now();
      const latencies = [];
      let stickyHits = 0;
      let totalCacheRead = 0;
      let totalInput = 0;
      const history = [];

      for (let turn = 0; turn < turns; turn++) {
        const isControl = mode === "control";
        const sessionId = isControl ? `bench-ctrl-${ts}-${turn}` : `bench-sticky-${ts}`;
        const turnMessages = isControl
          ? [
              { role: "user", content: `[nonce=${ts}-${turn}] Analyze module turn 0` },
              ...history.slice(1),
              ...(turn > 0 ? [{ role: "user", content: `Follow-up turn ${turn}: summarize diff` }] : []),
            ]
          : [
              ...history,
              { role: "user", content: `Turn ${turn}: inspect shared workspace context` },
            ];

        const t0 = performance.now();
        let res;
        if (protocol === "anthropic") {
          res = await this.messages(
            {
              model,
              max_tokens: 128,
              stream: false,
              system: [
                {
                  type: "text",
                  text: systemPrompt,
                  cache_control: { type: "ephemeral" },
                },
              ],
              messages: turnMessages,
            },
            { sessionId }
          );
        } else if (protocol === "responses") {
          res = await this.responses(
            {
              model,
              stream: false,
              instructions: systemPrompt,
              input: turnMessages.map((m) => `${m.role}: ${m.content}`).join("\n"),
            },
            { sessionId }
          );
        } else {
          res = await this.chatCompletions(
            {
              model,
              stream: false,
              messages: [{ role: "system", content: systemPrompt }, ...turnMessages],
            },
            { sessionId }
          );
        }
        const elapsedMs = Number((performance.now() - t0).toFixed(2));
        if (res.status < 200 || res.status >= 300) {
          throw new Error(
            `Benchmark ${mode} turn ${turn} failed with HTTP ${res.status}: ${JSON.stringify(res.data)}`
          );
        }

        latencies.push(elapsedMs);
        if ((res.headers["x-gateway-sticky-hit"] || "").toLowerCase() === "true") {
          stickyHits += 1;
        }
        const { cacheRead, input } = extractUsage(res.data);
        totalCacheRead += cacheRead;
        totalInput += input;

        history.push({ role: "user", content: `Turn ${turn}: inspect shared workspace context` });
        history.push({ role: "assistant", content: `Ack turn ${turn}` });
      }

      const avgRatio = totalInput > 0 ? Number((totalCacheRead / totalInput).toFixed(4)) : 0;
      const avgTtft =
        latencies.length > 0
          ? Number((latencies.reduce((acc, v) => acc + v, 0) / latencies.length).toFixed(2))
          : 0;

      return {
        turns,
        sticky_hits: stickyHits,
        cache_read_tokens: totalCacheRead,
        input_tokens: totalInput,
        avg_cache_hit_ratio: avgRatio,
        avg_ttft_ms: avgTtft,
        p95_ttft_ms: percentile(latencies, 0.95),
        latencies_ms: latencies,
      };
    };

    const control = await runGroup("control");
    const treatment = await runGroup("treatment");
    const cache_hit_lift_pp = Number(
      ((treatment.avg_cache_hit_ratio - control.avg_cache_hit_ratio) * 100).toFixed(2)
    );

    return {
      model,
      protocol,
      turns,
      control,
      treatment,
      cache_hit_lift_pp,
    };
  }

  exportForkDiff(originalStepId, forkedStepId, redactSecrets = true) {
    return this._mustOk("POST", "/api/steps/export-diff", {
      original_step_id: originalStepId,
      forked_step_id: forkedStepId,
      redact_secrets: redactSecrets,
    });
  }

  callMcpTool(tool, args = {}) {
    return this._mustOk("POST", "/api/mcp/call", { tool, arguments: args });
  }

  cloudStatus() {
    return this._mustOk("GET", "/api/cloud/status");
  }

  async cloudLogin(controlPlaneUrl, email, password) {
    const res = await this._mustOk("POST", "/api/cloud/login", {
      control_plane_url: controlPlaneUrl,
      email,
      password,
    });
    return res.cloud;
  }

  async cloudSync() {
    const res = await this._mustOk("POST", "/api/cloud/sync");
    return res.cloud;
  }

  async cloudLogout() {
    const res = await this._mustOk("POST", "/api/cloud/logout");
    return res.cloud;
  }

  savings(days = 30) {
    return this._mustOk("GET", `/api/analytics/savings?days=${encodeURIComponent(String(days))}`);
  }

  async discoverLocal(customPorts = []) {
    const q = customPorts.length > 0 ? `?ports=${encodeURIComponent(customPorts.join(","))}` : "";
    const res = await this._mustOk("GET", `/api/local/discover${q}`);
    return res.providers || [];
  }

  async importLocal(provider, opts = {}) {
    const res = await this._mustOk("POST", "/api/local/import", {
      provider,
      channel_id: opts.channelId ?? null,
      offline_fallback: Boolean(opts.offlineFallback),
    });
    return res.channel;
  }

  messages(payload, opts = {}) {
    return this._request("POST", "/v1/messages", payload, opts);
  }

  chatCompletions(payload, opts = {}) {
    return this._request("POST", "/v1/chat/completions", payload, opts);
  }

  generateContent(model, payload, opts = {}) {
    return this._request(
      "POST",
      `/v1beta/models/${encodeURIComponent(model)}:generateContent`,
      payload,
      opts
    );
  }

  responses(payload, opts = {}) {
    return this._request("POST", "/v1/responses", payload, opts);
  }

  async inspector(limit = 50) {
    const res = await this._mustOk("GET", `/api/inspector?limit=${encodeURIComponent(String(limit))}`);
    return res.entries || [];
  }

  clearInspector() {
    return this._mustOk("DELETE", "/api/inspector");
  }

  license() {
    return this._mustOk("GET", "/api/license");
  }

  activateLicense(licenseKey) {
    return this._mustOk("POST", "/api/license/activate", { license_key: licenseKey });
  }

  clearLicense() {
    return this._mustOk("DELETE", "/api/license");
  }

  async metrics() {
    const headers = this._buildHeaders();
    delete headers["Content-Type"];
    const res = await this.fetchImpl(`${this.baseUrl}/metrics`, {
      method: "GET",
      headers,
    });
    const text = await res.text();
    if (res.status < 200 || res.status >= 300) {
      throw new Error(`LoomGate HTTP ${res.status} on GET /metrics: ${text}`);
    }
    return text;
  }
}

export default LoomGateClient;

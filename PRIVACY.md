# Privacy Policy & Data Handling

LoomGate is built around a **Local-First Privacy** invariant: your prompts, repository context, tool outputs, and model responses belong on your machine, not on a third-party proxy server.

## 1. Local-First SQLite WAL Storage

- **What stays local**: All conversation trajectories, system prompts, message histories, tool call arguments/results, and model responses are persisted strictly in your local SQLite WAL database (`GATEWAY_DB_PATH`, default local host storage).
- **Live Traffic Inspector**: `LiveTrafficInspector` (`crates/gateway-core/src/inspector.rs`) keeps a bounded in-memory ring buffer of at most **200 entries** (`MAX_PREVIEW_CHARS = 4096`) with automatic secret/PII redaction applied before preview capture. It is never uploaded off-host and can be cleared anytime via `DELETE /api/inspector` or the Studio **Clear** button.

## 2. Guardrail Redaction Before Upstream & Exports

- **Before Upstream Dispatch**: When `GuardrailMiddleware` is enabled, LoomGate deterministically redacts API tokens (`sk-*`, `sk-ant-*`, `Bearer`, `AIza*`, `ghp_*`, `gho_*`, `AKIA*`) and PII (email addresses, phone numbers) before forwarding requests to external model providers.
- **Before Sharing or Dataset Export**:
  - Trajectory Fork & Diff Markdown reports (`POST /api/steps/export-diff`) and SVG/PNG share cards apply Guardrail secret/PII redaction by default (`redact_secrets = true`).
  - JSONL Evaluation Dataset exports (`GET /api/sessions/export-eval`, `loomgate eval-export`) scrub secrets and PII by default unless explicitly disabled with `--no-redact`.

## 3. Zero Raw Prompt Telemetry to Cloud Control Plane

When you opt in to the optional **Cloud Control Plane** (`crates/cloud-control-plane`):
- **Permitted fields**: Only `SanitizedTelemetryUpload` metadata leaves the edge node: `tenant_id`, `edge_node_id`, SHA-256 `session_hash`, `step_id`, `protocol`, `channel_id`, `actual_model`, `route_mode`, `sticky_hit`, `ttft_ms`, token counts (`input_tokens`, `cache_read_tokens`, `output_tokens`), `cost_micros`, `status`, and `ts_ms`.
- **No raw prompt egress**: Raw prompt text, system messages, tool arguments, and model outputs are structurally absent from the upload struct and actively rejected with `HTTP 400` by `cloud-control-plane/src/telemetry.rs` if any forbidden key appears.
- **Production storage backends**: Optional PostgreSQL (`TenantPolicy`), Redis Lua (atomic budget counters), and ClickHouse (`ClickHouseBatchSink`) store only policy rules, hashed identifiers, and aggregate billing/latency metrics.

## 4. Upstream Model Providers & User Control

- Requests routed through LoomGate to external upstream APIs (Anthropic, OpenAI, Google Gemini, or third-party endpoints you configure) are transmitted directly from your host/gateway to those providers and are governed by your agreements and privacy policies with them.
- For **100% air-gapped / zero-cloud-egress** operation, route exclusively to auto-discovered local runtimes (Ollama, LM Studio, vLLM) and omit `cloud_sync` configuration.
- You retain full control to inspect, export, or permanently delete your local SQLite database (`GATEWAY_DB_PATH`) and clear in-memory Inspector entries at any time.

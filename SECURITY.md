# Security Policy

## Threat Model & Architectural Boundaries

LoomGate is engineered as a **local-first microkernel AI gateway** (`gateway-core`) with explicit security boundaries between local prompt storage, upstream inference channels, desktop/web UI surfaces, and optional team governance:

1. **No-Raw-Prompt-Egress Guarantee (Edge-Cloud Isolation)**
   - Complete prompts, system instructions, tool arguments, and model responses remain exclusively on your host inside the local SQLite WAL file (`GATEWAY_DB_PATH`).
   - When connected to the optional Cloud Control Plane (`crates/cloud-control-plane`), the edge node uploads only `SanitizedTelemetryUpload` records containing a one-way SHA-256 `session_hash` and numeric/categorical metrics (`ttft_ms`, token counts, `cost_micros`, model, channel, status).
   - As server-side defense-in-depth, `crates/cloud-control-plane/src/telemetry.rs` rejects (`HTTP 400`) any telemetry payload containing `FORBIDDEN_RAW_FIELDS` (`prompt`, `messages`, `system`, `response_text`, `content`, `request_json`, `tool_calls_json`).

2. **Split Authentication & OS/Network Boundary**
   - **Data Plane (`/v1/*`, `/v1beta/*`)**: guarded by `api_key` (`x-api-key`, `Authorization: Bearer`, or `x-goog-api-key`).
   - **Control Plane (`/api/*`, `/__admin/*`)**: guarded by `admin_password` (`x-admin-password` or `Authorization: Bearer`).
   - **Browser Web Console Auth**: when `admin_password` is active, the unlock secret is held only in ephemeral browser `sessionStorage` (never `localStorage`, cookies, or bundled JavaScript).
   - **Network Exposure**: when both keys are unset, LoomGate runs in passwordless `127.0.0.1` localhost mode. Whenever binding to `0.0.0.0`, LAN, Docker bridge, or Tailscale, **configure both `api_key` and `admin_password`**.
   - **OS & Subprocess Boundary**: `stdio` MCP servers run as explicit local child processes under the current OS user; atomic CLI config takeover writes sibling temp files and preserves `.edge-gateway.bak` snapshots locally without elevating privileges.

3. **Tauri Desktop CSP & IPC Hardening**
   - The Tauri v2 Desktop Studio enforces a strict Content Security Policy (`apps/desktop/src-tauri/tauri.conf.json`): `default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self' http://127.0.0.1:* http://localhost:* https://*`.
   - Desktop export cards use pure SVG (no `<foreignObject>`) and pure Canvas 2D rendering, and static web hosting in `gateway-daemon` enforces path-traversal protection with strict precedence for `/v1/*`, `/v1beta/*`, `/api/*`, and `/__admin/*`.

4. **Emergency Kill-Switch & Streaming Guardrail Protections**
   - **Emergency Kill-Switch**: `GatewayEngine` maintains an atomic `emergency_kill_switch` (`GET/POST /api/emergency/kill-switch`). When engaged from Desktop Studio, the mobile/Tailscale cockpit, or `dsh-loomgate`, all inference endpoints immediately return `503 emergency_kill_switch` (`X-Gateway-Middleware: emergency_kill_switch`) to stop runaway agent loops.
   - **Pre-Upstream & Mid-Stream Guardrail**: `GuardrailMiddleware` scrubs secrets (`sk-*`, `sk-ant-*`, `Bearer <token>`, `AIza*`, `ghp_*`, `gho_*`, `AKIA*`) and PII (emails, phone numbers) before upstream dispatch, while `StreamGuardrailChecker` inspects streaming tool calls mid-flight and aborts upstream TCP immediately on blocked tools or dangerous argument patterns (`guardrail_blocked`).

5. **Credential Hygiene**
   - `config.local.toml` and local SQLite files are excluded via `.gitignore` and `.dockerignore`.
   - Never commit upstream API keys or admin tokens into `config.example.toml` or trajectory exports.

## Reporting a Vulnerability

If you discover a security vulnerability in LoomGate:
- **Do not** open a public GitHub Issue with exploit details, proof-of-concept payloads, or credentials.
- Report privately via **[GitHub Private Vulnerability Reporting](https://github.com/yangdw2024/LoomGate/security/advisories/new)** on `yangdw2024/LoomGate`.
- Include the affected version/commit, reproduction steps, impact assessment, and suggested mitigation if known. We aim to acknowledge reports within **48 hours** and coordinate patched releases promptly.

# Changelog

## [2.1.1] - 2026-12-08

### Security & Hardening
- Added DNS-rebinding `Host` validation, cross-site `Origin` blocking, and non-loopback `admin_password` startup guard on `gateway-daemon`.
- Added HTTP/HTTPS scheme and cloud metadata (`169.254.169.254`) SSRF validation on upstream channel `base_url`, `quota_endpoint`, and `control_plane_url`.
- Added Web Console security headers (`Content-Security-Policy`, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`) and `LOOMGATE_CLIENT_HOME` clean-room isolation.
- Added `--version` / `--help` CLI flag handling across `gateway-daemon`, `cloud-control-plane`, and `loomgate` CLI.

All notable changes to **LoomGate** are documented in this file.

## [2.1.0] - 2026-11-29

### Added — Commercial & Industrial Hardening
- **Ed25519 Offline-Verifiable Commercial Licensing (`crates/gateway-core/src/license.rs`)**:
  - Added `LG1.<claims>.<sig>` Ed25519 signature + expiry verification (desktop/edge embeds verifying public key only; runtime override via `LOOMGATE_LICENSE_PUBLIC_KEY`), persisted in SQLite `gateway_kv`.
  - Exposed `GET /api/license`, `POST /api/license/activate`, `DELETE /api/license`, Tauri IPC commands, `loomgate license` CLI/SDK, and topbar edition pill + **Commercial License & Edition** activation card in LoomGate Studio.
- **Cloud Control Plane Production Auth, RBAC & Billing Webhooks (`crates/cloud-control-plane/src/auth.rs`)**:
  - Replaced plaintext in-memory passwords/sessions with **Argon2id** salted password hashing and stateless **HMAC-SHA256** `lgc1` tokens.
  - Added production fail-closed guard (`CLOUD_STORAGE_MODE=production` requires `CLOUD_JWT_SECRET` and disables default `dev@loomgate.dev` seeding unless `CLOUD_DEV_SEED=true`).
  - Added self-serve `POST /api/v1/auth/register`, RBAC `GET/POST /api/v1/admin/members`, and HMAC-verified idempotent `POST /api/v1/billing/webhook` for automated balance top-ups and plan upgrades.
- **Industrial Observability & Production Deployment Stack**:
  - Added standard Prometheus `GET /metrics` exposition on both `gateway-daemon` (`:8787/metrics`) and `cloud-control-plane` (`:8790/metrics`).
  - Added `crates/cloud-control-plane/deploy/docker-compose.prod.yml`, `prometheus.yml`, `.env.production.example`, and expanded `postgres_schema.sql` (`openai_responses`, `billing_webhooks_seen`, `licenses`, `audit_logs`).
- **Desktop Security, Packaging Checksums & Governance Docs**:
  - Replaced `csp: null` in `apps/desktop/src-tauri/tauri.conf.json` with a strict production CSP policy.
  - Backfilled verified `v2.0.0` SHA-256 checksums into Homebrew Cask, Scoop, and WinGet manifests and added `scripts/update_packaging_hashes.py`.
  - Added `SECURITY.md`, `PRIVACY.md`, `COMMERCIAL.md`, synced bilingual `README.md` / `README_ZH.md`, and added `tests/load_stress.py` concurrent stress harness.
- Expanded test coverage to **54 Rust unit tests**, **8 DSH plugin tests**, and **34/34 end-to-end conformance tests**.

## [2.0.0] - 2026-11-29

### Highlights — Ecosystem Distribution & DeepSeek Harness Integration
- **Official DeepSeek Harness Plugin (`plugins/dsh-loomgate/`)**:
  - Zero-dependency ESM plugin exposing 5 native DSH tools (`loomgate_status`, `loomgate_switch_mode`, `loomgate_inspector`, `loomgate_fork_diff`, `loomgate_kill_switch`), optional `x-admin-password` auth forwarding, `formatSavingsCapsule()` status-bar renderer, and 8/8 `node:test` unit tests.
- **Remote Emergency Kill-Switch & Mobile/Tailscale Responsive Cockpit**:
  - Added atomic `emergency_kill_switch` to `GatewayEngine` (returns `503 emergency_kill_switch` with `X-Gateway-Middleware: emergency_kill_switch` when active), exposed via `GET/POST /api/emergency/kill-switch`, Tauri IPC, and a prominent topbar **Kill-Switch** toggle + red alert banner in LoomGate Studio.
  - Added `@media (max-width: 768px)` mobile-responsive layout rules so developers can monitor spend and trigger emergency stop-loss from a phone over LAN / Tailscale.
- **Zero-Friction Package Manager Manifests (`packaging/`)**:
  - Added ready-to-publish manifests for **Homebrew Cask** (`packaging/homebrew/loomgate.rb`), **Scoop** (`packaging/scoop/loomgate.json`), and **WinGet** (`packaging/winget/yangdw2024.LoomGate.yaml`) matching GitHub Release assets.
- Expanded end-to-end conformance suite to **30/30** (plus **41/41** Rust unit tests and **8/8** DSH plugin unit tests).

## [1.3.0] - 2026-11-29

### Added
- **Pluggable Production Cloud Control Plane Backends (`crates/cloud-control-plane/src/storage.rs`)**:
  - Added env-driven `StorageConfig` (`CLOUD_STORAGE_MODE=memory|production`, `DATABASE_URL`, `REDIS_URL`, `CLICKHOUSE_URL`, `CLICKHOUSE_TABLE`) with graceful fallback to zero-infra in-memory mode.
  - Implemented `PostgresPolicyStore` (`tokio-postgres`, idempotent `postgres_schema.sql` bootstrap & policy persistence), `RedisLuaBilling` (`redis` `EVALSHA` execution of `deploy/redis_billing.lua`), and `ClickHouseBatchSink` (bounded 1,024-event async channel flushing `JSONEachRow` batches every 50 events or 250ms with zero raw prompt fields).
- **Team Budget Circuit Breakers & Policy Push**:
  - Added `TenantPolicy` (`daily_budget_micros`, `monthly_budget_micros`, `max_tokens_per_request`, `on_budget_exceeded: reject|downgrade`, `downgrade_model`) with `GET/PUT /api/v1/admin/policy` and automatic inclusion in `GET /api/v1/edge/bootstrap`.
  - Wired `CloudTenantPolicy` enforcement into `GatewayEngine`: rejects over-limit `max_tokens` with `400 policy_limit_exceeded` (`X-Gateway-Middleware: cloud_policy`), returns `402 DAILY_BUDGET_EXCEEDED` in `reject` mode, or explicitly routes to the team's economy model in `downgrade` mode with transparent `X-Gateway-Budget-Downgrade` + `X-Gateway-Actual-Model` headers.
- Expanded Rust workspace unit tests to **41/41** and end-to-end conformance suite to **28/28**.

## [1.2.0] - 2026-11-28

### Added
- **Trajectory Studio 3.0 — Edit & Replay Any Historical Turn**:
  - Added `EditReplayRequest`, `apply_edit_replay_overrides`, and `GatewayEngine::edit_and_replay_step` supporting cross-protocol overrides (Anthropic, OpenAI Chat, OpenAI Responses, Gemini) for target model, System Prompt, last User message, context pruning (`trim_messages_before`), or full JSON payload override.
  - Exposed `POST /api/steps/:step_id/replay`, Tauri `edit_and_replay_step`, SDK `client.editAndReplayStep`, and an inline **Edit & Replay** editor panel on every step card in `TrajectoryPage.tsx` with immediate Fork Diff rendering.
- **Built-In `loomgate bench` A/B Cache-Stickiness Benchmark**:
  - Added `LoomGateClient.runCacheBenchmark` and CLI `loomgate bench [--model <m>] [--turns <n>] [--protocol anthropic|openai|responses]` comparing unpinned Control turns against LoomGate Sticky Treatment turns (measuring sticky hits, `cache_read_tokens`, `avg_cache_hit_ratio`, `avg_ttft_ms`, `p95_ttft_ms`, and `cache_hit_lift_pp`).
- **Guardrail-Redacted JSONL Eval Dataset Export**:
  - Added `TrajectoryStore::export_eval_jsonl`, `GET /api/sessions/export-eval`, Tauri `export_eval_jsonl`, CLI `loomgate eval-export [session_id] [--no-redact]`, and Desktop **Export Eval JSONL** download button (deterministically scrubbing `sk-*`, `Bearer`, emails, and phone numbers by default).
- Expanded Rust workspace unit tests to **37/37** and end-to-end conformance suite to **25/25**.

## [1.1.0] - 2026-11-28

### Added
- **Native OpenAI Responses API (`POST /v1/responses`)**:
  - Added full lossless bidirectional `OpenAiResponsesCodec` (`crates/gateway-core/src/codec/openai_responses.rs`) supporting `instructions`, multi-item `input` (`message`, `function_call`, `function_call_output`, `reasoning`), `strict` tool schemas, `reasoning.effort`, cached token usage (`input_tokens_details.cached_tokens`), and native Responses SSE events (`response.created`, `response.output_text.delta`, `response.reasoning_summary_text.delta`, `response.function_call_arguments.delta`, `response.completed`).
  - Seamless cross-protocol translation between `/v1/responses`, Anthropic `/v1/messages`, OpenAI `/v1/chat/completions`, and Gemini native endpoints.
- **Live Traffic Inspector ("Charles for AI Agents")**:
  - Added bounded 200-entry `LiveTrafficInspector` ring buffer (`crates/gateway-core/src/inspector.rs`) with automatic Guardrail secret/PII redaction and UTF-8 safe preview truncation.
  - Exposed `GET/DELETE /api/inspector`, `GET /api/inspector/:request_id`, Tauri IPC commands, `loomgate inspector` CLI / SDK methods, and a brand-new **Live Inspector** split-pane UI tab displaying Canonical IR summaries, redacted Inbound/Upstream wire payloads, blocked-reason alerts, and ordered SSE event timelines.
- **Streaming Guardrail Tool Interception**:
  - Added `StreamGuardrailChecker` (`crates/gateway-core/src/middleware/guardrail.rs`) inside the live SSE pump to intercept blocked tool names and split dangerous argument chunks mid-stream, immediately canceling upstream TCP and recording `guardrail_blocked`.
  - Fixed UTF-8 multi-byte boundary safety in `redact_bearer_tokens`.
- **`stdio` MCP Subprocess Bridge**:
  - Extended `McpBridgeMiddleware` (`crates/gateway-core/src/middleware/mcp_bridge.rs`) with backward-compatible `McpTransport::Stdio` JSON-RPC 2.0 discovery (`tools/list`) and execution (`tools/call`) over `tokio::process::Command`.
- **12 Built-in Agent Profiles & Modular React Architecture**:
  - Added **DeepSeek Harness**, **OpenCode**, **Claude Desktop**, and **Aider** to `crates/gateway-core/src/cli_takeover.rs` (12 built-in profiles total) and documented `docs/ROADMAP.md`.
  - Refactored monolithic `apps/desktop/src/App.tsx` (1,804 → 308 lines) into clean page modules under `apps/desktop/src/pages/` and `apps/desktop/src/utils/diff.ts`.
- Expanded Rust workspace unit tests to **36/36** and end-to-end conformance suite to **22/22**.

## [1.0.0] - 2026-11-26

### Highlights — General Availability Release
**LoomGate v1.0.0** is the first stable, general-availability release of the Edge-Cloud Hybrid Microkernel AI Gateway — unifying native desktop ergonomics, one-command Docker team hosting, lossless 3-protocol translation, local offline resilience, and privacy-first trajectory observability.

### Added
- **Unified Dual-Runtime React Console (`apps/desktop/src/api/client.ts`)**:
  - Single React/Vite codebase runs seamlessly as both a **Tauri v2 Desktop Studio** (native IPC `invoke`) and a **Browser Web Console** (same-origin HTTP REST API).
  - Automatic ephemeral `sessionStorage` Admin Password unlock bar (`x-admin-password`) when `admin_password` is enabled (never persisted to `localStorage` or bundled source); passwordless on localhost when unset.
- **Built-in Static Web Hosting & Multi-Stage Docker Deployment**:
  - `gateway-daemon` supports `--web-dist <dir>` / `LOOMGATE_WEB_DIST` with path-traversal protection and strict API precedence (`/v1/*`, `/v1beta/*`, `/api/*`, `/__admin/*` never masked by SPA HTML), plus REST parity endpoints (`/api/status`, `/api/route-mode`, `/api/clients/:id/takeover`, `/api/clients/:id/restore`).
  - Added multi-stage root `Dockerfile`, `.dockerignore`, and `deploy/docker-compose.yml` (`docker compose -f deploy/docker-compose.yml up -d` serves both the 3-protocol AI Gateway and Web Control Studio at `http://localhost:8787`).
- **Open-Source Bilingual Storefront & Ecosystem Governance**:
  - Flagship English `README.md` and Chinese `README_ZH.md` with Mermaid architecture diagram, proxy comparison matrix, and 30-second quickstart (Desktop / Docker / npm CLI).
  - Added `docs/EXTENSIONS.md` (custom Client Profile TOML/JSON, custom Onion `Middleware` Trait, custom `ProtocolCodec` Trait), `CONTRIBUTING.md`, and `SECURITY.md`.
- Expanded end-to-end conformance suite to **18/18** and Rust workspace unit tests to **26/26** across all 4 crates.

## [0.5.0] - 2026-11-25

### Added
- **Local Model Auto-Discovery & Offline Fallback (`crates/gateway-core/src/local_discovery.rs`)**:
  - Parallel non-blocking scanner (`<= 350ms` per-probe timeout) detecting Ollama (`127.0.0.1:11434/api/tags`), LM Studio (`127.0.0.1:1234/v1/models`), vLLM (`127.0.0.1:8000/v1/models`), and user-specified custom localhost ports.
  - One-click import (`POST /api/local/import` & Desktop **Scan Local Models** button) adding discovered local services as OpenAI-compatible channels with optional `offline_fallback = true`, automatically taking over with `X-Gateway-Offline-Fallback: true` when all cloud channels trip or go offline.
- **Local Savings & Stop-Loss Telemetry Dashboard (`trajectory.rs` + `/api/analytics/savings`)**:
  - Aggregates local SQLite WAL trajectories over `7d` / `30d` / `All Time`: total requests, sticky hits, Prompt Caching read tokens & hit rate, `aborted_by_client` Ctrl+C stop-loss count, and estimated USD savings using built-in + `[model_pricing]`-overridable pricing.
  - Added lightweight zero-dependency CSS/SVG **Savings & Telemetry** tab in LoomGate Studio and `loomgate savings [days]` / `loomgate local scan` CLI & SDK methods.
- **Trajectory Studio 2.0 Export & Share (`export_fork_diff_markdown` + Pure Canvas 2D PNG / Pure SVG)**:
  - Added `POST /api/steps/export-diff`, Tauri `export_fork_diff_markdown`, and `loomgate diff-export`: reuses `GuardrailMiddleware` redaction (including `sk-*`, `Bearer <token>`, `AIza*`, `ghp_*`, `AKIA*`, emails, and CN phone numbers — enabled by default) to generate Markdown comparison reports.
  - Added **Copy Markdown Report**, **Export SVG Card** (pure SVG, zero `<foreignObject>`), and **Export PNG Card** (pure Canvas 2D API, zero WebView2 canvas taint) in Desktop Studio.
- Expanded `tests/conformance_suite.py` to **17/17** and Rust workspace unit tests to **25/25**.

## [0.4.0] - 2026-11-25

### Added
- **Declarative Client Profile Registry (`crates/gateway-core/src/cli_takeover.rs`)**:
  - Generalized CLI takeover into a declarative profile registry with 3 built-in Atomic Takeover profiles (`Claude Code`, `Codex CLI`, `Gemini CLI`) and 5 built-in Setup Wizard profiles (`Cursor`, `Cline / Roo Code`, `Cherry Studio`, `Trae`, `Generic OpenAI / Anthropic / Gemini SDK`).
  - Supports loading user-defined custom client profiles from `~/.loomgate/client_profiles.json`, `~/.loomgate/client_profiles.toml`, or `LOOMGATE_CLIENT_PROFILES` without modifying Rust code.
  - Exposed `GET /api/clients` on `gateway-daemon` and upgraded Desktop **Client Integrations** tab with one-click Copy Env / Copy JSON wizards.
- **Pure GUI Channel Pool Management & Upstream Network Generalization**:
  - Added `enabled`, `proxy_url` (per-channel HTTP/HTTPS/SOCKS5 via `reqwest` `socks`), `fallback_models` (explicit Stage-Aware fallback chain), and `quota_endpoint` to `ChannelConfig`.
  - Added `normalize_base_url()` to automatically strip redundant trailing `/v1` and `/v1beta` segments and prevent double-prefixing.
  - Added runtime channel CRUD (`upsert_channel`, `delete_channel`, `set_channel_enabled`) with atomic `config.local.toml` persistence (`GatewayConfig::save_atomic`).
  - Added `test_channel_connection` latency + status + optional quota probe API and full visual CRUD/probe UI with live 429 cooldown & quarantine countdowns in Tauri Desktop.
- **Claude CLI Preflight & Split Authentication**:
  - Added `POST /v1/messages/count_tokens` to both `gateway-daemon` and Tauri embedded proxy (forwards to native Anthropic upstreams when available; falls back seamlessly to deterministic Canonical IR estimation for OpenAI/Gemini upstreams).
  - Split authentication into `api_key` (`/v1/*`, `/v1beta/*`) and `admin_password` (`/api/*`, `/__admin/*`) while retaining passwordless localhost dev mode when unset.
- **GitHub Actions CI & Cross-Platform Release Automation**:
  - Added `.github/workflows/ci.yml` (Rust clippy, workspace tests, 14/14 conformance suite, desktop frontend build, npm SDK tests).
  - Added `.github/workflows/release.yml` using `tauri-apps/tauri-action` to build and publish Windows (NSIS/MSI), macOS (DMG), and Linux (AppImage/deb) installers automatically on `v*` tags.
- Expanded `tests/conformance_suite.py` to **14/14** tests and workspace Rust unit tests to **22/22**.

## [0.3.0] - 2026-11-25

### Added
- **Native Gemini Protocol Codec (`crates/gateway-core/src/codec/gemini.rs`)**: Full `generateContent` & `streamGenerateContent?alt=sse`, Tool Calling, `thought_signature` sidecar caching & cross-turn hydration, and Google API error formatting.
- **Onion-Model Middleware Pipeline (`crates/gateway-core/src/middleware/`)**: Symmetric pre/post pipeline with Ingress RPM/Burst rate limiting, Guardrail secret/PII redaction & high-risk tool interception, Context/Memory workspace injection, and unified MCP Server bridge (`mcp__<server>__<tool>`).
- **Cloud Control Plane (`crates/cloud-control-plane`) & Edge-Cloud Sync (`crates/gateway-core/src/cloud_sync.rs`)**: Standalone Axum control plane, PostgreSQL/ClickHouse schemas, Redis Lua two-phase atomic reserve/settle billing script, hot team-pool merging, and strictly desensitized telemetry analytics.
- **LoomGate Desktop Branding & UX**: Formal icons, dynamic Lock (Blue) / Stage-Aware (Green) tray LED, `—` cold-start TTFT display, Windows autostart, local auth token UI, and line-level LCS Fork & Diff highlight view.
- **Official npm Package (`packages/loomgate`)**: Published zero-dependency TypeScript SDK & CLI (`loomgate`).

## [0.2.1] - 2026-11-25

### Added
- Initial verified baseline: Lossless Canonical IR for Anthropic & OpenAI, UTF-8 safe zero-buffer SSE FSM with Drop cancel propagation, Turn-1-stable Prefix-Cache Sticky + P2C Router, 4-Tier Error Governance, SQLite WAL Trajectory Store with Fork & Diff, Atomic CLI Takeover, and Tauri v2 Desktop Studio with graceful shutdown.

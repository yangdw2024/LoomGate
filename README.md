<div align="center">

# LoomGate

**The local-first Rust AI gateway built for Claude Code, Codex CLI, Gemini CLI, DeepSeek Harness, and Cursor — stop burning prompt cache, losing thinking signatures, or paying for aborted streams.**

[![Release](https://img.shields.io/github/v/release/yangdw2024/LoomGate?color=388bfd&label=Release)](https://github.com/yangdw2024/LoomGate/releases)
[![CI](https://img.shields.io/github/actions/workflow/status/yangdw2024/LoomGate/ci.yml?label=CI)](https://github.com/yangdw2024/LoomGate/actions/workflows/ci.yml)
[![npm](https://img.shields.io/npm/v/loomgate?color=3fb950&label=npm%20loomgate)](https://www.npmjs.com/package/loomgate)
[![Rust + Tauri v2](https://img.shields.io/badge/Rust%20%2B%20Tauri%20v2-Microkernel-24c8db.svg)](https://v2.tauri.app/)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**English** | **[简体中文](README_ZH.md)**

<br />

<img src="docs/assets/loomgate-trajectory-diff.png" alt="LoomGate Studio — Trajectory Fork & Diff, Prefix-Cache Sticky P2C Routing, and Local Savings Telemetry" width="960" />

</div>

---

Ordinary API proxies break coding agents in subtle, expensive ways: round-robin load balancing destroys KV prompt cache every turn, protocol translators silently strip `cache_control` or `thought_signature`, `Ctrl+C` leaves upstream streams billing in the background, and you have no way to inspect, edit, or replay a bad turn on another model.

**LoomGate** is a single Rust microkernel (`gateway-core`) embedded in a lightweight **Tauri v2 desktop app** (and runnable as a **Docker Web Console** with a **Mobile/Tailscale cockpit**) that fixes all four while keeping **100% of your prompts in local SQLite WAL**.

---

## Why LoomGate vs. Ordinary Proxies

| Capability | Direct to Provider | Ordinary Proxy (LiteLLM / One-API) | **LoomGate (`v2.0.0`)** |
|---|:---:|:---:|:---:|
| **Lossless 4-Protocol IR** (`Anthropic` / `OpenAI Chat` / `Responses /v1/responses` / `Gemini`) | Single vendor only | Often drops `cache_control`, `thinking/signature`, `thought_signature`, `reasoning.effort`, or `strict` tools | **Lossless Canonical IR + sidecar `SignatureCache`** (auto-rehydrates stripped `thought_signature` across turns) |
| **Prompt-Cache Prefix Affinity** | Tied to 1 key/account | Round-robin / random routing invalidates KV cache across channels | **Turn-1-stable Prefix-Cache Sticky + P2C Router** + built-in `loomgate bench` A/B proof |
| **Zero Silent Downgrade & Budget Circuit Breakers** | N/A | Silent fallback can quietly swap models | Explicit **`Lock`** vs **`Stage-Aware`** + **Team Budget Circuit Breakers** (`reject` / explicit `X-Gateway-Budget-Downgrade`) |
| **Mid-Stream `Ctrl+C` Stop-Loss & Kill-Switch** | Client-dependent | Proxy often drains upstream response after client disconnects | **Zero-buffer UTF-8 SSE FSM with `Drop` cancel** + **Emergency Kill-Switch** (`503 emergency_kill_switch`) |
| **Live Traffic Inspector & Streaming Guardrail** | None | Raw text logs only | **"Charles for AI Agents"**: 200-entry redacted ring buffer, Canonical IR + SSE timeline, mid-stream tool interception |
| **Trajectory Studio 3.0 (Edit, Replay & Eval)** | None | Centralized request logs only (no branching replay) | **SQLite WAL tree**: edit & replay any turn (`/api/steps/:id/replay`), line diff, Guardrail-redacted Markdown/SVG/PNG & **JSONL Eval export** |
| **Agent Ecosystem & Local Offline Fallback** | None | Manual config | **12 built-in agent profiles** + **`dsh-loomgate` plugin** + **`<= 350ms` Ollama/LM Studio/vLLM auto-discovery** + `stdio` MCP bridge |
| **Privacy Boundary** | Sent to vendor | Centralized proxy stores full prompts | **100% local SQLite WAL**; optional Cloud Control Plane (PostgreSQL/Redis Lua/ClickHouse) accepts **SHA-256 hashed IDs & metrics only** |

---

## Architecture

```mermaid
flowchart TB
    subgraph Agents["AI Coding Agents, Plugins & SDKs (12 Built-in Profiles)"]
        A1["Claude Code / Codex CLI / Gemini CLI<br/>(One-Click Atomic .bak Takeover)"]
        A2["DeepSeek Harness (dsh-loomgate) / Cursor / OpenCode / Aider<br/>(Setup Wizards + Custom TOML/JSON Profiles)"]
        A3["OpenAI (/v1/responses & /v1/chat/completions) · Anthropic · Gemini SDKs · npx loomgate"]
    end

    subgraph Kernel["LoomGate Microkernel (127.0.0.1:8787 · Tauri v2 Desktop · Docker Web Console · Mobile/Tailscale Cockpit)"]
        direction TB
        IN["Protocol Ingress, Split Auth & Emergency Kill-Switch<br/>/v1/messages · /v1/messages/count_tokens · /v1/chat/completions · /v1/responses · /v1beta/models/:action<br/>api_key (/v1*, /v1beta*) | admin_password (/api*) | GET/POST /api/emergency/kill-switch"]
        MW["Onion Middleware Pipeline + Live Traffic Inspector (200-entry redacted ring buffer)<br/>RateLimit → Guardrail (Pre-Upstream Redaction + Streaming Tool Intercept) → Context/Memory → HTTP/stdio MCP"]
        IR["Lossless Canonical IR + Sidecar SignatureCache<br/>cache_control · thinking/signature · thought_signature · reasoning.effort · UTF-8 SSE FSM + Drop Cancel"]
        RT["Prefix-Cache Sticky + P2C Router + 4-Tier Error Governance + Team Budget Circuit Breakers<br/>Lock | Stage-Aware | Per-Channel HTTP/SOCKS5 Proxy | Offline Fallback"]
        SQL[("Local SQLite WAL Trajectory Store<br/>Raw Prompts Stay 100% Local<br/>Edit & Replay · Fork & Diff · Redacted JSONL Eval Export · Savings Dashboard")]
        IN --> MW --> IR --> RT --> SQL
    end

    subgraph Upstreams["Upstream Channels & Optional Governance"]
        U1["Cloud Providers<br/>Anthropic · OpenAI · Gemini"]
        U2["Auto-Discovered Local Runtimes<br/>Ollama · LM Studio · vLLM"]
        U3["Optional Cloud Control Plane<br/>PostgreSQL · Redis Lua · ClickHouse<br/>(Zero Raw Prompt Telemetry)"]
    end

    Agents --> IN
    RT --> U1
    RT -. "Auto-takeover if cloud channels trip/offline" .-> U2
    SQL -. "SHA-256 session_hash + numeric metrics only" .-> U3
```

---

## 5-Minute Quick Start

### Step 1: Install & Start LoomGate (`127.0.0.1:8787`)

Pick your preferred runtime (all run the same `gateway-core` microkernel):

- **Package Managers (macOS & Windows)**:
  - **macOS (Homebrew Cask — Apple Silicon)**:
    ```bash
    brew install --cask ./packaging/homebrew/loomgate.rb
    ```
  - **Windows (Scoop)**:
    ```powershell
    scoop install ./packaging/scoop/loomgate.json
    ```
  - **Windows (WinGet)**:
    ```powershell
    winget install --manifest ./packaging/winget/yangdw2024.LoomGate.yaml
    ```
- **Desktop Installers** — Download from **[GitHub Releases (`v2.0.0`)](https://github.com/yangdw2024/LoomGate/releases/tag/v2.0.0)**:
  - **Windows**: `LoomGate_2.0.0_x64-setup.exe` (NSIS) or `LoomGate_2.0.0_x64_en-US.msi` (MSI)
  - **macOS (Apple Silicon)**: `LoomGate_2.0.0_aarch64.dmg`
  - **Linux**: `LoomGate_2.0.0_amd64.AppImage`, `LoomGate_2.0.0_amd64.deb`, or `LoomGate-2.0.0-1.x86_64.rpm`
- **Docker Compose (Gateway + Web Console + Mobile/Tailscale Cockpit at `http://localhost:8787`)**:
  ```bash
  git clone https://github.com/yangdw2024/LoomGate.git
  cd LoomGate
  docker compose -f deploy/docker-compose.yml up -d
  ```
- **From Source (Rust Daemon)**:
  ```bash
  cp config.example.toml config.local.toml   # Edit with your real base_url & api_key (gitignored)
  GATEWAY_CONFIG=config.local.toml cargo run -p gateway-daemon
  ```

Open **Channels & Routing** → click **+ Add Channel** (or **Scan Local Models** for Ollama/LM Studio/vLLM) → click **Test**.

### Step 2: Connect Your Coding Agent (Copy-Paste)

> **Tip**: In **LoomGate Studio → Client Integrations**, **12 built-in agent profiles** are supported (including atomic `.edge-gateway.bak` takeover for Claude Code, Codex CLI, and Gemini CLI, plus setup wizards for DeepSeek Harness, Cursor, OpenCode, Claude Desktop, Aider, Cline/Roo Code, Cherry Studio, Trae, and Generic SDKs). Replace `local-loomgate` below with your configured `api_key` if enabled.

#### Claude Code
```bash
export ANTHROPIC_BASE_URL="http://127.0.0.1:8787"
export ANTHROPIC_AUTH_TOKEN="local-loomgate"
claude
```
*(PowerShell: `$env:ANTHROPIC_BASE_URL="http://127.0.0.1:8787"; $env:ANTHROPIC_AUTH_TOKEN="local-loomgate"; claude`)*

#### Codex CLI (Chat Completions or Native `/v1/responses`)
Add to `~/.codex/config.toml` (or click **Take Over** in LoomGate Studio):
```toml
openai_base_url = "http://127.0.0.1:8787/v1"
```
Or via environment variables:
```bash
export OPENAI_BASE_URL="http://127.0.0.1:8787/v1"
export OPENAI_API_KEY="local-loomgate"
```

#### Gemini CLI
```bash
export GEMINI_API_BASE_URL="http://127.0.0.1:8787"
export GEMINI_API_KEY="local-loomgate"
gemini
```

#### Cursor
1. Open **Cursor Settings → Models → OpenAI API Key**.
2. Enable **Override OpenAI Base URL** and set `http://127.0.0.1:8787/v1`.
3. Set API Key to `local-loomgate` (or your configured LoomGate `api_key`).

#### DeepSeek Harness Plugin (`plugins/dsh-loomgate/`)
Zero-dependency ESM plugin exposing 5 native DSH tools (`loomgate_status`, `loomgate_switch_mode`, `loomgate_inspector`, `loomgate_fork_diff`, `loomgate_kill_switch`) and a status-bar savings capsule (`formatSavingsCapsule()`). See [`plugins/dsh-loomgate/README.md`](plugins/dsh-loomgate/README.md).

#### Official npm CLI & TypeScript SDK (`loomgate`)
```bash
npm install loomgate
npx loomgate status
npx loomgate local scan
npx loomgate inspector 20
npx loomgate bench --model claude-sonnet-4-20250514 --turns 6 --protocol anthropic
npx loomgate savings 30
npx loomgate sessions
npx loomgate fork <step_id> gpt-4o
npx loomgate eval-export --out evals.jsonl
npx loomgate diff-export <orig_step_id> <fork_step_id>
```

---

## Remote Emergency Kill-Switch & Team Governance

- **Emergency Kill-Switch**: Toggle from the LoomGate Studio topbar (desktop or mobile/Tailscale view at `<= 768px`), `POST /api/emergency/kill-switch`, or `loomgate_kill_switch` in `dsh-loomgate`. All inference traffic pauses immediately with `503 emergency_kill_switch` (`X-Gateway-Middleware: emergency_kill_switch`).
- **Team Budget Circuit Breakers**: Configure per-tenant `daily_budget_micros`, `monthly_budget_micros`, `max_tokens_per_request`, and `on_budget_exceeded` (`reject` → `402 DAILY_BUDGET_EXCEEDED`, or `downgrade` → explicit `X-Gateway-Budget-Downgrade` + `X-Gateway-Actual-Model`) via `cloud-control-plane` (in-memory or production **PostgreSQL + Redis Lua + ClickHouse**).

---

## Benchmark & Cache Hit Proof (Reproducible Verification)

LoomGate `v2.0.0` is verified by **30/30** end-to-end conformance checks (`tests/conformance_suite.py`), **41/41** Rust workspace unit tests, and **8/8** `dsh-loomgate` unit tests.

### 1. Automated 30/30 Conformance & Sticky-Routing Suite (Local Mock Cluster)
```bash
cd apps/desktop && npm ci && npm run build && cd ../..
cargo build -p gateway-daemon -p cloud-control-plane
python3 tests/mock_upstream.py &
./target/debug/cloud-control-plane &
GATEWAY_CONFIG=config.example.toml LOOMGATE_WEB_DIST=apps/desktop/dist ./target/debug/gateway-daemon &
python3 tests/conformance_suite.py
```

Covers: Turn-1 session stickiness without `X-Session-Id` (`9/9`), `< 1s` `Ctrl+C` cancel propagation, 4-tier error governance, 4-protocol interop (`/v1/messages`, `/v1/chat/completions`, `/v1/responses`, `/v1beta`) + `thought_signature` sidecar hydration, Live Traffic Inspector redaction, streaming Guardrail tool interception, `stdio` MCP subprocess bridge, Trajectory Studio 3.0 Edit & Replay + JSONL Eval export, Team Budget Circuit Breakers, and Emergency Kill-Switch.

### 2. Built-In A/B Cache-Stickiness & Live Upstream Benchmark
```bash
GATEWAY_CONFIG=config.local.toml cargo run -p gateway-daemon
npx loomgate bench --model claude-sonnet-4-20250514 --turns 6 --protocol anthropic
python3 tests/live_upstream_verify.py --anthropic-model claude-sonnet-4-20250514 --openai-model gpt-4o
npx loomgate savings 30
```

| Verified Run | Model / Cluster | Sticky Affinity | Tool Calling / Signature | `Ctrl+C` Stop-Loss | Observed Metrics |
|---|---|---:|---|---|---|
| **Conformance Cluster** (`tests/conformance_suite.py`) | 4-channel cluster (Anthropic x2, OpenAI, Gemini) | **9/9 (100% from Turn 1, no `X-Session-Id`)** | Stripped `thoughtSignature` restored on Turn 2 | `aborted=1, completed=0` (`< 1s` TCP abort) | 33 reqs, **42.2% avg cache hit**, `$0.03486` cache saved, local discovery **356–370 ms** |
| **Live Upstream Run** (`tests/live_upstream_verify.py`) | `claude-sonnet-4-6` (Anthropic `/v1/messages`) | **2/2 (`X-Gateway-Sticky-Hit: true`)** | `tool_calls=1` round-trip passed | Persisted `aborted_by_client` (`$0.012` est. stop-loss) | 11,473 input / 371 output tokens; *note: upstream relay did not report provider KV cache counters* |
| **Live Cross-Protocol Run** (`tests/live_upstream_verify.py`) | `gemini-3.8-flash` (Anthropic → Gemini native) | **`X-Gateway-Sticky-Hit: true`** | 820-byte `thoughtSignature` sidecar hydrated + `tool_use` round-trip | Persisted `aborted_by_client` | Zero schema loss across Anthropic → Gemini native translation |

---

## Visual Tour

### P2C Channel Pool, Explicit Lock / Stage-Aware & Local Offline Fallback
<img src="docs/assets/loomgate-dashboard-channels.png" alt="LoomGate Studio — P2C Upstream Channel Pool, Lock Mode, Local Ollama Offline Fallback, and Split Local Security" width="960" />

### Live Traffic Inspector ("Charles for AI Agents" — Canonical IR, Redacted Wire & SSE Timeline)
<img src="docs/assets/loomgate-live-inspector.png" alt="LoomGate Studio — Live Traffic Inspector showing Canonical IR, Redacted Inbound/Upstream Wire, and Mid-Stream Guardrail Block" width="960" />

### Local Prompt Caching Savings & `Ctrl+C` Stop-Loss Telemetry
<img src="docs/assets/loomgate-savings-telemetry.png" alt="LoomGate Studio — Local Prompt Caching Savings, KV Hit Rate, and Ctrl+C Stop-Loss Dashboard" width="960" />

---

## Governance, Extensions & Contributing

- **Security & Threat Model**: [`SECURITY.md`](SECURITY.md)
- **Privacy Policy & Local-First Data Handling**: [`PRIVACY.md`](PRIVACY.md)
- **Open-Core Licensing & Commercial SLAs**: [`COMMERCIAL.md`](COMMERCIAL.md)
- **Extend LoomGate** (custom `client_profiles.toml`, Onion `Middleware`, `ProtocolCodec`): [`docs/EXTENSIONS.md`](docs/EXTENSIONS.md)
- **Roadmap**: [`docs/ROADMAP.md`](docs/ROADMAP.md)
- **Contributing & Local Green Gates**: [`CONTRIBUTING.md`](CONTRIBUTING.md)
- **Full Release History**: [`CHANGELOG.md`](CHANGELOG.md)

## License

MIT — see [`LICENSE`](LICENSE).

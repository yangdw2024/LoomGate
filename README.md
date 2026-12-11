<div align="center">

# LoomGate

**The local-first Rust AI gateway built for Claude Code, Codex CLI, Gemini CLI, DeepSeek Harness, and Cursor — stop burning prompt cache, losing thinking signatures, or paying for aborted streams.**

[![Release](https://img.shields.io/github/v/release/yangdw2024/LoomGate?color=388bfd&label=Release)](https://github.com/yangdw2024/LoomGate/releases)
[![CI](https://img.shields.io/github/actions/workflow/status/yangdw2024/LoomGate/ci.yml?label=CI)](https://github.com/yangdw2024/LoomGate/actions/workflows/ci.yml)
[![npm](https://img.shields.io/npm/v/loomgate?color=3fb950&label=npm%20loomgate)](https://www.npmjs.com/package/loomgate)
[![Rust + Tauri v2](https://img.shields.io/badge/Rust%20%2B%20Tauri%20v2-Microkernel-24c8db.svg)](https://v2.tauri.app/)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.24932736.svg)](https://doi.org/10.5281/zenodo.24932736)
[![Website](https://img.shields.io/badge/Website-Live_Portal-2563eb?style=flat-square&logo=githubpages&logoColor=white)](https://yangdw2024.github.io/LoomGate/) [![Platform](https://img.shields.io/badge/platform-Windows_%7C_macOS_%7C_Linux-475569?style=flat-square)](https://yangdw2024.github.io/LoomGate/)

**English** | **[简体中文](README_ZH.md)**

<br />

<img src="docs/assets/loomgate-demo.gif" alt="LoomGate Studio — 20-Second Product Walkthrough (Sticky P2C Routing, Live Traffic Inspector, and Trajectory Fork & Diff)" width="960" />

</div>

---

Ordinary API proxies break coding agents in subtle, expensive ways: round-robin load balancing destroys KV prompt cache every turn, protocol translators silently strip `cache_control` or `thought_signature`, `Ctrl+C` leaves upstream streams billing in the background, and you have no way to inspect, edit, or replay a bad turn on another model.

**LoomGate** is a single Rust microkernel (`gateway-core`) embedded in a lightweight **Tauri v2 desktop app** (and runnable as a **Docker Web Console** with a **Mobile/Tailscale cockpit**) that fixes all four while keeping **100% of your raw prompts in local SQLite WAL**.

---

## Why LoomGate vs. Ordinary Proxies

| Capability | Direct to Provider | Ordinary Proxy (LiteLLM / One-API) | **LoomGate (`v2.1.1`)** |
|---|:---:|:---:|:---:|
| **4-Protocol Fidelity** (`Anthropic` / `OpenAI Chat` / `Responses /v1/responses` / `Gemini`) | Single vendor only | Often drops `cache_control`, `thinking/signature`, `thought_signature`, `reasoning.effort`, or `strict` tools | **Same-protocol field passthrough + explicit cross-protocol Canonical IR mapping with sidecar `SignatureCache` restoration** ([details](docs/PROTOCOL_FIDELITY.md)) |
| **Prompt-Cache Prefix Affinity** | Tied to 1 key/account | Round-robin / random routing invalidates KV cache across channels | **Turn-1-stable Prefix-Cache Sticky + P2C Router** + built-in `loomgate bench` A/B proof ([benchmarks](docs/BENCHMARKS.md)) |
| **Zero Silent Downgrade & Budget Circuit Breakers** | N/A | Silent fallback can quietly swap models | Explicit **`Lock`** vs **`Stage-Aware`** + **Budget Circuit Breakers** (`reject` / explicit `X-Gateway-Budget-Downgrade`) |
| **Mid-Stream `Ctrl+C` Stop-Loss & Kill-Switch** | Client-dependent | Proxy often drains upstream response after client disconnects | **Zero-buffer UTF-8 SSE FSM with `Drop` cancel** + **Emergency Kill-Switch** (`503 emergency_kill_switch`) |
| **Live Traffic Inspector & Streaming Guardrail** | None | Raw text logs only | **"Charles for AI Agents"**: 200-entry redacted ring buffer, Canonical IR + SSE timeline, mid-stream tool interception |
| **Trajectory Studio 3.0 (Edit, Replay & Eval)** | None | Centralized request logs only (no branching replay) | **SQLite WAL tree**: edit & replay any turn (`/api/steps/:id/replay`), line diff, Guardrail-redacted Markdown/SVG/PNG & **JSONL Eval export** |
| **Agent Ecosystem & Local Offline Fallback** | None | Manual config | **12 built-in agent profiles** + **`dsh-loomgate` plugin** + **`<= 350ms` Ollama/LM Studio/vLLM auto-discovery** + `stdio` MCP bridge |
| **Privacy Boundary** | Sent to vendor | Centralized proxy stores full prompts | **100% local SQLite WAL**; optional reference `cloud-control-plane` accepts **SHA-256 hashed IDs & metrics only** |

---

## Architecture & Scope Boundary

LoomGate intentionally separates its workspace into **Tier-1 Mainline** (90% of engineering focus on coding-agent protocol fidelity and local UX) and **Experimental / Reference Scope** (stabilized & frozen against sprawl):

- **Tier-1 Mainline (Active Core)**: `gateway-core` (microkernel, passthrough + Canonical IR codecs, `SignatureCache`, sticky P2C router, SSE `Drop` stop-loss, SQLite WAL), `gateway-daemon`, **Tauri Desktop Studio** (+ Web Console), and **`loomgate` CLI / SDK**.
- **Experimental / Reference Scope (Stabilized & Frozen)**: `cloud-control-plane` (PostgreSQL / Redis Lua / ClickHouse) and commercial Ed25519 offline licensing — feature-complete reference components maintained for self-hosted teams without adding bloat to the local edge runtime.

```mermaid
flowchart TB
    subgraph Agents["AI Coding Agents, Plugins & SDKs (12 Built-in Profiles)"]
        A1["Claude Code / Codex CLI / Gemini CLI<br/>(One-Click Atomic .bak Takeover)"]
        A2["DeepSeek Harness (dsh-loomgate) / Cursor / OpenCode / Aider<br/>(Setup Wizards + Custom TOML/JSON Profiles)"]
        A3["OpenAI (/v1/responses & /v1/chat/completions) · Anthropic · Gemini SDKs · npx loomgate"]
    end

    subgraph Kernel["Tier-1 Mainline: LoomGate Microkernel (127.0.0.1:8787 · Tauri v2 Desktop · Docker Web Console · Mobile/Tailscale Cockpit)"]
        direction TB
        IN["Protocol Ingress, Split Auth & Emergency Kill-Switch<br/>/v1/messages · /v1/messages/count_tokens · /v1/chat/completions · /v1/responses · /v1beta/models/:action<br/>api_key (/v1*, /v1beta*) | admin_password (/api*) | GET/POST /api/emergency/kill-switch"]
        MW["Onion Middleware Pipeline + Live Traffic Inspector (200-entry redacted ring buffer)<br/>RateLimit → Guardrail (Pre-Upstream Redaction + Streaming Tool Intercept) → Context/Memory → HTTP/stdio MCP"]
        IR["Same-Protocol Passthrough + Cross-Protocol Canonical IR + Sidecar SignatureCache<br/>cache_control · thinking/signature · thought_signature · reasoning.effort · UTF-8 SSE FSM + Drop Cancel"]
        RT["Prefix-Cache Sticky + P2C Router + 4-Tier Error Governance + Budget Circuit Breakers<br/>Lock | Stage-Aware | Per-Channel HTTP/SOCKS5 Proxy | Offline Fallback"]
        SQL[("Local SQLite WAL Trajectory Store<br/>Raw Prompts Stay 100% Local<br/>Edit & Replay · Fork & Diff · Redacted JSONL Eval Export · Savings Dashboard")]
        IN --> MW --> IR --> RT --> SQL
    end

    subgraph Upstreams["Upstream Channels & Reference Governance"]
        U1["Cloud Providers<br/>Anthropic · OpenAI · Gemini"]
        U2["Auto-Discovered Local Runtimes<br/>Ollama · LM Studio · vLLM"]
        U3["Reference Cloud Control Plane (Frozen Scope)<br/>PostgreSQL · Redis Lua · ClickHouse<br/>(Zero Raw Prompt Telemetry)"]
    end

    Agents --> IN
    RT --> U1
    RT -. "Auto-takeover if cloud channels trip/offline" .-> U2
    SQL -. "SHA-256 session_hash + numeric metrics only" .-> U3
```

---

## 3-Minute Zero-Pitfall Setup Guides

Follow the copy-paste guide for your coding agent (each covers 1-command startup, atomic `.edge-gateway.bak` takeover + env fallback, verification, and 1-command restore):

- **[Claude Code Setup Guide](docs/guides/claude-code.md)** (`~/.claude/settings.json` takeover, `/v1/messages`, thinking & `cache_control`)
- **[Codex CLI Setup Guide](docs/guides/codex-cli.md)** (`~/.codex/config.toml` takeover, `/v1/responses` & `/v1/chat/completions`, `reasoning.effort`)
- **[Gemini CLI Setup Guide](docs/guides/gemini-cli.md)** (`~/.gemini/settings.json` takeover, `/v1beta/models`, `thoughtSignature` sidecar cache)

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
- **Desktop Installers** — Download from **[GitHub Releases (`v2.1.1`)](https://github.com/yangdw2024/LoomGate/releases/tag/v2.1.1)**:
  - **Windows**: `LoomGate_2.1.1_x64-setup.exe` (NSIS) or `LoomGate_2.1.1_x64_en-US.msi` (MSI)
  - **macOS (Apple Silicon)**: `LoomGate_2.1.1_aarch64.dmg`
  - **Linux**: `LoomGate_2.1.1_amd64.AppImage`, `LoomGate_2.1.1_amd64.deb`, or `LoomGate-2.1.1-1.x86_64.rpm`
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

> **Tip**: In **LoomGate Studio → Client Integrations** (or via `POST /api/clients/:id/takeover` / `restore`), **12 built-in agent profiles** are supported (atomic `.edge-gateway.bak` takeover for Claude Code, Codex CLI, and Gemini CLI, plus setup wizards for DeepSeek Harness, Cursor, OpenCode, Claude Desktop, Aider, Cline/Roo Code, Cherry Studio, Trae, and Generic SDKs). Replace `local-loomgate` below with your configured `api_key` if enabled.

#### Claude Code ([Full Guide](docs/guides/claude-code.md))
```bash
export ANTHROPIC_BASE_URL="http://127.0.0.1:8787"
export ANTHROPIC_AUTH_TOKEN="local-loomgate"
claude
```
*(PowerShell: `$env:ANTHROPIC_BASE_URL="http://127.0.0.1:8787"; $env:ANTHROPIC_AUTH_TOKEN="local-loomgate"; claude`)*

#### Codex CLI ([Full Guide](docs/guides/codex-cli.md))
Add to `~/.codex/config.toml` (or click **Take Over** in LoomGate Studio):
```toml
openai_base_url = "http://127.0.0.1:8787/v1"
```
Or via environment variables:
```bash
export OPENAI_BASE_URL="http://127.0.0.1:8787/v1"
export OPENAI_API_KEY="local-loomgate"
```

#### Gemini CLI ([Full Guide](docs/guides/gemini-cli.md))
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
npx loomgate eval-export
npx loomgate diff-export <orig_step_id> <fork_step_id>
```

---

## Remote Emergency Kill-Switch & Governance

- **Emergency Kill-Switch**: Toggle from the LoomGate Studio topbar (desktop or mobile/Tailscale view at `<= 768px`), `POST /api/emergency/kill-switch`, or `loomgate_kill_switch` in `dsh-loomgate`. All inference traffic pauses immediately with `503 emergency_kill_switch` (`X-Gateway-Middleware: emergency_kill_switch`).
- **Team Budget Circuit Breakers** *(Reference Scope)*: Configure per-tenant `daily_budget_micros`, `monthly_budget_micros`, `max_tokens_per_request`, and `on_budget_exceeded` (`reject` → `402 DAILY_BUDGET_EXCEEDED`, or `downgrade` → explicit `X-Gateway-Budget-Downgrade` + `X-Gateway-Actual-Model`) via `cloud-control-plane` (in-memory or PostgreSQL + Redis Lua + ClickHouse).

---

## Benchmark & Cache Hit Proof (Reproducible Verification)

LoomGate `v2.1.1` is verified by **40/40** end-to-end conformance checks (`tests/conformance_suite.py`), a **48-case 4×4 protocol matrix** (`tests/test_protocol_matrix.py`), a reproducible live-upstream runner (`tests/live_upstream_conformance.py`), **54** Rust workspace unit tests, and **8/8** `dsh-loomgate` unit tests. See **[docs/BENCHMARKS.md](docs/BENCHMARKS.md)** for real measured proxy overhead (`+0.268 ms` p50, `13.3 MB` RSS, `81.0%` 10-turn KV cache hit ratio) and **[docs/PROTOCOL_FIDELITY.md](docs/PROTOCOL_FIDELITY.md)** for the passthrough vs. Canonical IR boundary matrix.

### 1. Automated 40/40 Conformance & 48-Case Protocol Matrix (Local Mock Cluster)
```bash
cd apps/desktop && npm ci && npm run build && cd ../..
cargo build -p gateway-daemon -p cloud-control-plane
python3 tests/mock_upstream.py &
./target/debug/cloud-control-plane &
GATEWAY_CONFIG=config.example.toml LOOMGATE_WEB_DIST=apps/desktop/dist ./target/debug/gateway-daemon &
python3 tests/conformance_suite.py
```

Covers: Turn-1 session stickiness without `X-Session-Id` (`9/9`), `< 1s` `Ctrl+C` cancel propagation, 4-tier error governance, 4-protocol interop (`/v1/messages`, `/v1/chat/completions`, `/v1/responses`, `/v1beta`) + `thought_signature` sidecar hydration, Live Traffic Inspector redaction, streaming Guardrail tool interception, `stdio` MCP subprocess bridge, Trajectory Studio 3.0 Edit & Replay + JSONL Eval export, Team Budget Circuit Breakers, Prometheus `/metrics`, Ed25519 license verification, and Emergency Kill-Switch.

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
| **Live Cross-Protocol Run** (`tests/live_upstream_verify.py`) | `gemini-3.8-flash` (Anthropic → Gemini native) | **`X-Gateway-Sticky-Hit: true`** | 820-byte `thoughtSignature` sidecar hydrated + `tool_use` round-trip | Persisted `aborted_by_client` | Explicit Canonical IR mapping across Anthropic → Gemini native translation ([fidelity matrix](docs/PROTOCOL_FIDELITY.md)) |

---

## Known Limitations

- **Cross-Protocol Fidelity Boundary**: Same-protocol routes pass fields through untouched; cross-protocol translations (e.g., Anthropic ↔ OpenAI ↔ Gemini) use an explicit Canonical IR mapping, meaning vendor-exclusive extensions with no target equivalent are not synthesized. See [`docs/PROTOCOL_FIDELITY.md`](docs/PROTOCOL_FIDELITY.md).
- **Upstream Cache Telemetry Visibility**: Actual KV-cache savings depend on the upstream provider supporting prefix caching and reporting `cache_read_input_tokens` / `cached_tokens`; third-party relays that strip usage details will show `0` upstream cache read counters despite sticky routing.
- **CLI Scope in `v2.1.1`**: Atomic client takeover/restore is exposed in **LoomGate Studio** and via `POST /api/clients/:id/takeover|restore`, while `npx loomgate bench` currently benchmarks `--protocol anthropic|openai|responses` (use `loomgate inspector` and `loomgate savings` for Gemini CLI checks).
- **Reference Scope Freeze**: `cloud-control-plane` (PostgreSQL/Redis/ClickHouse) and Ed25519 offline licensing are stabilized as Reference Scope and are optional/unnecessary for single-developer Tier-1 usage.

---

## Visual Tour

### P2C Channel Pool, Explicit Lock / Stage-Aware & Local Offline Fallback
<img src="docs/assets/loomgate-dashboard-channels.png" alt="LoomGate Studio — P2C Upstream Channel Pool, Lock Mode, Local Ollama Offline Fallback, and Split Local Security" width="960" />

### Live Traffic Inspector ("Charles for AI Agents" — Canonical IR, Redacted Wire & SSE Timeline)
<img src="docs/assets/loomgate-live-inspector.png" alt="LoomGate Studio — Live Traffic Inspector showing Canonical IR, Redacted Inbound/Upstream Wire, and Mid-Stream Guardrail Block" width="960" />

### Trajectory Fork & Diff
<img src="docs/assets/loomgate-trajectory-diff.png" alt="LoomGate Studio — Trajectory Fork & Diff, Prefix-Cache Sticky P2C Routing, and Local Savings Telemetry" width="960" />

### Local Prompt Caching Savings & `Ctrl+C` Stop-Loss Telemetry
<img src="docs/assets/loomgate-savings-telemetry.png" alt="LoomGate Studio — Local Prompt Caching Savings, KV Hit Rate, and Ctrl+C Stop-Loss Dashboard" width="960" />

---

## Governance, Extensions & Contributing

- **Protocol Fidelity Matrix**: [`docs/PROTOCOL_FIDELITY.md`](docs/PROTOCOL_FIDELITY.md)
- **Benchmarks & Methodology**: [`docs/BENCHMARKS.md`](docs/BENCHMARKS.md)
- **Setup Guides**: [Claude Code](docs/guides/claude-code.md) · [Codex CLI](docs/guides/codex-cli.md) · [Gemini CLI](docs/guides/gemini-cli.md)
- **Security & Threat Model**: [`SECURITY.md`](SECURITY.md)
- **Privacy Policy & Local-First Data Handling**: [`PRIVACY.md`](PRIVACY.md)
- **Open-Core Licensing & Tier-1 Focus**: [`COMMERCIAL.md`](COMMERCIAL.md)
- **Extend LoomGate** (custom `client_profiles.toml`, Onion `Middleware`, `ProtocolCodec`): [`docs/EXTENSIONS.md`](docs/EXTENSIONS.md)
- **Roadmap**: [`docs/ROADMAP.md`](docs/ROADMAP.md)
- **Contributing & Local Green Gates**: [`CONTRIBUTING.md`](CONTRIBUTING.md)
- **Full Release History**: [`CHANGELOG.md`](CHANGELOG.md)

## License

MIT — see [`LICENSE`](LICENSE).

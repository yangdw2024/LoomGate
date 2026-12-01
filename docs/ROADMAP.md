# LoomGate Architecture Focus & Roadmap

LoomGate `v1.0.0`–`v2.1.0` established the local-first Rust microkernel (`gateway-core`), same-protocol field passthrough plus explicit 4-protocol Canonical IR mapping (Anthropic / OpenAI Chat / OpenAI Responses / Gemini) with sidecar `SignatureCache`, Turn-1-stable Prefix-Cache Sticky + P2C routing, zero-buffer SSE `Drop` stop-loss, local SQLite WAL Trajectory Replay/Fork/Diff, and offline local-runtime fallback.

---

## Architectural Focus: Tier-1 Mainline vs. Experimental / Reference Scope

Starting from `v2.1.0`, LoomGate enforces an explicit scope boundary so **90% of engineering focus** remains on coding-agent protocol fidelity and local UX:

- **Tier-1 Mainline (Active Core)**:
  - **`gateway-core`**: Same-protocol passthrough, explicit cross-protocol Canonical IR codecs (see [`docs/PROTOCOL_FIDELITY.md`](PROTOCOL_FIDELITY.md)), `SignatureCache`, sticky prefix-cache P2C routing, zero-buffer SSE `Drop` cancellation, and SQLite WAL trajectory storage.
  - **`gateway-daemon`**: Local HTTP/SSE server, split local auth (`api_key` vs. `admin_password`), atomic client config takeover/restore (`/api/clients/:id/*`), and static Web Console hosting.
  - **Tauri Desktop Studio**: Native macOS/Windows/Linux desktop workbench (Live Traffic Inspector, Trajectory Studio 3.0, Channels & Routing, Savings Telemetry, Client Integrations).
  - **`loomgate` CLI / SDK**: Zero-dependency npm CLI & TypeScript SDK (`status`, `inspector`, `bench`, `savings`, `sessions`, `fork`, `eval-export`, `diff-export`).
- **Experimental / Reference Scope (Stabilized & Frozen)**:
  - **`cloud-control-plane`** (PostgreSQL / Redis Lua / ClickHouse backends, RBAC, billing webhooks) and **commercial Ed25519 offline licensing**: Feature-complete reference implementations, stabilized and frozen against unnecessary sprawl. Only security fixes or critical bug fixes are taken here so enterprise bloat never slows down the local coding-agent microkernel.

---

## Shipped Milestones (`v1.1.0` – `v2.1.0`)

### `v1.1.0` — Protocol Breadth, Live Observability & Agent Ecosystem
- **OpenAI Responses API (`/v1/responses`)**: First-class ingress, streaming SSE event translation, and Canonical IR mapping alongside `/v1/messages` and `/v1/chat/completions`.
- **Live Traffic Inspector ("Charles for AI Agents")**: Real-time request/response stream viewer showing headers, routing decisions, cache hit attribution, token deltas, and redacted vs. canonical payloads.
- **Streaming Guardrail Tool Interception**: Mid-stream inspection and blocking of high-risk tool calls before execution, complementing ingress PII/secret redaction.
- **`stdio` MCP Subprocess Bridge**: Native local subprocess lifecycle management to expose `stdio`-based MCP servers through the gateway middleware pipeline.
- **12 Built-in Agent Profiles** & **Modular React Frontend**.

### `v1.2.0` — Trajectory Studio 3.0, Benchmarking & Eval Pipelines
- **Trajectory Studio 3.0 (Edit & Replay Any Turn)**: Edit system prompts, tool outputs, or user/assistant messages at any historical turn and replay downstream branches against any configured model or channel.
- **Built-in `loomgate bench`**: Reproducible A/B benchmark CLI comparing unpinned vs. LoomGate sticky routing.
- **Guardrail-Redacted JSONL Eval Dataset Export**: One-click export of scrubbed multi-turn trajectories to JSONL.

### `v1.3.0` — Reference Cloud Control Plane & Team Governance *(Now Reference Scope)*
- **Pluggable Storage Backends**: PostgreSQL (`sqlx`/`tokio-postgres`), Redis Lua `EVALSHA`, and ClickHouse async batching alongside zero-infra in-memory mode.
- **Team Budget Circuit Breakers**: Per-tenant spend caps with `reject` (`402`) or explicit `downgrade` (`X-Gateway-Budget-Downgrade`).

### `v2.0.0` — Native Harness Integration, Mobile Cockpit & Universal Distribution
- **Official DeepSeek Harness Plugin (`dsh-loomgate`)**: 5 native DSH tools and status-bar savings capsule.
- **Mobile / Tailscale Cockpit & Emergency Kill-Switch**: Responsive <=768px console and `503 emergency_kill_switch`.
- **Native Package Managers**: Homebrew Cask, Scoop, and WinGet manifests alongside Tauri installers, Docker Compose, and npm (`loomgate`).

### `v2.1.0` — Hardening, Observability & Honest Fidelity Baseline *(Current Release)*
- **Prometheus `/metrics`**, strict Tauri CSP, verified packaging SHA-256 checksums, and expanded **54 Rust unit tests + 40/40 E2E conformance + 48-case 4×4 protocol matrix + live-upstream runner**.
- **Reference Hardening**: Argon2id + stateless HMAC tokens and Ed25519 offline license verification (frozen as Reference Scope).
- **Documentation & Fidelity Transparency**: 3-minute zero-pitfall agent guides (`docs/guides/`), explicit passthrough vs. Canonical IR fidelity matrix ([`docs/PROTOCOL_FIDELITY.md`](PROTOCOL_FIDELITY.md)), and reproducible benchmark methodology ([`docs/BENCHMARKS.md`](BENCHMARKS.md)).

---

## Next Priorities (Tier-1 Mainline Only)

1. **Same-Protocol Passthrough Coverage**: Minimize JSON normalization edge cases for new Anthropic beta headers, OpenAI Responses `previous_response_id` / reasoning items, and Gemini thinking/tool parts.
2. **CLI Takeover Ergonomics**: Expand `loomgate` CLI ergonomics and one-command local diagnostics for coding-agent setups.
3. **Desktop Studio Performance & UX**: Faster large-trajectory rendering, richer diff filtering, and zero-friction onboarding for local Ollama / LM Studio / vLLM fallback.

---

## Milestone Summary

| Version | Tier-1 Focus | Key Deliverables |
|---|---|---|
| **`v1.1.0`** | Protocol & Observability | `/v1/responses`, Live Traffic Inspector, Streaming Guardrail tool interception, `stdio` MCP bridge, 12 built-in agent profiles |
| **`v1.2.0`** | Studio 3.0 & Evals | Edit & Replay any turn, `loomgate bench`, Guardrail-redacted JSONL Eval export |
| **`v1.3.0`** | Reference Control Plane | PostgreSQL, Redis Lua `EVALSHA`, ClickHouse async batching, team budget circuit breakers *(Reference Scope)* |
| **`v2.0.0`** | Ecosystem & Distribution | `dsh-loomgate` plugin, Mobile/Tailscale cockpit & kill-switch, Homebrew / WinGet / Scoop packages |
| **`v2.1.0`** | Hardening & Tier-1 Focus | Prometheus `/metrics`, strict CSP, verified installer hashes, 40/40 conformance + 48-case protocol matrix + live benchmarks, Tier-1 vs Reference boundary, setup guides & protocol fidelity matrix |

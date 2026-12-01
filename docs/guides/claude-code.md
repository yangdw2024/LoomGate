# Claude Code — 3-Minute Zero-Pitfall Setup Guide

Route **Claude Code** through LoomGate (`v2.1.0`) for Turn-1-stable Prompt Cache affinity, automatic `thinking`/`signature` & `cache_control` preservation, `Ctrl+C` upstream stop-loss, and live traffic inspection.

---

## 1. Install & Start LoomGate (1 Command)

Pick one runtime (default gateway bind: `http://127.0.0.1:8787`):

```bash
# macOS (Homebrew Cask — Apple Silicon)
brew install --cask ./packaging/homebrew/loomgate.rb

# Windows (Scoop)
scoop install ./packaging/scoop/loomgate.json

# Windows (WinGet)
winget install --manifest ./packaging/winget/yangdw2024.LoomGate.yaml

# Docker Compose (Daemon + Web Console)
docker compose -f deploy/docker-compose.yml up -d

# Or from source (Rust Daemon)
cp config.example.toml config.local.toml && GATEWAY_CONFIG=config.local.toml cargo run -p gateway-daemon
```

Verify the daemon is listening:

```bash
curl -s http://127.0.0.1:8787/healthz
```

Make sure at least one Anthropic-capable channel is added and tested in **LoomGate Studio → Channels & Routing**.

---

## 2. Connect Claude Code (Atomic Takeover or Env Fallback)

### Option A: Atomic Takeover (Recommended — Reversible `.edge-gateway.bak`)

- **Desktop / Web Studio**: Open **Client Integrations → Claude Code** and click **Take Over**.
- **HTTP API (1 command)**:

```bash
curl -s -X POST http://127.0.0.1:8787/api/clients/claude_code/takeover
```

*(If you enabled `admin_password`, add `-H "x-admin-password: YOUR_ADMIN_PASSWORD"`. Note: the `loomgate` npm CLI does not include a `takeover` subcommand in `v2.1.0`; use Studio or this endpoint.)*

This atomically backs up `~/.claude/settings.json` to `~/.claude/settings.json.edge-gateway.bak` and writes:
- `env.ANTHROPIC_BASE_URL` → `http://127.0.0.1:8787`
- `env.ANTHROPIC_AUTH_TOKEN` (inserted if absent) → `local-loomgate` (or your configured `api_key`)

Then launch Claude Code normally:

```bash
claude
```

### Option B: Manual Environment Fallback (No File Edits)

**macOS / Linux (bash / zsh):**
```bash
export ANTHROPIC_BASE_URL="http://127.0.0.1:8787"
export ANTHROPIC_AUTH_TOKEN="local-loomgate"
claude
```

**Windows (PowerShell):**
```powershell
$env:ANTHROPIC_BASE_URL="http://127.0.0.1:8787"
$env:ANTHROPIC_AUTH_TOKEN="local-loomgate"
claude
```

*(Replace `local-loomgate` with your configured LoomGate `api_key` if inbound auth is enabled.)*

---

## 3. Verify End-to-End Traffic & Prompt Cache Stickiness

Run a quick `/v1/messages` smoke test (or run a real prompt in `claude`), then inspect the traffic and cache benchmark:

```bash
# 1. Direct Anthropic ingress probe (inspect response headers for X-Gateway-Sticky-Hit)
curl -i -s -X POST http://127.0.0.1:8787/v1/messages \
  -H "Content-Type: application/json" \
  -H "x-api-key: local-loomgate" \
  -H "anthropic-version: 2023-06-01" \
  -d '{"model":"claude-sonnet-4-20250514","max_tokens":32,"messages":[{"role":"user","content":"Reply with OK"}]}'

# 2. Check gateway health, channels & middleware via official CLI
npx loomgate status

# 3. View redacted Live Traffic Inspector entries
npx loomgate inspector 10

# 4. Run reproducible A/B Prompt Cache stickiness benchmark
npx loomgate bench --model claude-sonnet-4-20250514 --turns 4 --protocol anthropic
```

**Zero-Pitfall Checklist:**
- **No trailing `/v1`**: `ANTHROPIC_BASE_URL` must be `http://127.0.0.1:8787` (Claude Code appends `/v1/messages` automatically).
- **Split Local Auth**: `ANTHROPIC_AUTH_TOKEN` authenticates `/v1/*` against `api_key`; `/api/*` management routes use `admin_password` (passwordless on localhost by default).
- **Thinking & `cache_control`**: Same-protocol Anthropic upstreams pass `cache_control` and `thinking`/`signature` fields through untouched; cross-protocol targets use explicit Canonical IR mapping (see [`docs/PROTOCOL_FIDELITY.md`](../PROTOCOL_FIDELITY.md)).

---

## 4. Restore Original Config (1 Command)

- **Desktop / Web Studio**: Open **Client Integrations → Claude Code** and click **Restore**.
- **HTTP API (1 command)**:

```bash
curl -s -X POST http://127.0.0.1:8787/api/clients/claude_code/restore
```

This restores `~/.claude/settings.json` from `~/.claude/settings.json.edge-gateway.bak` and removes the backup file. If you used Option B (env vars), run:

```bash
unset ANTHROPIC_BASE_URL ANTHROPIC_AUTH_TOKEN
```

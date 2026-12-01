# Codex CLI — 3-Minute Zero-Pitfall Setup Guide

Route **OpenAI Codex CLI** (both `/v1/responses` and `/v1/chat/completions`) through LoomGate (`v2.1.0`) with sticky prefix-cache routing, explicit `reasoning.effort` and `strict` tool schema preservation, and local SQLite WAL trajectory capture.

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

Make sure at least one OpenAI-compatible or cross-protocol upstream channel is configured and passing **Test** in **LoomGate Studio → Channels & Routing**.

---

## 2. Connect Codex CLI (Atomic Takeover or Env Fallback)

### Option A: Atomic Takeover (Recommended — Reversible `.edge-gateway.bak`)

- **Desktop / Web Studio**: Open **Client Integrations → Codex CLI** and click **Take Over**.
- **HTTP API (1 command)**:

```bash
curl -s -X POST http://127.0.0.1:8787/api/clients/codex/takeover
```

*(If you enabled `admin_password`, add `-H "x-admin-password: YOUR_ADMIN_PASSWORD"`. Note: the `loomgate` npm CLI does not include a `takeover` subcommand in `v2.1.0`; use Studio or this endpoint.)*

This atomically backs up `~/.codex/config.toml` to `~/.codex/config.toml.edge-gateway.bak` and sets:
- `openai_base_url = "http://127.0.0.1:8787/v1"`

Then set your API key if needed and launch Codex CLI:

```bash
export OPENAI_API_KEY="local-loomgate"
codex
```

### Option B: Manual Environment Fallback (No File Edits)

**macOS / Linux (bash / zsh):**
```bash
export OPENAI_BASE_URL="http://127.0.0.1:8787/v1"
export OPENAI_API_KEY="local-loomgate"
codex
```

**Windows (PowerShell):**
```powershell
$env:OPENAI_BASE_URL="http://127.0.0.1:8787/v1"
$env:OPENAI_API_KEY="local-loomgate"
codex
```

*(Replace `local-loomgate` with your configured LoomGate `api_key` if inbound auth is enabled.)*

---

## 3. Verify End-to-End Traffic & `/v1/responses` Routing

Verify native Responses API routing, inspect captured payloads, and benchmark sticky cache affinity:

```bash
# 1. Direct OpenAI Responses API ingress probe
curl -i -s -X POST http://127.0.0.1:8787/v1/responses \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer local-loomgate" \
  -d '{"model":"gpt-5-codex","input":"Reply with OK"}'

# 2. Check gateway health, channels & middleware via official CLI
npx loomgate status

# 3. View redacted Live Traffic Inspector entries
npx loomgate inspector 10

# 4. Run reproducible A/B Prompt Cache stickiness benchmark on /v1/responses
npx loomgate bench --model gpt-5-codex --turns 4 --protocol responses
```

**Zero-Pitfall Checklist:**
- **Include `/v1` in `OPENAI_BASE_URL`**: Codex CLI expects `http://127.0.0.1:8787/v1` (unlike Claude Code and Gemini CLI, which omit `/v1`).
- **Both `/v1/responses` and `/v1/chat/completions` work**: LoomGate natively handles Responses API items (`message`, `function_call`, `function_call_output`, `reasoning`) as well as Chat Completions. See [`docs/PROTOCOL_FIDELITY.md`](../PROTOCOL_FIDELITY.md) for cross-protocol translation rules.
- **Keep your `OPENAI_API_KEY` non-empty**: Even when upstream keys live in LoomGate channels, Codex CLI checks that `OPENAI_API_KEY` is set locally (`local-loomgate` when gateway `api_key` auth is disabled).

---

## 4. Restore Original Config (1 Command)

- **Desktop / Web Studio**: Open **Client Integrations → Codex CLI** and click **Restore**.
- **HTTP API (1 command)**:

```bash
curl -s -X POST http://127.0.0.1:8787/api/clients/codex/restore
```

This restores `~/.codex/config.toml` from `~/.codex/config.toml.edge-gateway.bak` and deletes the backup file. If you used Option B (env vars), run:

```bash
unset OPENAI_BASE_URL OPENAI_API_KEY
```

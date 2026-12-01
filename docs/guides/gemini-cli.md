# Gemini CLI — 3-Minute Zero-Pitfall Setup Guide

Route **Google Gemini CLI** through LoomGate (`v2.1.0`) with automatic `thoughtSignature` sidecar preservation across turns, sticky channel routing, and local trajectory capture.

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

Make sure at least one Gemini-capable (or cross-protocol Anthropic/OpenAI) channel is added and passing **Test** in **LoomGate Studio → Channels & Routing**.

---

## 2. Connect Gemini CLI (Atomic Takeover or Env Fallback)

### Option A: Atomic Takeover (Recommended — Reversible `.edge-gateway.bak`)

- **Desktop / Web Studio**: Open **Client Integrations → Gemini CLI** and click **Take Over**.
- **HTTP API (1 command)**:

```bash
curl -s -X POST http://127.0.0.1:8787/api/clients/gemini_cli/takeover
```

*(If you enabled `admin_password`, add `-H "x-admin-password: YOUR_ADMIN_PASSWORD"`. Note: the `loomgate` npm CLI does not include a `takeover` subcommand in `v2.1.0`; use Studio or this endpoint.)*

This atomically backs up `~/.gemini/settings.json` to `~/.gemini/settings.json.edge-gateway.bak` and writes:
- `env.GEMINI_API_BASE_URL` → `http://127.0.0.1:8787`

Then export `GEMINI_API_KEY` (if required by your local setup) and launch Gemini CLI:

```bash
export GEMINI_API_KEY="local-loomgate"
gemini
```

### Option B: Manual Environment Fallback (No File Edits)

**macOS / Linux (bash / zsh):**
```bash
export GEMINI_API_BASE_URL="http://127.0.0.1:8787"
export GEMINI_API_KEY="local-loomgate"
gemini
```

**Windows (PowerShell):**
```powershell
$env:GEMINI_API_BASE_URL="http://127.0.0.1:8787"
$env:GEMINI_API_KEY="local-loomgate"
gemini
```

*(Replace `local-loomgate` with your configured LoomGate `api_key` if inbound auth is enabled.)*

---

## 3. Verify End-to-End Traffic & `thoughtSignature` Hydration

Test the native `/v1beta/models/:action` endpoint and inspect captured requests in LoomGate:

```bash
# 1. Direct Gemini ingress probe
curl -i -s -X POST "http://127.0.0.1:8787/v1beta/models/gemini-2.5-pro:generateContent?key=local-loomgate" \
  -H "Content-Type: application/json" \
  -d '{"contents":[{"role":"user","parts":[{"text":"Reply with OK"}]}]}'

# 2. Check gateway health, channels & middleware via official CLI
npx loomgate status

# 3. View redacted Live Traffic Inspector entries
npx loomgate inspector 10

# 4. Check local savings & stop-loss telemetry
npx loomgate savings 30
```

*(Note: `npx loomgate bench` supports `--protocol anthropic|openai|responses` in `v2.1.0`; use `npx loomgate inspector 10` and `npx loomgate savings 30` to verify live Gemini CLI sessions.)*

**Zero-Pitfall Checklist:**
- **No trailing `/v1` or `/v1beta`**: `GEMINI_API_BASE_URL` must be `http://127.0.0.1:8787` (Gemini CLI appends `/v1beta/models/...` automatically).
- **`thoughtSignature` Sidecar Cache**: Even if a downstream client strips `thoughtSignature` between multi-turn tool calls, LoomGate's sidecar `SignatureCache` restores it on subsequent turns. See [`docs/PROTOCOL_FIDELITY.md`](../PROTOCOL_FIDELITY.md) for cross-protocol translation scope.
- **Local Key Placeholder**: Keep `GEMINI_API_KEY="local-loomgate"` set when gateway `api_key` auth is off so Gemini CLI skips OAuth login prompts and routes directly to localhost.

---

## 4. Restore Original Config (1 Command)

- **Desktop / Web Studio**: Open **Client Integrations → Gemini CLI** and click **Restore**.
- **HTTP API (1 command)**:

```bash
curl -s -X POST http://127.0.0.1:8787/api/clients/gemini_cli/restore
```

This restores `~/.gemini/settings.json` from `~/.gemini/settings.json.edge-gateway.bak` and removes the backup file. If you used Option B (env vars), run:

```bash
unset GEMINI_API_BASE_URL GEMINI_API_KEY
```

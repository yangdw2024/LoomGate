# dsh-loomgate

Official zero-dependency **DeepSeek Harness (DSH)** plugin for **LoomGate AI Gateway** (`v2.0.0`).

## Features

- **Zero runtime dependencies** — pure Node.js ESM (`>= 18.0.0`) using built-in `fetch`.
- **5 native DSH tools** wired directly to LoomGate's local daemon HTTP API:
  | Tool | Endpoint | Description |
  | --- | --- | --- |
  | `loomgate_status` | `GET /healthz`, `GET /api/status`, `GET /api/analytics/savings` | Health, active channels, routing mode, savings summary, and DSH status bar capsule |
  | `loomgate_switch_mode` | `POST /api/route-mode` | Switch between `lock` (KV-cache sticky pinning) and `stage_aware` |
  | `loomgate_inspector` | `GET/DELETE /api/inspector`, `GET /api/inspector/:id` | List, inspect, or clear Live Traffic Inspector entries |
  | `loomgate_fork_diff` | `POST /api/steps/:id/fork`, `POST /api/steps/export-diff` | Fork & diff a historical step on another model (optional redacted Markdown export) |
  | `loomgate_kill_switch` | `GET/POST /api/emergency/kill-switch` | Query or toggle the emergency traffic kill switch |
- **Status bar helper**: `formatSavingsCapsule(health, savings)` renders a concise capsule such as `LoomGate [LOCK] | Cache 84.2% | Saved $12.34`.

## Usage

```js
import { createLoomGatePlugin, formatSavingsCapsule } from "dsh-loomgate";

const plugin = createLoomGatePlugin({
  baseUrl: "http://127.0.0.1:8787",
  adminPassword: process.env.LOOMGATE_ADMIN_PASSWORD,
});

const status = await plugin.callTool("loomgate_status", { days: 30 });
console.log(status.capsule);
```

## Testing

```bash
cd plugins/dsh-loomgate
npm test
```

#!/usr/bin/env node
import fs from "node:fs";
import { LoomGateClient } from "../dist/index.js";
const PKG_VERSION = JSON.parse(fs.readFileSync(new URL("../package.json", import.meta.url), "utf8")).version;

function usage() {
  console.log(`LoomGate CLI v${PKG_VERSION} — Edge-Cloud Hybrid Microkernel AI Gateway

Usage:
  loomgate status                                Show health, channels, middleware & cloud status
  loomgate sessions                              List local SQLite trajectory sessions
  loomgate steps <session_id>                    List turns/steps in a session
  loomgate fork <step_id> <target_model>         Fork & diff a historical step on another model
  loomgate diff-export <orig_id> <fork_id>       Export Guardrail-redacted Markdown Fork & Diff report
  loomgate eval-export [session_id] [--no-redact] Export Guardrail-redacted JSONL evaluation dataset
  loomgate bench [--model <m>] [--turns <n>] [--protocol anthropic|openai|responses]
                                                 Run A/B Prompt Cache stickiness benchmark (Control vs Treatment)
  loomgate savings [days]                        Show Prompt Caching & Ctrl+C stop-loss savings (default: 30d)
  loomgate inspector [limit]                     List recent Live Traffic Inspector entries (default: 50)
  loomgate local scan [ports_csv]                Scan localhost for Ollama / LM Studio / vLLM runtimes
  loomgate mcp list                              List aggregated MCP tools & middleware layers
  loomgate mcp call <tool> [json_args]           Invoke a bridged MCP tool
  loomgate cloud status                          Show Cloud Control Plane connection status
  loomgate cloud login <url> <email> <password>  Sign in to Cloud Control Plane & sync team pool
  loomgate cloud sync                            Refresh team channel pool from Cloud Control Plane
  loomgate cloud logout                          Disconnect from Cloud Control Plane
  loomgate license [activate <key>|clear]        Show, activate, or clear commercial Ed25519 license
  loomgate metrics                               Fetch Prometheus metrics (/metrics)

Environment:
  LOOMGATE_URL    Gateway base URL (default: http://127.0.0.1:8787)
  LOOMGATE_TOKEN  Optional local inbound auth token
`);
}

async function main() {
  const args = process.argv.slice(2);
  if (args[0] === "-v" || args[0] === "-V" || args[0] === "--version") {
    console.log(`loomgate v${PKG_VERSION}`);
    process.exit(0);
  }
  if (args.length === 0 || args[0] === "-h" || args[0] === "--help") {
    usage();
    process.exit(0);
  }

  const client = new LoomGateClient();
  const [cmd, sub, a1, a2, a3] = args;

  try {
    if (cmd === "status") {
      const [health, channels, middleware, cloud] = await Promise.all([
        client.health(),
        client.channels().catch(() => []),
        client.middleware().catch(() => ({ layers: [], mcp_tools: [] })),
        client.cloudStatus().catch(() => null),
      ]);
      console.log(JSON.stringify({ health, channels, middleware, cloud }, null, 2));
    } else if (cmd === "sessions") {
      console.log(JSON.stringify(await client.sessions(), null, 2));
    } else if (cmd === "steps" && sub) {
      console.log(JSON.stringify(await client.sessionSteps(sub), null, 2));
    } else if (cmd === "fork" && sub && a1) {
      console.log(JSON.stringify(await client.forkStep(sub, a1), null, 2));
    } else if (cmd === "diff-export" && sub && a1) {
      const noRedact = args.includes("--no-redact");
      const res = await client.exportForkDiff(sub, a1, !noRedact);
      console.log(res.markdown);
    } else if (cmd === "eval-export") {
      const rest = args.slice(1);
      const noRedact = rest.includes("--no-redact");
      let sessionId;
      let limit;
      for (let i = 0; i < rest.length; i++) {
        const tok = rest[i];
        if (tok === "--no-redact") continue;
        if (tok === "--limit" && rest[i + 1]) {
          limit = Number(rest[++i]);
        } else if (tok.startsWith("--limit=")) {
          limit = Number(tok.slice("--limit=".length));
        } else if (!tok.startsWith("--") && !sessionId) {
          sessionId = tok;
        }
      }
      const res = await client.exportEvalJsonl({
        sessionId,
        redact: !noRedact,
        ...(Number.isFinite(limit) ? { limit } : {}),
      });
      if (res.jsonl) {
        process.stdout.write(res.jsonl.endsWith("\n") ? res.jsonl : `${res.jsonl}\n`);
      }
    } else if (cmd === "bench") {
      const rest = args.slice(1);
      let model;
      let turns;
      let protocol;
      for (let i = 0; i < rest.length; i++) {
        const tok = rest[i];
        if (tok === "--model" && rest[i + 1]) {
          model = rest[++i];
        } else if (tok.startsWith("--model=")) {
          model = tok.slice("--model=".length);
        } else if (tok === "--turns" && rest[i + 1]) {
          turns = Number(rest[++i]);
        } else if (tok.startsWith("--turns=")) {
          turns = Number(tok.slice("--turns=".length));
        } else if (tok === "--protocol" && rest[i + 1]) {
          protocol = rest[++i];
        } else if (tok.startsWith("--protocol=")) {
          protocol = tok.slice("--protocol=".length);
        }
      }
      const report = await client.runCacheBenchmark({
        ...(model ? { model } : {}),
        ...(Number.isFinite(turns) ? { turns } : {}),
        ...(protocol ? { protocol } : {}),
      });
      console.log(JSON.stringify(report, null, 2));
    } else if (cmd === "savings") {
      const days = sub !== undefined ? Number(sub) : 30;
      console.log(JSON.stringify(await client.savings(Number.isFinite(days) ? days : 30), null, 2));
    } else if (cmd === "inspector") {
      const limit = sub !== undefined ? Number(sub) : 50;
      console.log(JSON.stringify(await client.inspector(Number.isFinite(limit) ? limit : 50), null, 2));
    } else if (cmd === "local" && sub === "scan") {
      const ports = a1
        ? a1
            .split(",")
            .map((p) => Number(p.trim()))
            .filter((n) => Number.isInteger(n) && n > 0)
        : [];
      console.log(JSON.stringify(await client.discoverLocal(ports), null, 2));
    } else if (cmd === "mcp" && sub === "list") {
      console.log(JSON.stringify(await client.middleware(), null, 2));
    } else if (cmd === "mcp" && sub === "call" && a1) {
      const parsed = a2 ? JSON.parse(a2) : {};
      console.log(JSON.stringify(await client.callMcpTool(a1, parsed), null, 2));
    } else if (cmd === "cloud" && sub === "status") {
      console.log(JSON.stringify(await client.cloudStatus(), null, 2));
    } else if (cmd === "cloud" && sub === "login" && a1 && a2 && a3) {
      console.log(JSON.stringify(await client.cloudLogin(a1, a2, a3), null, 2));
    } else if (cmd === "cloud" && sub === "sync") {
      console.log(JSON.stringify(await client.cloudSync(), null, 2));
    } else if (cmd === "cloud" && sub === "logout") {
      console.log(JSON.stringify(await client.cloudLogout(), null, 2));
    } else if (cmd === "license" && (!sub || sub === "status")) {
      console.log(JSON.stringify(await client.license(), null, 2));
    } else if (cmd === "license" && sub === "activate" && a1) {
      console.log(JSON.stringify(await client.activateLicense(a1), null, 2));
    } else if (cmd === "license" && sub === "clear") {
      console.log(JSON.stringify(await client.clearLicense(), null, 2));
    } else if (cmd === "metrics") {
      const text = await client.metrics();
      process.stdout.write(text.endsWith("\n") ? text : `${text}\n`);
    } else {
      console.error(`Unknown or incomplete command: ${args.join(" ")}`);
      usage();
      process.exit(1);
    }
  } catch (err) {
    console.error(err instanceof Error ? err.message : String(err));
    process.exit(1);
  }
}

main();

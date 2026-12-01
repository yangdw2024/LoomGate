# LoomGate Benchmarks & Cross-Gateway Audit Guide

LoomGate ships a standalone, zero-dependency Python benchmark and protocol-fidelity audit harness at [`scripts/gateway_bench_matrix.py`](../scripts/gateway_bench_matrix.py).

Every number reported for LoomGate or any comparison gateway is generated directly from live runs of this script against local or real endpoints—no synthetic or hardcoded competitor figures are included.

---

## 1. Reproducible Methodology

### What `gateway_bench_matrix.py` Measures

1. **Direct Upstream vs. LoomGate Proxy Latency (`p50`, `p95`, `p99` ms)**
   - Runs `--iterations` (default `100`, plus warmup) sequential HTTP/1.1 keep-alive non-streaming requests directly to `--direct-url` and through `--gateway-url`.
   - Reports exact added proxy overhead (`gateway_ms - direct_ms`) at `p50`, `p95`, and `p99`.
2. **`gateway-daemon` Steady-State RSS Memory (MB)**
   - Reads the live resident set size (RSS) of the `gateway-daemon` process after the latency workload via `tasklist` (Windows), `/proc/<pid>/status` `VmRSS` (Linux), or `ps -o rss=` (macOS).
3. **10-Turn A/B KV-Cache Stickiness (Unpinned vs. LoomGate Sticky)**
   - **Arm A (Unpinned Baseline)**: Sends 10 turns with a rotating `X-Session-Id` per turn to simulate a non-sticky / full-payload-hash router that drifts across upstream channels.
   - **Arm B (LoomGate Sticky)**: Sends 10 growing multi-turn coding-agent requests **without** `X-Session-Id`, verifying LoomGate's Turn-1-stable `prefix_fingerprint` pins the session from Turn 1 through Turn 10.
   - Reports `sticky_hits`, `cache_hit_ratio`, `cache_read_tokens`, and estimated input token cost savings % (using the standard `0.1x` prompt-cache read cost multiplier relative to uncached input tokens).
4. **6 Standardized Coding-Agent Protocol Fidelity Probes**
   - `anthropic_cache_control`: `cache_control: {"type": "ephemeral"}` preserved across `system`, `tools`, and `messages`.
   - `anthropic_thinking_signature`: `thinking` config and `thinking.signature` preserved across turns.
   - `gemini_thought_signature`: explicit `thoughtSignature` passthrough + Turn-2 restoration from sidecar `SignatureCache` when stripped by the client.
   - `openai_strict_tool_schema`: `tools[].function.strict: true` and `additionalProperties: false` preserved.
   - `reasoning_effort`: `reasoning.effort` preserved on `/v1/responses`.
   - `midstream_abort_propagation`: mid-stream client TCP close (`Ctrl+C`) aborts the upstream stream in `< 1000 ms` with `completed_streams == 0`.

---

## 2. How to Run

### Isolated One-Command Run (Recommended)

Spawns isolated mock upstreams (`tests/mock_upstream.py`) and a release `gateway-daemon` on free localhost ports, runs the full matrix, and tears everything down cleanly:

```bash
python scripts/gateway_bench_matrix.py --spawn
```

Emit machine-readable JSON for CI or archival:

```bash
python scripts/gateway_bench_matrix.py --spawn --json
```

### Cross-Gateway Head-to-Head Comparison (`--compare-url`)

To benchmark a third-party gateway (such as **LiteLLM**, **New API**, or **One-API**) on the exact same machine and upstream target, point that gateway at the local upstream (or `tests/mock_upstream.py`) and pass `--compare-url`:

```bash
python scripts/gateway_bench_matrix.py --spawn --compare-url http://127.0.0.1:4000 --compare-api-key sk-local-compare
```

> **Note on verification mode**: When the comparison gateway routes to `tests/mock_upstream.py` channels whose `/__admin/stats` endpoints are reachable, the script performs `upstream_inspected` verification on the exact JSON received by the upstream. Otherwise it performs `black_box` response validation and labels each probe accordingly.

---

## 3. Benchmark Results Matrix

<!-- BENCHMARK_RESULTS_START -->
> **Measured Run Environment**: `2026-12-01T13:44:32Z` · Windows 10 (AMD64) · Python 3.13.13 · Release `gateway-daemon v2.1.0` · `100` HTTP/1.1 keep-alive iterations (+5 warmup) · `tests/mock_upstream.py` isolated localhost cluster (`--spawn --iterations 100 --json`).

### 3.1 Latency, Memory & 10-Turn KV-Cache Stickiness

| Metric | Direct Upstream | LoomGate `v2.1.0` | LiteLLM (via `--compare-url`) | New API / One-API (via `--compare-url`) |
| --- | --- | --- | --- | --- |
| Latency `p50` (ms) | `0.325` | `0.593` | Run `--compare-url <url>` to populate locally | Run `--compare-url <url>` to populate locally |
| Latency `p95` (ms) | `0.533` | `0.740` | Run `--compare-url <url>` to populate locally | Run `--compare-url <url>` to populate locally |
| Latency `p99` (ms) | `0.618` | `0.773` | Run `--compare-url <url>` to populate locally | Run `--compare-url <url>` to populate locally |
| Added Proxy Overhead `p50 / p95` (ms) | `0.000` (baseline) | **`+0.268 / +0.207` ms** | Run `--compare-url <url>` to populate locally | Run `--compare-url <url>` to populate locally |
| Process RSS Memory (MB) | N/A | **`13.3` MB** | Run `--compare-url <url>` to populate locally | Run `--compare-url <url>` to populate locally |
| 10-Turn Sticky Hits (follow-ups) | `0 / 9` (unpinned `0.0%`) | **`9 / 9` (`100.0%`, 1 channel)** | Run `--compare-url <url>` to populate locally | Run `--compare-url <url>` to populate locally |
| 10-Turn KV `cache_hit_ratio` | `0.0%` (unpinned) | **`81.0%` (`0.81`)** | Run `--compare-url <url>` to populate locally | Run `--compare-url <url>` to populate locally |
| 10-Turn `cache_read_tokens` | `0 / 10,000` | **`8,100 / 10,000`** | Run `--compare-url <url>` to populate locally | Run `--compare-url <url>` to populate locally |
| Est. Input Cost Savings (%) | `0.0%` (unpinned) | **`72.9%`** (`0.1x` read price) | Run `--compare-url <url>` to populate locally | Run `--compare-url <url>` to populate locally |

### 3.2 Coding-Agent Protocol Fidelity Probes

| Probe | LoomGate `v2.1.0` | LiteLLM (via `--compare-url`) | New API / One-API (via `--compare-url`) |
| --- | --- | --- | --- |
| 1. Anthropic `cache_control` breakpoint preservation | **PASS** (`upstream_inspected`: `system=True, tools=True, messages=True`) | Run `--compare-url <url>` to populate locally | Run `--compare-url <url>` to populate locally |
| 2. Anthropic `thinking.signature` preservation | **PASS** (`upstream_inspected`: `thinking_config=True, signature_preserved=True`) | Run `--compare-url <url>` to populate locally | Run `--compare-url <url>` to populate locally |
| 3. Gemini `thoughtSignature` preservation / restoration | **PASS** (`upstream_inspected`: `explicit_preserved=True, sidecar_restored=True`) | Run `--compare-url <url>` to populate locally | Run `--compare-url <url>` to populate locally |
| 4. OpenAI `strict: true` tool schema preservation | **PASS** (`upstream_inspected`: `strict=True, additionalProperties=True`) | Run `--compare-url <url>` to populate locally | Run `--compare-url <url>` to populate locally |
| 5. `reasoning.effort` preservation (`/v1/responses`) | **PASS** (`upstream_inspected`: `reasoning.effort='high'`) | Run `--compare-url <url>` to populate locally | Run `--compare-url <url>` to populate locally |
| 6. Mid-stream `Ctrl+C` upstream abort (`<1s`) | **PASS** (`upstream_inspected`: `531.0 ms`, `aborted=1, completed=0`) | Run `--compare-url <url>` to populate locally | Run `--compare-url <url>` to populate locally |

### 3.3 Live-Upstream Conformance Spot Check (`tests/live_upstream_conformance.py`)

Verified against a real local upstream endpoint (`http://127.0.0.1:8045` via gitignored `config.local.toml`, routing `gemini-3.5-flash-lite`):

| Check | Anthropic Inbound → Live Upstream | Gemini Native → Live Upstream |
| --- | --- | --- |
| Non-stream roundtrip + `X-Gateway-Actual-Model` | **PASS** (`HTTP 200`) | **PASS** (`HTTP 200`) |
| 2-Turn Sticky Affinity (`X-Gateway-Sticky-Hit: true`) | **PASS** (`sticky=true`) | **PASS** (`sticky=true`) |
| Tool Calling round-trip | **PASS** (`tool_use_count=1`) | **PASS** (`functionCall_count=1`) |
| Live SSE UTF-8 streaming | **PASS** (`1,716` bytes, UTF-8 clean) | **PASS** (`1,011` bytes, UTF-8 clean) |
| Mid-stream `Ctrl+C` TCP abort stop-loss | **PASS** (`close=0.000s`, `status=aborted_by_client`) | **PASS** (`close=0.000s`, `status=aborted_by_client`) |

> Reproduce with your own API keys via `python tests/live_upstream_conformance.py --spawn` (see `--help` for env vars).
<!-- BENCHMARK_RESULTS_END -->

#!/usr/bin/env python3
"""
LoomGate Reproducible Benchmark & Cross-Gateway Protocol Fidelity Audit.

Python standard library only. Measures:
  1. Direct upstream vs LoomGate proxy latency (p50, p95, p99 ms) & added overhead
  2. gateway-daemon process RSS memory (MB)
  3. 10-turn A/B KV-cache stickiness test (Unpinned vs LoomGate Sticky)
  4. 6 standardized Coding-Agent Protocol Fidelity Probes (LoomGate + optional --compare-url)

Usage:
  python scripts/gateway_bench_matrix.py --spawn
  python scripts/gateway_bench_matrix.py --gateway-url http://127.0.0.1:8787 --direct-url http://127.0.0.1:18081
  python scripts/gateway_bench_matrix.py --spawn --compare-url http://127.0.0.1:4000 --json
"""

from __future__ import annotations

import argparse
import csv
import http.client
from http.server import ThreadingHTTPServer
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid


REPO_ROOT = Path(__file__).resolve().parent.parent
CACHE_READ_COST_RATIO = 0.1  # Standard 90% prompt-cache read discount (0.1x uncached input)


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    rank = (pct / 100.0) * (len(sorted_vals) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return sorted_vals[lo]
    frac = rank - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def summarize_latencies(samples_ms: list[float]) -> dict[str, float]:
    s = sorted(samples_ms)
    if not s:
        return {"count": 0, "min_ms": 0.0, "mean_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0, "max_ms": 0.0}
    return {
        "count": len(s),
        "min_ms": round(s[0], 3),
        "mean_ms": round(sum(s) / len(s), 3),
        "p50_ms": round(percentile(s, 50.0), 3),
        "p95_ms": round(percentile(s, 95.0), 3),
        "p99_ms": round(percentile(s, 99.0), 3),
        "max_ms": round(s[-1], 3),
    }


def get_header(headers: dict[str, str], name: str) -> str | None:
    low = name.lower()
    for k, v in headers.items():
        if k.lower() == low:
            return v
    return None


def http_json(
    method: str,
    url: str,
    payload: dict | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 15.0,
) -> tuple[int, dict[str, str], dict]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if payload is not None:
        req.add_header("Content-Type", "application/json")
    if headers:
        for k, v in headers.items():
            req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            body = json.loads(raw) if raw.strip() else {}
            return resp.status, dict(resp.headers), body
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw)
        except Exception:
            body = {"raw": raw}
        return e.code, dict(e.headers), body
    except Exception as exc:
        return 0, {}, {"error": str(exc)}


def auth_headers_for(protocol: str, api_key: str | None, extra: dict[str, str] | None = None) -> dict[str, str]:
    hdrs: dict[str, str] = {"Content-Type": "application/json"}
    if protocol == "anthropic":
        hdrs["anthropic-version"] = "2023-06-01"
        if api_key:
            hdrs["x-api-key"] = api_key
            hdrs["Authorization"] = f"Bearer {api_key}"
    elif protocol == "gemini":
        if api_key:
            hdrs["x-goog-api-key"] = api_key
            hdrs["Authorization"] = f"Bearer {api_key}"
    else:
        if api_key:
            hdrs["Authorization"] = f"Bearer {api_key}"
    if extra:
        hdrs.update(extra)
    return hdrs


class KeepAliveClient:
    """Reuses a single HTTP/1.1 connection per target to avoid ephemeral port exhaustion."""

    def __init__(self, base_url: str, timeout: float = 15.0):
        parsed = urllib.parse.urlparse(base_url)
        self.scheme = parsed.scheme or "http"
        self.host = parsed.hostname or "127.0.0.1"
        self.port = parsed.port or (443 if self.scheme == "https" else 80)
        self.base_path = parsed.path.rstrip("/")
        self.timeout = timeout
        self.conn: http.client.HTTPConnection | None = None

    def _connect(self) -> http.client.HTTPConnection:
        if self.conn is None:
            if self.scheme == "https":
                self.conn = http.client.HTTPSConnection(self.host, self.port, timeout=self.timeout)
            else:
                self.conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        return self.conn

    def post_json(self, path: str, body_bytes: bytes, headers: dict[str, str]) -> tuple[int, dict[str, str], bytes]:
        full_path = f"{self.base_path}{path}"
        for attempt in range(2):
            conn = self._connect()
            try:
                conn.request("POST", full_path, body=body_bytes, headers=headers)
                resp = conn.getresponse()
                data = resp.read()
                resp_hdrs = {k: v for k, v in resp.getheaders()}
                if (resp_hdrs.get("Connection") or "").lower() == "close":
                    self.close()
                return resp.status, resp_hdrs, data
            except (http.client.HTTPException, OSError):
                self.close()
                if attempt == 1:
                    raise
        raise RuntimeError("unreachable")

    def close(self) -> None:
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = None


def load_mock_upstream_module():
    mock_path = REPO_ROOT / "tests" / "mock_upstream.py"
    if not mock_path.exists():
        raise FileNotFoundError(f"mock_upstream.py not found at {mock_path}")
    spec = importlib.util.spec_from_file_location("loomgate_mock_upstream", str(mock_path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"failed to load {mock_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def locate_or_build_daemon() -> Path:
    exe_suffix = ".exe" if sys.platform.startswith("win") else ""
    target_dir = Path(os.environ.get("CARGO_TARGET_DIR") or (REPO_ROOT / "target"))
    candidates = [
        target_dir / "release" / f"gateway-daemon{exe_suffix}",
        target_dir / "debug" / f"gateway-daemon{exe_suffix}",
        REPO_ROOT / "target" / "release" / f"gateway-daemon{exe_suffix}",
        REPO_ROOT / "target" / "debug" / f"gateway-daemon{exe_suffix}",
    ]
    for c in candidates:
        if c.exists():
            return c
    which = shutil.which("gateway-daemon")
    if which:
        return Path(which)

    log("[spawn] gateway-daemon binary not found; building release binary via cargo...")
    proc = subprocess.run(
        ["cargo", "build", "--release", "-p", "gateway-daemon"],
        cwd=str(REPO_ROOT),
        stdout=sys.stderr,
        stderr=sys.stderr,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"cargo build --release -p gateway-daemon failed with exit code {proc.returncode}")
    rel = target_dir / "release" / f"gateway-daemon{exe_suffix}"
    if not rel.exists():
        raise FileNotFoundError(f"expected built binary at {rel}")
    return rel


class SpawnedEnvironment:
    """Starts isolated mock upstreams and gateway-daemon on ephemeral ports and cleans up reliably."""

    def __init__(self):
        self.servers: list[tuple[str, int, ThreadingHTTPServer, object]] = []
        self.upstream_urls: dict[str, str] = {}
        self.gateway_url: str = ""
        self.direct_url: str = ""
        self.daemon_proc: subprocess.Popen | None = None
        self.tmpdir: tempfile.TemporaryDirectory | None = None

    def __enter__(self) -> "SpawnedEnvironment":
        mock_mod = load_mock_upstream_module()
        specs = [
            ("anthropic-primary", "anthropic"),
            ("anthropic-backup", "anthropic"),
            ("openai-primary", "openai"),
            ("gemini-primary", "gemini"),
        ]
        for cid, proto in specs:
            state = mock_mod.ChannelState(cid, proto)
            srv = ThreadingHTTPServer(("127.0.0.1", 0), mock_mod.make_handler(state))
            port = int(srv.server_port)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            self.servers.append((cid, port, srv, state))
            self.upstream_urls[cid] = f"http://127.0.0.1:{port}"

        self.direct_url = self.upstream_urls["anthropic-primary"]
        daemon_bin = locate_or_build_daemon()
        gw_port = find_free_port()
        self.gateway_url = f"http://127.0.0.1:{gw_port}"

        self.tmpdir = tempfile.TemporaryDirectory(prefix="loomgate_bench_")
        tmp_path = Path(self.tmpdir.name)
        cfg_path = tmp_path / "bench_gateway.toml"
        persist_path = tmp_path / "bench_persist.toml"
        db_path = tmp_path / "bench_trajectory.db"

        cfg_text = f"""[server]
bind_addr = "127.0.0.1:{gw_port}"
request_timeout_secs = 60

[routing]
default_mode = "lock"
sticky_ttl_secs = 1800
prefix_hash_turns = 4

[routing.stage_models]
title_generation = "gpt-4o-mini"

[error_governance]
l1_max_retries = 2
l1_base_backoff_ms = 200
l1_max_backoff_ms = 500
l2_cooldown_secs = 30
l3_quarantine_secs = 120

[middleware]
rpm_limit = 0
rate_limit_burst = 0
redact_secrets = false
redact_pii = false
memory_enabled = false

[[channels]]
id = "anthropic-primary"
protocol = "anthropic"
base_url = "{self.upstream_urls['anthropic-primary']}"
api_key = "sk-ant-bench-primary"
weight = 100
models = ["claude-sonnet-4-20250514", "claude-3-5-haiku-20241022"]

[[channels]]
id = "anthropic-backup"
protocol = "anthropic"
base_url = "{self.upstream_urls['anthropic-backup']}"
api_key = "sk-ant-bench-backup"
weight = 100
models = ["claude-sonnet-4-20250514", "claude-3-5-haiku-20241022"]

[[channels]]
id = "openai-primary"
protocol = "openai"
base_url = "{self.upstream_urls['openai-primary']}"
api_key = "sk-openai-bench-primary"
weight = 100
models = ["gpt-4o", "gpt-4o-mini", "o3-mini"]

[[channels]]
id = "openai-responses-primary"
protocol = "openai_responses"
base_url = "{self.upstream_urls['openai-primary']}"
api_key = "sk-openai-bench-responses"
weight = 100
models = ["gpt-5-codex", "o4-mini"]

[[channels]]
id = "gemini-primary"
protocol = "gemini"
base_url = "{self.upstream_urls['gemini-primary']}"
api_key = "AIza-bench-gemini-primary"
weight = 100
models = ["gemini-2.5-pro", "gemini-2.5-flash"]
"""
        cfg_path.write_text(cfg_text, encoding="utf-8")

        env = os.environ.copy()
        env["GATEWAY_BIND_ADDR"] = f"127.0.0.1:{gw_port}"
        env["GATEWAY_DB_PATH"] = str(db_path)
        env["GATEWAY_PERSIST_CONFIG"] = str(persist_path)

        self.daemon_proc = subprocess.Popen(
            [str(daemon_bin), str(cfg_path)],
            cwd=str(REPO_ROOT),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )

        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if self.daemon_proc.poll() is not None:
                err_out = ""
                if self.daemon_proc.stderr:
                    err_out = self.daemon_proc.stderr.read().decode("utf-8", errors="replace")
                raise RuntimeError(f"gateway-daemon exited early ({self.daemon_proc.returncode}): {err_out}")
            st, _, _ = http_json("GET", f"{self.gateway_url}/healthz", timeout=1.0)
            if st == 200:
                log(f"[spawn] isolated cluster ready: gateway={self.gateway_url} (pid={self.daemon_proc.pid}), direct={self.direct_url}")
                return self
            time.sleep(0.1)

        raise TimeoutError(f"gateway-daemon did not become healthy within 15s at {self.gateway_url}")

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.daemon_proc is not None:
            try:
                if self.daemon_proc.poll() is None:
                    self.daemon_proc.terminate()
                    try:
                        self.daemon_proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        self.daemon_proc.kill()
                        self.daemon_proc.wait(timeout=3)
            except Exception:
                pass
            if self.daemon_proc.stderr:
                try:
                    self.daemon_proc.stderr.close()
                except Exception:
                    pass
        for _, _, srv, _ in self.servers:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
        if self.tmpdir is not None:
            try:
                self.tmpdir.cleanup()
            except Exception:
                pass


def measure_rss_mb(pid: int | None) -> tuple[float | None, int | None, str]:
    """Cross-platform RSS memory reader in MB (Windows tasklist / Linux /proc / macOS ps)."""
    resolved_pid = pid
    if resolved_pid is None:
        if sys.platform.startswith("win"):
            try:
                out = subprocess.check_output(
                    ["tasklist", "/FI", "IMAGENAME eq gateway-daemon.exe", "/FO", "CSV", "/NH"],
                    text=True,
                    stderr=subprocess.DEVNULL,
                )
                rows = list(csv.reader(io.StringIO(out)))
                valid = [r for r in rows if len(r) >= 5 and "gateway-daemon" in r[0].lower()]
                if len(valid) == 1:
                    resolved_pid = int(valid[0][1])
            except Exception:
                pass
        else:
            try:
                out = subprocess.check_output(["pgrep", "-x", "gateway-daemon"], text=True, stderr=subprocess.DEVNULL).strip()
                pids = [int(x) for x in out.splitlines() if x.strip()]
                if len(pids) == 1:
                    resolved_pid = pids[0]
            except Exception:
                pass

    if resolved_pid is None:
        return None, None, "pid_not_provided_or_remote"

    if sys.platform.startswith("win"):
        try:
            out = subprocess.check_output(
                ["tasklist", "/FI", f"PID eq {resolved_pid}", "/FO", "CSV", "/NH"],
                text=True,
                stderr=subprocess.DEVNULL,
            )
            for row in csv.reader(io.StringIO(out)):
                if len(row) >= 5 and row[1].strip() == str(resolved_pid):
                    digits = re.sub(r"[^0-9]", "", row[4])
                    if digits:
                        kb = int(digits)
                        return round(kb / 1024.0, 2), resolved_pid, "windows_tasklist"
        except Exception as exc:
            return None, resolved_pid, f"tasklist_error: {exc}"
        return None, resolved_pid, "pid_not_found_in_tasklist"

    proc_status = Path(f"/proc/{resolved_pid}/status")
    if proc_status.exists():
        try:
            for line in proc_status.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("VmRSS:"):
                    m = re.search(r"(\d+)", line)
                    if m:
                        kb = int(m.group(1))
                        return round(kb / 1024.0, 2), resolved_pid, "linux_proc_vmrss"
        except Exception as exc:
            return None, resolved_pid, f"proc_status_error: {exc}"

    try:
        out = subprocess.check_output(
            ["ps", "-o", "rss=", "-p", str(resolved_pid)],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        if out:
            kb = int(out.splitlines()[0].strip())
            return round(kb / 1024.0, 2), resolved_pid, "posix_ps_rss"
    except Exception as exc:
        return None, resolved_pid, f"ps_error: {exc}"

    return None, resolved_pid, "rss_unavailable"


def reset_cluster(gateway_url: str, upstream_map: dict[str, str]) -> None:
    http_json("POST", f"{gateway_url}/__admin/reset", timeout=3.0)
    for url in upstream_map.values():
        http_json("POST", f"{url}/__admin/reset", timeout=3.0)


def discover_upstreams(gateway_url: str, direct_url: str, explicit_map: dict[str, str] | None) -> dict[str, str]:
    if explicit_map:
        return explicit_map
    discovered: dict[str, str] = {}
    st, _, body = http_json("GET", f"{gateway_url}/api/channels", timeout=3.0)
    if st == 200 and isinstance(body.get("channels"), list):
        for ch in body["channels"]:
            cid = ch.get("id")
            burl = ch.get("base_url")
            if cid and burl:
                st_adm, _, adm = http_json("GET", f"{burl.rstrip('/')}/__admin/stats", timeout=1.5)
                if st_adm == 200 and "channel_id" in adm:
                    discovered[cid] = burl.rstrip("/")
    if not discovered:
        st_d, _, adm_d = http_json("GET", f"{direct_url.rstrip('/')}/__admin/stats", timeout=1.5)
        if st_d == 200 and "channel_id" in adm_d:
            discovered[adm_d["channel_id"]] = direct_url.rstrip("/")
        for port, cid in [(18081, "anthropic-primary"), (18082, "anthropic-backup"), (18083, "openai-primary"), (18084, "gemini-primary")]:
            candidate = f"http://127.0.0.1:{port}"
            if candidate not in discovered.values():
                st_p, _, adm_p = http_json("GET", f"{candidate}/__admin/stats", timeout=1.0)
                if st_p == 200 and "channel_id" in adm_p:
                    discovered[adm_p.get("channel_id", cid)] = candidate
    return discovered


def run_latency_bench(
    base_url: str,
    iterations: int,
    model: str,
    api_key: str | None,
    session_id: str | None,
    allow_openai_fallback: bool = False,
) -> dict:
    warmup = min(5, max(1, iterations // 10))
    ant_path = "/v1/messages"
    ant_payload = json.dumps({
        "model": model,
        "max_tokens": 64,
        "stream": False,
        "messages": [{"role": "user", "content": "Ping latency probe. Reply briefly."}],
    }).encode("utf-8")
    ant_headers = auth_headers_for(
        "anthropic",
        api_key,
        {"X-Session-Id": session_id} if session_id else None,
    )

    client = KeepAliveClient(base_url, timeout=20.0)
    path = ant_path
    payload = ant_payload
    headers = ant_headers
    protocol_used = "anthropic"

    try:
        # Probe first request (and optionally fall back to OpenAI Chat format for third-party gateways)
        st, _, data = client.post_json(path, payload, headers)
        if allow_openai_fallback and st in (404, 405, 501):
            protocol_used = "openai"
            path = "/v1/chat/completions"
            payload = json.dumps({
                "model": model,
                "max_tokens": 64,
                "stream": False,
                "messages": [{"role": "user", "content": "Ping latency probe. Reply briefly."}],
            }).encode("utf-8")
            headers = auth_headers_for(
                "openai",
                api_key,
                {"X-Session-Id": session_id} if session_id else None,
            )
            st, _, data = client.post_json(path, payload, headers)

        if not (200 <= st < 300):
            return {
                "ok": False,
                "protocol": protocol_used,
                "error": f"HTTP {st}: {data.decode('utf-8', errors='replace')[:200]}",
                "summary": summarize_latencies([]),
            }

        for _ in range(max(0, warmup - 1)):
            client.post_json(path, payload, headers)

        samples: list[float] = []
        errors = 0
        for _ in range(iterations):
            t0 = time.perf_counter()
            st_i, _, _ = client.post_json(path, payload, headers)
            dt_ms = (time.perf_counter() - t0) * 1000.0
            if 200 <= st_i < 300:
                samples.append(dt_ms)
            else:
                errors += 1

        return {
            "ok": errors == 0 and len(samples) == iterations,
            "protocol": protocol_used,
            "warmup": warmup,
            "iterations": iterations,
            "errors": errors,
            "summary": summarize_latencies(samples),
        }
    except Exception as exc:
        return {
            "ok": False,
            "protocol": protocol_used,
            "error": str(exc),
            "summary": summarize_latencies([]),
        }
    finally:
        client.close()


def extract_anthropic_usage(body: dict) -> tuple[int, int]:
    usage = body.get("usage")
    if not isinstance(usage, dict):
        return 0, 0
    if "input_tokens" in usage or "cache_read_input_tokens" in usage:
        uncached = int(usage.get("input_tokens") or 0)
        cached = int(usage.get("cache_read_input_tokens") or 0)
        return uncached, cached
    # Fallback if a gateway returned OpenAI-style usage
    prompt_t = int(usage.get("prompt_tokens") or 0)
    cached_t = int(((usage.get("prompt_tokens_details") or {}).get("cached_tokens")) or 0)
    return max(0, prompt_t - cached_t), cached_t


def run_ab_cache_stickiness_arm(
    target_url: str,
    model: str,
    api_key: str | None,
    mode: str,
    turns: int = 10,
) -> dict:
    """
    Runs a 10-turn coding-agent conversation.
      - mode == 'unpinned': changes X-Session-Id every turn to emulate an unpinned/hash-drifting router.
      - mode == 'sticky': sends NO X-Session-Id so LoomGate's Turn-1 prefix fingerprint pins automatically.
      - mode == 'compare': sends NO X-Session-Id to measure a third-party gateway's native multi-turn stickiness.
    """
    run_tag = uuid.uuid4().hex[:8]
    messages: list[dict] = []
    pinned_channel: str | None = None
    channels_seen: list[str] = []
    sticky_hits = 0
    total_uncached = 0
    total_cached = 0
    errors = 0

    system_blocks = [
        {
            "type": "text",
            "text": "You are a strict coding agent auditing a Rust/TypeScript monorepo. Follow repository invariants.",
            "cache_control": {"type": "ephemeral"},
        }
    ]

    for turn in range(turns):
        messages.append({"role": "user", "content": f"Turn {turn}: inspect module and verify invariants."})
        payload = {
            "model": model,
            "max_tokens": 128,
            "stream": False,
            "system": system_blocks,
            "messages": messages,
        }
        extra_hdrs: dict[str, str] = {}
        if mode == "unpinned":
            extra_hdrs["X-Session-Id"] = f"unpinned-{run_tag}-t{turn}"

        st, hdrs, body = http_json(
            "POST",
            f"{target_url}/v1/messages",
            payload,
            headers=auth_headers_for("anthropic", api_key, extra_hdrs),
            timeout=20.0,
        )
        if not (200 <= st < 300):
            errors += 1
            messages.append({"role": "assistant", "content": f"Ack turn {turn}"})
            continue

        ch = get_header(hdrs, "X-Gateway-Channel-Id") or ""
        if ch:
            channels_seen.append(ch)
            if turn == 0:
                pinned_channel = ch
        if (get_header(hdrs, "X-Gateway-Sticky-Hit") or "").lower() == "true":
            sticky_hits += 1

        uncached, cached = extract_anthropic_usage(body)
        total_uncached += uncached
        total_cached += cached
        messages.append({"role": "assistant", "content": f"Ack turn {turn}"})

    total_input = total_uncached + total_cached
    cache_hit_ratio = (total_cached / total_input) if total_input > 0 else 0.0
    effective_cost_units = total_uncached + (CACHE_READ_COST_RATIO * total_cached)
    savings_pct = ((1.0 - (effective_cost_units / total_input)) * 100.0) if total_input > 0 else 0.0

    return {
        "mode": mode,
        "turns": turns,
        "errors": errors,
        "pinned_channel": pinned_channel,
        "distinct_channels": len(set(channels_seen)),
        "sticky_hits": sticky_hits,
        "sticky_hit_rate_followups": round(sticky_hits / max(1, turns - 1), 4),
        "uncached_input_tokens": total_uncached,
        "cache_read_tokens": total_cached,
        "total_input_tokens": total_input,
        "cache_hit_ratio": round(cache_hit_ratio, 4),
        "estimated_cost_savings_pct": round(savings_pct, 2),
    }


def fetch_upstream_last_request(upstream_map: dict[str, str], channel_id: str | None, fallback_cid: str) -> tuple[dict | None, str]:
    cid = channel_id if (channel_id and channel_id in upstream_map) else fallback_cid
    url = upstream_map.get(cid)
    if not url:
        return None, "black_box"
    st, _, stats = http_json("GET", f"{url}/__admin/stats", timeout=3.0)
    if st == 200 and isinstance(stats, dict):
        return stats, "upstream_inspected"
    return None, "black_box"


def probe_1_anthropic_cache_control(gateway_url: str, api_key: str | None, upstream_map: dict[str, str], model: str) -> dict:
    payload = {
        "model": model,
        "max_tokens": 128,
        "stream": False,
        "system": [
            {"type": "text", "text": "Coding agent system", "cache_control": {"type": "ephemeral"}}
        ],
        "tools": [
            {
                "name": "read_file",
                "description": "Read a file",
                "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
                "cache_control": {"type": "ephemeral"},
            }
        ],
        "messages": [
            {"role": "user", "content": [{"type": "text", "text": "Inspect Cargo.toml", "cache_control": {"type": "ephemeral"}}]}
        ],
    }
    st, hdrs, body = http_json(
        "POST",
        f"{gateway_url}/v1/messages",
        payload,
        headers=auth_headers_for("anthropic", api_key, {"X-Session-Id": f"probe-cc-{uuid.uuid4().hex[:6]}"}),
    )
    if not (200 <= st < 300):
        return {"probe": "anthropic_cache_control", "passed": False, "verification": "http_error", "detail": f"HTTP {st}: {body}"}

    ch = get_header(hdrs, "X-Gateway-Channel-Id")
    stats, mode = fetch_upstream_last_request(upstream_map, ch, "anthropic-primary")
    if stats and isinstance(stats.get("last_request"), dict):
        lr = stats["last_request"]
        sys_ok = (lr.get("system") or [{}])[0].get("cache_control") == {"type": "ephemeral"}
        tool_ok = (lr.get("tools") or [{}])[0].get("cache_control") == {"type": "ephemeral"}
        msg_ok = (((lr.get("messages") or [{}])[0].get("content") or [{}])[0]).get("cache_control") == {"type": "ephemeral"}
        passed = sys_ok and tool_ok and msg_ok
        return {
            "probe": "anthropic_cache_control",
            "passed": passed,
            "verification": mode,
            "detail": f"system={sys_ok}, tools={tool_ok}, messages={msg_ok}",
        }
    return {
        "probe": "anthropic_cache_control",
        "passed": body.get("type") == "message",
        "verification": "black_box",
        "detail": "HTTP 200 Anthropic response (upstream inspection unavailable)",
    }


def probe_2_anthropic_thinking_signature(gateway_url: str, api_key: str | None, upstream_map: dict[str, str], model: str) -> dict:
    sig_val = "sig_ant_opaque_probe_001"
    payload = {
        "model": model,
        "max_tokens": 256,
        "stream": False,
        "thinking": {"type": "enabled", "budget_tokens": 2048},
        "messages": [
            {"role": "user", "content": "Analyze bug"},
            {
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": "Checking AST invariants...", "signature": sig_val},
                    {"type": "text", "text": "Identified root cause."},
                ],
            },
            {"role": "user", "content": "Emit fix"},
        ],
    }
    st, hdrs, body = http_json(
        "POST",
        f"{gateway_url}/v1/messages",
        payload,
        headers=auth_headers_for("anthropic", api_key, {"X-Session-Id": f"probe-antsig-{uuid.uuid4().hex[:6]}"}),
    )
    if not (200 <= st < 300):
        return {"probe": "anthropic_thinking_signature", "passed": False, "verification": "http_error", "detail": f"HTTP {st}: {body}"}

    ch = get_header(hdrs, "X-Gateway-Channel-Id")
    stats, mode = fetch_upstream_last_request(upstream_map, ch, "anthropic-primary")
    if stats and isinstance(stats.get("last_request"), dict):
        lr = stats["last_request"]
        thinking_cfg_ok = lr.get("thinking") == {"type": "enabled", "budget_tokens": 2048}
        asst_blocks = (lr.get("messages") or [{}, {}])[1].get("content") or []
        block0 = asst_blocks[0] if asst_blocks else {}
        sig_ok = block0.get("type") == "thinking" and block0.get("signature") == sig_val
        return {
            "probe": "anthropic_thinking_signature",
            "passed": thinking_cfg_ok and sig_ok,
            "verification": mode,
            "detail": f"thinking_config={thinking_cfg_ok}, signature_preserved={sig_ok}",
        }
    return {
        "probe": "anthropic_thinking_signature",
        "passed": body.get("type") == "message",
        "verification": "black_box",
        "detail": "HTTP 200 Anthropic response (upstream inspection unavailable)",
    }


def probe_3_gemini_thought_signature(gateway_url: str, api_key: str | None, upstream_map: dict[str, str]) -> dict:
    sess_id = f"probe-gemsig-{uuid.uuid4().hex[:8]}"
    endpoint = f"{gateway_url}/v1beta/models/gemini-2.5-pro:generateContent"

    # Turn 1: get upstream thoughtSignature (and populate LoomGate sidecar SignatureCache)
    st1, _, b1 = http_json(
        "POST",
        endpoint,
        {
            "contents": [{"role": "user", "parts": [{"text": "Turn 1 Gemini reasoning"}]}],
            "generationConfig": {"thinkingConfig": {"includeThoughts": True, "thinkingBudget": 1024}},
        },
        headers=auth_headers_for("gemini", api_key, {"X-Session-Id": sess_id}),
    )
    if not (200 <= st1 < 300):
        return {"probe": "gemini_thought_signature", "passed": False, "verification": "http_error", "detail": f"Turn 1 HTTP {st1}: {b1}"}

    parts1 = (((b1.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
    turn1_sig = None
    for p in parts1:
        if isinstance(p, dict) and (p.get("thoughtSignature") or p.get("thought_signature")):
            turn1_sig = p.get("thoughtSignature") or p.get("thought_signature")
            break

    # Turn 2a: explicit thoughtSignature preservation
    explicit_sig = "sig_gem_explicit_probe"
    st2a, hdrs2a, _ = http_json(
        "POST",
        endpoint,
        {
            "contents": [
                {"role": "user", "parts": [{"text": "Turn 1 Gemini reasoning"}]},
                {"role": "model", "parts": [{"thought": True, "text": "Reasoning", "thoughtSignature": explicit_sig}, {"text": "Answer"}]},
                {"role": "user", "parts": [{"text": "Turn 2 explicit sig"}]},
            ]
        },
        headers=auth_headers_for("gemini", api_key, {"X-Session-Id": f"{sess_id}-explicit"}),
    )
    ch2a = get_header(hdrs2a, "X-Gateway-Channel-Id")
    stats2a, mode = fetch_upstream_last_request(upstream_map, ch2a, "gemini-primary")
    explicit_ok = False
    if stats2a and isinstance(stats2a.get("last_request"), dict):
        lr = stats2a["last_request"]
        p0 = (((lr.get("contents") or [{}, {}])[1]).get("parts") or [{}])[0]
        explicit_ok = p0.get("thoughtSignature") == explicit_sig

    # Turn 2b: stripped thoughtSignature -> sidecar SignatureCache restoration
    st2b, hdrs2b, _ = http_json(
        "POST",
        endpoint,
        {
            "contents": [
                {"role": "user", "parts": [{"text": "Turn 1 Gemini reasoning"}]},
                {"role": "model", "parts": [{"thought": True, "text": "Gemini internal reasoning"}, {"text": "Answer"}]},
                {"role": "user", "parts": [{"text": "Turn 2 stripped sig"}]},
            ]
        },
        headers=auth_headers_for("gemini", api_key, {"X-Session-Id": sess_id}),
    )
    ch2b = get_header(hdrs2b, "X-Gateway-Channel-Id")
    stats2b, _ = fetch_upstream_last_request(upstream_map, ch2b, "gemini-primary")
    restored_ok = False
    restored_val = None
    if stats2b and isinstance(stats2b.get("last_request"), dict):
        lr = stats2b["last_request"]
        p0 = (((lr.get("contents") or [{}, {}])[1]).get("parts") or [{}])[0]
        restored_val = p0.get("thoughtSignature")
        restored_ok = bool(turn1_sig and restored_val == turn1_sig)

    if mode == "upstream_inspected":
        return {
            "probe": "gemini_thought_signature",
            "passed": (200 <= st2a < 300) and (200 <= st2b < 300) and explicit_ok and restored_ok,
            "verification": mode,
            "detail": f"explicit_preserved={explicit_ok}, sidecar_restored={restored_ok} ({restored_val})",
        }
    return {
        "probe": "gemini_thought_signature",
        "passed": bool(turn1_sig) and (200 <= st2a < 300) and (200 <= st2b < 300),
        "verification": "black_box",
        "detail": f"turn1_sig_present={bool(turn1_sig)} (upstream inspection unavailable)",
    }


def probe_4_openai_strict_schema(gateway_url: str, api_key: str | None, upstream_map: dict[str, str]) -> dict:
    payload = {
        "model": "gpt-4o",
        "stream": False,
        "messages": [{"role": "user", "content": "Apply patch safely"}],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "apply_patch",
                    "description": "Apply structured patch",
                    "strict": True,
                    "parameters": {
                        "type": "object",
                        "properties": {"file": {"type": "string"}},
                        "required": ["file"],
                        "additionalProperties": False,
                    },
                },
            }
        ],
    }
    st, hdrs, body = http_json(
        "POST",
        f"{gateway_url}/v1/chat/completions",
        payload,
        headers=auth_headers_for("openai", api_key, {"X-Session-Id": f"probe-strict-{uuid.uuid4().hex[:6]}"}),
    )
    if not (200 <= st < 300):
        return {"probe": "openai_strict_tool_schema", "passed": False, "verification": "http_error", "detail": f"HTTP {st}: {body}"}

    ch = get_header(hdrs, "X-Gateway-Channel-Id")
    stats, mode = fetch_upstream_last_request(upstream_map, ch, "openai-primary")
    if stats and isinstance(stats.get("last_request"), dict):
        lr = stats["last_request"]
        fn = ((lr.get("tools") or [{}])[0]).get("function") or {}
        strict_ok = fn.get("strict") is True
        add_props_ok = (fn.get("parameters") or {}).get("additionalProperties") is False
        return {
            "probe": "openai_strict_tool_schema",
            "passed": strict_ok and add_props_ok,
            "verification": mode,
            "detail": f"strict={fn.get('strict')}, additionalProperties={add_props_ok}",
        }
    return {
        "probe": "openai_strict_tool_schema",
        "passed": body.get("object") == "chat.completion",
        "verification": "black_box",
        "detail": "HTTP 200 OpenAI response (upstream inspection unavailable)",
    }


def probe_5_reasoning_effort(gateway_url: str, api_key: str | None, upstream_map: dict[str, str]) -> dict:
    payload = {
        "model": "gpt-5-codex",
        "stream": False,
        "reasoning": {"effort": "high"},
        "input": "Plan module refactor",
    }
    st, hdrs, body = http_json(
        "POST",
        f"{gateway_url}/v1/responses",
        payload,
        headers=auth_headers_for("openai", api_key, {"X-Session-Id": f"probe-effort-{uuid.uuid4().hex[:6]}"}),
    )
    if not (200 <= st < 300):
        return {"probe": "reasoning_effort", "passed": False, "verification": "http_error", "detail": f"HTTP {st}: {body}"}

    ch = get_header(hdrs, "X-Gateway-Channel-Id")
    stats, mode = fetch_upstream_last_request(upstream_map, ch, "openai-primary")
    if stats and isinstance(stats.get("last_request"), dict):
        lr = stats["last_request"]
        effort_val = (lr.get("reasoning") or {}).get("effort")
        return {
            "probe": "reasoning_effort",
            "passed": effort_val == "high",
            "verification": mode,
            "detail": f"reasoning.effort={effort_val!r}",
        }
    return {
        "probe": "reasoning_effort",
        "passed": body.get("object") == "response",
        "verification": "black_box",
        "detail": "HTTP 200 Responses API response (upstream inspection unavailable)",
    }


def probe_6_midstream_abort(gateway_url: str, api_key: str | None, upstream_map: dict[str, str], model: str) -> dict:
    parsed = urllib.parse.urlparse(gateway_url)
    scheme = parsed.scheme or "http"
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if scheme == "https" else 80)
    base_path = parsed.path.rstrip("/")

    # Reset upstream stats if available so aborted_streams / completed_streams are isolated
    for url in upstream_map.values():
        http_json("POST", f"{url}/__admin/reset", timeout=2.0)

    conn = http.client.HTTPSConnection(host, port, timeout=10) if scheme == "https" else http.client.HTTPConnection(host, port, timeout=10)
    payload = json.dumps({
        "model": model,
        "max_tokens": 512,
        "stream": True,
        "mock_slow_chunks": 20,
        "messages": [{"role": "user", "content": "Stream slowly for mid-stream abort test."}],
    })
    hdrs = auth_headers_for("anthropic", api_key, {"X-Session-Id": f"probe-abort-{uuid.uuid4().hex[:6]}"})

    try:
        conn.request("POST", f"{base_path}/v1/messages", body=payload, headers=hdrs)
        resp = conn.getresponse()
        if resp.status != 200:
            return {"probe": "midstream_abort_propagation", "passed": False, "verification": "http_error", "detail": f"HTTP {resp.status}"}
        ch = resp.getheader("X-Gateway-Channel-Id")
        first_chunk = resp.read(96)
        if not first_chunk:
            return {"probe": "midstream_abort_propagation", "passed": False, "verification": "stream_empty", "detail": "no initial SSE bytes"}
        t_close = time.perf_counter()
        conn.close()
    except Exception as exc:
        try:
            conn.close()
        except Exception:
            pass
        return {"probe": "midstream_abort_propagation", "passed": False, "verification": "connect_error", "detail": str(exc)}

    target_cid = ch if (ch and ch in upstream_map) else "anthropic-primary"
    target_upstream = upstream_map.get(target_cid)
    if target_upstream:
        deadline = time.monotonic() + 1.0
        last_stats = None
        while time.monotonic() < deadline:
            st, _, stats = http_json("GET", f"{target_upstream}/__admin/stats", timeout=1.0)
            if st == 200 and isinstance(stats, dict):
                last_stats = stats
                if stats.get("aborted_streams", 0) >= 1:
                    elapsed_ms = round((time.perf_counter() - t_close) * 1000.0, 1)
                    completed = stats.get("completed_streams", 0)
                    passed = elapsed_ms < 1000.0 and completed == 0
                    return {
                        "probe": "midstream_abort_propagation",
                        "passed": passed,
                        "verification": "upstream_inspected",
                        "abort_latency_ms": elapsed_ms,
                        "detail": f"channel={target_cid}, aborted={stats.get('aborted_streams')}, completed={completed}, elapsed_ms={elapsed_ms} (<1000ms)",
                    }
            time.sleep(0.05)
        return {
            "probe": "midstream_abort_propagation",
            "passed": False,
            "verification": "upstream_inspected",
            "detail": f"upstream did not observe stream abort within 1000ms: {last_stats}",
        }

    return {
        "probe": "midstream_abort_propagation",
        "passed": False,
        "verification": "black_box",
        "detail": "client TCP socket closed, but upstream /__admin/stats unavailable to confirm server-side abort within <1s",
    }


def run_probe_suite(gateway_url: str, api_key: str | None, upstream_map: dict[str, str], model: str) -> list[dict]:
    reset_cluster(gateway_url, upstream_map)
    probes = [
        probe_1_anthropic_cache_control(gateway_url, api_key, upstream_map, model),
        probe_2_anthropic_thinking_signature(gateway_url, api_key, upstream_map, model),
        probe_3_gemini_thought_signature(gateway_url, api_key, upstream_map),
        probe_4_openai_strict_schema(gateway_url, api_key, upstream_map),
        probe_5_reasoning_effort(gateway_url, api_key, upstream_map),
        probe_6_midstream_abort(gateway_url, api_key, upstream_map, model),
    ]
    return probes


def render_human_report(report: dict) -> str:
    lines: list[str] = []
    meta = report["meta"]
    lines.append("=" * 78)
    lines.append(f"LoomGate Benchmark & Protocol Fidelity Matrix ({meta['platform']})")
    lines.append(f"Gateway: {meta['gateway_url']} | Direct: {meta['direct_url']} | Iterations: {meta['iterations']}")
    if meta.get("compare_url"):
        lines.append(f"Compare Gateway: {meta['compare_url']}")
    lines.append("=" * 78)

    lat = report["latency"]
    d = lat["direct"]["summary"]
    g = lat["loomgate"]["summary"]
    ov = lat["loomgate_overhead_ms"]
    lines.append("")
    lines.append("[1] Direct vs LoomGate Latency (ms)")
    lines.append(f"  Direct Upstream : p50={d['p50_ms']:.3f}  p95={d['p95_ms']:.3f}  p99={d['p99_ms']:.3f}  (errors={lat['direct'].get('errors', 0)})")
    lines.append(f"  LoomGate Proxy  : p50={g['p50_ms']:.3f}  p95={g['p95_ms']:.3f}  p99={g['p99_ms']:.3f}  (errors={lat['loomgate'].get('errors', 0)})")
    lines.append(f"  Added Overhead  : p50={ov['p50_ms']:+.3f}  p95={ov['p95_ms']:+.3f}  p99={ov['p99_ms']:+.3f}")
    if "compare" in lat:
        c = lat["compare"]["summary"]
        lines.append(f"  Compare Gateway : p50={c['p50_ms']:.3f}  p95={c['p95_ms']:.3f}  p99={c['p99_ms']:.3f}  (ok={lat['compare']['ok']}, proto={lat['compare']['protocol']})")

    mem = report["memory"]
    rss_str = f"{mem['rss_mb']:.2f} MB (pid={mem['pid']}, via={mem['method']})" if mem["rss_mb"] is not None else f"N/A ({mem['method']})"
    lines.append("")
    lines.append(f"[2] gateway-daemon RSS Memory: {rss_str}")

    ab = report["kv_cache_ab"]
    arm_a = ab["unpinned_baseline"]
    arm_b = ab["loomgate_sticky"]
    lines.append("")
    lines.append("[3] 10-Turn A/B KV-Cache Stickiness (Anthropic Prompt Caching)")
    lines.append(
        f"  Unpinned Baseline : sticky_hits={arm_a['sticky_hits']}/9 | cache_hit_ratio={arm_a['cache_hit_ratio']*100:.1f}% | "
        f"cache_read={arm_a['cache_read_tokens']} | est_savings={arm_a['estimated_cost_savings_pct']:.1f}%"
    )
    lines.append(
        f"  LoomGate Sticky   : sticky_hits={arm_b['sticky_hits']}/9 | cache_hit_ratio={arm_b['cache_hit_ratio']*100:.1f}% | "
        f"cache_read={arm_b['cache_read_tokens']} | est_savings={arm_b['estimated_cost_savings_pct']:.1f}% (pinned={arm_b['pinned_channel']})"
    )
    if "compare" in ab:
        ac = ab["compare"]
        lines.append(
            f"  Compare Gateway   : cache_hit_ratio={ac['cache_hit_ratio']*100:.1f}% | "
            f"cache_read={ac['cache_read_tokens']} | est_savings={ac['estimated_cost_savings_pct']:.1f}%"
        )

    lines.append("")
    lines.append("[4] 6 Standardized Coding-Agent Protocol Fidelity Probes")
    for p in report["fidelity_probes"]["loomgate"]:
        badge = "PASS" if p["passed"] else "FAIL"
        lines.append(f"  [{badge}] {p['probe']} ({p['verification']}): {p['detail']}")
    if "compare" in report["fidelity_probes"]:
        lines.append("")
        lines.append("  -- Compare Gateway Probes --")
        for p in report["fidelity_probes"]["compare"]:
            badge = "PASS" if p["passed"] else "FAIL"
            lines.append(f"  [{badge}] {p['probe']} ({p['verification']}): {p['detail']}")

    return chr(10).join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="LoomGate Benchmark & Protocol Fidelity Audit Matrix")
    parser.add_argument("--gateway-url", default="http://127.0.0.1:8787", help="LoomGate base URL")
    parser.add_argument("--direct-url", default="http://127.0.0.1:18081", help="Direct upstream base URL")
    parser.add_argument("--compare-url", default=None, help="Optional third-party gateway URL (e.g. LiteLLM / New API)")
    parser.add_argument("--api-key", default=os.environ.get("LOOMGATE_TOKEN", ""), help="Optional API key for gateway")
    parser.add_argument("--compare-api-key", default=os.environ.get("COMPARE_API_KEY", ""), help="Optional API key for compare gateway")
    parser.add_argument("--gateway-pid", type=int, default=None, help="Optional PID of running gateway-daemon for RSS measurement")
    parser.add_argument("--model", default="claude-sonnet-4-20250514", help="Primary Anthropic model id for benchmarks")
    parser.add_argument("--iterations", type=int, default=100, help="Latency benchmark iterations (default: 100)")
    parser.add_argument("--spawn", action="store_true", help="Spawn isolated mock upstreams + gateway-daemon and tear down cleanly")
    parser.add_argument("--json", action="store_true", help="Print JSON report to stdout")
    args = parser.parse_args()

    def run_all(gateway_url: str, direct_url: str, upstream_map: dict[str, str], daemon_pid: int | None) -> dict:
        gateway_url = gateway_url.rstrip("/")
        direct_url = direct_url.rstrip("/")

        reset_cluster(gateway_url, upstream_map)
        direct_lat = run_latency_bench(direct_url, args.iterations, args.model, args.api_key or None, session_id=None)
        gw_lat = run_latency_bench(gateway_url, args.iterations, args.model, args.api_key or None, session_id="bench-latency")

        d_sum = direct_lat["summary"]
        g_sum = gw_lat["summary"]
        overhead = {
            "p50_ms": round(g_sum["p50_ms"] - d_sum["p50_ms"], 3),
            "p95_ms": round(g_sum["p95_ms"] - d_sum["p95_ms"], 3),
            "p99_ms": round(g_sum["p99_ms"] - d_sum["p99_ms"], 3),
        }

        lat_block: dict = {
            "direct": direct_lat,
            "loomgate": gw_lat,
            "loomgate_overhead_ms": overhead,
        }
        if args.compare_url:
            comp_key = (args.compare_api_key or args.api_key) or None
            lat_block["compare"] = run_latency_bench(
                args.compare_url.rstrip("/"),
                args.iterations,
                args.model,
                comp_key,
                session_id="bench-compare",
                allow_openai_fallback=True,
            )

        rss_mb, resolved_pid, rss_method = measure_rss_mb(daemon_pid)

        reset_cluster(gateway_url, upstream_map)
        arm_a = run_ab_cache_stickiness_arm(gateway_url, args.model, args.api_key or None, mode="unpinned", turns=10)
        reset_cluster(gateway_url, upstream_map)
        arm_b = run_ab_cache_stickiness_arm(gateway_url, args.model, args.api_key or None, mode="sticky", turns=10)

        ab_block: dict = {
            "pricing_assumption": f"Anthropic prompt cache read = {CACHE_READ_COST_RATIO}x uncached input token cost",
            "unpinned_baseline": arm_a,
            "loomgate_sticky": arm_b,
        }
        if args.compare_url:
            comp_key = (args.compare_api_key or args.api_key) or None
            ab_block["compare"] = run_ab_cache_stickiness_arm(
                args.compare_url.rstrip("/"),
                args.model,
                comp_key,
                mode="compare",
                turns=10,
            )

        lg_probes = run_probe_suite(gateway_url, args.api_key or None, upstream_map, args.model)
        probes_block: dict = {"loomgate": lg_probes}
        if args.compare_url:
            comp_key = (args.compare_api_key or args.api_key) or None
            probes_block["compare"] = run_probe_suite(args.compare_url.rstrip("/"), comp_key, upstream_map, args.model)

        return {
            "meta": {
                "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "platform": f"{platform.system()} {platform.release()} ({platform.machine()})",
                "python_version": platform.python_version(),
                "spawned": args.spawn,
                "gateway_url": gateway_url,
                "direct_url": direct_url,
                "compare_url": args.compare_url.rstrip("/") if args.compare_url else None,
                "iterations": args.iterations,
                "model": args.model,
            },
            "latency": lat_block,
            "memory": {
                "pid": resolved_pid,
                "rss_mb": rss_mb,
                "method": rss_method,
            },
            "kv_cache_ab": ab_block,
            "fidelity_probes": probes_block,
        }

    if args.spawn:
        with SpawnedEnvironment() as env:
            pid = env.daemon_proc.pid if env.daemon_proc else None
            report = run_all(env.gateway_url, env.direct_url, env.upstream_urls, pid)
    else:
        upstream_map = discover_upstreams(args.gateway_url.rstrip("/"), args.direct_url.rstrip("/"), None)
        report = run_all(args.gateway_url, args.direct_url, upstream_map, args.gateway_pid)

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(render_human_report(report))

    all_lg_passed = all(p.get("passed", False) for p in report["fidelity_probes"]["loomgate"])
    lat_ok = report["latency"]["direct"]["ok"] and report["latency"]["loomgate"]["ok"]
    return 0 if (all_lg_passed and lat_ok) else 1


if __name__ == "__main__":
    raise SystemExit(main())

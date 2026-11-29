#!/usr/bin/env python3
"""
LoomGate Standalone Concurrent Load & Sticky-Routing Stress Test.

Dispatches 60 concurrent multi-turn sticky & cross-protocol requests against
the local LoomGate edge daemon (default http://127.0.0.1:8787), reports
throughput (req/s), p50/p95 latency, error count (0 required), sticky hit rate,
and verifies GET /metrics reflects the completed requests.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request


DEFAULT_GATEWAY = os.environ.get("LOOMGATE_URL", "http://127.0.0.1:8787").rstrip("/")
DEFAULT_TOKEN = os.environ.get("LOOMGATE_TOKEN", "")


def build_headers(session_id: str, token: str) -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "X-Session-Id": session_id,
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def get_header(headers: dict[str, str], name: str) -> str | None:
    target = name.lower()
    for k, v in headers.items():
        if k.lower() == target:
            return v
    return None


def fetch_metrics(gateway: str, token: str) -> tuple[int, dict[str, float]]:
    req = urllib.request.Request(f"{gateway}/metrics", method="GET")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=15) as resp:
        text = resp.read().decode("utf-8", errors="replace")
        parsed: dict[str, float] = {}
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            m = re.match(r"^([a-zA-Z_:][a-zA-Z0-9_:]*(?:\{[^}]*\})?)\s+([0-9eE.+-]+)$", line)
            if m:
                try:
                    parsed[m.group(1)] = float(m.group(2))
                except ValueError:
                    pass
        return resp.status, parsed


def make_payload(protocol: str, session_id: str, turn: int) -> tuple[str, dict]:
    prompt = f"[stress:{session_id}:turn={turn}] Summarize LoomGate canonical IR routing."
    if protocol == "anthropic":
        return "/v1/messages", {
            "model": "claude-sonnet-4-20250514",
            "max_tokens": 128,
            "stream": False,
            "system": [
                {
                    "type": "text",
                    "text": "You are a concise LoomGate stress test assistant.",
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            "messages": [{"role": "user", "content": prompt}],
        }
    if protocol == "openai":
        return "/v1/chat/completions", {
            "model": "gpt-4o",
            "stream": False,
            "messages": [
                {"role": "system", "content": "You are a concise LoomGate stress test assistant."},
                {"role": "user", "content": prompt},
            ],
        }
    if protocol == "responses":
        return "/v1/responses", {
            "model": "gpt-5-codex",
            "stream": False,
            "instructions": "You are a concise LoomGate stress test assistant.",
            "input": prompt,
        }
    return "/v1beta/models/gemini-2.5-pro:generateContent", {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
    }


def send_one(gateway: str, token: str, session_id: str, protocol: str, turn: int) -> dict:
    path, payload = make_payload(protocol, session_id, turn)
    raw = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(f"{gateway}{path}", data=raw, method="POST")
    for k, v in build_headers(session_id, token).items():
        req.add_header(k, v)

    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            _ = resp.read()
            latency_ms = (time.perf_counter() - t0) * 1000.0
            hdrs = dict(resp.headers)
            sticky_hdr = (get_header(hdrs, "X-Gateway-Sticky-Hit") or "").lower() == "true"
            channel_id = get_header(hdrs, "X-Gateway-Channel-Id") or ""
            return {
                "ok": 200 <= resp.status < 300,
                "status": resp.status,
                "latency_ms": latency_ms,
                "sticky_hit": sticky_hdr,
                "channel_id": channel_id,
                "protocol": protocol,
                "turn": turn,
                "error": None,
            }
    except urllib.error.HTTPError as e:
        latency_ms = (time.perf_counter() - t0) * 1000.0
        body = e.read().decode("utf-8", errors="replace")
        return {
            "ok": False,
            "status": e.code,
            "latency_ms": latency_ms,
            "sticky_hit": False,
            "channel_id": "",
            "protocol": protocol,
            "turn": turn,
            "error": f"HTTP {e.code}: {body[:200]}",
        }
    except Exception as exc:
        latency_ms = (time.perf_counter() - t0) * 1000.0
        return {
            "ok": False,
            "status": 0,
            "latency_ms": latency_ms,
            "sticky_hit": False,
            "channel_id": "",
            "protocol": protocol,
            "turn": turn,
            "error": str(exc),
        }


def percentile(sorted_values: list[float], p: float) -> float:
    if not sorted_values:
        return 0.0
    idx = min(len(sorted_values) - 1, max(0, int((len(sorted_values) * p + 0.999999)) - 1))
    return sorted_values[idx]


def run_stress(gateway: str, token: str, total_requests: int, turns_per_session: int, concurrency: int) -> int:
    if total_requests < turns_per_session or total_requests % turns_per_session != 0:
        raise ValueError("total_requests must be a positive multiple of turns_per_session")

    num_sessions = total_requests // turns_per_session
    protocols = ["anthropic", "openai", "responses", "gemini"]
    run_id = int(time.time())

    st_before, metrics_before = fetch_metrics(gateway, token)
    if st_before != 200:
        raise RuntimeError(f"GET /metrics before stress failed with {st_before}")
    req_before = int(metrics_before.get("loomgate_requests_total", 0))
    comp_before = int(metrics_before.get("loomgate_requests_completed_total", 0))

    sessions = [
        {
            "session_id": f"stress-{run_id}-{i}",
            "primary_protocol": protocols[i % len(protocols)],
        }
        for i in range(num_sessions)
    ]

    results: list[dict] = []
    wall_t0 = time.perf_counter()

    # Wave 0: seed sticky affinity concurrently across all sessions
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        wave0_futures = [
            pool.submit(send_one, gateway, token, s["session_id"], s["primary_protocol"], 0)
            for s in sessions
        ]
        for fut in as_completed(wave0_futures):
            results.append(fut.result())

    # Follow-up waves: concurrent multi-turn sticky & cross-protocol traffic
    followup_tasks = []
    for turn in range(1, turns_per_session):
        for s in sessions:
            followup_tasks.append((s["session_id"], s["primary_protocol"], turn))

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        followup_futures = [
            pool.submit(send_one, gateway, token, sid, proto, turn)
            for sid, proto, turn in followup_tasks
        ]
        for fut in as_completed(followup_futures):
            results.append(fut.result())

    wall_elapsed_s = max(1e-6, time.perf_counter() - wall_t0)

    errors = [r for r in results if not r["ok"]]
    latencies = sorted(r["latency_ms"] for r in results)
    p50_ms = percentile(latencies, 0.50)
    p95_ms = percentile(latencies, 0.95)
    throughput = len(results) / wall_elapsed_s

    followup_results = [r for r in results if r["turn"] > 0]
    sticky_hits = sum(1 for r in followup_results if r["sticky_hit"])
    sticky_rate = (sticky_hits / len(followup_results) * 100.0) if followup_results else 0.0

    # Brief pause so async SQLite/trajectory writes flush before /metrics check
    time.sleep(0.25)
    st_after, metrics_after = fetch_metrics(gateway, token)
    if st_after != 200:
        raise RuntimeError(f"GET /metrics after stress failed with {st_after}")
    req_after = int(metrics_after.get("loomgate_requests_total", 0))
    comp_after = int(metrics_after.get("loomgate_requests_completed_total", 0))
    req_delta = req_after - req_before
    comp_delta = comp_after - comp_before

    summary = {
        "gateway": gateway,
        "total_requests": len(results),
        "concurrency": concurrency,
        "sessions": num_sessions,
        "turns_per_session": turns_per_session,
        "succeeded": len(results) - len(errors),
        "error_count": len(errors),
        "elapsed_s": round(wall_elapsed_s, 3),
        "throughput_rps": round(throughput, 2),
        "latency_p50_ms": round(p50_ms, 2),
        "latency_p95_ms": round(p95_ms, 2),
        "sticky_hits": sticky_hits,
        "sticky_eligible": len(followup_results),
        "sticky_hit_rate_pct": round(sticky_rate, 2),
        "metrics_requests_total_before": req_before,
        "metrics_requests_total_after": req_after,
        "metrics_requests_delta": req_delta,
        "metrics_completed_delta": comp_delta,
    }
    print(json.dumps(summary, indent=2))

    if errors:
        print(f"Stress test failed with {len(errors)} errors. Sample: {errors[:3]}", file=sys.stderr)
        return 1
    if comp_delta < len(results) and req_delta < len(results):
        print(
            f"Warning/Failure: /metrics delta ({req_delta} total, {comp_delta} completed) < {len(results)}",
            file=sys.stderr,
        )
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="LoomGate concurrent multi-turn & cross-protocol load stress test")
    parser.add_argument("--gateway", default=DEFAULT_GATEWAY, help="LoomGate base URL (default: http://127.0.0.1:8787)")
    parser.add_argument("--requests", type=int, default=60, help="Total requests to dispatch (default: 60)")
    parser.add_argument("--turns", type=int, default=3, help="Turns per sticky session (default: 3)")
    parser.add_argument("--concurrency", type=int, default=12, help="ThreadPoolExecutor concurrency (default: 12)")
    args = parser.parse_args()
    return run_stress(args.gateway.rstrip("/"), DEFAULT_TOKEN, args.requests, args.turns, args.concurrency)


if __name__ == "__main__":
    sys.exit(main())

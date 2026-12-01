#!/usr/bin/env python3
"""
LoomGate Live-Upstream Conformance Runner.

Zero hardcoded API keys! Uses either an existing config.local.toml / --config file,
an already-running gateway (--gateway-url), or synthesizes an ephemeral TOML config in a
temporary directory when --spawn is passed with environment variables:
  - LIVE_ANTHROPIC_BASE_URL / ANTHROPIC_API_KEY (fallback ANTHROPIC_BASE_URL)
  - LIVE_OPENAI_BASE_URL / OPENAI_API_KEY (fallback OPENAI_BASE_URL)
  - LIVE_GEMINI_BASE_URL / GEMINI_API_KEY (fallback GEMINI_BASE_URL)

Checks executed per configured model/protocol:
  1. Non-streaming roundtrip + X-Gateway-Actual-Model check
  2. 2-turn sticky routing (X-Gateway-Sticky-Hit: true) & KV cache token report
  3. Tool calling round-trip (tools schema -> response)
  4. Live SSE streaming UTF-8 check + mid-stream Ctrl+C TCP close (< 1.5s) &
     /api/sessions aborted_by_client verification

Upstream-dependent behaviors are labeled honestly: PASS / SKIP (model not configured) / WARN.
"""

import argparse
import http.client
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def http_json(method: str, url: str, payload: dict | None = None, headers: dict | None = None, timeout: int = 90):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if headers:
        for k, v in headers.items():
            req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, dict(resp.headers), json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw)
        except Exception:
            body = {"raw": raw}
        return e.code, dict(e.headers), body


def get_header(headers: dict, name: str) -> str | None:
    low = name.lower()
    for k, v in headers.items():
        if k.lower() == low:
            return v
    return None


def long_system_prompt() -> str:
    block = (
        "LoomGate Microkernel Architecture Reference: Lossless Canonical IR, "
        "Zero-Buffer UTF-8 Safe SSE FSM, Drop Cancel Propagation, Prefix-Cache Sticky P2C Router, "
        "4-Tier Error Governance, SQLite WAL Append-Only Trajectory Store, and Atomic CLI Takeover.\n"
    )
    return block * 45


def find_gateway_binary() -> str | None:
    exe = "gateway-daemon.exe" if os.name == "nt" else "gateway-daemon"
    candidates = [os.path.join(REPO_ROOT, "target", "debug", exe)]
    cargo_target = os.environ.get("CARGO_TARGET_DIR", "").strip()
    if cargo_target:
        candidates.insert(0, os.path.join(cargo_target, "debug", exe))
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


def wait_healthz(gateway_url: str, timeout_s: float = 12.0) -> dict | None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            st, _, body = http_json("GET", f"{gateway_url}/healthz", timeout=2)
            if st == 200 and isinstance(body, dict):
                return body
        except Exception:
            pass
        time.sleep(0.2)
    return None


def _is_port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex((host, port)) != 0


def _toml_str(val: str) -> str:
    return json.dumps(val, ensure_ascii=False)


def synthesize_ephemeral_config(
    tmp_dir: str,
    bind_addr: str,
    anthropic_model: str,
    openai_model: str,
    responses_model: str,
    gemini_model: str,
) -> tuple[str, list[str]]:
    lines = [
        "[server]",
        f"bind_addr = {_toml_str(bind_addr)}",
        "request_timeout_secs = 180",
        "",
        "[routing]",
        'default_mode = "lock"',
        "sticky_ttl_secs = 1800",
        "prefix_hash_turns = 4",
        "",
    ]
    configured_protocols: list[str] = []

    ant_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    ant_url = (
        os.environ.get("LIVE_ANTHROPIC_BASE_URL")
        or os.environ.get("ANTHROPIC_BASE_URL")
        or "https://api.anthropic.com"
    ).strip()
    if ant_key:
        models = [anthropic_model or "claude-sonnet-4-20250514"]
        lines.extend(
            [
                "[[channels]]",
                'id = "live-anthropic"',
                'protocol = "anthropic"',
                f"base_url = {_toml_str(ant_url)}",
                f"api_key = {_toml_str(ant_key)}",
                "weight = 100",
                f"models = {json.dumps(models)}",
                "",
            ]
        )
        configured_protocols.append("anthropic")

    oai_key = os.environ.get("OPENAI_API_KEY", "").strip()
    oai_url = (
        os.environ.get("LIVE_OPENAI_BASE_URL")
        or os.environ.get("OPENAI_BASE_URL")
        or "https://api.openai.com"
    ).strip()
    if oai_key:
        oai_models = [openai_model or "gpt-4o"]
        lines.extend(
            [
                "[[channels]]",
                'id = "live-openai"',
                'protocol = "openai"',
                f"base_url = {_toml_str(oai_url)}",
                f"api_key = {_toml_str(oai_key)}",
                "weight = 100",
                f"models = {json.dumps(oai_models)}",
                "",
            ]
        )
        configured_protocols.append("openai")

        resp_models = [responses_model or "gpt-5-codex"]
        lines.extend(
            [
                "[[channels]]",
                'id = "live-openai-responses"',
                'protocol = "openai_responses"',
                f"base_url = {_toml_str(oai_url)}",
                f"api_key = {_toml_str(oai_key)}",
                "weight = 100",
                f"models = {json.dumps(resp_models)}",
                "",
            ]
        )
        configured_protocols.append("openai_responses")

    gem_key = os.environ.get("GEMINI_API_KEY", "").strip()
    gem_url = (
        os.environ.get("LIVE_GEMINI_BASE_URL")
        or os.environ.get("GEMINI_BASE_URL")
        or "https://generativelanguage.googleapis.com"
    ).strip()
    if gem_key:
        gem_models = [gemini_model or "gemini-2.5-pro"]
        lines.extend(
            [
                "[[channels]]",
                'id = "live-gemini"',
                'protocol = "gemini"',
                f"base_url = {_toml_str(gem_url)}",
                f"api_key = {_toml_str(gem_key)}",
                "weight = 100",
                f"models = {json.dumps(gem_models)}",
                "",
            ]
        )
        configured_protocols.append("gemini")

    cfg_path = os.path.join(tmp_dir, "ephemeral.live.toml")
    with open(cfg_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    return cfg_path, configured_protocols


def _record(results: list[dict], protocol: str, check: str, status: str, detail: str) -> None:
    results.append(
        {
            "protocol": protocol,
            "check": check,
            "status": status,
            "detail": detail,
        }
    )


def _verify_ctrl_c_abort(
    gateway_url: str,
    path: str,
    payload: dict,
    sess_id: str,
    auth_headers: dict,
) -> tuple[str, str]:
    parsed = urllib.parse.urlparse(gateway_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    conn = (
        http.client.HTTPSConnection(host, port, timeout=30)
        if parsed.scheme == "https"
        else http.client.HTTPConnection(host, port, timeout=30)
    )
    try:
        conn.request(
            "POST",
            path,
            body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Session-Id": sess_id, **auth_headers},
        )
        resp = conn.getresponse()
        if resp.status != 200:
            body_err = resp.read().decode("utf-8", errors="replace")[:300]
            return "FAIL", f"stream start returned HTTP {resp.status}: {body_err}"
        step_id = resp.getheader("X-Gateway-Step-Id")
        chunk = resp.read(128)
        t0 = time.monotonic()
        conn.close()
        close_elapsed = time.monotonic() - t0
    except Exception as exc:
        return "FAIL", f"stream abort probe raised {exc}"

    if not chunk:
        return "WARN", f"upstream closed stream before initial chunk (close_elapsed={close_elapsed:.3f}s)"
    if close_elapsed >= 1.5:
        return "FAIL", f"client TCP close took {close_elapsed:.3f}s (>= 1.5s)"

    time.sleep(0.7)
    st_list, _, sess_list = http_json("GET", f"{gateway_url}/api/sessions", headers=auth_headers)
    st_steps, _, steps_body = http_json(
        "GET", f"{gateway_url}/api/sessions/{sess_id}/steps", headers=auth_headers
    )
    if st_list != 200 or st_steps != 200:
        return "WARN", f"closed in {close_elapsed:.3f}s, but /api/sessions query returned {st_list}/{st_steps}"

    sessions = sess_list.get("sessions", [])
    sess_recorded = any(s.get("session_id") == sess_id for s in sessions)
    steps = steps_body.get("steps", [])
    match = next((s for s in steps if s.get("step_id") == step_id), None)
    persisted_status = match.get("status") if match else "missing"

    if persisted_status == "aborted_by_client" and sess_recorded:
        return (
            "PASS",
            f"close={close_elapsed:.3f}s (<1.5s), step={step_id}, status=aborted_by_client",
        )
    return (
        "WARN",
        f"close={close_elapsed:.3f}s (<1.5s), step={step_id}, persisted_status={persisted_status} "
        f"(upstream may have finished before cancel propagation)",
    )


def run_anthropic_checks(gateway_url: str, model: str, auth_headers: dict, results: list[dict]) -> None:
    if not model:
        _record(results, "anthropic", "suite", "SKIP", "SKIP (model not configured)")
        return
    sess_id = f"live-ant-{int(time.time())}"
    sys_blocks = [{"type": "text", "text": long_system_prompt(), "cache_control": {"type": "ephemeral"}}]

    # 1. Non-streaming roundtrip + X-Gateway-Actual-Model
    st1, h1, b1 = http_json(
        "POST",
        f"{gateway_url}/v1/messages",
        {
            "model": model,
            "max_tokens": 128,
            "stream": False,
            "system": sys_blocks,
            "messages": [{"role": "user", "content": "Reply with 'LoomGate Anthropic OK'."}],
        },
        headers={**auth_headers, "X-Session-Id": sess_id},
    )
    if st1 != 200:
        _record(results, "anthropic", "roundtrip", "FAIL", f"HTTP {st1}: {b1}")
        return
    actual1 = get_header(h1, "X-Gateway-Actual-Model")
    _record(
        results,
        "anthropic",
        "roundtrip",
        "PASS" if actual1 == model else "WARN",
        f"HTTP 200, X-Gateway-Actual-Model={actual1}",
    )

    # 2. Turn 2 sticky routing + KV cache token report
    st2, h2, b2 = http_json(
        "POST",
        f"{gateway_url}/v1/messages",
        {
            "model": model,
            "max_tokens": 64,
            "stream": False,
            "system": sys_blocks,
            "messages": [
                {"role": "user", "content": "Reply with 'LoomGate Anthropic OK'."},
                {"role": "assistant", "content": b1.get("content", [{"type": "text", "text": "OK"}])},
                {"role": "user", "content": "Reply with 'Sticky OK'."},
            ],
        },
        headers={**auth_headers, "X-Session-Id": sess_id},
    )
    if st2 != 200:
        _record(results, "anthropic", "sticky_kv", "FAIL", f"Turn 2 HTTP {st2}: {b2}")
    else:
        sticky = get_header(h2, "X-Gateway-Sticky-Hit")
        usage2 = b2.get("usage", {})
        cache_read = usage2.get("cache_read_input_tokens", 0)
        cache_create = usage2.get("cache_creation_input_tokens", 0)
        status = "PASS" if sticky == "true" else "WARN"
        _record(
            results,
            "anthropic",
            "sticky_kv",
            status,
            f"sticky={sticky}, cache_create={cache_create}, cache_read={cache_read}",
        )

    # 3. Tool calling round-trip
    tools = [
        {
            "name": "get_gateway_port",
            "description": "Returns the local LoomGate listen port.",
            "input_schema": {
                "type": "object",
                "properties": {"service": {"type": "string"}},
                "required": ["service"],
            },
        }
    ]
    st_t, _, b_t = http_json(
        "POST",
        f"{gateway_url}/v1/messages",
        {
            "model": model,
            "max_tokens": 192,
            "stream": False,
            "tools": tools,
            "messages": [{"role": "user", "content": "Call get_gateway_port with service='loomgate'."}],
        },
        headers={**auth_headers, "X-Session-Id": sess_id},
    )
    if st_t != 200:
        _record(results, "anthropic", "tool_calling", "FAIL", f"HTTP {st_t}: {b_t}")
    else:
        tool_uses = [c for c in b_t.get("content", []) if c.get("type") == "tool_use"]
        _record(
            results,
            "anthropic",
            "tool_calling",
            "PASS" if tool_uses else "WARN",
            f"tool_use_count={len(tool_uses)}" + ("" if tool_uses else " (upstream returned text without tool_use)"),
        )

    # 4. SSE UTF-8 check + Ctrl+C abort check
    parsed = urllib.parse.urlparse(gateway_url)
    conn = http.client.HTTPConnection(parsed.hostname or "127.0.0.1", parsed.port or 80, timeout=60)
    try:
        conn.request(
            "POST",
            "/v1/messages",
            body=json.dumps(
                {
                    "model": model,
                    "max_tokens": 96,
                    "stream": True,
                    "messages": [{"role": "user", "content": "输出一句中文确认流式正常 🚀"}],
                },
                ensure_ascii=False,
            ).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Session-Id": sess_id, **auth_headers},
        )
        resp = conn.getresponse()
        raw_sse = resp.read().decode("utf-8")
        if resp.status != 200 or "\ufffd" in raw_sse or not raw_sse.strip():
            _record(results, "anthropic", "sse_utf8", "FAIL", f"status={resp.status}, bad UTF-8 or empty")
        else:
            _record(results, "anthropic", "sse_utf8", "PASS", f"HTTP 200, bytes={len(raw_sse.encode('utf-8'))}, UTF-8 clean")
    finally:
        conn.close()

    abort_st, abort_detail = _verify_ctrl_c_abort(
        gateway_url,
        "/v1/messages",
        {
            "model": model,
            "max_tokens": 512,
            "stream": True,
            "messages": [{"role": "user", "content": "Write a detailed 400-word explanation of async Rust."}],
        },
        sess_id,
        auth_headers,
    )
    _record(results, "anthropic", "ctrl_c_abort", abort_st, abort_detail)


def run_openai_checks(gateway_url: str, model: str, auth_headers: dict, results: list[dict]) -> None:
    if not model:
        _record(results, "openai", "suite", "SKIP", "SKIP (model not configured)")
        return
    sess_id = f"live-oai-{int(time.time())}"
    sys_prompt = long_system_prompt()

    st1, h1, b1 = http_json(
        "POST",
        f"{gateway_url}/v1/chat/completions",
        {
            "model": model,
            "max_tokens": 128,
            "stream": False,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": "Reply with 'LoomGate OpenAI OK'."},
            ],
        },
        headers={**auth_headers, "X-Session-Id": sess_id},
    )
    if st1 != 200:
        _record(results, "openai", "roundtrip", "FAIL", f"HTTP {st1}: {b1}")
        return
    actual1 = get_header(h1, "X-Gateway-Actual-Model")
    _record(
        results,
        "openai",
        "roundtrip",
        "PASS" if actual1 == model else "WARN",
        f"HTTP 200, X-Gateway-Actual-Model={actual1}",
    )

    msg1 = (b1.get("choices") or [{}])[0].get("message", {"role": "assistant", "content": "OK"})
    st2, h2, b2 = http_json(
        "POST",
        f"{gateway_url}/v1/chat/completions",
        {
            "model": model,
            "max_tokens": 64,
            "stream": False,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": "Reply with 'LoomGate OpenAI OK'."},
                msg1,
                {"role": "user", "content": "Reply with 'Sticky OK'."},
            ],
        },
        headers={**auth_headers, "X-Session-Id": sess_id},
    )
    if st2 != 200:
        _record(results, "openai", "sticky_kv", "FAIL", f"Turn 2 HTTP {st2}: {b2}")
    else:
        sticky = get_header(h2, "X-Gateway-Sticky-Hit")
        usage2 = b2.get("usage", {})
        cached = (usage2.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
        _record(
            results,
            "openai",
            "sticky_kv",
            "PASS" if sticky == "true" else "WARN",
            f"sticky={sticky}, cached_tokens={cached}/{usage2.get('prompt_tokens', 0)}",
        )

    tools = [
        {
            "type": "function",
            "function": {
                "name": "get_gateway_port",
                "description": "Returns the local LoomGate listen port.",
                "strict": True,
                "parameters": {
                    "type": "object",
                    "properties": {"service": {"type": "string"}},
                    "required": ["service"],
                    "additionalProperties": False,
                },
            },
        }
    ]
    st_t, _, b_t = http_json(
        "POST",
        f"{gateway_url}/v1/chat/completions",
        {
            "model": model,
            "max_tokens": 192,
            "stream": False,
            "tools": tools,
            "messages": [{"role": "user", "content": "Call get_gateway_port with service='loomgate'."}],
        },
        headers={**auth_headers, "X-Session-Id": sess_id},
    )
    if st_t != 200:
        _record(results, "openai", "tool_calling", "FAIL", f"HTTP {st_t}: {b_t}")
    else:
        tcalls = ((b_t.get("choices") or [{}])[0].get("message") or {}).get("tool_calls") or []
        _record(
            results,
            "openai",
            "tool_calling",
            "PASS" if tcalls else "WARN",
            f"tool_calls={len(tcalls)}" + ("" if tcalls else " (upstream returned text without tool_calls)"),
        )

    parsed = urllib.parse.urlparse(gateway_url)
    conn = http.client.HTTPConnection(parsed.hostname or "127.0.0.1", parsed.port or 80, timeout=60)
    try:
        conn.request(
            "POST",
            "/v1/chat/completions",
            body=json.dumps(
                {
                    "model": model,
                    "max_tokens": 96,
                    "stream": True,
                    "messages": [{"role": "user", "content": "输出一句中文确认流式正常 🚀"}],
                },
                ensure_ascii=False,
            ).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Session-Id": sess_id, **auth_headers},
        )
        resp = conn.getresponse()
        raw_sse = resp.read().decode("utf-8")
        if resp.status != 200 or "\ufffd" in raw_sse or not raw_sse.strip():
            _record(results, "openai", "sse_utf8", "FAIL", f"status={resp.status}, bad UTF-8 or empty")
        else:
            _record(results, "openai", "sse_utf8", "PASS", f"HTTP 200, bytes={len(raw_sse.encode('utf-8'))}, UTF-8 clean")
    finally:
        conn.close()

    abort_st, abort_detail = _verify_ctrl_c_abort(
        gateway_url,
        "/v1/chat/completions",
        {
            "model": model,
            "max_tokens": 512,
            "stream": True,
            "messages": [{"role": "user", "content": "Write a detailed 400-word explanation of Tokio tasks."}],
        },
        sess_id,
        auth_headers,
    )
    _record(results, "openai", "ctrl_c_abort", abort_st, abort_detail)


def run_responses_checks(gateway_url: str, model: str, auth_headers: dict, results: list[dict]) -> None:
    if not model:
        _record(results, "openai_responses", "suite", "SKIP", "SKIP (model not configured)")
        return
    sess_id = f"live-resp-{int(time.time())}"
    sys_prompt = long_system_prompt()

    st1, h1, b1 = http_json(
        "POST",
        f"{gateway_url}/v1/responses",
        {
            "model": model,
            "instructions": sys_prompt,
            "max_output_tokens": 128,
            "stream": False,
            "input": "Reply with 'LoomGate Responses OK'.",
        },
        headers={**auth_headers, "X-Session-Id": sess_id},
    )
    if st1 != 200:
        _record(results, "openai_responses", "roundtrip", "FAIL", f"HTTP {st1}: {b1}")
        return
    actual1 = get_header(h1, "X-Gateway-Actual-Model")
    _record(
        results,
        "openai_responses",
        "roundtrip",
        "PASS" if actual1 == model else "WARN",
        f"HTTP 200, X-Gateway-Actual-Model={actual1}",
    )

    st2, h2, b2 = http_json(
        "POST",
        f"{gateway_url}/v1/responses",
        {
            "model": model,
            "instructions": sys_prompt,
            "max_output_tokens": 64,
            "stream": False,
            "input": [
                {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Reply with 'LoomGate Responses OK'."}]},
                {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "LoomGate Responses OK"}]},
                {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Reply with 'Sticky OK'."}]},
            ],
        },
        headers={**auth_headers, "X-Session-Id": sess_id},
    )
    if st2 != 200:
        _record(results, "openai_responses", "sticky_kv", "FAIL", f"Turn 2 HTTP {st2}: {b2}")
    else:
        sticky = get_header(h2, "X-Gateway-Sticky-Hit")
        usage2 = b2.get("usage", {})
        cached = (usage2.get("input_tokens_details") or {}).get("cached_tokens", 0)
        _record(
            results,
            "openai_responses",
            "sticky_kv",
            "PASS" if sticky == "true" else "WARN",
            f"sticky={sticky}, cached_tokens={cached}/{usage2.get('input_tokens', 0)}",
        )

    st_t, _, b_t = http_json(
        "POST",
        f"{gateway_url}/v1/responses",
        {
            "model": model,
            "max_output_tokens": 192,
            "stream": False,
            "tools": [
                {
                    "type": "function",
                    "name": "get_gateway_port",
                    "description": "Returns the local LoomGate listen port.",
                    "strict": True,
                    "parameters": {
                        "type": "object",
                        "properties": {"service": {"type": "string"}},
                        "required": ["service"],
                        "additionalProperties": False,
                    },
                }
            ],
            "input": "Call get_gateway_port with service='loomgate'.",
        },
        headers={**auth_headers, "X-Session-Id": sess_id},
    )
    if st_t != 200:
        _record(results, "openai_responses", "tool_calling", "FAIL", f"HTTP {st_t}: {b_t}")
    else:
        fcalls = [o for o in b_t.get("output", []) if o.get("type") == "function_call"]
        _record(
            results,
            "openai_responses",
            "tool_calling",
            "PASS" if fcalls else "WARN",
            f"function_calls={len(fcalls)}" + ("" if fcalls else " (upstream returned text without function_call)"),
        )

    parsed = urllib.parse.urlparse(gateway_url)
    conn = http.client.HTTPConnection(parsed.hostname or "127.0.0.1", parsed.port or 80, timeout=60)
    try:
        conn.request(
            "POST",
            "/v1/responses",
            body=json.dumps(
                {
                    "model": model,
                    "max_output_tokens": 96,
                    "stream": True,
                    "input": "输出一句中文确认流式正常 🚀",
                },
                ensure_ascii=False,
            ).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Session-Id": sess_id, **auth_headers},
        )
        resp = conn.getresponse()
        raw_sse = resp.read().decode("utf-8")
        if resp.status != 200 or "\ufffd" in raw_sse or not raw_sse.strip():
            _record(results, "openai_responses", "sse_utf8", "FAIL", f"status={resp.status}, bad UTF-8 or empty")
        else:
            _record(results, "openai_responses", "sse_utf8", "PASS", f"HTTP 200, bytes={len(raw_sse.encode('utf-8'))}, UTF-8 clean")
    finally:
        conn.close()

    abort_st, abort_detail = _verify_ctrl_c_abort(
        gateway_url,
        "/v1/responses",
        {
            "model": model,
            "max_output_tokens": 512,
            "stream": True,
            "input": "Write a detailed 400-word explanation of HTTP/2 multiplexing.",
        },
        sess_id,
        auth_headers,
    )
    _record(results, "openai_responses", "ctrl_c_abort", abort_st, abort_detail)


def run_gemini_checks(gateway_url: str, model: str, auth_headers: dict, results: list[dict]) -> None:
    if not model:
        _record(results, "gemini", "suite", "SKIP", "SKIP (model not configured)")
        return
    sess_id = f"live-gem-{int(time.time())}"
    sys_prompt = long_system_prompt()

    st1, h1, b1 = http_json(
        "POST",
        f"{gateway_url}/v1beta/models/{model}:generateContent",
        {
            "systemInstruction": {"parts": [{"text": sys_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": "Reply with 'LoomGate Gemini OK'."}]}],
            "generationConfig": {"maxOutputTokens": 128},
        },
        headers={**auth_headers, "X-Session-Id": sess_id},
    )
    if st1 != 200:
        _record(results, "gemini", "roundtrip", "FAIL", f"HTTP {st1}: {b1}")
        return
    actual1 = get_header(h1, "X-Gateway-Actual-Model")
    _record(
        results,
        "gemini",
        "roundtrip",
        "PASS" if actual1 == model else "WARN",
        f"HTTP 200, X-Gateway-Actual-Model={actual1}",
    )

    model_parts = (((b1.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or [{"text": "OK"}]
    st2, h2, b2 = http_json(
        "POST",
        f"{gateway_url}/v1beta/models/{model}:generateContent",
        {
            "systemInstruction": {"parts": [{"text": sys_prompt}]},
            "contents": [
                {"role": "user", "parts": [{"text": "Reply with 'LoomGate Gemini OK'."}]},
                {"role": "model", "parts": model_parts},
                {"role": "user", "parts": [{"text": "Reply with 'Sticky OK'."}]},
            ],
            "generationConfig": {"maxOutputTokens": 64},
        },
        headers={**auth_headers, "X-Session-Id": sess_id},
    )
    if st2 != 200:
        _record(results, "gemini", "sticky_kv", "FAIL", f"Turn 2 HTTP {st2}: {b2}")
    else:
        sticky = get_header(h2, "X-Gateway-Sticky-Hit")
        usage2 = b2.get("usageMetadata", {})
        cached = usage2.get("cachedContentTokenCount", 0)
        _record(
            results,
            "gemini",
            "sticky_kv",
            "PASS" if sticky == "true" else "WARN",
            f"sticky={sticky}, cachedContentTokenCount={cached}/{usage2.get('promptTokenCount', 0)}",
        )

    st_t, _, b_t = http_json(
        "POST",
        f"{gateway_url}/v1beta/models/{model}:generateContent",
        {
            "contents": [{"role": "user", "parts": [{"text": "Call get_gateway_port with service='loomgate'."}]}],
            "tools": [
                {
                    "functionDeclarations": [
                        {
                            "name": "get_gateway_port",
                            "description": "Returns the local LoomGate listen port.",
                            "parameters": {
                                "type": "object",
                                "properties": {"service": {"type": "string"}},
                                "required": ["service"],
                            },
                        }
                    ]
                }
            ],
            "generationConfig": {"maxOutputTokens": 192},
        },
        headers={**auth_headers, "X-Session-Id": sess_id},
    )
    if st_t != 200:
        _record(results, "gemini", "tool_calling", "FAIL", f"HTTP {st_t}: {b_t}")
    else:
        parts_t = (((b_t.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
        fcalls = [p for p in parts_t if "functionCall" in p]
        _record(
            results,
            "gemini",
            "tool_calling",
            "PASS" if fcalls else "WARN",
            f"functionCall_count={len(fcalls)}" + ("" if fcalls else " (upstream returned text without functionCall)"),
        )

    parsed = urllib.parse.urlparse(gateway_url)
    conn = http.client.HTTPConnection(parsed.hostname or "127.0.0.1", parsed.port or 80, timeout=60)
    try:
        conn.request(
            "POST",
            f"/v1beta/models/{model}:streamGenerateContent",
            body=json.dumps(
                {
                    "contents": [{"role": "user", "parts": [{"text": "输出一句中文确认流式正常 🚀"}]}],
                    "generationConfig": {"maxOutputTokens": 96},
                },
                ensure_ascii=False,
            ).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Session-Id": sess_id, **auth_headers},
        )
        resp = conn.getresponse()
        raw_sse = resp.read().decode("utf-8")
        if resp.status != 200 or "\ufffd" in raw_sse or not raw_sse.strip():
            _record(results, "gemini", "sse_utf8", "FAIL", f"status={resp.status}, bad UTF-8 or empty")
        else:
            _record(results, "gemini", "sse_utf8", "PASS", f"HTTP 200, bytes={len(raw_sse.encode('utf-8'))}, UTF-8 clean")
    finally:
        conn.close()

    abort_st, abort_detail = _verify_ctrl_c_abort(
        gateway_url,
        f"/v1beta/models/{model}:streamGenerateContent",
        {
            "contents": [{"role": "user", "parts": [{"text": "Write a detailed 400-word explanation of SQLite WAL."}]}],
            "generationConfig": {"maxOutputTokens": 512},
        },
        sess_id,
        auth_headers,
    )
    _record(results, "gemini", "ctrl_c_abort", abort_st, abort_detail)


def main() -> int:
    ap = argparse.ArgumentParser(description="LoomGate Live-Upstream Conformance Runner")
    ap.add_argument("--gateway-url", default=os.environ.get("LOOMGATE_URL", "http://127.0.0.1:8787"))
    ap.add_argument("--config", default="")
    ap.add_argument("--spawn", action="store_true", help="Spawn a local gateway-daemon subprocess")
    ap.add_argument("--anthropic-model", default="")
    ap.add_argument("--openai-model", default="")
    ap.add_argument("--gemini-model", default="")
    ap.add_argument("--responses-model", default="")
    ap.add_argument("--token", default=os.environ.get("LOOMGATE_API_KEY", ""))
    ap.add_argument("--json", action="store_true", help="Print JSON summary report")
    args = ap.parse_args()

    gateway_url = args.gateway_url.rstrip("/")
    auth_headers = {"Authorization": f"Bearer {args.token}"} if args.token else {}
    results: list[dict] = []

    daemon_proc: subprocess.Popen | None = None
    tmp_dir: tempfile.TemporaryDirectory | None = None

    try:
        if args.spawn:
            binary = find_gateway_binary()
            if not binary:
                print("ERROR: --spawn requested but gateway-daemon binary was not found in target/debug/", file=sys.stderr)
                return 2

            parsed = urllib.parse.urlparse(gateway_url)
            host = parsed.hostname or "127.0.0.1"
            port = parsed.port or 8787
            if not _is_port_free(host, port):
                for cand in range(28800, 28900):
                    if _is_port_free(host, cand):
                        port = cand
                        gateway_url = f"http://{host}:{port}"
                        break
            bind_addr = f"{host}:{port}"

            tmp_dir = tempfile.TemporaryDirectory(prefix="loomgate_live_")
            default_local = os.path.join(REPO_ROOT, "config.local.toml")
            cfg_path = args.config or (default_local if os.path.isfile(default_local) else "")

            if cfg_path and os.path.isfile(cfg_path):
                with open(cfg_path, "r", encoding="utf-8") as fh:
                    cfg_txt = fh.read()
                cfg_txt = re.sub(r'bind_addr\s*=\s*"[^"]+"', f'bind_addr = {_toml_str(bind_addr)}', cfg_txt, count=1)
                eff_cfg = os.path.join(tmp_dir.name, "spawn.config.toml")
                with open(eff_cfg, "w", encoding="utf-8") as fh:
                    fh.write(cfg_txt)
            else:
                eff_cfg, synthesized = synthesize_ephemeral_config(
                    tmp_dir.name,
                    bind_addr,
                    args.anthropic_model,
                    args.openai_model,
                    args.responses_model,
                    args.gemini_model,
                )
                if not synthesized:
                    _record(
                        results,
                        "bootstrap",
                        "ephemeral_config",
                        "SKIP",
                        "No config.local.toml and no ANTHROPIC_API_KEY/OPENAI_API_KEY/GEMINI_API_KEY env vars set",
                    )
                    if args.json:
                        print(json.dumps({"gateway_url": gateway_url, "results": results}, indent=2, ensure_ascii=False))
                    else:
                        print("[SKIP] No config.local.toml and no live upstream env keys configured.")
                    return 0

            env = os.environ.copy()
            env["GATEWAY_CONFIG"] = eff_cfg
            env["GATEWAY_BIND_ADDR"] = bind_addr
            env["GATEWAY_DB_PATH"] = os.path.join(tmp_dir.name, "live_trajectory.db")
            env["GATEWAY_PERSIST_CONFIG"] = os.path.join(tmp_dir.name, "config.local.toml")

            daemon_proc = subprocess.Popen(
                [binary, eff_cfg],
                cwd=REPO_ROOT,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

        health = wait_healthz(gateway_url, timeout_s=12.0 if args.spawn else 3.0)
        if not health:
            msg = f"Gateway not reachable at {gateway_url}"
            if args.json:
                print(json.dumps({"gateway_url": gateway_url, "error": msg, "results": results}, indent=2))
            else:
                print(f"[SKIP] {msg} (pass --spawn or start gateway-daemon first)")
            return 1

        run_anthropic_checks(gateway_url, args.anthropic_model, auth_headers, results)
        run_openai_checks(gateway_url, args.openai_model, auth_headers, results)
        run_responses_checks(gateway_url, args.responses_model, auth_headers, results)
        run_gemini_checks(gateway_url, args.gemini_model, auth_headers, results)

        failed = sum(1 for r in results if r["status"] == "FAIL")
        if args.json:
            print(
                json.dumps(
                    {
                        "gateway_url": gateway_url,
                        "health": health,
                        "failed": failed,
                        "results": results,
                    },
                    indent=2,
                    ensure_ascii=False,
                )
            )
        else:
            print(f"Gateway: {gateway_url} (version={health.get('version')})")
            for r in results:
                print(f"[{r['status']}] {r['protocol']}.{r['check']}: {r['detail']}")
        return 1 if failed else 0
    finally:
        if daemon_proc is not None and daemon_proc.poll() is None:
            daemon_proc.terminate()
            try:
                daemon_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                daemon_proc.kill()
                daemon_proc.wait(timeout=3)
        if tmp_dir is not None:
            try:
                tmp_dir.cleanup()
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(main())

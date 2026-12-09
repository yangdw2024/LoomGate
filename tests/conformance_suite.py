#!/usr/bin/env python3
"""
Edge Gateway v0.2.1 Automated Conformance & Stress Suite (Isolated Runner).

Every test resets both the mock upstreams AND the gateway's in-memory sticky/cooldown
state via POST /__admin/reset so tests never pollute each other, and all 7 tests execute
independently before reporting the final scorecard.
"""

import hashlib
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid

GATEWAY = "http://127.0.0.1:8787"
CLOUD_CONTROL_PLANE = "http://127.0.0.1:8790"
UPSTREAMS = {
    "anthropic-primary": "http://127.0.0.1:18081",
    "anthropic-backup": "http://127.0.0.1:18082",
    "openai-primary": "http://127.0.0.1:18083",
    "gemini-primary": "http://127.0.0.1:18084",
}


def http_json(method: str, url: str, payload: dict | None = None, headers: dict | None = None):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if headers:
        for k, v in headers.items():
            req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, dict(resp.headers), json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw)
        except Exception:
            body = {"raw": raw}
        return e.code, dict(e.headers), body


def http_text(url: str, headers: dict | None = None):
    req = urllib.request.Request(url, method="GET")
    if headers:
        for k, v in headers.items():
            req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, dict(resp.headers), resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode("utf-8", errors="replace")


def http_raw_post(url: str, raw_bytes: bytes, headers: dict | None = None):
    req = urllib.request.Request(url, data=raw_bytes, method="POST")
    req.add_header("Content-Type", "application/json")
    if headers:
        for k, v in headers.items():
            req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, dict(resp.headers), json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw)
        except Exception:
            body = {"raw": raw}
        return e.code, dict(e.headers), body


def get_header(headers: dict, name: str):
    low = name.lower()
    for k, v in headers.items():
        if k.lower() == low:
            return v
    return None


def reset_all():
    http_json("POST", f"{GATEWAY}/__admin/reset")
    for base in UPSTREAMS.values():
        http_json("POST", f"{base}/__admin/reset")


def test_1_session_stickiness_without_session_id():
    reset_all()
    messages = []
    pinned_channel = None
    sticky_hits = 0

    for turn in range(10):
        messages.append({"role": "user", "content": f"Turn {turn}: inspect module"})
        payload = {
            "model": "claude-sonnet-4-20250514",
            "max_tokens": 256,
            "stream": False,
            "system": [
                {
                    "type": "text",
                    "text": "You are a strict coding agent.",
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            "messages": messages,
        }
        status, headers, body = http_json("POST", f"{GATEWAY}/v1/messages", payload)
        assert status == 200, f"expected 200, got {status}: {body}"
        assert body.get("type") == "message", f"expected Anthropic message body, got {body}"
        ch = get_header(headers, "X-Gateway-Channel-Id")
        is_sticky = get_header(headers, "X-Gateway-Sticky-Hit") == "true"

        if turn == 0:
            pinned_channel = ch
        else:
            assert ch == pinned_channel, f"session stickiness broken! jumped {pinned_channel} -> {ch}"
            if is_sticky:
                sticky_hits += 1
        messages.append({"role": "assistant", "content": f"Ack turn {turn}"})

    _, _, stats = http_json("GET", f"{UPSTREAMS[pinned_channel]}/__admin/stats")
    hit_rate = stats["cache_hits"] / 9.0
    assert sticky_hits == 9 and hit_rate == 1.0, f"expected 9/9 sticky hits, got {sticky_hits}/9"
    return f"pinned={pinned_channel}, sticky_hits=9/9 (100% from Turn 1 without X-Session-Id)"


def test_2_session_stickiness_with_session_id():
    reset_all()
    pinned_channel = None
    sticky_hits = 0
    for turn in range(6):
        status, headers, _ = http_json(
            "POST",
            f"{GATEWAY}/v1/messages",
            {
                "model": "claude-sonnet-4-20250514",
                "stream": False,
                "messages": [{"role": "user", "content": f"msg {turn}"}],
            },
            headers={"X-Session-Id": "explicit-sess-99"},
        )
        assert status == 200
        ch = get_header(headers, "X-Gateway-Channel-Id")
        if turn == 0:
            pinned_channel = ch
        else:
            assert ch == pinned_channel
            if get_header(headers, "X-Gateway-Sticky-Hit") == "true":
                sticky_hits += 1
    assert sticky_hits == 5
    return f"pinned={pinned_channel}, sticky_hits=5/5 (explicit X-Session-Id)"


def test_3_cancel_propagation():
    reset_all()
    conn = http.client.HTTPConnection("127.0.0.1", 8787, timeout=10)
    payload = json.dumps(
        {
            "model": "claude-sonnet-4-20250514",
            "max_tokens": 1024,
            "stream": True,
            "mock_slow_chunks": 20,
            "messages": [{"role": "user", "content": "stream slowly"}],
        }
    )
    conn.request(
        "POST",
        "/v1/messages",
        body=payload,
        headers={"Content-Type": "application/json", "X-Session-Id": "cancel-test"},
    )
    resp = conn.getresponse()
    assert resp.status == 200
    ch = resp.getheader("X-Gateway-Channel-Id")
    assert len(resp.read(128)) > 0
    conn.close()

    time.sleep(0.8)
    _, _, stats = http_json("GET", f"{UPSTREAMS[ch]}/__admin/stats")
    assert stats["aborted_streams"] >= 1 and stats["completed_streams"] == 0
    return f"channel={ch}, aborted={stats['aborted_streams']}, completed=0 (<1s TCP abort)"


def test_4_four_tier_error_governance():
    # L1: 502 transient jitter -> retries in-place without evicting channel
    reset_all()
    http_json("POST", f"{UPSTREAMS['anthropic-primary']}/__admin/fault", {"status": 502, "body": "bad gateway", "count": 1})
    http_json("POST", f"{UPSTREAMS['anthropic-backup']}/__admin/fault", {"status": 502, "body": "bad gateway", "count": 1})
    st_l1, _, _ = http_json(
        "POST",
        f"{GATEWAY}/v1/messages",
        {"model": "claude-sonnet-4-20250514", "stream": False, "messages": [{"role": "user", "content": "l1"}]},
        headers={"X-Session-Id": "l1-test"},
    )
    assert st_l1 == 200, f"L1 should recover in-place, got {st_l1}"

    # L2: Hard 429 -> short cooldown + seamless failover
    reset_all()
    http_json("POST", f"{UPSTREAMS['anthropic-primary']}/__admin/fault", {"status": 429, "body": "RPM exceeded", "retry_after": 60, "count": 2})
    st_l2, _, _ = http_json(
        "POST",
        f"{GATEWAY}/v1/messages",
        {"model": "claude-sonnet-4-20250514", "stream": False, "messages": [{"role": "user", "content": "l2"}]},
        headers={"X-Session-Id": "l2-test"},
    )
    assert st_l2 == 200, f"L2 should failover to healthy backup, got {st_l2}"

    # L3: 401 auth failure -> quarantine + unbind affinity + failover
    reset_all()
    http_json("POST", f"{UPSTREAMS['anthropic-primary']}/__admin/fault", {"status": 401, "body": "invalid api key schema", "count": 2})
    st_l3, _, _ = http_json(
        "POST",
        f"{GATEWAY}/v1/messages",
        {"model": "claude-sonnet-4-20250514", "stream": False, "messages": [{"role": "user", "content": "l3"}]},
        headers={"X-Session-Id": "l3-test"},
    )
    assert st_l3 == 200, f"L3 should quarantine primary and failover, got {st_l3}"

    # L4: 400 semantic error -> immediate native Anthropic error response, zero retry
    reset_all()
    for ch in ("anthropic-primary", "anthropic-backup"):
        http_json("POST", f"{UPSTREAMS[ch]}/__admin/fault", {"status": 400, "body": "invalid_request_error: bad schema", "count": 1})
    st_l4, hdr_l4, body_l4 = http_json(
        "POST",
        f"{GATEWAY}/v1/messages",
        {"model": "claude-sonnet-4-20250514", "stream": False, "messages": [{"role": "user", "content": "l4"}]},
        headers={"X-Session-Id": "l4-test"},
    )
    assert st_l4 == 400
    assert body_l4.get("type") == "error" and "error" in body_l4, f"expected native Anthropic error schema, got {body_l4}"
    assert get_header(hdr_l4, "X-Gateway-Error-Tier") == "L4SemanticNoRetry"
    return "L1 in-place retry=200, L2 failover=200, L3 quarantine+failover=200, L4 native Anthropic 400"


def test_5_cross_protocol_non_streaming_response():
    reset_all()
    status, headers, body = http_json(
        "POST",
        f"{GATEWAY}/v1/messages",
        {
            "model": "claude-sonnet-4-20250514",
            "stream": False,
            "messages": [{"role": "user", "content": "generate title"}],
        },
        headers={"X-Gateway-Route-Mode": "stage_aware", "X-Gateway-Task-Stage": "title_generation"},
    )
    assert status == 200
    assert get_header(headers, "X-Gateway-Actual-Model") == "gpt-4o-mini"
    # Verify body is translated back into valid Anthropic Messages format!
    assert body.get("type") == "message", f"cross-protocol response not translated to Anthropic: {body}"
    assert body.get("role") == "assistant"
    assert isinstance(body.get("content"), list) and body["content"][0]["type"] == "text"
    assert body.get("stop_reason") == "end_turn"
    return "Anthropic -> OpenAI gpt-4o-mini -> valid Anthropic Messages JSON body"


def test_6_cross_protocol_streaming_frames_and_utf8():
    reset_all()
    conn = http.client.HTTPConnection("127.0.0.1", 8787, timeout=10)
    payload = json.dumps(
        {
            "model": "claude-sonnet-4-20250514",
            "stream": True,
            "messages": [{"role": "user", "content": "stream title"}],
        }
    )
    conn.request(
        "POST",
        "/v1/messages",
        body=payload,
        headers={
            "Content-Type": "application/json",
            "X-Gateway-Route-Mode": "stage_aware",
            "X-Gateway-Task-Stage": "title_generation",
        },
    )
    resp = conn.getresponse()
    assert resp.status == 200
    raw_sse = resp.read().decode("utf-8")
    conn.close()

    assert "\ufffd" not in raw_sse, "UTF-8 replacement character detected in SSE stream!"
    events = [line.split("event:", 1)[1].strip() for line in raw_sse.splitlines() if line.startswith("event:")]
    assert "message_start" in events, f"missing message_start in {events}"
    assert "content_block_start" in events, f"missing content_block_start in {events}"
    assert "content_block_delta" in events, f"missing content_block_delta in {events}"
    assert "content_block_stop" in events, f"missing content_block_stop in {events}"
    assert "message_stop" in events, f"missing message_stop in {events}"
    assert events.count("message_stop") == 1, f"duplicate message_stop detected in {events}"
    assert "跨协议中文" in raw_sse
    return f"events={events[:4]}...{events[-2:]}, CJK UTF-8 intact"


def test_7_trajectory_fork_and_diff():
    reset_all()
    sess_id = f"fork-demo-{int(time.time())}"
    status, headers, _ = http_json(
        "POST",
        f"{GATEWAY}/v1/messages",
        {
            "model": "claude-sonnet-4-20250514",
            "stream": False,
            "messages": [{"role": "user", "content": "Explain P2C load balancing"}],
        },
        headers={"X-Session-Id": sess_id},
    )
    assert status == 200
    step_id = get_header(headers, "X-Gateway-Step-Id")
    assert step_id

    st_code, _, diff = http_json(
        "POST",
        f"{GATEWAY}/api/steps/{step_id}/fork",
        {"target_model": "gpt-4o"},
    )
    assert st_code == 200, f"fork failed: {st_code} {diff}"
    assert diff["original"]["actual_model"] == "claude-sonnet-4-20250514"
    assert diff["forked"]["actual_model"] == "gpt-4o"
    assert diff["forked"]["parent_step_id"] == step_id

    st_code2, _, steps_resp = http_json("GET", f"{GATEWAY}/api/sessions/{sess_id}/steps")
    assert st_code2 == 200 and len(steps_resp["steps"]) == 2
    return f"forked {step_id} -> {diff['forked']['step_id']} (gpt-4o), 2 steps persisted"


def test_8_gemini_native_and_three_protocol_interop():
    reset_all()

    # 8a. Native Gemini -> Gemini upstream
    st1, h1, b1 = http_json(
        "POST",
        f"{GATEWAY}/v1beta/models/gemini-2.5-pro:generateContent",
        {
            "contents": [{"role": "user", "parts": [{"text": "Hello Gemini native"}]}],
            "generationConfig": {"maxOutputTokens": 256},
        },
    )
    assert st1 == 200, f"native gemini failed: {st1} {b1}"
    assert get_header(h1, "X-Gateway-Actual-Model") == "gemini-2.5-pro"
    parts1 = b1["candidates"][0]["content"]["parts"]
    assert any("Gemini reply from gemini-primary" in p.get("text", "") for p in parts1), f"unexpected gemini body: {b1}"

    # 8b. Gemini client -> OpenAI upstream (cross-protocol non-streaming)
    st2, h2, b2 = http_json(
        "POST",
        f"{GATEWAY}/v1beta/models/gpt-4o-mini:generateContent",
        {
            "contents": [{"role": "user", "parts": [{"text": "Gemini to OpenAI"}]}],
        },
    )
    assert st2 == 200, f"gemini->openai failed: {st2} {b2}"
    assert get_header(h2, "X-Gateway-Actual-Model") == "gpt-4o-mini"
    assert "candidates" in b2 and b2["candidates"][0]["finishReason"] == "STOP"
    assert "OpenAI reply from openai-primary" in b2["candidates"][0]["content"]["parts"][0]["text"]

    # 8c. OpenAI client -> Gemini upstream (cross-protocol non-streaming)
    st3, h3, b3 = http_json(
        "POST",
        f"{GATEWAY}/v1/chat/completions",
        {
            "model": "gemini-2.5-pro",
            "stream": False,
            "messages": [{"role": "user", "content": "OpenAI to Gemini"}],
        },
    )
    assert st3 == 200, f"openai->gemini failed: {st3} {b3}"
    assert get_header(h3, "X-Gateway-Actual-Model") == "gemini-2.5-pro"
    assert b3.get("object") == "chat.completion"
    assert "Gemini reply from gemini-primary" in b3["choices"][0]["message"]["content"]

    # 8d. Anthropic client -> Gemini upstream (cross-protocol SSE streaming + CJK UTF-8)
    conn = http.client.HTTPConnection("127.0.0.1", 8787, timeout=10)
    conn.request(
        "POST",
        "/v1/messages",
        body=json.dumps(
            {
                "model": "gemini-2.5-pro",
                "stream": True,
                "messages": [{"role": "user", "content": "Anthropic stream to Gemini"}],
            }
        ),
        headers={"Content-Type": "application/json"},
    )
    resp = conn.getresponse()
    assert resp.status == 200, f"anthropic->gemini stream failed: {resp.status}"
    raw_sse = resp.read().decode("utf-8")
    conn.close()
    assert "\ufffd" not in raw_sse
    events = [line.split("event:", 1)[1].strip() for line in raw_sse.splitlines() if line.startswith("event:")]
    assert "message_start" in events and "content_block_start" in events and "message_stop" in events
    assert "Gemini中文分片" in raw_sse

    return "Gemini native + Gemini<->OpenAI + Anthropic->Gemini SSE all green"


def test_9_gemini_thought_signature_sidecar_restoration():
    reset_all()
    sess_id = f"gem-sig-{int(time.time())}"

    # Turn 1: Gemini upstream returns thoughtSignature = sig_gemini_1, cached by GatewayEngine
    st1, _, b1 = http_json(
        "POST",
        f"{GATEWAY}/v1beta/models/gemini-2.5-pro:generateContent",
        {
            "contents": [{"role": "user", "parts": [{"text": "Turn 1 reasoning"}]}],
            "generationConfig": {"thinkingConfig": {"includeThoughts": True, "thinkingBudget": 1024}},
        },
        headers={"X-Session-Id": sess_id},
    )
    assert st1 == 200, f"turn 1 failed: {st1} {b1}"
    turn1_sig = b1["candidates"][0]["content"]["parts"][0].get("thoughtSignature")
    assert turn1_sig == "sig_gemini_1", f"expected sig_gemini_1, got {turn1_sig}"

    # Turn 2: Client strips thoughtSignature from history; gateway must hydrate it from SignatureCache
    st2, _, b2 = http_json(
        "POST",
        f"{GATEWAY}/v1beta/models/gemini-2.5-pro:generateContent",
        {
            "contents": [
                {"role": "user", "parts": [{"text": "Turn 1 reasoning"}]},
                {
                    "role": "model",
                    "parts": [
                        {"thought": True, "text": "Gemini internal reasoning"},
                        {"text": "Gemini reply from gemini-primary (gemini-2.5-pro)"},
                    ],
                },
                {"role": "user", "parts": [{"text": "Turn 2 follow-up"}]},
            ],
        },
        headers={"X-Session-Id": sess_id},
    )
    assert st2 == 200, f"turn 2 failed: {st2} {b2}"

    _, _, stats = http_json("GET", f"{UPSTREAMS['gemini-primary']}/__admin/stats")
    last_req = stats.get("last_request") or {}
    restored_sig = last_req["contents"][1]["parts"][0].get("thoughtSignature")
    assert restored_sig == "sig_gemini_1", f"expected hydrated sig_gemini_1, got {restored_sig} in {last_req}"
    return f"stripped thoughtSignature transparently restored as '{restored_sig}' on Turn 2"


def test_10_onion_middleware_pipeline_and_outbound_guardrail():
    reset_all()
    st_mw, _, mw_info = http_json("GET", f"{GATEWAY}/api/middleware")
    assert st_mw == 200, f"/api/middleware failed: {st_mw} {mw_info}"
    expected_layers = ["ingress_rate_limit", "guardrail", "context_memory", "mcp_bridge"]
    assert mw_info.get("layers") == expected_layers, f"unexpected layers: {mw_info}"

    # Send a prompt containing an API key & email -> verify Guardrail redacts before upstream sees it
    st, headers, _ = http_json(
        "POST",
        f"{GATEWAY}/v1/chat/completions",
        {
            "model": "gpt-4o-mini",
            "stream": False,
            "messages": [
                {
                    "role": "user",
                    "content": "My key is sk-ant-secret1234567890 and email is dev@loomgate.dev",
                }
            ],
        },
        headers={"X-Session-Id": "mw-guardrail-test"},
    )
    assert st == 200, f"request failed: {st}"
    assert get_header(headers, "X-Gateway-Guardrail-Redactions") == "2", f"missing redaction header: {headers}"

    _, _, stats = http_json("GET", f"{UPSTREAMS['openai-primary']}/__admin/stats")
    sent_msg = stats["last_request"]["messages"][0]["content"]
    assert "sk-ant-secret" not in sent_msg and "[REDACTED_SECRET]" in sent_msg, f"secret leaked: {sent_msg}"
    assert "dev@loomgate.dev" not in sent_msg and "[REDACTED_EMAIL]" in sent_msg, f"email leaked: {sent_msg}"
    return f"layers={expected_layers}, 2 secrets/PII redacted before upstream"


def test_11_edge_cloud_hybrid_login_billing_and_sanitized_telemetry():
    reset_all()
    # 11a. Login directly to Cloud Control Plane to register a team-only model channel
    st_cp, _, cp_login = http_json(
        "POST",
        f"{CLOUD_CONTROL_PLANE}/api/v1/auth/login",
        {"email": "dev@loomgate.dev", "password": "loomgate-dev-password"},
    )
    assert st_cp == 200, f"cloud control plane unreachable ({st_cp}): {cp_login}"
    cp_token = cp_login["token"]
    cp_auth = {"Authorization": f"Bearer {cp_token}"}

    st_reg, _, reg_body = http_json(
        "POST",
        f"{CLOUD_CONTROL_PLANE}/api/v1/admin/channels",
        {
            "channel": {
                "id": "team-cloud-openai",
                "protocol": "openai",
                "base_url": "http://127.0.0.1:18083",
                "api_key": "sk-team-pool-key",
                "weight": 100,
                "models": ["gpt-4o-team"],
            }
        },
        headers=cp_auth,
    )
    assert st_reg == 200, f"failed to register team channel: {st_reg} {reg_body}"

    # 11b. Edge daemon logs in -> hot-merges team channel pool without restart
    st_edge, _, edge_login = http_json(
        "POST",
        f"{GATEWAY}/api/cloud/login",
        {
            "control_plane_url": CLOUD_CONTROL_PLANE,
            "email": "dev@loomgate.dev",
            "password": "loomgate-dev-password",
        },
    )
    assert st_edge == 200 and edge_login["cloud"]["connected"], f"edge cloud login failed: {st_edge} {edge_login}"
    assert edge_login["cloud"]["synced_channels"] >= 1

    try:
        # 11c. Send request targeting the team-only model with a private sentinel string
        sentinel = "CONFIDENTIAL_LOCAL_PROMPT_XYZ_9988"
        st_req, h_req, _ = http_json(
            "POST",
            f"{GATEWAY}/v1/chat/completions",
            {
                "model": "gpt-4o-team",
                "stream": False,
                "messages": [{"role": "user", "content": f"Analyze {sentinel}"}],
            },
            headers={"X-Session-Id": "cloud-hybrid-sess"},
        )
        assert st_req == 200, f"team-pool routed request failed: {st_req}"
        assert get_header(h_req, "X-Gateway-Channel-Id") == "team-cloud-openai"

        # 11d. Verify atomic 2-phase reserve/settle closed cleanly with 0 leaked reservation
        st_bal, _, bal = http_json("GET", f"{CLOUD_CONTROL_PLANE}/api/v1/billing/balance", headers=cp_auth)
        assert st_bal == 200
        assert bal["reserved_micros"] == 0, f"unreleased billing reservation: {bal}"
        assert bal["total_settled_micros"] > 0, f"expected settled charge > 0: {bal}"

        # 11e. Verify ClickHouse-compatible telemetry ingested metadata with ZERO raw prompt text
        st_ana, _, ana = http_json("GET", f"{CLOUD_CONTROL_PLANE}/api/v1/telemetry/analytics", headers=cp_auth)
        assert st_ana == 200
        assert ana["summary"]["total_events"] >= 1
        raw_ana = json.dumps(ana)
        assert sentinel not in raw_ana, "PRIVACY BREACH: raw prompt leaked to cloud telemetry!"
        assert "cloud-hybrid-sess" not in raw_ana, "PRIVACY BREACH: unhashed session_id leaked to cloud!"

        return (
            f"team channel hot-merged, settled={bal['total_settled_micros']} micro-USD "
            f"(reserved=0), sanitized events={ana['summary']['total_events']} (0 raw text leaked)"
        )
    finally:
        http_json("POST", f"{GATEWAY}/api/cloud/logout")


def test_12_claude_cli_preflight_count_tokens():
    reset_all()
    st, _, body = http_json(
        "POST",
        f"{GATEWAY}/v1/messages/count_tokens",
        {
            "model": "claude-sonnet-4-20250514",
            "system": "You are LoomGate coding assistant.",
            "messages": [{"role": "user", "content": "Count tokens for this Claude CLI preflight check."}],
        },
    )
    assert st == 200, f"count_tokens failed: {st} {body}"
    assert isinstance(body.get("input_tokens"), int) and body["input_tokens"] > 0, f"invalid count_tokens: {body}"
    return f"input_tokens={body['input_tokens']}"


def test_13_declarative_client_registry_and_live_channel_crud():
    reset_all()
    # 13a. Client Profile Registry (3 atomic + 5 setup wizards)
    st_c, _, clients_body = http_json("GET", f"{GATEWAY}/api/clients")
    assert st_c == 200, f"/api/clients failed: {st_c} {clients_body}"
    ids = {p["id"] for p in clients_body.get("profiles", [])}
    required = {
        "claude_code",
        "codex",
        "gemini_cli",
        "cursor",
        "cline_roo",
        "cherry_studio",
        "trae",
        "generic_sdk",
    }
    assert required.issubset(ids), f"missing client profiles: {required - ids}"

    # 13b. Live Channel Upsert with redundant /v1/ -> auto-normalized + Test Connection + Toggle + Delete
    draft = {
        "id": "dynamic-test-ch",
        "protocol": "openai",
        "base_url": "http://127.0.0.1:18083/v1/",
        "api_key": "sk-dyn-test",
        "weight": 100,
        "enabled": True,
        "models": ["gpt-4o-dyn"],
        "fallback_models": ["gpt-4o-mini"],
        "quota_endpoint": "http://127.0.0.1:18083/__admin/stats",
    }
    st_up, _, up_body = http_json("POST", f"{GATEWAY}/api/channels", draft)
    assert st_up == 200 and up_body["ok"], f"upsert failed: {st_up} {up_body}"
    assert up_body["channel"]["base_url"] == "http://127.0.0.1:18083", f"base_url not normalized: {up_body}"

    st_probe, _, probe = http_json("POST", f"{GATEWAY}/api/channels/test", draft)
    assert st_probe == 200 and probe["ok"], f"channel probe failed: {st_probe} {probe}"
    assert probe.get("quota_info") is not None, f"expected quota_info from quota_endpoint: {probe}"

    st_tog, _, tog = http_json("POST", f"{GATEWAY}/api/channels/dynamic-test-ch/toggle", {"enabled": False})
    assert st_tog == 200 and tog["channel"]["enabled"] is False

    st_del, _, del_body = http_json("DELETE", f"{GATEWAY}/api/channels/dynamic-test-ch")
    assert st_del == 200 and del_body["deleted"] is True

    return f"8 built-in profiles verified; base_url normalized; probe={probe['latency_ms']}ms with quota_info"


def test_14_split_api_key_and_admin_password_auth():
    reset_all()
    api_secret = "lg_api_split_test"
    admin_secret = "lg_admin_split_test"

    st_set, _, set_body = http_json(
        "POST",
        f"{GATEWAY}/api/auth/settings",
        {"api_key": api_secret, "admin_password": admin_secret},
    )
    assert st_set == 200 and set_body["ok"], f"failed to set split auth: {st_set} {set_body}"

    try:
        # Inference rejects missing key and admin password; accepts api_key
        st_no_key, _, _ = http_json(
            "POST",
            f"{GATEWAY}/v1/messages/count_tokens",
            {"model": "claude-sonnet-4-20250514", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert st_no_key == 401, f"expected 401 without api_key, got {st_no_key}"

        st_wrong_key, _, _ = http_json(
            "POST",
            f"{GATEWAY}/v1/messages/count_tokens",
            {"model": "claude-sonnet-4-20250514", "messages": [{"role": "user", "content": "hi"}]},
            headers={"x-api-key": admin_secret},
        )
        assert st_wrong_key == 401, f"admin_password must NOT unlock inference: got {st_wrong_key}"

        st_ok_key, _, _ = http_json(
            "POST",
            f"{GATEWAY}/v1/messages/count_tokens",
            {"model": "claude-sonnet-4-20250514", "messages": [{"role": "user", "content": "hi"}]},
            headers={"x-api-key": api_secret},
        )
        assert st_ok_key == 200, f"expected 200 with api_key, got {st_ok_key}"

        # Admin rejects api_key; accepts admin_password
        st_adm_deny, _, _ = http_json(
            "GET", f"{GATEWAY}/api/channels", headers={"Authorization": f"Bearer {api_secret}"}
        )
        assert st_adm_deny == 401, f"api_key must NOT unlock /api/* admin: got {st_adm_deny}"

        st_adm_ok, _, _ = http_json(
            "GET", f"{GATEWAY}/api/channels", headers={"x-admin-password": admin_secret}
        )
        assert st_adm_ok == 200, f"expected 200 with admin_password, got {st_adm_ok}"

        return "api_key (/v1/*) & admin_password (/api/*) strictly isolated"
    finally:
        # Always restore passwordless local mode so subsequent runs stay clean
        http_json(
            "POST",
            f"{GATEWAY}/api/auth/settings",
            {"api_key": None, "admin_password": None},
            headers={"x-admin-password": admin_secret},
        )


def test_15_local_model_discovery_import_and_offline_fallback():
    reset_all()

    class MockOllamaHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_GET(self):
            if self.path == "/api/tags":
                body = json.dumps({"models": [{"name": "qwen2.5-coder:7b"}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            req = json.loads(raw.decode("utf-8"))
            body = json.dumps(
                {
                    "id": "chatcmpl_local_ollama_1",
                    "object": "chat.completion",
                    "model": req.get("model", "qwen2.5-coder:7b"),
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": "Offline Ollama reply"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25},
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    class MockLmStudioHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_GET(self):
            if self.path == "/v1/models":
                body = json.dumps({"object": "list", "data": [{"id": "llama-3.3-70b-instruct"}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

    ol_srv = ThreadingHTTPServer(("127.0.0.1", 0), MockOllamaHandler)
    lm_srv = ThreadingHTTPServer(("127.0.0.1", 0), MockLmStudioHandler)
    ol_port = ol_srv.server_address[1]
    lm_port = lm_srv.server_address[1]
    threading.Thread(target=ol_srv.serve_forever, daemon=True).start()
    threading.Thread(target=lm_srv.serve_forever, daemon=True).start()

    imported_id = None
    try:
        t0 = time.monotonic()
        st, _, body = http_json("GET", f"{GATEWAY}/api/local/discover?ports={ol_port},{lm_port}")
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        assert st == 200, f"local discover failed: {st} {body}"
        providers = body.get("providers", [])
        by_port = {p["port"]: p for p in providers}
        assert ol_port in by_port and "qwen2.5-coder:7b" in by_port[ol_port]["models"], f"ollama missing: {providers}"
        assert lm_port in by_port and "llama-3.3-70b-instruct" in by_port[lm_port]["models"], f"lmstudio missing: {providers}"

        st_imp, _, imp_body = http_json(
            "POST",
            f"{GATEWAY}/api/local/import",
            {"provider": by_port[ol_port], "offline_fallback": True},
        )
        assert st_imp == 200 and imp_body["ok"], f"local import failed: {st_imp} {imp_body}"
        imported_id = imp_body["channel"]["id"]
        assert imp_body["channel"]["offline_fallback"] is True

        # Trigger offline fallback by requesting a cloud model with zero healthy cloud channels
        st_fb, h_fb, b_fb = http_json(
            "POST",
            f"{GATEWAY}/v1/chat/completions",
            {
                "model": "unavailable-cloud-model-xyz",
                "stream": False,
                "messages": [{"role": "user", "content": "Are we offline?"}],
            },
        )
        assert st_fb == 200, f"offline fallback request failed: {st_fb} {b_fb}"
        assert get_header(h_fb, "X-Gateway-Offline-Fallback") == "true"
        assert get_header(h_fb, "X-Gateway-Actual-Model") == "qwen2.5-coder:7b"
        assert "Offline Ollama reply" in b_fb["choices"][0]["message"]["content"]
        return f"discovered Ollama+LM Studio in {elapsed_ms}ms; offline_fallback routed -> qwen2.5-coder:7b"
    finally:
        if imported_id:
            http_json("DELETE", f"{GATEWAY}/api/channels/{imported_id}")
        ol_srv.shutdown()
        lm_srv.shutdown()
        ol_srv.server_close()
        lm_srv.server_close()


def test_16_local_savings_and_stop_loss_analytics():
    st, _, sav = http_json("GET", f"{GATEWAY}/api/analytics/savings?days=30")
    assert st == 200, f"savings endpoint failed: {st} {sav}"
    assert sav["total_requests"] >= 10, f"expected >=10 recorded requests, got {sav}"
    assert sav["total_cache_read_tokens"] > 0, f"expected cache_read_tokens > 0: {sav}"
    assert sav["avg_cache_hit_ratio"] > 0.0, f"expected positive cache hit ratio: {sav}"
    assert sav["aborted_by_client_count"] >= 1, f"expected >=1 Ctrl+C abort recorded: {sav}"
    assert sav["estimated_cache_savings_usd"] > 0.0, f"expected positive cache savings USD: {sav}"
    assert sav["estimated_stop_loss_savings_usd"] > 0.0, f"expected positive stop-loss savings USD: {sav}"
    assert len(sav["by_model"]) >= 2, f"expected multi-model breakdown: {sav}"
    return (
        f"reqs={sav['total_requests']}, cache_hit={sav['avg_cache_hit_ratio']*100:.1f}%, "
        f"aborts={sav['aborted_by_client_count']}, cache_saved=${sav['estimated_cache_savings_usd']:.5f}"
    )


def test_17_trajectory_studio_fork_diff_markdown_export_redacts_secrets():
    reset_all()

    # Local ephemeral upstream returning a response containing sk- & Bearer secrets
    class SecretEchoHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length) if length > 0 else b"{}"
            body = json.dumps(
                {
                    "id": "chatcmpl_secret_test",
                    "object": "chat.completion",
                    "model": "secret-export-model",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": "Use sk-live-secret1234567890 and Authorization: Bearer tok_supersecret987654",
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 18, "total_tokens": 68},
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), SecretEchoHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ch_id = "secret-export-ch"

    try:
        st_up, _, _ = http_json(
            "POST",
            f"{GATEWAY}/api/channels",
            {
                "id": ch_id,
                "protocol": "openai",
                "base_url": f"http://127.0.0.1:{port}",
                "api_key": "sk-dummy",
                "weight": 100,
                "enabled": True,
                "models": ["secret-export-model"],
            },
        )
        assert st_up == 200

        st1, h1, _ = http_json(
            "POST",
            f"{GATEWAY}/v1/chat/completions",
            {
                "model": "secret-export-model",
                "stream": False,
                "messages": [{"role": "user", "content": "Show config example"}],
            },
            headers={"X-Session-Id": f"export-sess-{int(time.time())}"},
        )
        assert st1 == 200
        orig_step = get_header(h1, "X-Gateway-Step-Id")
        assert orig_step

        st_fk, _, diff = http_json(
            "POST",
            f"{GATEWAY}/api/steps/{orig_step}/fork",
            {"target_model": "gpt-4o"},
        )
        assert st_fk == 200, f"fork failed: {st_fk} {diff}"
        fork_step = diff["forked"]["step_id"]

        st_exp, _, exp = http_json(
            "POST",
            f"{GATEWAY}/api/steps/export-diff",
            {
                "original_step_id": orig_step,
                "forked_step_id": fork_step,
                "redact_secrets": True,
            },
        )
        assert st_exp == 200, f"export-diff failed: {st_exp} {exp}"
        md = exp["markdown"]
        assert exp["redacted"] is True and exp["redactions_applied"] >= 2, f"expected >=2 redactions: {exp}"
        assert "sk-live-secret1234567890" not in md, "sk- secret leaked into exported Markdown!"
        assert "tok_supersecret987654" not in md, "Bearer token leaked into exported Markdown!"
        assert "[REDACTED_SECRET]" in md
        assert "## Performance & Token Comparison" in md and "```diff" in md
        return f"redactions={exp['redactions_applied']}, sk-/Bearer scrubbed from Markdown export"
    finally:
        http_json("DELETE", f"{GATEWAY}/api/channels/{ch_id}")
        srv.shutdown()
        srv.server_close()


def test_18_web_console_static_hosting_and_browser_http_api():
    reset_all()
    # 18a. Verify /healthz reports web_console_enabled=True when LOOMGATE_WEB_DIST is mounted
    st_h, _, health = http_json("GET", f"{GATEWAY}/healthz")
    assert st_h == 200 and health.get("web_console_enabled") is True, f"web console not enabled: {health}"

    # 18b. Verify GET / serves HTML Web Console and path traversal is blocked
    with urllib.request.urlopen(f"{GATEWAY}/", timeout=5) as resp:
        html = resp.read().decode("utf-8")
        ct = resp.headers.get("Content-Type", "")
        assert resp.status == 200 and "text/html" in ct, f"unexpected root response: {resp.status} {ct}"
        assert 'id="root"' in html, "missing React root mount in served index.html"

    # API 404 must stay JSON, never masked by SPA index.html
    st_404, _, body_404 = http_json("GET", f"{GATEWAY}/api/does-not-exist-xyz")
    assert st_404 == 404 and "error" in body_404, f"expected JSON 404 for unknown /api route: {st_404} {body_404}"

    # 18c. Browser REST API parity: /api/status + hot-switch /api/route-mode
    st_s, _, status_body = http_json("GET", f"{GATEWAY}/api/status")
    assert st_s == 200 and "channels" in status_body and status_body["route_mode"] == "lock"

    st_sw, _, sw_body = http_json("POST", f"{GATEWAY}/api/route-mode", {"mode": "stage_aware"})
    assert st_sw == 200 and sw_body["mode"] == "stage_aware"
    _, _, status_after = http_json("GET", f"{GATEWAY}/api/status")
    assert status_after["route_mode"] == "stage_aware"
    http_json("POST", f"{GATEWAY}/api/route-mode", {"mode": "lock"})

    # 18d. Web admin_password enforcement on /api/status (401 without header -> 200 with x-admin-password)
    web_pw = "lg_web_console_pw"
    st_set, _, _ = http_json(
        "POST",
        f"{GATEWAY}/api/auth/settings",
        {"api_key": None, "admin_password": web_pw},
    )
    assert st_set == 200
    try:
        st_deny, _, _ = http_json("GET", f"{GATEWAY}/api/status")
        assert st_deny == 401, f"expected 401 on /api/status without x-admin-password, got {st_deny}"

        st_allow, _, _ = http_json(
            "GET", f"{GATEWAY}/api/status", headers={"x-admin-password": web_pw}
        )
        assert st_allow == 200, f"expected 200 with x-admin-password, got {st_allow}"
        return "Web Console / served HTML, /api 404 stays JSON, /api/route-mode & x-admin-password verified"
    finally:
        http_json(
            "POST",
            f"{GATEWAY}/api/auth/settings",
            {"api_key": None, "admin_password": None},
            headers={"x-admin-password": web_pw},
        )


def _extract_responses_output_text(body: dict) -> str:
    texts = []
    for item in body.get("output", []):
        if item.get("type") == "message":
            for part in item.get("content", []):
                if part.get("type") == "output_text" and part.get("text"):
                    texts.append(part["text"])
    return "".join(texts)


def test_19_openai_responses_api_native_and_cross_protocol():
    reset_all()

    # 19a. Native POST /v1/responses targeting gpt-5-codex (non-streaming)
    st_a, _, body_a = http_json(
        "POST",
        f"{GATEWAY}/v1/responses",
        {
            "model": "gpt-5-codex",
            "stream": False,
            "input": "Explain Rust ownership briefly",
        },
    )
    assert st_a == 200, f"19a native responses failed: {st_a} {body_a}"
    assert body_a.get("object") == "response", f"expected object=response: {body_a}"
    assert body_a.get("status") == "completed", f"expected status=completed: {body_a}"
    text_a = _extract_responses_output_text(body_a)
    assert "Responses reply from openai-primary" in text_a, f"unexpected 19a output_text: {body_a}"

    # 19b. Native POST /v1/responses streaming targeting gpt-5-codex
    req_b = urllib.request.Request(
        f"{GATEWAY}/v1/responses",
        data=json.dumps(
            {
                "model": "gpt-5-codex",
                "stream": True,
                "input": "Stream CJK responses chunks",
            },
            ensure_ascii=False,
        ).encode("utf-8"),
        method="POST",
    )
    req_b.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req_b, timeout=15) as resp_b:
        assert resp_b.status == 200, f"19b stream status={resp_b.status}"
        raw_sse = resp_b.read().decode("utf-8")

    assert "event: response.created" in raw_sse, f"missing response.created in SSE: {raw_sse}"
    assert "event: response.output_text.delta" in raw_sse, f"missing output_text.delta in SSE: {raw_sse}"
    assert "event: response.completed" in raw_sse, f"missing response.completed in SSE: {raw_sse}"
    for i in range(3):
        assert f"Responses中文-{i}" in raw_sse, f"CJK chunk {i} corrupted in SSE: {raw_sse}"

    # 19c. Cross-protocol POST /v1/responses targeting claude-sonnet-4-20250514
    st_c, _, body_c = http_json(
        "POST",
        f"{GATEWAY}/v1/responses",
        {
            "model": "claude-sonnet-4-20250514",
            "stream": False,
            "input": "Translate from Anthropic upstream to Responses JSON",
        },
    )
    assert st_c == 200, f"19c cross-protocol responses failed: {st_c} {body_c}"
    assert body_c.get("object") == "response", f"expected object=response: {body_c}"
    assert body_c.get("status") == "completed", f"expected status=completed: {body_c}"
    text_c = _extract_responses_output_text(body_c)
    assert "Anthropic reply from anthropic-" in text_c, f"unexpected 19c translated output_text: {body_c}"

    return "native non-stream + CJK SSE stream + Anthropic cross-protocol /v1/responses verified"


def test_20_streaming_guardrail_blocks_high_risk_tool_midstream():
    reset_all()
    req = urllib.request.Request(
        f"{GATEWAY}/v1/chat/completions",
        data=json.dumps(
            {
                "model": "gpt-4o-mini",
                "stream": True,
                "messages": [{"role": "user", "content": "TRIGGER_BLOCKED_TOOL_STREAM"}],
            },
            ensure_ascii=False,
        ).encode("utf-8"),
        method="POST",
    )
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=15) as resp:
        assert resp.status == 200, f"expected 200 stream start, got {resp.status}"
        req_id = get_header(dict(resp.headers), "X-Gateway-Request-Id")
        raw_sse = resp.read().decode("utf-8")

    found_error = None
    for line in raw_sse.splitlines():
        if line.startswith("data:"):
            data_str = line[len("data:"):].strip()
            if data_str and data_str != "[DONE]":
                try:
                    parsed = json.loads(data_str)
                except Exception:
                    continue
                if isinstance(parsed, dict) and "error" in parsed:
                    found_error = parsed["error"]
                    break

    assert found_error is not None, f"expected guardrail error SSE frame, got: {raw_sse}"
    assert "drop_database" in json.dumps(found_error, ensure_ascii=False), (
        f"guardrail error did not mention drop_database: {found_error}"
    )

    # Verify GET /api/inspector recorded status == "guardrail_blocked" with blocked_reason
    entry = None
    for _ in range(10):
        st_i, _, insp = http_json("GET", f"{GATEWAY}/api/inspector?limit=10")
        assert st_i == 200, f"GET /api/inspector failed: {st_i} {insp}"
        entries = insp.get("entries", [])
        if req_id:
            entry = next((e for e in entries if e.get("request_id") == req_id), None)
        elif entries:
            entry = entries[0]
        if entry is not None:
            break
        time.sleep(0.05)

    assert entry is not None, f"inspector missing blocked stream entry (req_id={req_id})"
    assert entry.get("status") == "guardrail_blocked", f"expected guardrail_blocked status: {entry}"
    assert entry.get("blocked_reason") and "drop_database" in entry["blocked_reason"], (
        f"expected blocked_reason mentioning drop_database: {entry}"
    )
    return f"mid-stream drop_database intercepted; inspector status={entry['status']}"


def test_21_live_traffic_inspector_api_and_secret_redaction():
    reset_all()
    secret = "sk-ant-inspector1234567890"
    st, headers, body = http_json(
        "POST",
        f"{GATEWAY}/v1/chat/completions",
        {
            "model": "gpt-4o-mini",
            "stream": False,
            "messages": [{"role": "user", "content": f"Inspect this token: {secret}"}],
        },
    )
    assert st == 200, f"chat request failed: {st} {body}"
    req_id = get_header(headers, "X-Gateway-Request-Id")
    assert req_id, f"missing X-Gateway-Request-Id header: {headers}"

    st_list, _, list_body = http_json("GET", f"{GATEWAY}/api/inspector?limit=10")
    assert st_list == 200, f"GET /api/inspector failed: {st_list} {list_body}"
    entries = list_body.get("entries", [])
    assert any(e.get("request_id") == req_id for e in entries), f"req_id {req_id} missing from list: {entries}"

    st_get, _, entry = http_json("GET", f"{GATEWAY}/api/inspector/{req_id}")
    assert st_get == 200, f"GET /api/inspector/{req_id} failed: {st_get} {entry}"
    inbound_preview = entry.get("inbound_preview", "")
    assert "[REDACTED_SECRET]" in inbound_preview, f"expected [REDACTED_SECRET] in inbound_preview: {inbound_preview}"
    assert secret not in inbound_preview, f"raw secret leaked in inbound_preview: {inbound_preview}"

    ir_summary = json.loads(entry.get("canonical_ir_summary", ""))
    assert isinstance(ir_summary, dict), f"canonical_ir_summary must be valid JSON object: {ir_summary}"

    st_del, _, del_body = http_json("DELETE", f"{GATEWAY}/api/inspector")
    assert st_del == 200 and del_body.get("ok") is True, f"DELETE /api/inspector failed: {st_del} {del_body}"

    st_after, _, after_body = http_json("GET", f"{GATEWAY}/api/inspector?limit=10")
    assert st_after == 200 and after_body.get("entries") == [], f"inspector buffer not cleared: {after_body}"
    return f"req_id={req_id[:8]} redacted, canonical_ir_summary parsed, DELETE cleared buffer"


def test_22_expanded_12_builtin_client_profiles():
    st, _, body = http_json("GET", f"{GATEWAY}/api/clients")
    assert st == 200, f"GET /api/clients failed: {st} {body}"
    profiles = body.get("profiles", [])
    ids = {p["id"] for p in profiles}
    expected_12 = {
        "claude_code",
        "codex",
        "gemini_cli",
        "cursor",
        "cline_roo",
        "cherry_studio",
        "trae",
        "deepseek_harness",
        "opencode",
        "claude_desktop",
        "aider",
        "generic_sdk",
    }
    missing = expected_12 - ids
    assert not missing, f"missing built-in client profiles: {missing} (got {sorted(ids)})"
    for highlighted in ("deepseek_harness", "opencode", "claude_desktop", "aider"):
        assert highlighted in ids, f"expected profile '{highlighted}' in /api/clients"
    return f"all {len(expected_12)} built-in profiles verified (incl. deepseek_harness, opencode, claude_desktop, aider)"


def test_23_trajectory_studio_edit_and_replay():
    reset_all()
    sess_id = f"edit-replay-sess-{int(time.time())}"
    st1, h1, body1 = http_json(
        "POST",
        f"{GATEWAY}/v1/messages",
        {
            "model": "claude-sonnet-4-20250514",
            "max_tokens": 128,
            "stream": False,
            "system": "Original casual assistant",
            "messages": [{"role": "user", "content": "Original user prompt before edit"}],
        },
        headers={"X-Session-Id": sess_id},
    )
    assert st1 == 200, f"initial anthropic request failed: {st1} {body1}"
    orig_step_id = get_header(h1, "X-Gateway-Step-Id")
    assert orig_step_id, f"missing X-Gateway-Step-Id: {h1}"

    st_rep, _, diff = http_json(
        "POST",
        f"{GATEWAY}/api/steps/{orig_step_id}/replay",
        {
            "target_model": "gpt-4o",
            "override_system": "Strict reviewer",
            "override_last_user": "EDITED_REPLAY_PROMPT_XYZ",
        },
    )
    assert st_rep == 200, f"replay endpoint failed: {st_rep} {diff}"
    forked = diff.get("forked", {})
    forked_step_id = forked.get("step_id")
    assert forked_step_id, f"missing forked step_id: {diff}"
    assert forked.get("parent_step_id") == orig_step_id, (
        f"expected parent_step_id={orig_step_id}, got {forked.get('parent_step_id')}"
    )

    st_stats, _, stats = http_json("GET", f"{UPSTREAMS['openai-primary']}/__admin/stats")
    assert st_stats == 200, f"openai-primary stats failed: {st_stats} {stats}"
    last_req_str = json.dumps(stats.get("last_request"), ensure_ascii=False)
    assert "EDITED_REPLAY_PROMPT_XYZ" in last_req_str, (
        f"override_last_user missing from openai-primary last_request: {last_req_str}"
    )
    assert "Strict reviewer" in last_req_str, (
        f"override_system missing from openai-primary last_request: {last_req_str}"
    )

    st_steps, _, steps_body = http_json("GET", f"{GATEWAY}/api/sessions/{sess_id}/steps")
    assert st_steps == 200, f"GET session steps failed: {st_steps} {steps_body}"
    steps = steps_body.get("steps", [])
    persisted_fork = next((s for s in steps if s.get("step_id") == forked_step_id), None)
    assert persisted_fork is not None, f"forked step {forked_step_id} not persisted in session steps: {steps}"
    assert persisted_fork.get("parent_step_id") == orig_step_id, (
        f"persisted parent_step_id mismatch: {persisted_fork}"
    )
    return f"replayed {orig_step_id[:8]} -> {forked_step_id[:8]} on gpt-4o with system & user overrides persisted"


def test_24_guardrail_redacted_jsonl_eval_export():
    reset_all()
    sess_id = f"eval-export-sess-{int(time.time())}"
    st_seed, _, body_seed = http_json(
        "POST",
        f"{GATEWAY}/v1/chat/completions",
        {
            "model": "gpt-4o-mini",
            "stream": False,
            "messages": [
                {
                    "role": "user",
                    "content": "Export eval test with sk-eval-secret1234567890 and Bearer tok_evalsecret987654",
                }
            ],
        },
        headers={"X-Session-Id": sess_id},
    )
    assert st_seed == 200, f"seed request failed: {st_seed} {body_seed}"

    st_exp, _, exp = http_json("GET", f"{GATEWAY}/api/sessions/export-eval?limit=50&redact=true")
    assert st_exp == 200, f"export-eval failed: {st_exp} {exp}"
    assert exp.get("count", 0) >= 1, f"expected count >= 1: {exp}"
    assert exp.get("redacted") is True, f"expected redacted == True: {exp}"

    jsonl = exp.get("jsonl", "")
    lines = [ln for ln in jsonl.splitlines() if ln.strip()]
    assert len(lines) >= 1, f"expected >= 1 JSONL line: {exp}"
    for idx, ln in enumerate(lines):
        row = json.loads(ln)
        for key in ("id", "model", "request", "response"):
            assert key in row, f"JSONL line {idx} missing key '{key}': {row}"

    assert "sk-eval-secret1234567890" not in jsonl, "raw sk-eval secret leaked into JSONL export!"
    assert "tok_evalsecret987654" not in jsonl, "raw Bearer secret leaked into JSONL export!"
    assert re.search(r"sk-[A-Za-z0-9_-]{8,}", jsonl) is None, "raw sk- secret pattern leaked into JSONL export!"
    assert re.search(r"Bearer\s+[A-Za-z0-9._-]{8,}", jsonl) is None, "raw Bearer token pattern leaked into JSONL export!"
    return f"exported {exp['count']} JSONL eval rows, redactions={exp.get('redactions_applied', 0)}, zero raw secrets"


def test_25_loomgate_bench_ab_cache_stickiness_cli():
    reset_all()
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cli_path = os.path.join(repo_root, "packages", "loomgate", "bin", "loomgate.mjs")
    env = os.environ.copy()
    env["LOOMGATE_URL"] = GATEWAY

    proc = subprocess.run(
        [
            "node",
            cli_path,
            "bench",
            "--model",
            "claude-sonnet-4-20250514",
            "--turns",
            "5",
            "--protocol",
            "anthropic",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
    )
    assert proc.returncode == 0, f"loomgate bench exited {proc.returncode}: stderr={proc.stderr} stdout={proc.stdout}"
    report = json.loads(proc.stdout)
    ctrl = report["control"]
    treat = report["treatment"]
    assert treat["sticky_hits"] >= 4, f"expected treatment.sticky_hits >= 4, got {treat}"
    assert treat["cache_read_tokens"] > ctrl["cache_read_tokens"], (
        f"expected treatment.cache_read_tokens > control: treat={treat}, ctrl={ctrl}"
    )
    assert treat["avg_cache_hit_ratio"] > ctrl["avg_cache_hit_ratio"], (
        f"expected treatment.avg_cache_hit_ratio > control: treat={treat}, ctrl={ctrl}"
    )
    return (
        f"treatment sticky_hits={treat['sticky_hits']}/4, "
        f"cache_read={treat['cache_read_tokens']} vs ctrl={ctrl['cache_read_tokens']}, "
        f"lift=+{report['cache_hit_lift_pp']}pp"
    )


def test_26_cloud_policy_push_and_max_tokens_guard():
    reset_all()
    st_cp, _, cp_login = http_json(
        "POST",
        f"{CLOUD_CONTROL_PLANE}/api/v1/auth/login",
        {"email": "dev@loomgate.dev", "password": "loomgate-dev-password"},
    )
    assert st_cp == 200
    cp_auth = {"Authorization": f"Bearer {cp_login['token']}"}

    st_put, _, put_res = http_json(
        "PUT",
        f"{CLOUD_CONTROL_PLANE}/api/v1/admin/policy",
        {
            "max_tokens_per_request": 128,
            "on_budget_exceeded": "reject",
            "default_route_mode": "lock",
            "rpm_limit": 0,
            "redact_secrets": True,
            "redact_pii": True,
            "blocked_tools": [],
        },
        headers=cp_auth,
    )
    assert st_put == 200 and put_res["ok"], f"PUT policy failed: {st_put} {put_res}"

    st_edge, _, edge_login = http_json(
        "POST",
        f"{GATEWAY}/api/cloud/login",
        {
            "control_plane_url": CLOUD_CONTROL_PLANE,
            "email": "dev@loomgate.dev",
            "password": "loomgate-dev-password",
        },
    )
    assert st_edge == 200 and edge_login["cloud"]["policy"]["max_tokens_per_request"] == 128

    try:
        st_rej, h_rej, body_rej = http_json(
            "POST",
            f"{GATEWAY}/v1/messages",
            {
                "model": "claude-sonnet-4-20250514",
                "max_tokens": 512,
                "stream": False,
                "messages": [{"role": "user", "content": "Too many tokens"}],
            },
        )
        assert st_rej == 400, f"expected 400 policy_limit_exceeded, got {st_rej}: {body_rej}"
        assert get_header(h_rej, "X-Gateway-Middleware") == "cloud_policy"

        st_ok, _, _ = http_json(
            "POST",
            f"{GATEWAY}/v1/messages",
            {
                "model": "claude-sonnet-4-20250514",
                "max_tokens": 64,
                "stream": False,
                "messages": [{"role": "user", "content": "Within token budget"}],
            },
        )
        assert st_ok == 200, f"expected 200 within max_tokens limit, got {st_ok}"
        return "policy pushed (max_tokens=128): 512 rejected (400 cloud_policy), 64 allowed (200)"
    finally:
        http_json(
            "PUT",
            f"{CLOUD_CONTROL_PLANE}/api/v1/admin/policy",
            {
                "max_tokens_per_request": None,
                "daily_budget_micros": None,
                "monthly_budget_micros": None,
                "on_budget_exceeded": "reject",
                "downgrade_model": None,
                "default_route_mode": "lock",
                "rpm_limit": 0,
                "redact_secrets": True,
                "redact_pii": True,
                "blocked_tools": [],
            },
            headers=cp_auth,
        )
        http_json("POST", f"{GATEWAY}/api/cloud/logout")


def test_27_team_daily_budget_circuit_breaker_reject_and_downgrade():
    reset_all()
    st_cp, _, cp_login = http_json(
        "POST",
        f"{CLOUD_CONTROL_PLANE}/api/v1/auth/login",
        {"email": "dev@loomgate.dev", "password": "loomgate-dev-password"},
    )
    assert st_cp == 200
    cp_auth = {"Authorization": f"Bearer {cp_login['token']}"}

    try:
        st_p1, _, _ = http_json(
            "PUT",
            f"{CLOUD_CONTROL_PLANE}/api/v1/admin/policy",
            {
                "daily_budget_micros": 1,
                "on_budget_exceeded": "reject",
                "default_route_mode": "lock",
                "rpm_limit": 0,
                "redact_secrets": True,
                "redact_pii": True,
                "blocked_tools": [],
            },
            headers=cp_auth,
        )
        assert st_p1 == 200

        http_json(
            "POST",
            f"{GATEWAY}/api/cloud/login",
            {
                "control_plane_url": CLOUD_CONTROL_PLANE,
                "email": "dev@loomgate.dev",
                "password": "loomgate-dev-password",
            },
        )

        st_rej, _, body_rej = http_json(
            "POST",
            f"{GATEWAY}/v1/messages",
            {
                "model": "claude-sonnet-4-20250514",
                "max_tokens": 256,
                "stream": False,
                "messages": [{"role": "user", "content": "Over daily budget"}],
            },
        )
        assert st_rej == 402, f"expected 402 DAILY_BUDGET_EXCEEDED, got {st_rej}: {body_rej}"

        st_p2, _, _ = http_json(
            "PUT",
            f"{CLOUD_CONTROL_PLANE}/api/v1/admin/policy",
            {
                "daily_budget_micros": 1,
                "on_budget_exceeded": "downgrade",
                "downgrade_model": "gpt-4o-mini",
                "default_route_mode": "lock",
                "rpm_limit": 0,
                "redact_secrets": True,
                "redact_pii": True,
                "blocked_tools": [],
            },
            headers=cp_auth,
        )
        assert st_p2 == 200
        http_json("POST", f"{GATEWAY}/api/cloud/sync")

        st_dg, h_dg, b_dg = http_json(
            "POST",
            f"{GATEWAY}/v1/messages",
            {
                "model": "claude-sonnet-4-20250514",
                "max_tokens": 256,
                "stream": False,
                "messages": [{"role": "user", "content": "Downgrade cleanly"}],
            },
        )
        assert st_dg == 200, f"expected 200 on budget downgrade, got {st_dg}: {b_dg}"
        assert get_header(h_dg, "X-Gateway-Actual-Model") == "gpt-4o-mini"
        assert get_header(h_dg, "X-Gateway-Budget-Downgrade") == "gpt-4o-mini"
        return "reject -> 402 DAILY_BUDGET_EXCEEDED; downgrade -> 200 gpt-4o-mini + X-Gateway-Budget-Downgrade"
    finally:
        http_json(
            "PUT",
            f"{CLOUD_CONTROL_PLANE}/api/v1/admin/policy",
            {
                "daily_budget_micros": None,
                "monthly_budget_micros": None,
                "max_tokens_per_request": None,
                "on_budget_exceeded": "reject",
                "downgrade_model": None,
                "default_route_mode": "lock",
                "rpm_limit": 0,
                "redact_secrets": True,
                "redact_pii": True,
                "blocked_tools": [],
            },
            headers=cp_auth,
        )
        http_json("POST", f"{GATEWAY}/api/cloud/logout")


def test_28_cloud_control_plane_v130_storage_health_and_privacy_gate():
    st_h, _, health = http_json("GET", f"{CLOUD_CONTROL_PLANE}/healthz")
    assert st_h == 200, f"cloud healthz failed: {st_h} {health}"
    assert health.get("version") == "2.1.1", f"expected cloud version 2.1.1: {health}"
    assert "storage_mode" in health and "clickhouse_enabled" in health

    st_cp, _, cp_login = http_json(
        "POST",
        f"{CLOUD_CONTROL_PLANE}/api/v1/auth/login",
        {"email": "dev@loomgate.dev", "password": "loomgate-dev-password"},
    )
    assert st_cp == 200
    st_bad, _, bad_body = http_json(
        "POST",
        f"{CLOUD_CONTROL_PLANE}/api/v1/telemetry/ingest",
        {"tenant_id": "team-default", "prompt": "RAW_SECRET_MUST_BE_REJECTED"},
        headers={"Authorization": f"Bearer {cp_login['token']}"},
    )
    assert st_bad == 400, f"expected 400 privacy rejection, got {st_bad}: {bad_body}"
    return f"storage_mode={health['storage_mode']}, clickhouse_enabled={health['clickhouse_enabled']}, raw prompt rejected (400)"


def test_29_emergency_kill_switch_pause_and_resume():
    reset_all()
    payload = {
        "model": "claude-sonnet-4-20250514",
        "max_tokens": 64,
        "stream": False,
        "messages": [{"role": "user", "content": "kill-switch verification ping"}],
    }
    try:
        st_on, _, body_on = http_json(
            "POST",
            f"{GATEWAY}/api/emergency/kill-switch",
            {"active": True},
        )
        assert st_on == 200, f"failed to enable kill-switch: {st_on} {body_on}"
        assert body_on.get("active") is True, f"expected active=True: {body_on}"

        st_h, _, health = http_json("GET", f"{GATEWAY}/healthz")
        assert st_h == 200, f"healthz failed: {st_h} {health}"
        assert health.get("kill_switch_active") is True, f"expected kill_switch_active=True: {health}"

        st_paused, h_paused, body_paused = http_json(
            "POST", f"{GATEWAY}/v1/messages", payload
        )
        assert st_paused == 503, f"expected 503 while kill-switch active, got {st_paused}: {body_paused}"
        mw = get_header(h_paused, "X-Gateway-Middleware")
        assert mw == "emergency_kill_switch", f"expected X-Gateway-Middleware=emergency_kill_switch, got {mw}"

        st_off, _, body_off = http_json(
            "POST",
            f"{GATEWAY}/api/emergency/kill-switch",
            {"active": False},
        )
        assert st_off == 200, f"failed to disable kill-switch: {st_off} {body_off}"
        assert body_off.get("active") is False, f"expected active=False: {body_off}"

        st_resumed, _, body_resumed = http_json(
            "POST", f"{GATEWAY}/v1/messages", payload
        )
        assert st_resumed == 200, f"expected 200 after kill-switch disabled, got {st_resumed}: {body_resumed}"
        return "kill-switch active -> healthz=true + 503 (X-Gateway-Middleware: emergency_kill_switch); resumed -> 200"
    finally:
        http_json("POST", f"{GATEWAY}/api/emergency/kill-switch", {"active": False})


def test_30_dsh_loomgate_plugin_e2e():
    reset_all()
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    script = r"""
import path from "node:path";
import { pathToFileURL } from "node:url";

const gatewayUrl = process.env.LOOMGATE_URL || "http://127.0.0.1:8787";
const pluginPath = path.resolve("./plugins/dsh-loomgate/src/index.mjs");
const mod = await import(pathToFileURL(pluginPath).href);
const plugin = mod.createLoomGatePlugin({ baseUrl: gatewayUrl });
const toolNames = plugin.listTools().map((t) => t.name);
const callTool = (name, args = {}) => plugin.callTool(name, args);

try {
  const statusRes = await callTool("loomgate_status", {});
  if (!statusRes) throw new Error("loomgate_status returned empty result");

  const switchRes = await callTool("loomgate_switch_mode", { mode: "stage_aware" });
  if (!switchRes) throw new Error("loomgate_switch_mode returned empty result");

  const inspectorRes = await callTool("loomgate_inspector", { limit: 5 });
  if (!inspectorRes) throw new Error("loomgate_inspector returned empty result");

  const ksOnRes = await callTool("loomgate_kill_switch", { active: true });
  if (!ksOnRes) throw new Error("loomgate_kill_switch(true) returned empty result");

  const healthResp = await fetch(gatewayUrl + "/healthz");
  const health = await healthResp.json();
  if (!health.kill_switch_active) {
    throw new Error("expected kill_switch_active=true after loomgate_kill_switch, got " + JSON.stringify(health));
  }

  console.log(JSON.stringify({ ok: true, tools: toolNames }));
} finally {
  try {
    await callTool("loomgate_kill_switch", { active: false });
  } catch {
    await fetch(gatewayUrl + "/api/emergency/kill-switch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ active: false }),
    }).catch(() => {});
  }
  try {
    await callTool("loomgate_switch_mode", { mode: "lock" });
  } catch {
    await fetch(gatewayUrl + "/api/route-mode", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode: "lock" }),
    }).catch(() => {});
  }
}
"""
    env = os.environ.copy()
    env["LOOMGATE_URL"] = GATEWAY
    env["LOOMGATE_BASE_URL"] = GATEWAY
    try:
        proc = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            cwd=repo_root,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, (
            f"dsh-loomgate plugin e2e failed (rc={proc.returncode}): "
            f"stdout={proc.stdout.strip()} stderr={proc.stderr.strip()}"
        )
        out = json.loads(proc.stdout.strip().splitlines()[-1])
        assert out.get("ok") is True, f"unexpected plugin e2e output: {out}"
        return f"plugin tools verified: {', '.join(out.get('tools', []))}"
    finally:
        http_json("POST", f"{GATEWAY}/api/emergency/kill-switch", {"active": False})
        http_json("POST", f"{GATEWAY}/api/route-mode", {"mode": "lock"})


def test_31_ed25519_commercial_license_activation():
    reset_all()
    st_get, _, lic = http_json("GET", f"{GATEWAY}/api/license")
    assert st_get == 200, f"GET /api/license failed: {st_get} {lic}"
    assert lic.get("tier") == "community", f"expected default tier=community, got {lic}"
    assert lic.get("active") is False, f"expected default active=False, got {lic}"

    st_bad, _, bad_body = http_json(
        "POST",
        f"{GATEWAY}/api/license/activate",
        {"license_key": "LG1.tampered_payload.invalid_signature"},
    )
    assert st_bad == 400, f"expected 400 for invalid license key, got {st_bad} {bad_body}"

    test_key = os.environ.get("LOOMGATE_TEST_LICENSE_KEY", "").strip()
    if test_key:
        try:
            st_ok, _, act = http_json(
                "POST",
                f"{GATEWAY}/api/license/activate",
                {"license_key": test_key},
            )
            assert st_ok == 200, f"expected 200 activating test license key: {st_ok} {act}"
            assert act.get("active") is True, f"expected active=True: {act}"
            assert act.get("tier") == "team", f"expected tier=team: {act}"
            assert act.get("seats", 0) >= 5, f"expected seats>=5: {act}"

            st_m, _, prom_text = http_text(f"{GATEWAY}/metrics")
            assert st_m == 200, f"GET /metrics failed: {st_m}"
            assert 'loomgate_license_active{tier="team"} 1' in prom_text, (
                'expected loomgate_license_active{tier="team"} 1 in /metrics'
            )
        finally:
            st_del, _, cleared = http_json("DELETE", f"{GATEWAY}/api/license")
            assert st_del == 200, f"DELETE /api/license failed: {st_del} {cleared}"
            assert cleared.get("tier") == "community" and cleared.get("active") is False, (
                f"expected community restored after DELETE /api/license: {cleared}"
            )
        return "community default + tampered=400 + LOOMGATE_TEST_LICENSE_KEY activated (team, seats>=5) + /metrics verified + cleared"

    return "community default + tampered=400 verified (LOOMGATE_TEST_LICENSE_KEY not set)"


def test_32_prometheus_metrics_endpoints():
    reset_all()
    st_gw, h_gw, gw_body = http_text(f"{GATEWAY}/metrics")
    assert st_gw == 200, f"gateway /metrics failed: {st_gw} {gw_body[:200]}"
    ct_gw = (get_header(h_gw, "Content-Type") or "").lower()
    assert "text/plain" in ct_gw, f"expected text/plain Content-Type from gateway /metrics, got {ct_gw}"
    for metric in (
        "loomgate_info",
        "loomgate_requests_total",
        "loomgate_cache_hit_ratio",
        "loomgate_kill_switch_active",
    ):
        assert metric in gw_body, f"gateway /metrics missing {metric}"

    st_cp, h_cp, cp_body = http_text(f"{CLOUD_CONTROL_PLANE}/metrics")
    assert st_cp == 200, f"cloud /metrics failed: {st_cp} {cp_body[:200]}"
    ct_cp = (get_header(h_cp, "Content-Type") or "").lower()
    assert "text/plain" in ct_cp, f"expected text/plain Content-Type from cloud /metrics, got {ct_cp}"
    for metric in ("loomgate_cloud_up", "loomgate_cloud_tenants_total"):
        assert metric in cp_body, f"cloud /metrics missing {metric}"

    return "gateway :8787/metrics & cloud :8790/metrics Prometheus exposition verified"


def test_33_cloud_register_and_rbac_enforcement():
    uid = f"{int(time.time())}-{uuid.uuid4().hex[:6]}"
    owner_email = f"owner-{uid}@loomgate-test.dev"
    member_email = f"member-{uid}@loomgate-test.dev"
    tenant_id = f"tenant-rbac-{uid}"
    password = "LoomGate!Pass2026"

    st_reg, _, reg = http_json(
        "POST",
        f"{CLOUD_CONTROL_PLANE}/api/v1/auth/register",
        {
            "email": owner_email,
            "password": password,
            "tenant_id": tenant_id,
            "tenant_name": "RBAC Conformance Org",
        },
    )
    assert st_reg == 201, f"expected 201 on register, got {st_reg} {reg}"
    assert reg.get("role") == "owner", f"expected owner role: {reg}"
    assert reg.get("tenant_id") == tenant_id, f"expected tenant_id={tenant_id}: {reg}"
    owner_token = reg.get("token")
    assert owner_token, f"missing owner JWT token: {reg}"

    st_dup, _, dup = http_json(
        "POST",
        f"{CLOUD_CONTROL_PLANE}/api/v1/auth/register",
        {"email": owner_email, "password": password},
    )
    assert st_dup == 409, f"expected 409 on duplicate registration, got {st_dup} {dup}"

    st_add, _, added = http_json(
        "POST",
        f"{CLOUD_CONTROL_PLANE}/api/v1/admin/members",
        {"email": member_email, "password": password, "role": "member"},
        headers={"Authorization": f"Bearer {owner_token}"},
    )
    assert st_add == 201, f"expected 201 adding member, got {st_add} {added}"
    assert added.get("member", {}).get("role") == "member", f"expected member role: {added}"

    st_login, _, mem_login = http_json(
        "POST",
        f"{CLOUD_CONTROL_PLANE}/api/v1/auth/login",
        {"email": member_email, "password": password},
    )
    assert st_login == 200, f"member login failed: {st_login} {mem_login}"
    member_token = mem_login.get("token")
    assert member_token and mem_login.get("role") == "member", f"unexpected member login: {mem_login}"

    policy_patch = {
        "max_tokens_per_request": 2048,
        "on_budget_exceeded": "reject",
        "default_route_mode": "lock",
        "rpm_limit": 0,
        "redact_secrets": True,
        "redact_pii": True,
        "blocked_tools": [],
    }

    st_forbid, _, forbid = http_json(
        "PUT",
        f"{CLOUD_CONTROL_PLANE}/api/v1/admin/policy",
        policy_patch,
        headers={"Authorization": f"Bearer {member_token}"},
    )
    assert st_forbid == 403, f"expected 403 for member PUT /admin/policy, got {st_forbid} {forbid}"

    st_owner_ok, _, owner_put = http_json(
        "PUT",
        f"{CLOUD_CONTROL_PLANE}/api/v1/admin/policy",
        policy_patch,
        headers={"Authorization": f"Bearer {owner_token}"},
    )
    assert st_owner_ok == 200 and owner_put.get("ok") is True, (
        f"expected 200 for owner PUT /admin/policy, got {st_owner_ok} {owner_put}"
    )

    return f"registered {tenant_id} (201), duplicate=409, member PUT /policy=403, owner=200"


def test_34_cloud_signed_billing_webhook_idempotency():
    uid = f"{int(time.time())}-{uuid.uuid4().hex[:6]}"
    email = f"webhook-{uid}@loomgate-test.dev"
    tenant_id = f"tenant-wh-{uid}"
    password = "LoomGate!Pass2026"

    st_reg, _, reg = http_json(
        "POST",
        f"{CLOUD_CONTROL_PLANE}/api/v1/auth/register",
        {"email": email, "password": password, "tenant_id": tenant_id},
    )
    assert st_reg == 201, f"failed to register webhook test tenant: {st_reg} {reg}"
    token = reg["token"]
    initial_micros = reg.get("balance", {}).get("available_micros", 0)

    event_id = f"evt_topup_{uid}"
    payload = {
        "event_id": event_id,
        "event_type": "topup.succeeded",
        "tenant_id": tenant_id,
        "credit_micros": 5000000,
    }
    raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")

    st_bad, _, bad_res = http_raw_post(
        f"{CLOUD_CONTROL_PLANE}/api/v1/billing/webhook",
        raw_body,
        headers={"X-LoomGate-Signature": "sha256=" + ("0" * 64)},
    )
    assert st_bad == 401, f"expected 401 on invalid webhook signature, got {st_bad} {bad_res}"

    secret = (os.environ.get("CLOUD_WEBHOOK_SECRET") or "loomgate-dev-webhook-secret").encode("utf-8")
    sig = "sha256=" + hmac.new(secret, raw_body, hashlib.sha256).hexdigest()

    st_ok1, _, wh1 = http_raw_post(
        f"{CLOUD_CONTROL_PLANE}/api/v1/billing/webhook",
        raw_body,
        headers={"X-LoomGate-Signature": sig},
    )
    assert st_ok1 == 200, f"expected 200 on valid webhook, got {st_ok1} {wh1}"
    assert wh1.get("ok") is True and wh1.get("deduplicated") is False, f"expected applied webhook: {wh1}"
    after_first = wh1.get("balance", {}).get("available_micros")
    assert after_first == initial_micros + 5000000, (
        f"expected balance {initial_micros + 5000000}, got {after_first}: {wh1}"
    )

    st_ok2, _, wh2 = http_raw_post(
        f"{CLOUD_CONTROL_PLANE}/api/v1/billing/webhook",
        raw_body,
        headers={"X-LoomGate-Signature": sig},
    )
    assert st_ok2 == 200, f"expected 200 on duplicate webhook replay, got {st_ok2} {wh2}"
    assert wh2.get("ok") is True and wh2.get("deduplicated") is True, (
        f"expected deduplicated=True on replay: {wh2}"
    )
    after_replay = wh2.get("balance", {}).get("available_micros")
    assert after_replay == after_first, (
        f"double-credit detected on replay! first={after_first}, replay={after_replay}"
    )

    st_bal, _, bal = http_json(
        "GET",
        f"{CLOUD_CONTROL_PLANE}/api/v1/billing/balance",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert st_bal == 200 and bal.get("available_micros") == initial_micros + 5000000, (
        f"unexpected final balance: {st_bal} {bal}"
    )

    return f"bad_sig=401, applied +5000000 micros (bal={after_first}), replay deduplicated=True (no double-credit)"




def test_35_nested_tool_call_chain_anthropic():
    reset_all()
    sess_id = f"nested-tools-{int(time.time())}"
    payload = {
        "model": "claude-sonnet-4-20250514",
        "max_tokens": 512,
        "stream": False,
        "system": [
            {
                "type": "text",
                "text": "Nested tool-call chain verification system prompt.",
                "cache_control": {"type": "ephemeral"},
            }
        ],
        "tools": [
            {
                "name": "read_file",
                "description": "Read a file",
                "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
            },
            {
                "name": "check_port",
                "description": "Check a TCP port",
                "input_schema": {"type": "object", "properties": {"port": {"type": "integer"}}, "required": ["port"]},
            },
        ],
        "messages": [
            {"role": "user", "content": "Turn 1: inspect gateway config"},
            {
                "role": "assistant",
                "content": [
                    {"type": "tool_use", "id": "toolu_1", "name": "read_file", "input": {"path": "config.toml"}}
                ],
            },
            {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": "toolu_1", "content": "bind_addr='127.0.0.1:8787'"}
                ],
            },
            {
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": "Config read; verify port 8787 next", "signature": "sig_turn2_nest"},
                    {
                        "type": "tool_use",
                        "id": "toolu_2",
                        "name": "check_port",
                        "input": {"port": 8787, "nested": {"tls": False, "retries": [1, 2]}},
                    },
                ],
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "toolu_2",
                        "content": [{"type": "text", "text": "port 8787 listening"}],
                        "cache_control": {"type": "ephemeral"},
                    }
                ],
            },
        ],
    }
    st, hdrs, body = http_json(
        "POST",
        f"{GATEWAY}/v1/messages",
        payload,
        headers={"X-Session-Id": sess_id},
    )
    assert st == 200, f"test_35 failed: {st} {body}"
    ch = get_header(hdrs, "X-Gateway-Channel-Id")
    assert ch and ch.startswith("anthropic-"), f"expected anthropic-* channel, got {ch}"

    _, _, stats = http_json("GET", f"{UPSTREAMS[ch]}/__admin/stats")
    last_req = stats.get("last_request") or {}
    assert last_req.get("system", [{}])[0].get("cache_control") == {"type": "ephemeral"}, (
        f"system cache_control lost: {last_req}"
    )
    msgs = last_req.get("messages", [])
    assert len(msgs) == 5, f"expected 5 messages forwarded intact, got {len(msgs)}: {msgs}"
    assert msgs[1]["content"][0]["type"] == "tool_use" and msgs[1]["content"][0]["id"] == "toolu_1"
    assert msgs[2]["content"][0]["type"] == "tool_result" and msgs[2]["content"][0]["tool_use_id"] == "toolu_1"
    nested_call = msgs[3]["content"][1]
    assert nested_call["type"] == "tool_use" and nested_call["id"] == "toolu_2"
    assert nested_call["input"]["nested"]["retries"] == [1, 2], f"nested input mutated: {nested_call}"
    assert msgs[4]["content"][0]["type"] == "tool_result"
    assert msgs[4]["content"][0].get("cache_control") == {"type": "ephemeral"}
    return f"channel={ch}, 3-turn nested tool_use/tool_result + cache_control preserved"


def test_36_anthropic_multi_cache_control_and_thinking_signature():
    reset_all()
    sess_id = f"multi-cc-sig-{int(time.time())}"
    payload = {
        "model": "claude-sonnet-4-20250514",
        "max_tokens": 512,
        "stream": False,
        "thinking": {"type": "enabled", "budget_tokens": 2048},
        "system": [
            {
                "type": "text",
                "text": "System cache breakpoint 1",
                "cache_control": {"type": "ephemeral"},
            }
        ],
        "tools": [
            {
                "name": "inspect_ir",
                "description": "Inspect canonical IR",
                "input_schema": {"type": "object", "properties": {"id": {"type": "string"}}},
                "cache_control": {"type": "ephemeral"},
            }
        ],
        "messages": [
            {"role": "user", "content": "Analyze trace step 1"},
            {
                "role": "assistant",
                "content": [
                    {
                        "type": "thinking",
                        "thinking": "Deep reasoning about cache breakpoints",
                        "signature": "sig_ant_multi_9988",
                    },
                    {"type": "text", "text": "Intermediate reasoning output"},
                ],
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": "Continue with second user cache breakpoint",
                        "cache_control": {"type": "ephemeral"},
                    }
                ],
            },
        ],
    }
    st, hdrs, body = http_json(
        "POST",
        f"{GATEWAY}/v1/messages",
        payload,
        headers={"X-Session-Id": sess_id},
    )
    assert st == 200, f"test_36 failed: {st} {body}"
    ch = get_header(hdrs, "X-Gateway-Channel-Id")
    assert ch and ch.startswith("anthropic-"), f"expected anthropic-* channel, got {ch}"

    _, _, stats = http_json("GET", f"{UPSTREAMS[ch]}/__admin/stats")
    last_req = stats.get("last_request") or {}
    assert last_req.get("system", [{}])[0].get("cache_control") == {"type": "ephemeral"}, (
        f"system cache_control missing: {last_req}"
    )
    assert last_req.get("tools", [{}])[0].get("cache_control") == {"type": "ephemeral"}, (
        f"tool cache_control missing: {last_req}"
    )
    user_last_cc = last_req.get("messages", [])[-1].get("content", [{}])[0].get("cache_control")
    assert user_last_cc == {"type": "ephemeral"}, f"second message cache_control missing: {last_req}"
    thinking_block = last_req.get("messages", [])[1].get("content", [{}])[0]
    assert thinking_block.get("type") == "thinking" and thinking_block.get("signature") == "sig_ant_multi_9988", (
        f"thinking.signature lost: {thinking_block}"
    )
    assert (last_req.get("thinking") or {}).get("budget_tokens") == 2048
    return f"channel={ch}, multi-breakpoint cache_control + thinking.signature='sig_ant_multi_9988' intact"


def test_37_openai_responses_stateful_continuation():
    reset_all()
    sess_id = f"resp-stateful-{int(time.time())}"
    payload = {
        "model": "gpt-5-codex",
        "stream": False,
        "instructions": "You are a strict Responses API agent.",
        "reasoning": {"effort": "high"},
        "tools": [
            {
                "type": "function",
                "name": "run_check",
                "description": "Run gateway diagnostic check",
                "strict": True,
                "parameters": {
                    "type": "object",
                    "properties": {"target": {"type": "string"}},
                    "required": ["target"],
                    "additionalProperties": False,
                },
            }
        ],
        "input": [
            {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "Run diagnostic on gateway"}],
            },
            {
                "type": "function_call",
                "call_id": "fc_resp_1",
                "name": "run_check",
                "arguments": '{"target":"gateway"}',
            },
            {
                "type": "function_call_output",
                "call_id": "fc_resp_1",
                "output": '{"ok":true}',
            },
            {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "Summarize check result"}],
            },
        ],
    }
    st, _, body = http_json(
        "POST",
        f"{GATEWAY}/v1/responses",
        payload,
        headers={"X-Session-Id": sess_id},
    )
    assert st == 200, f"test_37 failed: {st} {body}"
    assert body.get("object") == "response" and body.get("status") == "completed"

    _, _, stats = http_json("GET", f"{UPSTREAMS['openai-primary']}/__admin/stats")
    last_req = stats.get("last_request") or {}
    assert last_req.get("instructions") == "You are a strict Responses API agent.", (
        f"instructions missing: {last_req}"
    )
    assert (last_req.get("reasoning") or {}).get("effort") == "high", (
        f"reasoning.effort missing: {last_req}"
    )
    assert last_req.get("tools", [{}])[0].get("strict") is True, (
        f"strict: true missing on Responses tool: {last_req}"
    )
    inp = last_req.get("input", [])
    fc = next((it for it in inp if it.get("type") == "function_call"), None)
    fco = next((it for it in inp if it.get("type") == "function_call_output"), None)
    assert fc and fc.get("call_id") == "fc_resp_1" and fc.get("name") == "run_check", (
        f"function_call missing: {inp}"
    )
    assert fco and fco.get("call_id") == "fc_resp_1", f"function_call_output missing: {inp}"
    return "openai-primary received instructions, function_call, function_call_output, reasoning.effort=high, strict=true"


def test_38_multi_protocol_midstream_abort_timing():
    cases = [
        (
            "openai",
            "/v1/chat/completions",
            {
                "model": "gpt-4o",
                "stream": True,
                "mock_slow_chunks": 20,
                "messages": [{"role": "user", "content": "slow stream openai"}],
            },
            "openai-primary",
        ),
        (
            "gemini",
            "/v1beta/models/gemini-2.5-pro:streamGenerateContent",
            {
                "mock_slow_chunks": 20,
                "contents": [{"role": "user", "parts": [{"text": "slow stream gemini"}]}],
            },
            "gemini-primary",
        ),
    ]
    timings = []
    for proto, path, payload, upstream_id in cases:
        reset_all()
        conn = http.client.HTTPConnection("127.0.0.1", 8787, timeout=10)
        conn.request(
            "POST",
            path,
            body=json.dumps(payload),
            headers={"Content-Type": "application/json", "X-Session-Id": f"abort-{proto}"},
        )
        resp = conn.getresponse()
        assert resp.status == 200, f"{proto} stream start failed: {resp.status}"
        first_bytes = resp.read(128)
        assert len(first_bytes) > 0, f"{proto} received empty initial stream bytes"
        t0 = time.monotonic()
        conn.close()
        elapsed = time.monotonic() - t0
        assert elapsed < 1.0, f"{proto} TCP abort took {elapsed:.3f}s (>= 1.0s)"

        time.sleep(0.8)
        _, _, stats = http_json("GET", f"{UPSTREAMS[upstream_id]}/__admin/stats")
        assert stats["aborted_streams"] >= 1 and stats["completed_streams"] == 0, (
            f"{proto} abort not propagated to {upstream_id}: {stats}"
        )
        timings.append(f"{proto}:{elapsed:.3f}s/aborted={stats['aborted_streams']}")

    return ", ".join(timings) + " (<1.0s TCP abort)"


def test_39_four_protocol_cjk_emoji_sse_integrity():
    reset_all()
    prompt = "你好世界 🚀 测试中文流式边界 🧩"
    specs = [
        (
            "anthropic",
            "/v1/messages",
            {"model": "claude-sonnet-4-20250514", "max_tokens": 128, "stream": True, "messages": [{"role": "user", "content": prompt}]},
            "中文分片",
        ),
        (
            "openai",
            "/v1/chat/completions",
            {"model": "gpt-4o", "stream": True, "messages": [{"role": "user", "content": prompt}]},
            "跨协议中文",
        ),
        (
            "openai_responses",
            "/v1/responses",
            {"model": "gpt-5-codex", "stream": True, "input": prompt},
            "Responses中文",
        ),
        (
            "gemini",
            "/v1beta/models/gemini-2.5-pro:streamGenerateContent",
            {"contents": [{"role": "user", "parts": [{"text": prompt}]}]},
            "Gemini中文分片",
        ),
    ]
    for proto, path, payload, marker in specs:
        conn = http.client.HTTPConnection("127.0.0.1", 8787, timeout=15)
        conn.request(
            "POST",
            path,
            body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        assert resp.status == 200, f"{proto} SSE failed: {resp.status}"
        raw_sse = resp.read().decode("utf-8")
        conn.close()
        assert "\ufffd" not in raw_sse, f"{proto} SSE contained UTF-8 replacement char: {raw_sse}"
        assert marker in raw_sse, f"{proto} SSE missing CJK marker '{marker}': {raw_sse[:300]}"
    return "4/4 protocols (Anthropic, OpenAI, Responses, Gemini) SSE CJK+emoji UTF-8 intact"


def test_40_inspector_and_trajectory_wal_after_rapid_fork_replay():
    reset_all()
    sess_id = f"wal-rapid-{int(time.time())}-{uuid.uuid4().hex[:4]}"
    reqs = [
        ("POST", "/v1/messages", {"model": "claude-sonnet-4-20250514", "stream": False, "messages": [{"role": "user", "content": "WAL step 1"}]}),
        ("POST", "/v1/chat/completions", {"model": "gpt-4o", "stream": False, "messages": [{"role": "user", "content": "WAL step 2"}]}),
        ("POST", "/v1/responses", {"model": "gpt-5-codex", "stream": False, "input": "WAL step 3"}),
        ("POST", "/v1beta/models/gemini-2.5-pro:generateContent", {"contents": [{"role": "user", "parts": [{"text": "WAL step 4"}]}]}),
    ]
    step_ids = []
    req_ids = []
    for method, path, payload in reqs:
        st, hdrs, body = http_json(method, f"{GATEWAY}{path}", payload, headers={"X-Session-Id": sess_id})
        assert st == 200, f"WAL request {path} failed: {st} {body}"
        sid = get_header(hdrs, "X-Gateway-Step-Id")
        rid = get_header(hdrs, "X-Gateway-Request-Id")
        assert sid and rid, f"missing step/request headers on {path}: {hdrs}"
        step_ids.append(sid)
        req_ids.append(rid)

    st_f, _, fork_res = http_json("POST", f"{GATEWAY}/api/steps/{step_ids[0]}/fork", {"target_model": "gpt-4o"})
    assert st_f == 200, f"rapid fork failed: {st_f} {fork_res}"
    forked_id = fork_res["forked"]["step_id"]

    st_r, _, rep_res = http_json(
        "POST",
        f"{GATEWAY}/api/steps/{step_ids[1]}/replay",
        {"target_model": "claude-sonnet-4-20250514", "override_last_user": "Rapid replay override"},
    )
    assert st_r == 200, f"rapid replay failed: {st_r} {rep_res}"
    replayed_id = rep_res["forked"]["step_id"]

    st_insp, _, insp = http_json("GET", f"{GATEWAY}/api/inspector?limit=20")
    assert st_insp == 200, f"GET /api/inspector failed: {st_insp} {insp}"
    insp_ids = {e.get("request_id") for e in insp.get("entries", [])}
    missing_insp = [rid for rid in req_ids if rid not in insp_ids]
    assert not missing_insp, f"inspector missing rapid request_ids: {missing_insp}"

    st_steps, _, steps_body = http_json("GET", f"{GATEWAY}/api/sessions/{sess_id}/steps")
    assert st_steps == 200, f"GET session steps failed: {st_steps} {steps_body}"
    steps = steps_body.get("steps", [])
    assert len(steps) == 6, f"expected 6 persisted steps (4 orig + fork + replay), got {len(steps)}"
    by_id = {s["step_id"]: s for s in steps}
    assert by_id[forked_id]["parent_step_id"] == step_ids[0]
    assert by_id[replayed_id]["parent_step_id"] == step_ids[1]

    st_sess, _, sess_body = http_json("GET", f"{GATEWAY}/api/sessions")
    assert st_sess == 200, f"GET /api/sessions failed: {st_sess} {sess_body}"
    sess_summary = next((s for s in sess_body.get("sessions", []) if s.get("session_id") == sess_id), None)
    assert sess_summary is not None, f"session {sess_id} missing from /api/sessions: {sess_body}"
    assert sess_summary["step_count"] == 6 and sess_summary["fork_count"] == 2, (
        f"WAL summary mismatch: {sess_summary}"
    )
    return f"inspector recorded 4/4 reqs, SQLite WAL persisted 6 steps (fork_count=2) consistently"


if __name__ == "__main__":
    tests = [
        ("1. Session Stickiness (no X-Session-Id)", test_1_session_stickiness_without_session_id),
        ("2. Session Stickiness (explicit X-Session-Id)", test_2_session_stickiness_with_session_id),
        ("3. Cancel Propagation (mid-stream Ctrl+C)", test_3_cancel_propagation),
        ("4. 4-Tier Error Governance (L1/L2/L3/L4)", test_4_four_tier_error_governance),
        ("5. Cross-Protocol Non-Streaming IR Body", test_5_cross_protocol_non_streaming_response),
        ("6. Cross-Protocol SSE Framing & UTF-8", test_6_cross_protocol_streaming_frames_and_utf8),
        ("7. Stage 2 Trajectory Replay & Fork/Diff", test_7_trajectory_fork_and_diff),
        ("8. Gemini Native & 3-Protocol Interop", test_8_gemini_native_and_three_protocol_interop),
        ("9. Gemini thought_signature Sidecar Restoration", test_9_gemini_thought_signature_sidecar_restoration),
        ("10. Stage 3 Onion Middleware & Guardrail Redaction", test_10_onion_middleware_pipeline_and_outbound_guardrail),
        ("11. Stage 3 Edge-Cloud Sync, 2PC Billing & Sanitized Telemetry", test_11_edge_cloud_hybrid_login_billing_and_sanitized_telemetry),
        ("12. v0.4.0 Claude CLI Preflight count_tokens", test_12_claude_cli_preflight_count_tokens),
        ("13. v0.4.0 Declarative Client Registry & Live Channel CRUD/Probe", test_13_declarative_client_registry_and_live_channel_crud),
        ("14. v0.4.0 Split Auth (api_key vs admin_password)", test_14_split_api_key_and_admin_password_auth),
        ("15. v0.5.0 Local Model Auto-Discovery, Import & Offline Fallback", test_15_local_model_discovery_import_and_offline_fallback),
        ("16. v0.5.0 Local Savings & Stop-Loss Telemetry Dashboard", test_16_local_savings_and_stop_loss_analytics),
        ("17. v0.5.0 Trajectory Studio Fork/Diff Markdown Export & Redaction", test_17_trajectory_studio_fork_diff_markdown_export_redacts_secrets),
        ("18. v1.0.0 Web Console Static Hosting & Browser HTTP API Auth", test_18_web_console_static_hosting_and_browser_http_api),
        ("19. v1.1.0 OpenAI Responses API Native & Cross-Protocol", test_19_openai_responses_api_native_and_cross_protocol),
        ("20. v1.1.0 Mid-Stream Guardrail Blocks High-Risk Tool", test_20_streaming_guardrail_blocks_high_risk_tool_midstream),
        ("21. v1.1.0 Live Traffic Inspector API & Secret Redaction", test_21_live_traffic_inspector_api_and_secret_redaction),
        ("22. v1.1.0 Expanded 12 Built-In Client Profiles", test_22_expanded_12_builtin_client_profiles),
        ("23. v1.2.0 Trajectory Studio Edit & Replay", test_23_trajectory_studio_edit_and_replay),
        ("24. v1.2.0 Guardrail-Redacted JSONL Eval Export", test_24_guardrail_redacted_jsonl_eval_export),
        ("25. v1.2.0 loomgate bench A/B Cache Stickiness CLI", test_25_loomgate_bench_ab_cache_stickiness_cli),
        ("26. v1.3.0 Cloud Policy Push & max_tokens_per_request Guard", test_26_cloud_policy_push_and_max_tokens_guard),
        ("27. v1.3.0 Team Daily Budget Circuit Breaker (Reject & Downgrade)", test_27_team_daily_budget_circuit_breaker_reject_and_downgrade),
        ("28. v1.3.0 Cloud Storage Health & Raw-Prompt Privacy Rejection", test_28_cloud_control_plane_v130_storage_health_and_privacy_gate),
        ("29. v2.0.0 Emergency Kill-Switch Pause & Resume", test_29_emergency_kill_switch_pause_and_resume),
        ("30. v2.0.0 DSH LoomGate Plugin E2E", test_30_dsh_loomgate_plugin_e2e),
        ("31. v2.1.1 Ed25519 Commercial License Activation", test_31_ed25519_commercial_license_activation),
        ("32. v2.1.1 Prometheus /metrics Endpoints (:8787 & :8790)", test_32_prometheus_metrics_endpoints),
        ("33. v2.1.1 Cloud Self-Serve Register & RBAC Enforcement", test_33_cloud_register_and_rbac_enforcement),
        ("34. v2.1.1 Cloud Signed Billing Webhook & Idempotency", test_34_cloud_signed_billing_webhook_idempotency),
        ("35. v2.1.1 3-Turn Nested Tool-Call Chain (Anthropic)", test_35_nested_tool_call_chain_anthropic),
        ("36. v2.1.1 Multi-Breakpoint cache_control & Thinking Signature", test_36_anthropic_multi_cache_control_and_thinking_signature),
        ("37. v2.1.1 OpenAI Responses Stateful Continuation & Strict Tools", test_37_openai_responses_stateful_continuation),
        ("38. v2.1.1 Multi-Protocol Mid-Stream Ctrl+C Abort Timing", test_38_multi_protocol_midstream_abort_timing),
        ("39. v2.1.1 4-Protocol CJK + Emoji UTF-8 SSE Integrity", test_39_four_protocol_cjk_emoji_sse_integrity),
        ("40. v2.1.1 Inspector & Trajectory SQLite WAL Consistency", test_40_inspector_and_trajectory_wal_after_rapid_fork_replay),
    ]
    failed = 0
    for name, fn in tests:
        try:
            detail = fn()
            print(f"[PASS] {name}: {detail}")
        except Exception as exc:
            failed += 1
            print(f"[FAIL] {name}: {exc}", file=sys.stderr)

    print(f"\nSummary: {len(tests) - failed}/{len(tests)} passed.")
    sys.exit(1 if failed else 0)

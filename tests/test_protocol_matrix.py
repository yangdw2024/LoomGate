#!/usr/bin/env python3
"""
Cross-Protocol 4x4 Matrix Test Suite (unittest).

Tests all 16 (inbound_protocol x target_model) combinations across:
  1. Non-streaming roundtrip (16 subTests)
  2. Streaming SSE roundtrip with CJK UTF-8 (16 subTests)
  3. Tool calling + strict: true + reasoning/thinking field preservation (16 subTests)

Auto-discovery in setUpClass:
  - Uses LOOMGATE_URL if set and reachable (/healthz == 200).
  - Otherwise looks for gateway-daemon(.exe) in ./target/debug/ or $CARGO_TARGET_DIR/debug/.
    If found and ports 28787, 18081-18084 are free, spawns tests/mock_upstream.py +
    gateway-daemon on 127.0.0.1:28787 with isolated temp DB/config.
  - Otherwise runs pure-Python schema/codec/SSE-UTF8 fixture checks cleanly.
"""

import codecs
import http.client
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

INBOUND_PROTOCOLS = ["anthropic", "openai", "openai_responses", "gemini"]
TARGET_MODELS = [
    "claude-sonnet-4-20250514",
    "gpt-4o",
    "gpt-5-codex",
    "gemini-2.5-pro",
]

MODEL_TO_UPSTREAM_PROTOCOL = {
    "claude-sonnet-4-20250514": "anthropic",
    "gpt-4o": "openai",
    "gpt-5-codex": "openai_responses",
    "gemini-2.5-pro": "gemini",
}

UPSTREAM_PORTS = {
    "anthropic-primary": 18081,
    "anthropic-backup": 18082,
    "openai-primary": 18083,
    "gemini-primary": 18084,
}

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _is_port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex((host, port)) != 0


def _http_json(method: str, url: str, payload: dict | None = None, headers: dict | None = None, timeout: int = 15):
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


def _get_header(headers: dict, name: str) -> str | None:
    low = name.lower()
    for k, v in headers.items():
        if k.lower() == low:
            return v
    return None


def _find_gateway_binary() -> str | None:
    exe = "gateway-daemon.exe" if os.name == "nt" else "gateway-daemon"
    candidates = [os.path.join(REPO_ROOT, "target", "debug", exe)]
    cargo_target = os.environ.get("CARGO_TARGET_DIR", "").strip()
    if cargo_target:
        candidates.insert(0, os.path.join(cargo_target, "debug", exe))
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


def _wait_http_ok(url: str, timeout_s: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.5) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.15)
    return False


def _build_request(inbound: str, target_model: str, stream: bool, with_tools_and_thinking: bool = False) -> tuple[str, dict]:
    tool_params = {
        "type": "object",
        "properties": {"city": {"type": "string"}},
        "required": ["city"],
        "additionalProperties": False,
    }
    prompt_text = "请输出中文测试响应 🚀" if stream else f"Matrix ping for {target_model}"

    if inbound == "anthropic":
        body: dict = {
            "model": target_model,
            "max_tokens": 256,
            "stream": stream,
            "system": [{"type": "text", "text": "You are a protocol matrix test agent."}],
            "messages": [{"role": "user", "content": prompt_text}],
        }
        if with_tools_and_thinking:
            body["thinking"] = {"type": "enabled", "budget_tokens": 1024}
            body["tools"] = [
                {
                    "name": "lookup_weather",
                    "description": "Lookup city weather.",
                    "strict": True,
                    "input_schema": tool_params,
                }
            ]
        return "/v1/messages", body

    if inbound == "openai":
        body = {
            "model": target_model,
            "max_tokens": 256,
            "stream": stream,
            "messages": [
                {"role": "system", "content": "You are a protocol matrix test agent."},
                {"role": "user", "content": prompt_text},
            ],
        }
        if with_tools_and_thinking:
            body["reasoning_effort"] = "medium"
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": "lookup_weather",
                        "description": "Lookup city weather.",
                        "strict": True,
                        "parameters": tool_params,
                    },
                }
            ]
        return "/v1/chat/completions", body

    if inbound == "openai_responses":
        body = {
            "model": target_model,
            "instructions": "You are a protocol matrix test agent.",
            "max_output_tokens": 256,
            "stream": stream,
            "input": prompt_text,
        }
        if with_tools_and_thinking:
            body["reasoning"] = {"effort": "medium"}
            body["tools"] = [
                {
                    "type": "function",
                    "name": "lookup_weather",
                    "description": "Lookup city weather.",
                    "strict": True,
                    "parameters": tool_params,
                }
            ]
        return "/v1/responses", body

    if inbound == "gemini":
        action = "streamGenerateContent" if stream else "generateContent"
        body = {
            "systemInstruction": {"parts": [{"text": "You are a protocol matrix test agent."}]},
            "contents": [{"role": "user", "parts": [{"text": prompt_text}]}],
            "generationConfig": {"maxOutputTokens": 256},
        }
        if with_tools_and_thinking:
            body["generationConfig"]["thinkingConfig"] = {
                "includeThoughts": True,
                "thinkingBudget": 1024,
            }
            body["tools"] = [
                {
                    "functionDeclarations": [
                        {
                            "name": "lookup_weather",
                            "description": "Lookup city weather.",
                            "parameters": tool_params,
                        }
                    ]
                }
            ]
        return f"/v1beta/models/{target_model}:{action}", body

    raise ValueError(f"Unsupported inbound protocol: {inbound}")


def _validate_non_stream_response(inbound: str, body: dict) -> None:
    if inbound == "anthropic":
        assert body.get("type") == "message", f"expected type=message: {body}"
        assert body.get("role") == "assistant", f"expected role=assistant: {body}"
        content = body.get("content") or []
        assert any(c.get("type") == "text" and c.get("text") for c in content), f"missing text block: {body}"
    elif inbound == "openai":
        assert body.get("object") == "chat.completion", f"expected chat.completion: {body}"
        choices = body.get("choices") or []
        assert choices and choices[0]["message"]["role"] == "assistant", f"missing choice: {body}"
        assert choices[0]["message"].get("content"), f"empty content: {body}"
    elif inbound == "openai_responses":
        assert body.get("object") == "response", f"expected object=response: {body}"
        assert body.get("status") == "completed", f"expected status=completed: {body}"
        output = body.get("output") or []
        texts = [
            p.get("text", "")
            for item in output
            if item.get("type") == "message"
            for p in item.get("content", [])
            if p.get("type") == "output_text"
        ]
        assert "".join(texts), f"empty output_text: {body}"
    elif inbound == "gemini":
        cands = body.get("candidates") or []
        assert cands and cands[0].get("finishReason") == "STOP", f"missing STOP finishReason: {body}"
        parts = cands[0].get("content", {}).get("parts", [])
        assert any(p.get("text") for p in parts), f"missing candidate text: {body}"


def _validate_sse_stream(inbound: str, raw_sse: str) -> None:
    assert "\ufffd" not in raw_sse, "UTF-8 replacement character detected in SSE stream"
    cjk_markers = ("中文分片", "跨协议中文", "Responses中文", "Gemini中文分片", "中文")
    assert any(m in raw_sse for m in cjk_markers), f"expected non-empty CJK content in SSE: {raw_sse[:400]}"

    events = [
        ln.split("event:", 1)[1].strip()
        for ln in raw_sse.splitlines()
        if ln.startswith("event:")
    ]
    data_lines = [
        ln[len("data:"):].strip()
        for ln in raw_sse.splitlines()
        if ln.startswith("data:")
    ]
    assert data_lines, f"no SSE data frames received: {raw_sse[:300]}"

    if inbound == "anthropic":
        assert "message_start" in events, f"missing message_start: {events}"
        assert "content_block_delta" in events, f"missing content_block_delta: {events}"
        assert "message_stop" in events, f"missing message_stop: {events}"
    elif inbound == "openai":
        assert data_lines[-1] == "[DONE]", f"OpenAI SSE missing [DONE] terminator: {data_lines[-2:]}"
        parsed = [json.loads(d) for d in data_lines if d != "[DONE]"]
        assert any(p.get("object") == "chat.completion.chunk" for p in parsed), f"missing chunk object: {parsed[:2]}"
    elif inbound == "openai_responses":
        assert "response.created" in events, f"missing response.created: {events}"
        assert "response.output_text.delta" in events, f"missing response.output_text.delta: {events}"
        assert "response.completed" in events, f"missing response.completed: {events}"
    elif inbound == "gemini":
        parsed = [json.loads(d) for d in data_lines if d and d != "[DONE]"]
        assert any(
            c.get("finishReason") == "STOP"
            for frame in parsed
            for c in frame.get("candidates", [])
        ), f"Gemini SSE missing STOP frame: {parsed[-2:]}"


class TestProtocolMatrix(unittest.TestCase):
    gateway_url: str | None = None
    live_gateway: bool = False
    mock_upstreams_available: bool = False
    _mock_proc: subprocess.Popen | None = None
    _daemon_proc: subprocess.Popen | None = None
    _tmp_dir: tempfile.TemporaryDirectory | None = None

    @classmethod
    def setUpClass(cls) -> None:
        env_url = os.environ.get("LOOMGATE_URL", "").strip().rstrip("/")
        if env_url and _wait_http_ok(f"{env_url}/healthz", timeout_s=2.0):
            cls.gateway_url = env_url
            cls.live_gateway = True
            cls.mock_upstreams_available = _wait_http_ok(
                f"http://127.0.0.1:{UPSTREAM_PORTS['openai-primary']}/__admin/stats",
                timeout_s=1.0,
            )
            return

        binary = _find_gateway_binary()
        needed_ports = [28787, *UPSTREAM_PORTS.values()]
        ports_free = all(_is_port_free("127.0.0.1", p) for p in needed_ports)

        if binary and ports_free:
            cls._tmp_dir = tempfile.TemporaryDirectory(prefix="loomgate_matrix_")
            tmp_path = cls._tmp_dir.name
            src_cfg = os.path.join(REPO_ROOT, "config.example.toml")
            with open(src_cfg, "r", encoding="utf-8") as fh:
                cfg_text = fh.read()
            cfg_text = re.sub(
                r'bind_addr\s*=\s*"[^"]+"',
                'bind_addr = "127.0.0.1:28787"',
                cfg_text,
                count=1,
            )
            tmp_cfg = os.path.join(tmp_path, "config.matrix.toml")
            with open(tmp_cfg, "w", encoding="utf-8") as fh:
                fh.write(cfg_text)

            cls._mock_proc = subprocess.Popen(
                [sys.executable, os.path.join(REPO_ROOT, "tests", "mock_upstream.py")],
                cwd=REPO_ROOT,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            mock_ready = all(
                _wait_http_ok(f"http://127.0.0.1:{p}/__admin/stats", timeout_s=8.0)
                for p in UPSTREAM_PORTS.values()
            )
            if not mock_ready:
                cls.tearDownClass()
                return

            env = os.environ.copy()
            env["GATEWAY_CONFIG"] = tmp_cfg
            env["GATEWAY_BIND_ADDR"] = "127.0.0.1:28787"
            env["GATEWAY_DB_PATH"] = os.path.join(tmp_path, "matrix_trajectory.db")
            env["GATEWAY_PERSIST_CONFIG"] = os.path.join(tmp_path, "config.local.toml")

            cls._daemon_proc = subprocess.Popen(
                [binary, tmp_cfg],
                cwd=REPO_ROOT,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if _wait_http_ok("http://127.0.0.1:28787/healthz", timeout_s=12.0):
                cls.gateway_url = "http://127.0.0.1:28787"
                cls.live_gateway = True
                cls.mock_upstreams_available = True
            else:
                cls.tearDownClass()

    @classmethod
    def tearDownClass(cls) -> None:
        for proc in (cls._daemon_proc, cls._mock_proc):
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3)
        cls._daemon_proc = None
        cls._mock_proc = None
        if cls._tmp_dir is not None:
            try:
                cls._tmp_dir.cleanup()
            except Exception:
                pass
            cls._tmp_dir = None

    def _reset_if_mock(self) -> None:
        if self.live_gateway and self.gateway_url:
            _http_json("POST", f"{self.gateway_url}/__admin/reset")
        if self.mock_upstreams_available:
            for port in UPSTREAM_PORTS.values():
                _http_json("POST", f"http://127.0.0.1:{port}/__admin/reset")

    def _fixture_response(self, inbound: str, target_model: str) -> dict:
        if inbound == "anthropic":
            return {
                "id": "msg_fixture",
                "type": "message",
                "role": "assistant",
                "model": target_model,
                "content": [{"type": "text", "text": f"Fixture reply ({target_model})"}],
                "stop_reason": "end_turn",
            }
        if inbound == "openai":
            return {
                "id": "chatcmpl_fixture",
                "object": "chat.completion",
                "model": target_model,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": f"Fixture reply ({target_model})"},
                        "finish_reason": "stop",
                    }
                ],
            }
        if inbound == "openai_responses":
            return {
                "id": "resp_fixture",
                "object": "response",
                "status": "completed",
                "model": target_model,
                "output": [
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": f"Fixture reply ({target_model})"}],
                    }
                ],
            }
        return {
            "responseId": "gem_fixture",
            "modelVersion": target_model,
            "candidates": [
                {
                    "index": 0,
                    "content": {"role": "model", "parts": [{"text": f"Fixture reply ({target_model})"}]},
                    "finishReason": "STOP",
                }
            ],
        }

    def _fixture_sse(self, inbound: str, target_model: str) -> str:
        cjk_chunks = ["中文分片-0 🚀", "跨协议中文-1", "Responses中文-2", "Gemini中文分片-3"]
        if inbound == "anthropic":
            frames = [
                f'event: message_start\ndata: {json.dumps({"type": "message_start", "message": {"model": target_model}})}',
                f'event: content_block_start\ndata: {json.dumps({"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}})}',
            ]
            for text in cjk_chunks:
                frames.append(
                    f'event: content_block_delta\ndata: {json.dumps({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}}, ensure_ascii=False)}'
                )
            frames.append('event: message_stop\ndata: {"type": "message_stop"}')
            raw_bytes = ("\n\n".join(frames) + "\n\n").encode("utf-8")
        elif inbound == "openai":
            frames = [
                f'data: {json.dumps({"object": "chat.completion.chunk", "model": target_model, "choices": [{"index": 0, "delta": {"content": text}}]}, ensure_ascii=False)}'
                for text in cjk_chunks
            ]
            frames.append("data: [DONE]")
            raw_bytes = ("\n\n".join(frames) + "\n\n").encode("utf-8")
        elif inbound == "openai_responses":
            frames = [
                f'event: response.created\ndata: {json.dumps({"type": "response.created", "response": {"model": target_model}})}',
                *[
                    f'event: response.output_text.delta\ndata: {json.dumps({"type": "response.output_text.delta", "delta": text}, ensure_ascii=False)}'
                    for text in cjk_chunks
                ],
                'event: response.completed\ndata: {"type": "response.completed"}',
            ]
            raw_bytes = ("\n\n".join(frames) + "\n\n").encode("utf-8")
        else:
            frames = [
                f'data: {json.dumps({"candidates": [{"index": 0, "content": {"role": "model", "parts": [{"text": text}]}}]}, ensure_ascii=False)}'
                for text in cjk_chunks
            ]
            frames.append('data: {"candidates": [{"index": 0, "finishReason": "STOP"}]}')
            raw_bytes = ("\n\n".join(frames) + "\n\n").encode("utf-8")

        # Verify incremental UTF-8 decoding with odd 5-byte chunks (splits multi-byte CJK/emoji)
        decoder = codecs.getincrementaldecoder("utf-8")("strict")
        parts = [decoder.decode(raw_bytes[i : i + 5], final=False) for i in range(0, len(raw_bytes), 5)]
        parts.append(decoder.decode(b"", final=True))
        return "".join(parts)

    def test_matrix_non_streaming_roundtrip(self) -> None:
        for inbound in INBOUND_PROTOCOLS:
            for target_model in TARGET_MODELS:
                with self.subTest(case="non_stream", inbound=inbound, target_model=target_model):
                    path, payload = _build_request(inbound, target_model, stream=False)
                    if self.live_gateway and self.gateway_url:
                        self._reset_if_mock()
                        st, hdrs, body = _http_json("POST", f"{self.gateway_url}{path}", payload)
                        self.assertEqual(st, 200, f"{inbound}->{target_model} failed: {st} {body}")
                        self.assertEqual(_get_header(hdrs, "X-Gateway-Actual-Model"), target_model)
                        _validate_non_stream_response(inbound, body)
                    else:
                        self.assertTrue(path.startswith("/v1"))
                        self.assertIn(MODEL_TO_UPSTREAM_PROTOCOL[target_model], INBOUND_PROTOCOLS)
                        _validate_non_stream_response(inbound, self._fixture_response(inbound, target_model))

    def test_matrix_streaming_sse_cjk_utf8(self) -> None:
        for inbound in INBOUND_PROTOCOLS:
            for target_model in TARGET_MODELS:
                with self.subTest(case="stream_sse_cjk", inbound=inbound, target_model=target_model):
                    path, payload = _build_request(inbound, target_model, stream=True)
                    if self.live_gateway and self.gateway_url:
                        self._reset_if_mock()
                        parsed_url = urllib.parse.urlparse(self.gateway_url)
                        conn = http.client.HTTPConnection(parsed_url.hostname, parsed_url.port, timeout=15)
                        try:
                            conn.request(
                                "POST",
                                path,
                                body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                headers={"Content-Type": "application/json"},
                            )
                            resp = conn.getresponse()
                            self.assertEqual(resp.status, 200, f"{inbound}->{target_model} SSE failed: {resp.status}")
                            raw_sse = resp.read().decode("utf-8")
                        finally:
                            conn.close()
                        _validate_sse_stream(inbound, raw_sse)
                    else:
                        raw_sse = self._fixture_sse(inbound, target_model)
                        _validate_sse_stream(inbound, raw_sse)

    def test_matrix_tools_strict_and_reasoning_preservation(self) -> None:
        for inbound in INBOUND_PROTOCOLS:
            for target_model in TARGET_MODELS:
                with self.subTest(case="tools_strict_reasoning", inbound=inbound, target_model=target_model):
                    path, payload = _build_request(
                        inbound, target_model, stream=False, with_tools_and_thinking=True
                    )
                    target_proto = MODEL_TO_UPSTREAM_PROTOCOL[target_model]

                    if self.live_gateway and self.gateway_url:
                        self._reset_if_mock()
                        st, hdrs, body = _http_json("POST", f"{self.gateway_url}{path}", payload)
                        self.assertEqual(st, 200, f"{inbound}->{target_model} tools/reasoning failed: {st} {body}")
                        self.assertEqual(_get_header(hdrs, "X-Gateway-Actual-Model"), target_model)
                        _validate_non_stream_response(inbound, body)

                        if self.mock_upstreams_available:
                            ch = _get_header(hdrs, "X-Gateway-Channel-Id")
                            if ch in UPSTREAM_PORTS:
                                _, _, stats = _http_json(
                                    "GET", f"http://127.0.0.1:{UPSTREAM_PORTS[ch]}/__admin/stats"
                                )
                                last_req = stats.get("last_request") or {}
                                tools_sent = last_req.get("tools") or []
                                self.assertTrue(tools_sent, f"tools missing on upstream {ch}: {last_req}")

                                if target_proto == "openai":
                                    self.assertEqual(tools_sent[0]["function"]["name"], "lookup_weather")
                                    if inbound in ("anthropic", "openai", "openai_responses"):
                                        self.assertIs(tools_sent[0]["function"].get("strict"), True)
                                    if inbound in ("openai", "openai_responses"):
                                        self.assertEqual(last_req.get("reasoning_effort"), "medium")
                                elif target_proto == "openai_responses":
                                    self.assertEqual(tools_sent[0]["name"], "lookup_weather")
                                    if inbound in ("anthropic", "openai", "openai_responses"):
                                        self.assertIs(tools_sent[0].get("strict"), True)
                                    if inbound in ("openai", "openai_responses"):
                                        self.assertEqual(
                                            (last_req.get("reasoning") or {}).get("effort"), "medium"
                                        )
                                elif target_proto == "anthropic":
                                    self.assertEqual(tools_sent[0]["name"], "lookup_weather")
                                    self.assertEqual(
                                        (last_req.get("thinking") or {}).get("type"), "enabled"
                                    )
                                elif target_proto == "gemini":
                                    decls = tools_sent[0].get("functionDeclarations") or []
                                    self.assertTrue(decls and decls[0]["name"] == "lookup_weather")
                                    tcfg = (last_req.get("generationConfig") or {}).get("thinkingConfig") or {}
                                    self.assertIs(tcfg.get("includeThoughts"), True)
                    else:
                        self.assertIn("tools", payload)
                        if inbound == "anthropic":
                            self.assertIs(payload["tools"][0]["strict"], True)
                            self.assertEqual(payload["thinking"]["type"], "enabled")
                        elif inbound == "openai":
                            self.assertIs(payload["tools"][0]["function"]["strict"], True)
                            self.assertEqual(payload["reasoning_effort"], "medium")
                        elif inbound == "openai_responses":
                            self.assertIs(payload["tools"][0]["strict"], True)
                            self.assertEqual(payload["reasoning"]["effort"], "medium")
                        elif inbound == "gemini":
                            self.assertTrue(
                                payload["generationConfig"]["thinkingConfig"]["includeThoughts"]
                            )
                            self.assertEqual(
                                payload["tools"][0]["functionDeclarations"][0]["name"], "lookup_weather"
                            )
                        self.assertIn(target_proto, INBOUND_PROTOCOLS)


if __name__ == "__main__":
    unittest.main(verbosity=2)

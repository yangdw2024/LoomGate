# LoomGate Protocol Fidelity & Translation Boundary Matrix

This document defines the exact wire-level fidelity contract of LoomGate (`v2.1.0`) across its four supported LLM protocols:

1. **Anthropic Messages** (`POST /v1/messages`)
2. **OpenAI Chat Completions** (`POST /v1/chat/completions`)
3. **OpenAI Responses API** (`POST /v1/responses`)
4. **Google Gemini** (`POST /v1beta/models/{model}:{generateContent|streamGenerateContent}`)

Every claim below corresponds directly to the Rust codecs in `crates/gateway-core/src/ir.rs`, `crates/gateway-core/src/codec/`, `crates/gateway-core/src/signature_cache.rs`, `crates/gateway-core/src/router.rs`, and `crates/gateway-core/src/engine.rs`.

---

## 1. Architecture Overview: Same-Protocol Passthrough vs. Canonical IR

LoomGate parses every inbound request into `CanonicalRequest` (`crates/gateway-core/src/ir.rs`), runs routing and onion middleware, and encodes the outbound payload via the selected channel's `ProtocolCodec`.

`GatewayEngine` passes `same_protocol = (downstream_protocol == channel.config.protocol)` into `encode_request(canonical, upstream_model, same_protocol)`.

- **When `same_protocol == true`**: Unknown top-level vendor fields captured in `CanonicalRequest::extra_fields` (`BTreeMap<String, Value>`) and protocol-exclusive blocks (such as Gemini `toolConfig`) are re-emitted alongside first-class IR fields.
- **When `same_protocol == false`**: `extra_fields` are intentionally suppressed so vendor-specific top-level keys do not cause `400 Bad Request` schema rejections on a different upstream provider. First-class IR fields are translated explicitly, and non-equivalent semantics follow the honest boundaries documented in Section 3.

---

## 2. Same-Protocol Passthrough Fidelity

| Feature / Field | Anthropic -> Anthropic | OpenAI Chat -> OpenAI Chat | OpenAI Responses -> OpenAI Responses | Gemini -> Gemini | Code Pointer |
| --- | --- | --- | --- | --- | --- |
| Unknown top-level fields (`extra_fields`) | Preserved verbatim | Preserved verbatim | Preserved verbatim | Preserved verbatim | `ir.rs:130`, `codec/*.rs` |
| Anthropic `cache_control` breakpoints (`system`, `messages`, `tools`) | Preserved verbatim (`ephemeral`, optional `ttl`) | N/A | N/A | N/A | `codec/anthropic.rs:12-26, 304-339` |
| Anthropic `thinking` config & `thinking.signature` (`signature_delta`) | Preserved verbatim + sidecar cached | N/A | N/A | N/A | `codec/anthropic.rs:51-61, 106-114, 511-520` |
| Gemini `thoughtSignature` / `thought_signature` | N/A | N/A | N/A | Preserved verbatim + sidecar restored if stripped | `codec/gemini.rs:12-18, 376-420` |
| OpenAI `tools[].strict: true` | Not emitted (see Sec. 3) | Preserved verbatim (`function.strict`) | Preserved verbatim (`tool.strict`) | N/A | `codec/openai.rs:320`, `codec/openai_responses.rs:574` |
| Reasoning effort (`reasoning_effort` / `reasoning.effort`) | N/A | Preserved verbatim (`reasoning_effort`) | Preserved verbatim (`reasoning.effort`) | N/A | `codec/openai.rs:148, 346`, `codec/openai_responses.rs:365, 595` |
| OpenAI Responses `reasoning.encrypted_content` | N/A | N/A | Preserved verbatim + sidecar cached | N/A | `codec/openai_responses.rs:296-309, 500-517` |
| Gemini `toolConfig` | N/A | N/A | N/A | Preserved verbatim (`same_protocol` only) | `codec/gemini.rs:478-482` |
| OpenAI `o1/o3/o4` `max_completion_tokens` | N/A | Auto-mapped from `max_tokens` | Uses `max_output_tokens` | N/A | `codec/openai.rs:330-339` |
| OpenAI SSE `stream_options.include_usage` | N/A | Auto-injected on `stream: true` | Native `response.completed.usage` | N/A | `codec/openai.rs:216-218` |

---

## 3. Cross-Protocol Canonical IR Mapping & Honest Non-Equivalence Boundaries

LoomGate rejects silent schema corruption and clearly distinguishes **lossless structural mappings** from **cross-vendor non-equivalences**.

### 3.1 Prompt Caching Breakpoints (`cache_control`)

- **Anthropic**: Explicit inline breakpoints (`{"type": "ephemeral", "ttl"?: ...}`) on `system`, `tools`, and `messages` blocks are decoded into `CacheControl::Ephemeral`.
- **OpenAI Chat / OpenAI Responses**: OpenAI uses automatic server-side prefix caching and rejects Anthropic-style `cache_control` fields. When translating `Anthropic -> OpenAI`, `cache_control` is stripped from the outbound JSON while LoomGate's Turn-1 `prefix_fingerprint` sticky routing still pins the session to the same upstream channel so prefix locality is preserved.
- **Gemini**: Inline block `cache_control` is not equivalent to Gemini's out-of-band `cachedContent` resource API and is omitted when translating to Gemini.

### 3.2 Cryptographic Reasoning Signatures (`thinking.signature`, `thoughtSignature`, `encrypted_content`)

- **Same-protocol persistence & hydration**: `GatewayEngine` maintains a 1-hour TTL sidecar `SignatureCache` (`crates/gateway-core/src/signature_cache.rs`), keyed by `(prefix_key, block_index)`. Both streaming (`SignatureDelta`) and non-streaming (`CanonicalResponse`) reasoning signatures are recorded and automatically re-hydrated if a client omits them on subsequent turns of the same session.
  - On **Gemini**, if a client strips `thought` blocks entirely from history, `GeminiCodec::encode_request` falls back to attaching `opaque_state.thought_signature` onto the last `model` message's text or `functionCall` part (`codec/gemini.rs:395-420`).
- **Cross-protocol boundary**: Reasoning signatures are vendor-signed cryptographic payloads (`signature` for Anthropic, `thoughtSignature` for Gemini, `encrypted_content` for OpenAI Responses). **They are not portable across vendors.**
  - `OpenAiCodec::encode_request` omits `ContentPart::Thinking` from outbound Chat Completions history (`codec/openai.rs:279`), and `OpenAiCodec::encode_response` emits `text` + `tool_calls` without synthetic `Thinking` blocks (`codec/openai.rs:459-503`).
  - Cross-protocol routing (e.g., `Anthropic -> Gemini` or `OpenAI Responses -> Anthropic`) cannot convert an Anthropic signature into a valid Gemini `thoughtSignature` or OpenAI `encrypted_content`.

### 3.3 Reasoning Effort vs. Token Budget (`reasoning.effort` <-> `thinking.budget_tokens`)

`ReasoningConfig` (`ir.rs:18-26`) carries `enabled: bool`, `budget_tokens: Option<u32>`, and `effort: Option<String>`.

- **`budget_tokens` -> `OpenAI Responses reasoning.effort`** (`codec/openai_responses.rs:598-606`):
  - `budget_tokens <= 2048` -> `"low"`
  - `budget_tokens <= 8192` -> `"medium"`
  - `budget_tokens > 8192` -> `"high"`
  - `enabled == true` with `budget_tokens == None` -> `"medium"`
- **Current one-way boundaries (honest implementation limits)**:
  - `OpenAiCodec` (Chat Completions) only emits `reasoning_effort` when `ReasoningConfig.effort` is explicitly present (`codec/openai.rs:346-350`); it does **not** synthesize `reasoning_effort` from `budget_tokens`.
  - `AnthropicCodec` emits `thinking: { "type": "enabled", "budget_tokens": r.budget_tokens.unwrap_or(4096) }` when `r.enabled == true` (`codec/anthropic.rs:352-362`), and `GeminiCodec` emits `thinkingConfig: { "includeThoughts": true, "thinkingBudget"?: ... }` (`codec/gemini.rs:494-503`). Neither codec currently maps `"low" | "medium" | "high"` `effort` strings into custom token budgets beyond Anthropic's `4096` default.

### 3.4 Tool Calling & Strict JSON Schemas

| Source / Target | Tool Definition Mapping | `strict: true` Preservation | Tool Call / Result Mapping |
| --- | --- | --- | --- |
| Anthropic | `tools[].{name, description, input_schema, cache_control}` | Parsed into `StrictToolSchema.strict`, **not emitted** by `AnthropicCodec::encode_request` | `tool_use` <-> `tool_result` (`is_error` preserved) |
| OpenAI Chat | `tools[].function.{name, description, parameters, strict}` | **Preserved** (`strict: true`) | `tool_calls[]` <-> `role: "tool"` (`tool_call_id`) |
| OpenAI Responses | `tools[].{type: "function", name, description, parameters, strict}` | **Preserved** (`strict: true`) | `function_call` <-> `function_call_output` (`call_id`) |
| Gemini | `tools[0].functionDeclarations[].{name, description, parameters}` | **Omitted** (Gemini schema does not use `strict`) | `functionCall` <-> `functionResponse` (`call_id -> name` tracked in `gemini.rs:348-355`) |

### 3.5 Routing Transparency & Budget Governance (`Lock` vs. `StageAware` vs. Downgrade Header)

- **`RouteMode::Lock` (Default)**: Strictly locks the requested model (`router.rs:304, 378`). `fallback_models` and `stage_models` are never invoked, guaranteeing zero silent model downgrades.
- **`RouteMode::StageAware`**: Opt-in per config (`routing.default_mode = "stage_aware"`) or per request (`X-Gateway-Route-Mode: stage_aware` + `X-Gateway-Task-Stage: <stage>`). Permits explicit `stage_models` substitution and `fallback_models` failover.
- **Explicit Observability Headers**: Every response carries `X-Gateway-Actual-Model`, `X-Gateway-Channel-Id`, `X-Gateway-Route-Mode`, `X-Gateway-Sticky-Hit`, and `X-Gateway-Prefix-Key`. If the optional Cloud Control Plane budget circuit-breaker triggers a downgrade, LoomGate attaches `X-Gateway-Budget-Downgrade: <model>` (`engine.rs:1266-1268`).

### 3.6 Streaming Fidelity & Zero-Buffer Client Abort Propagation

- **Zero-Buffer SSE FSM** (`crates/gateway-core/src/sse_fsm.rs`): Parses chunked UTF-8 byte streams without splitting multi-byte sequences and normalizes cross-protocol lifecycle events (`message_start`, `content_block_start`, `content_block_delta`, `content_block_stop`, `message_delta`, single `message_stop`).
- **Mid-Stream Abort Propagation** (`engine.rs:1312-1411, 1552-1558`): `CancelPropagatingStream` cancels its `CancellationToken` on `Drop` (e.g., coding agent `Ctrl+C` or client socket close). The background task exits via `tokio::select! { biased; _ = bg_token.cancelled() => ... }` and drops the upstream `reqwest` byte stream immediately, halting upstream token generation in `<1s`.

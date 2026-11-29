<div align="center">

# LoomGate

**专为 Claude Code、Codex CLI、Gemini CLI、DeepSeek Harness 与 Cursor 打造的本地优先 Rust AI 网关——告别 Prompt Cache 反复失效、思考签名丢失与 Ctrl+C 断流白扣费。**

[![Release](https://img.shields.io/github/v/release/yangdw2024/LoomGate?color=388bfd&label=Release)](https://github.com/yangdw2024/LoomGate/releases)
[![CI](https://img.shields.io/github/actions/workflow/status/yangdw2024/LoomGate/ci.yml?label=CI)](https://github.com/yangdw2024/LoomGate/actions/workflows/ci.yml)
[![npm](https://img.shields.io/npm/v/loomgate?color=3fb950&label=npm%20loomgate)](https://www.npmjs.com/package/loomgate)
[![Rust + Tauri v2](https://img.shields.io/badge/Rust%20%2B%20Tauri%20v2-Microkernel-24c8db.svg)](https://v2.tauri.app/)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**[English](README.md)** | **简体中文**

<br />

<img src="docs/assets/loomgate-trajectory-diff.png" alt="LoomGate Studio — Trajectory Fork & Diff、前缀缓存粘滞路由与本地省钱仪表盘" width="960" />

</div>

---

普通中转/API 代理在 AI 编程 Agent 场景下经常暗中踩坑：轮询负载均衡每轮打碎 KV Prompt Cache、跨协议转换静默丢弃 `cache_control` 或 `thought_signature`、终端按 `Ctrl+C` 后上游仍在后台扣费生成、想抓包排查或改写某一轮换模型重跑却无从下手。

**LoomGate** 采用单一 Rust 微内核（`gateway-core`），一套前端同时运行于 **Tauri v2 原生桌面端**、**Docker Web 管理后台**与 **Mobile / Tailscale 响应式控制台**，完整解决上述痛点，且 **100% 原始 Prompt 与响应正文仅留存本地 SQLite WAL**。

---

## 为什么选择 LoomGate？（对比直连与普通代理）

| 核心能力 | 直连模型厂商 | 普通中转/代理（LiteLLM / One-API） | **LoomGate (`v2.0.0`)** |
|---|:---:|:---:|:---:|
| **四协议无损 Canonical IR**（Anthropic / OpenAI Chat / `Responses /v1/responses` / Gemini） | 仅单厂商 | 易丢弃 `cache_control`、`thinking/signature`、`thought_signature`、`reasoning.effort` 或 `strict` 工具 Schema | **无损统一 IR + 侧车 `SignatureCache`**（客户端剥离签名也能跨轮自动回填） |
| **Prompt Caching 前缀亲和路由** | 绑定单 Key | 轮询/随机分发导致多渠道 KV 缓存反复失效 | **Turn-1 稳定前缀指纹 + 粘滞 P2C 路由** + 内置 `loomgate bench` A/B 压测 |
| **绝不静默降级与团队预算熔断** | 不适用 | 失败回退可能静默切换廉价模型 | 显式 **`Lock`** / **`Stage-Aware`** + **团队预算熔断**（`reject` 或显式 `X-Gateway-Budget-Downgrade`） |
| **流式 `Ctrl+C` 断流止损与一键急停** | 视客户端而定 | 客户端断开后代理常继续拉完上游流并扣费 | **零缓冲 UTF-8 SSE 状态机 + Drop 断流传导** + **Emergency Kill-Switch**（`503 emergency_kill_switch`） |
| **Live Traffic Inspector 与流式护栏** | 无 | 仅纯文本日志 | **“AI Agent 的 Charles”**：200 条内存脱敏抓包、Canonical IR + SSE 时间线、流式高危工具拦截 |
| **Trajectory Studio 3.0（编辑重放与 Eval 导出）** | 无 | 仅中心日志，无法按轮修改分叉 | **SQLite WAL 轨迹树**：任意轮次在线编辑并重放（`/api/steps/:id/replay`）、行级 Diff、默认脱敏导出 Markdown/SVG/PNG 与 **JSONL Eval 数据集** |
| **Agent 生态与本机断网兜底** | 无 | 需手工维护配置 | **12 个内置 Agent Profile** + **`dsh-loomgate` 插件** + **`<= 350ms` Ollama/LM Studio/vLLM 探测** + `stdio` MCP 子进程桥 |
| **隐私边界** | 上送厂商 | 中心化代理服务器落盘完整 Prompt | **原始正文 100% 留存本地 SQLite WAL**；可选云端控制面（PostgreSQL/Redis Lua/ClickHouse）仅接收 **SHA-256 哈希与数值指标** |

---

## 5 分钟极速接入

### 第一步：安装并启动 LoomGate（默认监听 `127.0.0.1:8787`）

- **原生包管理器一键安装（推荐）**：
  - **macOS (Homebrew Cask — Apple Silicon)**：
    ```bash
    brew install --cask ./packaging/homebrew/loomgate.rb
    ```
  - **Windows (Scoop)**：
    ```powershell
    scoop install ./packaging/scoop/loomgate.json
    ```
  - **Windows (WinGet)**：
    ```powershell
    winget install --manifest ./packaging/winget/yangdw2024.LoomGate.yaml
    ```
- **桌面端安装包** — 前往 **[GitHub Releases (`v2.0.0`)](https://github.com/yangdw2024/LoomGate/releases/tag/v2.0.0)** 下载：
  - **Windows**：`LoomGate_2.0.0_x64-setup.exe`（NSIS）或 `LoomGate_2.0.0_x64_en-US.msi`（MSI）
  - **macOS (Apple Silicon)**：`LoomGate_2.0.0_aarch64.dmg`
  - **Linux**：`LoomGate_2.0.0_amd64.AppImage`、`LoomGate_2.0.0_amd64.deb` 或 `LoomGate-2.0.0-1.x86_64.rpm`
- **Docker Compose（网关 + Web 管理后台 + Mobile/Tailscale 控制台 `http://localhost:8787`）**：
  ```bash
  git clone https://github.com/yangdw2024/LoomGate.git
  cd LoomGate
  docker compose -f deploy/docker-compose.yml up -d
  ```
- **源码启动（Rust Daemon）**：
  ```bash
  cp config.example.toml config.local.toml   # 填入真实 base_url 与 api_key（已被 .gitignore 排除）
  GATEWAY_CONFIG=config.local.toml cargo run -p gateway-daemon
  ```

打开 **Channels & Routing** → 点击 **+ Add Channel**（或 **Scan Local Models** 自动扫描本机 Ollama / LM Studio / vLLM）→ 点击 **Test** 测速。

### 第二步：复制命令接入你的编程 Agent

> 在 **LoomGate Studio → Client Integrations** 页签中，内置 **12 个 Agent Profile**（Claude Code / Codex CLI / Gemini CLI 支持**一键原子接管与 `.edge-gateway.bak` 无损还原**；同时提供 DeepSeek Harness、Cursor、OpenCode、Claude Desktop、Aider、Cline/Roo Code、Cherry Studio、Trae 与通用 SDK 配置向导）。若你配置了 `api_key`，将下方 `local-loomgate` 替换为你的密钥即可。

#### Claude Code
```bash
export ANTHROPIC_BASE_URL="http://127.0.0.1:8787"
export ANTHROPIC_AUTH_TOKEN="local-loomgate"
claude
```

#### Codex CLI（支持 Chat Completions 与原生 `/v1/responses`）
写入 `~/.codex/config.toml`（或在 Studio 点击 **Take Over**）：
```toml
openai_base_url = "http://127.0.0.1:8787/v1"
```
或环境变量：
```bash
export OPENAI_BASE_URL="http://127.0.0.1:8787/v1"
export OPENAI_API_KEY="local-loomgate"
```

#### Gemini CLI
```bash
export GEMINI_API_BASE_URL="http://127.0.0.1:8787"
export GEMINI_API_KEY="local-loomgate"
gemini
```

#### Cursor
1. 打开 **Cursor Settings → Models → OpenAI API Key**。
2. 勾选 **Override OpenAI Base URL** 并填入 `http://127.0.0.1:8787/v1`。
3. API Key 填入 `local-loomgate`（或你配置的 LoomGate `api_key`）。

#### DeepSeek Harness 官方插件（`plugins/dsh-loomgate/`）
零依赖 Node.js ESM 插件，直接暴露 5 个原生 DSH 工具（`loomgate_status`、`loomgate_switch_mode`、`loomgate_inspector`、`loomgate_fork_diff`、`loomgate_kill_switch`）与状态栏省费胶囊 `formatSavingsCapsule()`，详见 [`plugins/dsh-loomgate/README.md`](plugins/dsh-loomgate/README.md)。

#### 官方 npm CLI 与 TypeScript SDK（`loomgate`）
```bash
npm install loomgate
npx loomgate status
npx loomgate local scan
npx loomgate inspector 20
npx loomgate bench --model claude-sonnet-4-20250514 --turns 6 --protocol anthropic
npx loomgate savings 30
npx loomgate sessions
npx loomgate fork <step_id> gpt-4o
npx loomgate eval-export --out evals.jsonl
npx loomgate diff-export <orig_step_id> <fork_step_id>
```

---

## 远程急停开关与团队预算治理

- **Emergency Kill-Switch（一键急停）**：可在桌面端顶部栏、手机/Tailscale 移动端视图（`<= 768px`）、`POST /api/emergency/kill-switch` 或 `dsh-loomgate` 的 `loomgate_kill_switch` 随时触发；开启后所有推理接口立即返回 `503 emergency_kill_switch`（`X-Gateway-Middleware: emergency_kill_switch`），瞬间止损失控 Agent 循环。
- **Team Budget Circuit Breakers（团队预算熔断）**：通过 `cloud-control-plane`（支持零依赖内存模式与生产级 **PostgreSQL + Redis Lua + ClickHouse** 后端）下发 `TenantPolicy`（日/月预算上限、单次 `max_tokens` 限制、超额 `reject` 返回 `402` 或显式 `downgrade` 并附带 `X-Gateway-Budget-Downgrade` 响应头）。

---

## 可复现验证与省费实测（Benchmark / Cache Hit Proof）

LoomGate `v2.0.0` 已通过 **30/30** 端到端契约测试（`tests/conformance_suite.py`）、**41/41** Rust 单元测试与 **8/8** `dsh-loomgate` 插件测试：

1. **30/30 全量契约与粘滞路由测试（本地 Mock 四渠道集群）**：
   ```bash
   cd apps/desktop && npm ci && npm run build && cd ../..
   cargo build -p gateway-daemon -p cloud-control-plane
   python3 tests/mock_upstream.py &
   ./target/debug/cloud-control-plane &
   GATEWAY_CONFIG=config.example.toml LOOMGATE_WEB_DIST=apps/desktop/dist ./target/debug/gateway-daemon &
   python3 tests/conformance_suite.py
   ```
   覆盖：无 `X-Session-Id` 10 轮 100% 粘滞命中（9/9）、`< 1s` `Ctrl+C` 断流传导、四级错误治理、四协议互通（含 `/v1/responses`）与 `thought_signature` 侧车回填、Live Inspector 脱敏、流式护栏工具拦截、`stdio` MCP 桥接、Edit & Replay + JSONL Eval 导出、团队预算熔断与 Emergency Kill-Switch。

2. **内置 `loomgate bench` 与真实上游实测**：
   ```bash
   GATEWAY_CONFIG=config.local.toml cargo run -p gateway-daemon
   npx loomgate bench --model claude-sonnet-4-20250514 --turns 6 --protocol anthropic
   python3 tests/live_upstream_verify.py --anthropic-model claude-sonnet-4-20250514 --openai-model gpt-4o
   npx loomgate savings 30
   ```

| 实测场景 | 模型 / 集群 | 粘滞亲和 | 工具调用 / 思考签名 | `Ctrl+C` 止损落库 | 实测观测结果 |
|---|---|---:|---|---|---|
| **契约压测集群**（`conformance_suite.py`） | 4 渠道集群（Anthropic x2 / OpenAI / Gemini） | **9/9（无 `X-Session-Id` 第 1 轮起 100% 锁定）** | 剥离 `thoughtSignature` 第 2 轮自动回填 | `aborted=1, completed=0`（`< 1s` 断流） | 33 请求、**42.2% 平均缓存命中**、估算省费 `$0.03486`、本机模型发现 **356–370 ms** |
| **真实上游实测**（`live_upstream_verify.py`） | `claude-sonnet-4-6`（Anthropic `/v1/messages`） | **2/2（`X-Gateway-Sticky-Hit: true`）** | `tool_calls=1` 完整往返 | 落库 `aborted_by_client`（估算止损 `$0.012`） | 11,473 input / 371 output tokens（注：该本地中继上游未透出厂商侧 KV 缓存计数） |
| **真实跨协议实测**（`live_upstream_verify.py`） | `gemini-3.8-flash`（Anthropic → Gemini 原生） | **`X-Gateway-Sticky-Hit: true`** | 820 字节真实 `thoughtSignature` 侧车回填 + `tool_use` 往返 | 落库 `aborted_by_client` | 跨协议零丢字段 |

---

## 界面实拍（Visual Tour）

### P2C 渠道池、Lock / Stage-Aware 热切与本机 Ollama 断网兜底
<img src="docs/assets/loomgate-dashboard-channels.png" alt="LoomGate 渠道池与分离鉴权控制台" width="960" />

### Live Traffic Inspector（“AI Agent 的 Charles” — Canonical IR、脱敏抓包与 SSE 时间线）
<img src="docs/assets/loomgate-live-inspector.png" alt="LoomGate Live Traffic Inspector 实时抓包与流式护栏拦截" width="960" />

### 本地 Prompt Caching 省费与 `Ctrl+C` 断流止损仪表盘
<img src="docs/assets/loomgate-savings-telemetry.png" alt="LoomGate 本地省钱与止损仪表盘" width="960" />

---

## 合规治理、扩展与社区

- **安全模型与漏洞披露**：[`SECURITY.md`](SECURITY.md)
- **隐私政策与本地数据边界**：[`PRIVACY.md`](PRIVACY.md)
- **Open-Core 授权与商业支持**：[`COMMERCIAL.md`](COMMERCIAL.md)
- **三类泛化扩展指南**（自定义 Agent Profile / `Middleware` 插件 / `ProtocolCodec`）：[`docs/EXTENSIONS.md`](docs/EXTENSIONS.md)
- **演进路线图**：[`docs/ROADMAP.md`](docs/ROADMAP.md)
- **贡献指南与门禁规范**：[`CONTRIBUTING.md`](CONTRIBUTING.md)
- **更新日志**：[`CHANGELOG.md`](CHANGELOG.md)

## 开源协议

MIT — 详见 [`LICENSE`](LICENSE)。

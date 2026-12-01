# Licensing & Commercial Overview

LoomGate follows a clear **Open-Core** model: the entire core gateway, desktop studio, protocol translators, CLI/SDK, and reference cloud control plane are permissively open-sourced under the **MIT License**, while optional commercial offerings provide enterprise governance, signed distribution, and production SLAs.

---

## Architectural Scope & Engineering Focus

To keep **90%+ of engineering focus** on coding-agent protocol fidelity and local developer UX, LoomGate separates its workspace into two clear tiers:

| Tier | Components | Status & Engineering Focus |
|---|---|---|
| **Tier-1 Mainline** *(Primary Focus)* | `gateway-core`, `gateway-daemon`, **Tauri Desktop Studio** (plus Web Console), and **`loomgate` CLI / SDK** | **Active flagship development**: same-protocol passthrough, cross-protocol Canonical IR + `SignatureCache`, Turn-1 sticky P2C routing, `Ctrl+C` stop-loss, Live Traffic Inspector, Trajectory Studio, and local runtime fallback. |
| **Experimental / Reference Scope** *(Stabilized & Frozen)* | `cloud-control-plane` (PostgreSQL / Redis Lua / ClickHouse) and commercial **Ed25519 offline licensing** | **Feature-complete reference implementation**: stabilized and frozen against unnecessary sprawl; maintained for self-hosted teams and OEM evaluation without bloating the local-first edge kernel. |

---

## Edition Comparison

| Capability | **MIT Core (Open Source)** | **Team / Pro (Self-Hosted)** | **Enterprise / OEM** |
|---|:---:|:---:|:---:|
| **License** | MIT (`LICENSE`) | Commercial Subscription | Custom Enterprise Agreement |
| **Tier-1 Mainline: Rust Microkernel (`gateway-core` / `gateway-daemon`)** | Included | Included | Included |
| **4-Protocol IR (Passthrough + Canonical IR Mapping)** (Anthropic, OpenAI Chat, Responses, Gemini) | Included | Included | Included |
| **Prefix-Cache Sticky + P2C Router & 4-Tier Governance** | Included | Included | Included |
| **Tauri v2 Desktop Studio + Web Console + Mobile/Tailscale Cockpit** | Included | Included | Included |
| **Live Traffic Inspector & Trajectory Studio 3.0 (Edit/Replay/Eval)** | Included | Included | Included |
| **Official `loomgate` npm SDK/CLI & `dsh-loomgate` Plugin** | Included | Included | Included |
| **Reference Cloud Control Plane** *(Experimental/Reference)* (PostgreSQL / Redis Lua / ClickHouse) | Included | Included + HA Blueprints | Included + Custom Deployment |
| **Team Budget Circuit Breakers** | Core Policy Engine | Managed Templates & Multi-Team Rollout | Org-Wide Governance & Audit Trails |
| **SSO / OIDC, RBAC & Signed Enterprise Installers** (EV / Notarized) | Community / Self-Build | Available | Included |
| **Support & SLA** | Community (GitHub Issues) | Business Hours Email & Patch SLA | Dedicated 24/7 SLA, Custom Codecs & Air-Gapped Support |

## Open-Core Commitments

1. **MIT Core Remains MIT Forever**: No artificial node limits, protocol paywalls, or telemetry lock-in in the open-source microkernel, Desktop Studio, or `loomgate` CLI/SDK.
2. **Self-Hostable Without Phone-Home**: Running the MIT Core—including Docker Compose Web Console and the reference `cloud-control-plane`—never requires a license key or external license check.
3. **Zero Prompt Exposure**: Commercial governance add-ons inherit the exact same architectural privacy guarantee—raw prompts and responses never leave your edge SQLite WAL.

## Inquiries & Enterprise Support

For commercial licensing, signed enterprise installer packages, custom `ProtocolCodec` / `Middleware` engineering, or self-hosted SLA inquiries, please open a discussion or issue at **[github.com/yangdw2024/LoomGate](https://github.com/yangdw2024/LoomGate)** (or use [Private Vulnerability Reporting](https://github.com/yangdw2024/LoomGate/security/advisories/new) for confidential security-sensitive inquiries).

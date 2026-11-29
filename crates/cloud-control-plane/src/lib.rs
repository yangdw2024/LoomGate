pub mod billing;
pub mod storage;
pub mod telemetry;

use axum::{
    extract::State,
    http::{HeaderMap, StatusCode},
    response::{IntoResponse, Response},
    routing::{get, post},
    Json, Router,
};
use billing::{estimate_cost_micros, BillingLedger, TenantPolicy};
use dashmap::DashMap;
use gateway_core::ChannelConfig;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::sync::Arc;
use storage::{ClickHouseBatchSink, PostgresPolicyStore, RedisLuaBilling, StorageConfig};
use telemetry::{validate_sanitized_json, SanitizedTelemetryEvent, TelemetryStore};
use tracing::{info, warn};
use uuid::Uuid;

pub const POSTGRES_SCHEMA_SQL: &str = include_str!("../deploy/postgres_schema.sql");

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UserAccount {
    pub email: String,
    pub password: String,
    pub tenant_id: String,
    pub role: String,
}

#[derive(Debug, Clone)]
pub struct AuthSession {
    pub email: String,
    pub tenant_id: String,
}

pub struct ControlPlaneState {
    pub users: DashMap<String, UserAccount>,
    pub sessions: DashMap<String, AuthSession>,
    pub team_channels: DashMap<String, Vec<ChannelConfig>>,
    pub policies: DashMap<String, TenantPolicy>,
    pub billing: BillingLedger,
    pub telemetry: TelemetryStore,
    pub storage_mode: String,
    pub clickhouse_sink: Option<ClickHouseBatchSink>,
    pub redis_billing: Option<RedisLuaBilling>,
    pub pg_store: Option<PostgresPolicyStore>,
}

impl ControlPlaneState {
    /// Initializes the Cloud Control Plane with a default developer team account (`dev@loomgate.dev`)
    /// and 100 USD (100_000_000 micro-USD) credit balance ready for immediate local/team onboarding.
    pub fn with_default_seed() -> Arc<Self> {
        let state = Self::new_seeded("memory".into(), None, None, None);
        Arc::new(state)
    }

    /// Initializes the Cloud Control Plane from environment variables (`CLOUD_STORAGE_MODE`,
    /// `DATABASE_URL`, `REDIS_URL`, `CLICKHOUSE_URL`, `CLICKHOUSE_TABLE`), falling back
    /// gracefully to seeded in-memory mode when optional production backends are absent or unreachable.
    pub async fn from_env() -> Arc<Self> {
        let cfg = StorageConfig::from_env();

        let clickhouse_sink = cfg.clickhouse_url.clone().map(|url| {
            info!(clickhouse_url = %url, table = %cfg.clickhouse_table, "ClickHouseBatchSink enabled");
            ClickHouseBatchSink::new(url, cfg.clickhouse_table.clone())
        });

        let mut redis_billing = None;
        let mut pg_store = None;

        if cfg.storage_mode == "production" {
            if let Some(ref redis_url) = cfg.redis_url {
                match RedisLuaBilling::new(redis_url) {
                    Ok(rb) => {
                        info!("RedisLuaBilling backend enabled");
                        redis_billing = Some(rb);
                    }
                    Err(e) => {
                        warn!(error = %e, "Failed to initialize RedisLuaBilling; falling back to in-memory ledger");
                    }
                }
            }
            if let Some(ref db_url) = cfg.database_url {
                match PostgresPolicyStore::connect(db_url).await {
                    Ok(pg) => {
                        pg_store = Some(pg);
                    }
                    Err(e) => {
                        warn!(error = %e, "Failed to initialize PostgresPolicyStore; falling back to in-memory policies");
                    }
                }
            }
        }

        let state = Self::new_seeded(
            cfg.storage_mode,
            clickhouse_sink,
            redis_billing,
            pg_store,
        );

        if let Some(ref pg) = state.pg_store {
            match pg.load_all_policies().await {
                Ok(loaded) => {
                    for (tenant_id, policy) in loaded {
                        state.policies.insert(tenant_id, policy);
                    }
                }
                Err(e) => {
                    warn!(error = %e, "Failed to preload tenant policies from PostgreSQL");
                }
            }
        }

        Arc::new(state)
    }

    fn new_seeded(
        storage_mode: String,
        clickhouse_sink: Option<ClickHouseBatchSink>,
        redis_billing: Option<RedisLuaBilling>,
        pg_store: Option<PostgresPolicyStore>,
    ) -> Self {
        let state = Self {
            users: DashMap::new(),
            sessions: DashMap::new(),
            team_channels: DashMap::new(),
            policies: DashMap::new(),
            billing: BillingLedger::new(),
            telemetry: TelemetryStore::new(),
            storage_mode,
            clickhouse_sink,
            redis_billing,
            pg_store,
        };
        state.users.insert(
            "dev@loomgate.dev".into(),
            UserAccount {
                email: "dev@loomgate.dev".into(),
                password: "loomgate-dev-password".into(),
                tenant_id: "team-default".into(),
                role: "admin".into(),
            },
        );
        state.billing.seed_tenant("team-default", 100_000_000);
        state.team_channels.insert("team-default".into(), vec![]);
        state
            .policies
            .insert("team-default".into(), TenantPolicy::default());
        state
    }

    fn authenticate(&self, headers: &HeaderMap) -> Option<AuthSession> {
        let token = headers
            .get("authorization")
            .and_then(|v| v.to_str().ok())
            .and_then(|s| s.strip_prefix("Bearer "))?;
        self.sessions.get(token).map(|s| s.clone())
    }

    fn tenant_policy(&self, tenant_id: &str) -> TenantPolicy {
        self.policies
            .get(tenant_id)
            .map(|p| p.clone())
            .unwrap_or_default()
    }
}

#[derive(Deserialize)]
struct LoginRequest {
    email: String,
    password: String,
}

#[derive(Deserialize)]
struct RegisterChannelRequest {
    channel: ChannelConfig,
}

#[derive(Deserialize)]
struct ReserveRequest {
    reservation_id: String,
    model: String,
    estimated_tokens: u64,
}

#[derive(Deserialize)]
struct SettleRequest {
    reservation_id: String,
    model: String,
    input_tokens: u64,
    cache_read_tokens: u64,
    output_tokens: u64,
    #[serde(default)]
    release_only: bool,
}

pub fn build_router(state: Arc<ControlPlaneState>) -> Router {
    Router::new()
        .route("/healthz", get(healthz))
        .route("/api/v1/auth/login", post(login))
        .route("/api/v1/edge/bootstrap", get(edge_bootstrap))
        .route("/api/v1/admin/channels", post(register_team_channel))
        .route(
            "/api/v1/admin/policy",
            get(get_tenant_policy).put(update_tenant_policy),
        )
        .route("/api/v1/billing/reserve", post(billing_reserve))
        .route("/api/v1/billing/settle", post(billing_settle))
        .route("/api/v1/billing/balance", get(billing_balance))
        .route("/api/v1/telemetry/ingest", post(telemetry_ingest))
        .route("/api/v1/telemetry/analytics", get(telemetry_analytics))
        .with_state(state)
}

async fn healthz(State(state): State<Arc<ControlPlaneState>>) -> impl IntoResponse {
    Json(json!({
        "status": "ok",
        "service": "loomgate-cloud-control-plane",
        "version": "2.0.0",
        "privacy_mode": "sanitized_metadata_only",
        "storage_mode": state.storage_mode,
        "clickhouse_enabled": state.clickhouse_sink.is_some(),
    }))
}

async fn login(
    State(state): State<Arc<ControlPlaneState>>,
    Json(req): Json<LoginRequest>,
) -> Response {
    let Some(user) = state.users.get(&req.email) else {
        return (
            StatusCode::UNAUTHORIZED,
            Json(json!({ "error": "invalid email or password" })),
        )
            .into_response();
    };
    if user.password != req.password {
        return (
            StatusCode::UNAUTHORIZED,
            Json(json!({ "error": "invalid email or password" })),
        )
            .into_response();
    }

    let token = format!("lgc_{}", Uuid::new_v4().simple());
    state.sessions.insert(
        token.clone(),
        AuthSession {
            email: user.email.clone(),
            tenant_id: user.tenant_id.clone(),
        },
    );

    let balance = state.billing.balance(&user.tenant_id);
    Json(json!({
        "token": token,
        "email": user.email,
        "tenant_id": user.tenant_id,
        "role": user.role,
        "balance": balance,
    }))
    .into_response()
}

async fn edge_bootstrap(
    State(state): State<Arc<ControlPlaneState>>,
    headers: HeaderMap,
) -> Response {
    let Some(sess) = state.authenticate(&headers) else {
        return (
            StatusCode::UNAUTHORIZED,
            Json(json!({ "error": "unauthorized" })),
        )
            .into_response();
    };
    let channels = state
        .team_channels
        .get(&sess.tenant_id)
        .map(|c| c.clone())
        .unwrap_or_default();
    let balance = state.billing.balance(&sess.tenant_id);
    let policy = state.tenant_policy(&sess.tenant_id);
    Json(json!({
        "tenant_id": sess.tenant_id,
        "channels": channels,
        "balance": balance,
        "policy": policy,
        "telemetry_policy": "sanitized_metadata_only"
    }))
    .into_response()
}

async fn get_tenant_policy(
    State(state): State<Arc<ControlPlaneState>>,
    headers: HeaderMap,
) -> Response {
    let Some(sess) = state.authenticate(&headers) else {
        return (
            StatusCode::UNAUTHORIZED,
            Json(json!({ "error": "unauthorized" })),
        )
            .into_response();
    };
    let policy = state.tenant_policy(&sess.tenant_id);
    Json(policy).into_response()
}

async fn update_tenant_policy(
    State(state): State<Arc<ControlPlaneState>>,
    headers: HeaderMap,
    Json(policy): Json<TenantPolicy>,
) -> Response {
    let Some(sess) = state.authenticate(&headers) else {
        return (
            StatusCode::UNAUTHORIZED,
            Json(json!({ "error": "unauthorized" })),
        )
            .into_response();
    };
    state
        .policies
        .insert(sess.tenant_id.clone(), policy.clone());
    if let Some(ref pg) = state.pg_store {
        if let Err(e) = pg.save_policy(&sess.tenant_id, &policy).await {
            warn!(error = %e, tenant_id = %sess.tenant_id, "failed to persist policy to PostgreSQL");
        }
    }
    Json(json!({ "ok": true, "policy": policy })).into_response()
}

async fn register_team_channel(
    State(state): State<Arc<ControlPlaneState>>,
    headers: HeaderMap,
    Json(req): Json<RegisterChannelRequest>,
) -> Response {
    let Some(sess) = state.authenticate(&headers) else {
        return (
            StatusCode::UNAUTHORIZED,
            Json(json!({ "error": "unauthorized" })),
        )
            .into_response();
    };
    let mut entry = state.team_channels.entry(sess.tenant_id).or_default();
    if let Some(existing) = entry.iter_mut().find(|c| c.id == req.channel.id) {
        *existing = req.channel;
    } else {
        entry.push(req.channel);
    }
    Json(json!({ "ok": true, "channel_count": entry.len() })).into_response()
}

async fn billing_reserve(
    State(state): State<Arc<ControlPlaneState>>,
    headers: HeaderMap,
    Json(req): Json<ReserveRequest>,
) -> Response {
    let Some(sess) = state.authenticate(&headers) else {
        return (
            StatusCode::UNAUTHORIZED,
            Json(json!({ "error": "unauthorized" })),
        )
            .into_response();
    };
    let est_micros =
        estimate_cost_micros(&req.model, req.estimated_tokens, 0, req.estimated_tokens / 2);
    let policy = state.policies.get(&sess.tenant_id).map(|p| p.clone());
    let mut res = state.billing.reserve_with_policy(
        &sess.tenant_id,
        &req.reservation_id,
        &req.model,
        est_micros,
        policy.as_ref(),
    );

    if res.ok {
        if let Some(ref rb) = state.redis_billing {
            let reserve_amount = if res.downgrade_to_model.is_some() {
                (est_micros / 4).max(1)
            } else {
                est_micros
            };
            match rb
                .reserve(&sess.tenant_id, &req.reservation_id, reserve_amount, 600)
                .await
            {
                Ok(mut redis_res) => {
                    redis_res.downgrade_to_model = res.downgrade_to_model.clone();
                    if res.code == "BUDGET_DOWNGRADED" && redis_res.ok {
                        redis_res.code = res.code.clone();
                    }
                    res = redis_res;
                }
                Err(e) => {
                    warn!(error = %e, "RedisLuaBilling reserve failed; using in-memory ledger result");
                }
            }
        }
    }

    if res.ok {
        Json(res).into_response()
    } else {
        (StatusCode::PAYMENT_REQUIRED, Json(res)).into_response()
    }
}

async fn billing_settle(
    State(state): State<Arc<ControlPlaneState>>,
    headers: HeaderMap,
    Json(req): Json<SettleRequest>,
) -> Response {
    let Some(sess) = state.authenticate(&headers) else {
        return (
            StatusCode::UNAUTHORIZED,
            Json(json!({ "error": "unauthorized" })),
        )
            .into_response();
    };
    let mut res = if req.release_only {
        state.billing.release(&req.reservation_id)
    } else {
        let actual_micros = estimate_cost_micros(
            &req.model,
            req.input_tokens,
            req.cache_read_tokens,
            req.output_tokens,
        );
        state.billing.settle(&req.reservation_id, actual_micros)
    };

    if let Some(ref rb) = state.redis_billing {
        let redis_outcome = if req.release_only {
            rb.release(&sess.tenant_id, &req.reservation_id).await
        } else {
            let actual_micros = estimate_cost_micros(
                &req.model,
                req.input_tokens,
                req.cache_read_tokens,
                req.output_tokens,
            );
            rb.settle(&sess.tenant_id, &req.reservation_id, actual_micros)
                .await
        };
        match redis_outcome {
            Ok(redis_res) => res = redis_res,
            Err(e) => {
                warn!(error = %e, "RedisLuaBilling settle/release failed; using in-memory ledger result");
            }
        }
    }

    Json(res).into_response()
}

async fn billing_balance(
    State(state): State<Arc<ControlPlaneState>>,
    headers: HeaderMap,
) -> Response {
    let Some(sess) = state.authenticate(&headers) else {
        return (
            StatusCode::UNAUTHORIZED,
            Json(json!({ "error": "unauthorized" })),
        )
            .into_response();
    };
    match state.billing.balance(&sess.tenant_id) {
        Some(snap) => Json(snap).into_response(),
        None => (
            StatusCode::NOT_FOUND,
            Json(json!({ "error": "tenant wallet not found" })),
        )
            .into_response(),
    }
}

async fn telemetry_ingest(
    State(state): State<Arc<ControlPlaneState>>,
    headers: HeaderMap,
    Json(raw): Json<Value>,
) -> Response {
    let Some(sess) = state.authenticate(&headers) else {
        return (
            StatusCode::UNAUTHORIZED,
            Json(json!({ "error": "unauthorized" })),
        )
            .into_response();
    };

    if let Err(msg) = validate_sanitized_json(&raw) {
        return (StatusCode::BAD_REQUEST, Json(json!({ "error": msg }))).into_response();
    }

    let mut ev: SanitizedTelemetryEvent = match serde_json::from_value(raw) {
        Ok(e) => e,
        Err(e) => {
            return (
                StatusCode::BAD_REQUEST,
                Json(json!({ "error": format!("invalid telemetry schema: {}", e) })),
            )
                .into_response();
        }
    };
    ev.tenant_id = sess.tenant_id;
    if let Some(ref sink) = state.clickhouse_sink {
        sink.enqueue(ev.clone());
    }
    state.telemetry.ingest(ev);
    Json(json!({ "ok": true })).into_response()
}

async fn telemetry_analytics(
    State(state): State<Arc<ControlPlaneState>>,
    headers: HeaderMap,
) -> Response {
    let Some(sess) = state.authenticate(&headers) else {
        return (
            StatusCode::UNAUTHORIZED,
            Json(json!({ "error": "unauthorized" })),
        )
            .into_response();
    };
    let summary = state.telemetry.summarize_tenant(&sess.tenant_id);
    let events = state.telemetry.events_for_tenant(&sess.tenant_id);
    Json(json!({
        "summary": summary,
        "recent_events": events,
    }))
    .into_response()
}

pub mod auth;
pub mod billing;
pub mod storage;
pub mod telemetry;

use axum::{
    body::Bytes,
    extract::State,
    http::{header, HeaderMap, StatusCode},
    response::{IntoResponse, Response},
    routing::{get, post},
    Json, Router,
};
use billing::{estimate_cost_micros, BillingLedger, TenantPolicy};
use dashmap::{mapref::entry::Entry, DashMap};
use gateway_core::ChannelConfig;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::sync::{
    atomic::{AtomicU64, Ordering},
    Arc,
};
use storage::{ClickHouseBatchSink, PostgresPolicyStore, RedisLuaBilling, StorageConfig};
use telemetry::{validate_sanitized_json, SanitizedTelemetryEvent, TelemetryStore};
use tracing::{info, warn};
use uuid::Uuid;

pub const POSTGRES_SCHEMA_SQL: &str = include_str!("../deploy/postgres_schema.sql");

const DEFAULT_DEV_JWT_SECRET: &[u8] = b"loomgate-dev-jwt-secret-change-in-production";
const DEFAULT_DEV_WEBHOOK_SECRET: &[u8] = b"loomgate-dev-webhook-secret";
const DEFAULT_TOKEN_TTL_SECS: u64 = 86_400;
const MIN_PROD_JWT_SECRET_LEN: usize = 16;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UserAccount {
    pub email: String,
    pub password_hash: String,
    pub tenant_id: String,
    pub role: String,
}

#[derive(Debug, Clone)]
pub struct AuthSession {
    pub email: String,
    pub tenant_id: String,
    pub role: String,
}

#[derive(Default)]
pub struct ControlPlaneMetrics {
    pub auth_login_success: AtomicU64,
    pub auth_login_failure: AtomicU64,
    pub auth_registrations: AtomicU64,
    pub billing_reserves_ok: AtomicU64,
    pub billing_reserves_rejected: AtomicU64,
    pub billing_settles: AtomicU64,
    pub webhooks_applied: AtomicU64,
    pub webhooks_deduplicated: AtomicU64,
    pub webhooks_rejected: AtomicU64,
    pub telemetry_accepted: AtomicU64,
    pub telemetry_rejected: AtomicU64,
}

pub struct ControlPlaneState {
    pub users: DashMap<String, UserAccount>,
    pub team_channels: DashMap<String, Vec<ChannelConfig>>,
    pub policies: DashMap<String, TenantPolicy>,
    pub tenant_plans: DashMap<String, String>,
    pub webhook_events_seen: DashMap<String, u64>,
    pub billing: BillingLedger,
    pub telemetry: TelemetryStore,
    pub metrics: ControlPlaneMetrics,
    pub storage_mode: String,
    pub jwt_secret: Vec<u8>,
    pub webhook_secret: Option<Vec<u8>>,
    pub clickhouse_sink: Option<ClickHouseBatchSink>,
    pub redis_billing: Option<RedisLuaBilling>,
    pub pg_store: Option<PostgresPolicyStore>,
}

impl ControlPlaneState {
    /// Initializes the Cloud Control Plane with a default developer team account (`dev@loomgate.dev`)
    /// and 100 USD (100_000_000 micro-USD) credit balance ready for immediate local/team onboarding.
    pub fn with_default_seed() -> Arc<Self> {
        let state = Self::new_state(
            "memory".into(),
            DEFAULT_DEV_JWT_SECRET.to_vec(),
            Some(DEFAULT_DEV_WEBHOOK_SECRET.to_vec()),
            true,
            None,
            None,
            None,
        );
        Arc::new(state)
    }

    /// Initializes the Cloud Control Plane from environment variables with fail-closed production guards:
    /// - When `CLOUD_STORAGE_MODE=production`, `CLOUD_JWT_SECRET` MUST be set (>= 16 chars),
    ///   `dev@loomgate.dev` is NOT seeded unless `CLOUD_DEV_SEED=true`, and `CLOUD_WEBHOOK_SECRET`
    ///   has no dev fallback.
    pub async fn try_from_env() -> Result<Arc<Self>, String> {
        let cfg = StorageConfig::from_env();
        let env_jwt = std::env::var("CLOUD_JWT_SECRET")
            .ok()
            .filter(|s| !s.trim().is_empty());
        let env_webhook = std::env::var("CLOUD_WEBHOOK_SECRET")
            .ok()
            .filter(|s| !s.trim().is_empty());
        let dev_seed_flag = std::env::var("CLOUD_DEV_SEED")
            .map(|v| v.trim().eq_ignore_ascii_case("true"))
            .unwrap_or(false);

        let (jwt_secret, webhook_secret, should_seed_dev) = if cfg.storage_mode == "production" {
            let secret = env_jwt.ok_or_else(|| {
                "CLOUD_JWT_SECRET must be set when CLOUD_STORAGE_MODE=production".to_string()
            })?;
            if secret.len() < MIN_PROD_JWT_SECRET_LEN {
                return Err(format!(
                    "CLOUD_JWT_SECRET must be at least {MIN_PROD_JWT_SECRET_LEN} characters in production mode"
                ));
            }
            (
                secret.into_bytes(),
                env_webhook.map(|s| s.into_bytes()),
                dev_seed_flag,
            )
        } else {
            (
                env_jwt
                    .map(|s| s.into_bytes())
                    .unwrap_or_else(|| DEFAULT_DEV_JWT_SECRET.to_vec()),
                Some(
                    env_webhook
                        .map(|s| s.into_bytes())
                        .unwrap_or_else(|| DEFAULT_DEV_WEBHOOK_SECRET.to_vec()),
                ),
                true,
            )
        };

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

        let state = Self::new_state(
            cfg.storage_mode,
            jwt_secret,
            webhook_secret,
            should_seed_dev,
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

        Ok(Arc::new(state))
    }

    pub async fn from_env() -> Arc<Self> {
        Self::try_from_env()
            .await
            .expect("failed to initialize ControlPlaneState from environment")
    }

    fn new_state(
        storage_mode: String,
        jwt_secret: Vec<u8>,
        webhook_secret: Option<Vec<u8>>,
        seed_dev: bool,
        clickhouse_sink: Option<ClickHouseBatchSink>,
        redis_billing: Option<RedisLuaBilling>,
        pg_store: Option<PostgresPolicyStore>,
    ) -> Self {
        let state = Self {
            users: DashMap::new(),
            team_channels: DashMap::new(),
            policies: DashMap::new(),
            tenant_plans: DashMap::new(),
            webhook_events_seen: DashMap::new(),
            billing: BillingLedger::new(),
            telemetry: TelemetryStore::new(),
            metrics: ControlPlaneMetrics::default(),
            storage_mode,
            jwt_secret,
            webhook_secret,
            clickhouse_sink,
            redis_billing,
            pg_store,
        };
        if seed_dev {
            let password_hash = auth::hash_password("loomgate-dev-password")
                .expect("argon2id hashing of default seed password must succeed");
            state.users.insert(
                "dev@loomgate.dev".into(),
                UserAccount {
                    email: "dev@loomgate.dev".into(),
                    password_hash,
                    tenant_id: "team-default".into(),
                    role: "owner".into(),
                },
            );
            state.billing.seed_tenant("team-default", 100_000_000);
            state.team_channels.insert("team-default".into(), vec![]);
            state
                .policies
                .insert("team-default".into(), TenantPolicy::default());
            state.tenant_plans.insert("team-default".into(), "team".into());
        }
        state
    }

    fn authenticate(&self, headers: &HeaderMap) -> Option<AuthSession> {
        let token = headers
            .get(header::AUTHORIZATION)
            .and_then(|v| v.to_str().ok())
            .and_then(|s| s.strip_prefix("Bearer "))?;
        let claims = auth::verify_token(&self.jwt_secret, token, auth::now_unix_secs())?;
        Some(AuthSession {
            email: claims.email,
            tenant_id: claims.tenant_id,
            role: claims.role,
        })
    }

    fn require_admin(&self, headers: &HeaderMap) -> Result<AuthSession, (StatusCode, &'static str)> {
        let Some(sess) = self.authenticate(headers) else {
            return Err((StatusCode::UNAUTHORIZED, "unauthorized"));
        };
        if sess.role != "owner" && sess.role != "admin" {
            return Err((
                StatusCode::FORBIDDEN,
                "forbidden: owner or admin role required",
            ));
        }
        Ok(sess)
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
struct RegisterRequest {
    email: String,
    password: String,
    #[serde(default)]
    tenant_id: Option<String>,
    #[serde(default)]
    tenant_name: Option<String>,
}

#[derive(Deserialize)]
struct CreateMemberRequest {
    email: String,
    password: String,
    #[serde(default)]
    role: Option<String>,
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

#[derive(Deserialize)]
struct BillingWebhookEvent {
    event_id: String,
    #[serde(default)]
    event_type: String,
    tenant_id: String,
    #[serde(default)]
    credit_micros: Option<u64>,
    #[serde(default)]
    plan: Option<String>,
}

pub fn build_router(state: Arc<ControlPlaneState>) -> Router {
    Router::new()
        .route("/healthz", get(healthz))
        .route("/metrics", get(prometheus_metrics))
        .route("/api/v1/auth/login", post(login))
        .route("/api/v1/auth/register", post(register_tenant))
        .route("/api/v1/edge/bootstrap", get(edge_bootstrap))
        .route("/api/v1/admin/channels", post(register_team_channel))
        .route(
            "/api/v1/admin/members",
            get(list_members).post(create_member),
        )
        .route(
            "/api/v1/admin/policy",
            get(get_tenant_policy).put(update_tenant_policy),
        )
        .route("/api/v1/billing/reserve", post(billing_reserve))
        .route("/api/v1/billing/settle", post(billing_settle))
        .route("/api/v1/billing/balance", get(billing_balance))
        .route("/api/v1/billing/webhook", post(billing_webhook))
        .route("/api/v1/telemetry/ingest", post(telemetry_ingest))
        .route("/api/v1/telemetry/analytics", get(telemetry_analytics))
        .with_state(state)
}

async fn healthz(State(state): State<Arc<ControlPlaneState>>) -> impl IntoResponse {
    Json(json!({
        "status": "ok",
        "service": "loomgate-cloud-control-plane",
        "version": "2.1.1",
        "privacy_mode": "sanitized_metadata_only",
        "storage_mode": state.storage_mode,
        "clickhouse_enabled": state.clickhouse_sink.is_some(),
        "webhook_configured": state.webhook_secret.is_some(),
    }))
}

async fn prometheus_metrics(State(state): State<Arc<ControlPlaneState>>) -> impl IntoResponse {
    let (wallet_count, total_avail, total_resv, total_settled) = state.billing.aggregate_totals();
    let users_total = state.users.len();
    let m = &state.metrics;

    use std::fmt::Write as _;
    let mut body = String::new();
    let _ = writeln!(body, "# HELP loomgate_cloud_up Cloud control plane liveness gauge.");
    let _ = writeln!(body, "# TYPE loomgate_cloud_up gauge");
    let _ = writeln!(body, "loomgate_cloud_up 1");
    let _ = writeln!(body, "# HELP loomgate_cloud_tenants_total Number of active tenant wallets.");
    let _ = writeln!(body, "# TYPE loomgate_cloud_tenants_total gauge");
    let _ = writeln!(body, "loomgate_cloud_tenants_total {wallet_count}");
    let _ = writeln!(body, "# HELP loomgate_cloud_users_total Number of registered user accounts.");
    let _ = writeln!(body, "# TYPE loomgate_cloud_users_total gauge");
    let _ = writeln!(body, "loomgate_cloud_users_total {users_total}");
    let _ = writeln!(body, "# HELP loomgate_cloud_auth_logins_total Login attempts by outcome.");
    let _ = writeln!(body, "# TYPE loomgate_cloud_auth_logins_total counter");
    let _ = writeln!(body, "loomgate_cloud_auth_logins_total{{outcome=\"success\"}} {}", m.auth_login_success.load(Ordering::Relaxed));
    let _ = writeln!(body, "loomgate_cloud_auth_logins_total{{outcome=\"failure\"}} {}", m.auth_login_failure.load(Ordering::Relaxed));
    let _ = writeln!(body, "# HELP loomgate_cloud_auth_registrations_total Self-serve tenant registrations.");
    let _ = writeln!(body, "# TYPE loomgate_cloud_auth_registrations_total counter");
    let _ = writeln!(body, "loomgate_cloud_auth_registrations_total {}", m.auth_registrations.load(Ordering::Relaxed));
    let _ = writeln!(body, "# HELP loomgate_cloud_billing_reserves_total Billing reserve operations by outcome.");
    let _ = writeln!(body, "# TYPE loomgate_cloud_billing_reserves_total counter");
    let _ = writeln!(body, "loomgate_cloud_billing_reserves_total{{outcome=\"ok\"}} {}", m.billing_reserves_ok.load(Ordering::Relaxed));
    let _ = writeln!(body, "loomgate_cloud_billing_reserves_total{{outcome=\"rejected\"}} {}", m.billing_reserves_rejected.load(Ordering::Relaxed));
    let _ = writeln!(body, "# HELP loomgate_cloud_billing_settles_total Billing settle/release operations.");
    let _ = writeln!(body, "# TYPE loomgate_cloud_billing_settles_total counter");
    let _ = writeln!(body, "loomgate_cloud_billing_settles_total {}", m.billing_settles.load(Ordering::Relaxed));
    let _ = writeln!(body, "# HELP loomgate_cloud_billing_webhooks_total Billing webhook deliveries by outcome.");
    let _ = writeln!(body, "# TYPE loomgate_cloud_billing_webhooks_total counter");
    let _ = writeln!(body, "loomgate_cloud_billing_webhooks_total{{outcome=\"applied\"}} {}", m.webhooks_applied.load(Ordering::Relaxed));
    let _ = writeln!(body, "loomgate_cloud_billing_webhooks_total{{outcome=\"deduplicated\"}} {}", m.webhooks_deduplicated.load(Ordering::Relaxed));
    let _ = writeln!(body, "loomgate_cloud_billing_webhooks_total{{outcome=\"rejected\"}} {}", m.webhooks_rejected.load(Ordering::Relaxed));
    let _ = writeln!(body, "# HELP loomgate_cloud_billing_available_micros_total Sum of available tenant credits in micro-USD.");
    let _ = writeln!(body, "# TYPE loomgate_cloud_billing_available_micros_total gauge");
    let _ = writeln!(body, "loomgate_cloud_billing_available_micros_total {total_avail}");
    let _ = writeln!(body, "# HELP loomgate_cloud_billing_reserved_micros_total Sum of in-flight reserved credits in micro-USD.");
    let _ = writeln!(body, "# TYPE loomgate_cloud_billing_reserved_micros_total gauge");
    let _ = writeln!(body, "loomgate_cloud_billing_reserved_micros_total {total_resv}");
    let _ = writeln!(body, "# HELP loomgate_cloud_billing_settled_micros_total Sum of settled spend in micro-USD.");
    let _ = writeln!(body, "# TYPE loomgate_cloud_billing_settled_micros_total counter");
    let _ = writeln!(body, "loomgate_cloud_billing_settled_micros_total {total_settled}");
    let _ = writeln!(body, "# HELP loomgate_cloud_telemetry_events_total Sanitized telemetry events by outcome.");
    let _ = writeln!(body, "# TYPE loomgate_cloud_telemetry_events_total counter");
    let _ = writeln!(body, "loomgate_cloud_telemetry_events_total{{outcome=\"accepted\"}} {}", m.telemetry_accepted.load(Ordering::Relaxed));
    let _ = writeln!(body, "loomgate_cloud_telemetry_events_total{{outcome=\"rejected\"}} {}", m.telemetry_rejected.load(Ordering::Relaxed));

    (
        StatusCode::OK,
        [(
            header::CONTENT_TYPE,
            "text/plain; version=0.0.4; charset=utf-8",
        )],
        body,
    )
}

async fn login(
    State(state): State<Arc<ControlPlaneState>>,
    Json(req): Json<LoginRequest>,
) -> Response {
    let email = req.email.trim().to_lowercase();
    let Some(user) = state.users.get(&email).map(|u| u.clone()) else {
        state
            .metrics
            .auth_login_failure
            .fetch_add(1, Ordering::Relaxed);
        return (
            StatusCode::UNAUTHORIZED,
            Json(json!({ "error": "invalid email or password" })),
        )
            .into_response();
    };

    if !auth::verify_password(&req.password, &user.password_hash) {
        state
            .metrics
            .auth_login_failure
            .fetch_add(1, Ordering::Relaxed);
        return (
            StatusCode::UNAUTHORIZED,
            Json(json!({ "error": "invalid email or password" })),
        )
            .into_response();
    }

    let token = match auth::issue_token(
        &state.jwt_secret,
        &user.email,
        &user.tenant_id,
        &user.role,
        DEFAULT_TOKEN_TTL_SECS,
    ) {
        Ok(t) => t,
        Err(e) => {
            warn!(error = %e, "failed to issue stateless auth token");
            return (
                StatusCode::INTERNAL_SERVER_ERROR,
                Json(json!({ "error": "failed to issue token" })),
            )
                .into_response();
        }
    };

    state
        .metrics
        .auth_login_success
        .fetch_add(1, Ordering::Relaxed);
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

async fn register_tenant(
    State(state): State<Arc<ControlPlaneState>>,
    Json(req): Json<RegisterRequest>,
) -> Response {
    let email = req.email.trim().to_lowercase();
    if !is_valid_email(&email) {
        return (
            StatusCode::BAD_REQUEST,
            Json(json!({ "error": "invalid email address" })),
        )
            .into_response();
    }
    if req.password.len() < 8 {
        return (
            StatusCode::BAD_REQUEST,
            Json(json!({ "error": "password must be at least 8 characters" })),
        )
            .into_response();
    }

    let tenant_id = match req.tenant_id {
        Some(raw) => {
            let trimmed = raw.trim().to_string();
            if !is_valid_tenant_id(&trimmed) {
                return (
                    StatusCode::BAD_REQUEST,
                    Json(json!({ "error": "invalid tenant_id format" })),
                )
                    .into_response();
            }
            if state.billing.balance(&trimmed).is_some()
                || state.tenant_plans.contains_key(&trimmed)
                || state.policies.contains_key(&trimmed)
            {
                return (
                    StatusCode::CONFLICT,
                    Json(json!({ "error": "tenant_id already exists" })),
                )
                    .into_response();
            }
            trimmed
        }
        None => format!("tenant-{}", &Uuid::new_v4().simple().to_string()[..12]),
    };

    let password_hash = match auth::hash_password(&req.password) {
        Ok(h) => h,
        Err(e) => {
            warn!(error = %e, "failed to hash password during registration");
            return (
                StatusCode::INTERNAL_SERVER_ERROR,
                Json(json!({ "error": "registration failed" })),
            )
                .into_response();
        }
    };

    match state.users.entry(email.clone()) {
        Entry::Occupied(_) => {
            return (
                StatusCode::CONFLICT,
                Json(json!({ "error": "email already registered" })),
            )
                .into_response();
        }
        Entry::Vacant(slot) => {
            slot.insert(UserAccount {
                email: email.clone(),
                password_hash,
                tenant_id: tenant_id.clone(),
                role: "owner".into(),
            });
        }
    }

    state.billing.seed_tenant(&tenant_id, 0);
    state.team_channels.insert(tenant_id.clone(), vec![]);
    state
        .policies
        .insert(tenant_id.clone(), TenantPolicy::default());
    state.tenant_plans.insert(tenant_id.clone(), "free".into());
    state
        .metrics
        .auth_registrations
        .fetch_add(1, Ordering::Relaxed);

    let token = match auth::issue_token(
        &state.jwt_secret,
        &email,
        &tenant_id,
        "owner",
        DEFAULT_TOKEN_TTL_SECS,
    ) {
        Ok(t) => t,
        Err(e) => {
            warn!(error = %e, "failed to issue registration token");
            return (
                StatusCode::INTERNAL_SERVER_ERROR,
                Json(json!({ "error": "failed to issue token" })),
            )
                .into_response();
        }
    };

    let balance = state.billing.balance(&tenant_id);
    (
        StatusCode::CREATED,
        Json(json!({
            "token": token,
            "email": email,
            "tenant_id": tenant_id,
            "tenant_name": req.tenant_name,
            "role": "owner",
            "plan": "free",
            "balance": balance,
        })),
    )
        .into_response()
}

async fn list_members(
    State(state): State<Arc<ControlPlaneState>>,
    headers: HeaderMap,
) -> Response {
    let sess = match state.require_admin(&headers) {
        Ok(s) => s,
        Err((status, msg)) => return (status, Json(json!({ "error": msg }))).into_response(),
    };

    let mut members: Vec<Value> = state
        .users
        .iter()
        .filter(|entry| entry.value().tenant_id == sess.tenant_id)
        .map(|entry| {
            let u = entry.value();
            json!({
                "email": u.email,
                "tenant_id": u.tenant_id,
                "role": u.role,
            })
        })
        .collect();
    members.sort_by(|a, b| {
        a.get("email")
            .and_then(|v| v.as_str())
            .cmp(&b.get("email").and_then(|v| v.as_str()))
    });

    Json(json!({
        "tenant_id": sess.tenant_id,
        "members": members,
    }))
    .into_response()
}

async fn create_member(
    State(state): State<Arc<ControlPlaneState>>,
    headers: HeaderMap,
    Json(req): Json<CreateMemberRequest>,
) -> Response {
    let sess = match state.require_admin(&headers) {
        Ok(s) => s,
        Err((status, msg)) => return (status, Json(json!({ "error": msg }))).into_response(),
    };

    let email = req.email.trim().to_lowercase();
    if !is_valid_email(&email) {
        return (
            StatusCode::BAD_REQUEST,
            Json(json!({ "error": "invalid email address" })),
        )
            .into_response();
    }
    if req.password.len() < 8 {
        return (
            StatusCode::BAD_REQUEST,
            Json(json!({ "error": "password must be at least 8 characters" })),
        )
            .into_response();
    }

    let role = req
        .role
        .as_deref()
        .unwrap_or("member")
        .trim()
        .to_lowercase();
    if !matches!(role.as_str(), "owner" | "admin" | "member" | "viewer") {
        return (
            StatusCode::BAD_REQUEST,
            Json(json!({ "error": "role must be one of: owner, admin, member, viewer" })),
        )
            .into_response();
    }
    if role == "owner" && sess.role != "owner" {
        return (
            StatusCode::FORBIDDEN,
            Json(json!({ "error": "only an owner may assign the owner role" })),
        )
            .into_response();
    }

    let password_hash = match auth::hash_password(&req.password) {
        Ok(h) => h,
        Err(e) => {
            warn!(error = %e, "failed to hash member password");
            return (
                StatusCode::INTERNAL_SERVER_ERROR,
                Json(json!({ "error": "member creation failed" })),
            )
                .into_response();
        }
    };

    match state.users.entry(email.clone()) {
        Entry::Occupied(_) => {
            return (
                StatusCode::CONFLICT,
                Json(json!({ "error": "email already registered" })),
            )
                .into_response();
        }
        Entry::Vacant(slot) => {
            slot.insert(UserAccount {
                email: email.clone(),
                password_hash,
                tenant_id: sess.tenant_id.clone(),
                role: role.clone(),
            });
        }
    }

    (
        StatusCode::CREATED,
        Json(json!({
            "ok": true,
            "member": {
                "email": email,
                "tenant_id": sess.tenant_id,
                "role": role,
            }
        })),
    )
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
    let plan = state
        .tenant_plans
        .get(&sess.tenant_id)
        .map(|p| p.clone())
        .unwrap_or_else(|| "team".into());
    Json(json!({
        "tenant_id": sess.tenant_id,
        "plan": plan,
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
    let sess = match state.require_admin(&headers) {
        Ok(s) => s,
        Err((status, msg)) => return (status, Json(json!({ "error": msg }))).into_response(),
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
    let sess = match state.require_admin(&headers) {
        Ok(s) => s,
        Err((status, msg)) => return (status, Json(json!({ "error": msg }))).into_response(),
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
        state
            .metrics
            .billing_reserves_ok
            .fetch_add(1, Ordering::Relaxed);
        Json(res).into_response()
    } else {
        state
            .metrics
            .billing_reserves_rejected
            .fetch_add(1, Ordering::Relaxed);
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

    state.metrics.billing_settles.fetch_add(1, Ordering::Relaxed);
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

async fn billing_webhook(
    State(state): State<Arc<ControlPlaneState>>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    let Some(ref secret) = state.webhook_secret else {
        state
            .metrics
            .webhooks_rejected
            .fetch_add(1, Ordering::Relaxed);
        return (
            StatusCode::SERVICE_UNAVAILABLE,
            Json(json!({ "error": "webhook secret not configured" })),
        )
            .into_response();
    };

    let Some(sig_header) = headers
        .get("x-loomgate-signature")
        .and_then(|v| v.to_str().ok())
    else {
        state
            .metrics
            .webhooks_rejected
            .fetch_add(1, Ordering::Relaxed);
        return (
            StatusCode::UNAUTHORIZED,
            Json(json!({ "error": "missing X-LoomGate-Signature header" })),
        )
            .into_response();
    };

    if !auth::verify_webhook_signature(secret, &body, sig_header) {
        state
            .metrics
            .webhooks_rejected
            .fetch_add(1, Ordering::Relaxed);
        return (
            StatusCode::UNAUTHORIZED,
            Json(json!({ "error": "invalid webhook signature" })),
        )
            .into_response();
    }

    let event: BillingWebhookEvent = match serde_json::from_slice(&body) {
        Ok(ev) => ev,
        Err(e) => {
            state
                .metrics
                .webhooks_rejected
                .fetch_add(1, Ordering::Relaxed);
            return (
                StatusCode::BAD_REQUEST,
                Json(json!({ "error": format!("invalid webhook payload: {e}") })),
            )
                .into_response();
        }
    };

    if event.event_id.trim().is_empty() || event.tenant_id.trim().is_empty() {
        state
            .metrics
            .webhooks_rejected
            .fetch_add(1, Ordering::Relaxed);
        return (
            StatusCode::BAD_REQUEST,
            Json(json!({ "error": "event_id and tenant_id are required" })),
        )
            .into_response();
    }

    let event_id = event.event_id.trim().to_string();
    let tenant_id = event.tenant_id.trim().to_string();

    match state.webhook_events_seen.entry(event_id.clone()) {
        Entry::Occupied(_) => {
            state
                .metrics
                .webhooks_deduplicated
                .fetch_add(1, Ordering::Relaxed);
            let plan = state
                .tenant_plans
                .get(&tenant_id)
                .map(|p| p.clone())
                .unwrap_or_else(|| "free".into());
            let balance = state.billing.balance(&tenant_id);
            return Json(json!({
                "ok": true,
                "deduplicated": true,
                "event_id": event_id,
                "event_type": event.event_type,
                "tenant_id": tenant_id,
                "plan": plan,
                "balance": balance,
            }))
            .into_response();
        }
        Entry::Vacant(slot) => {
            slot.insert(auth::now_unix_secs());
        }
    }

    if let Some(amount) = event.credit_micros.filter(|&a| a > 0) {
        state.billing.credit_tenant(&tenant_id, amount);
        if let Some(ref rb) = state.redis_billing {
            if let Err(e) = rb.credit(&tenant_id, amount).await {
                warn!(error = %e, tenant_id = %tenant_id, "RedisLuaBilling credit failed; in-memory ledger updated");
            }
        }
    }

    if let Some(ref plan) = event.plan {
        let trimmed = plan.trim();
        if !trimmed.is_empty() {
            state
                .tenant_plans
                .insert(tenant_id.clone(), trimmed.to_string());
        }
    }

    state
        .metrics
        .webhooks_applied
        .fetch_add(1, Ordering::Relaxed);
    let current_plan = state
        .tenant_plans
        .get(&tenant_id)
        .map(|p| p.clone())
        .unwrap_or_else(|| "free".into());
    let balance = state.billing.balance(&tenant_id);

    Json(json!({
        "ok": true,
        "deduplicated": false,
        "event_id": event_id,
        "event_type": event.event_type,
        "tenant_id": tenant_id,
        "plan": current_plan,
        "balance": balance,
    }))
    .into_response()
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
        state
            .metrics
            .telemetry_rejected
            .fetch_add(1, Ordering::Relaxed);
        return (StatusCode::BAD_REQUEST, Json(json!({ "error": msg }))).into_response();
    }

    let mut ev: SanitizedTelemetryEvent = match serde_json::from_value(raw) {
        Ok(e) => e,
        Err(e) => {
            state
                .metrics
                .telemetry_rejected
                .fetch_add(1, Ordering::Relaxed);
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
    state
        .metrics
        .telemetry_accepted
        .fetch_add(1, Ordering::Relaxed);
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

fn is_valid_email(email: &str) -> bool {
    let Some((local, domain)) = email.split_once('@') else {
        return false;
    };
    !local.is_empty() && domain.contains('.') && !domain.starts_with('.') && !domain.ends_with('.')
}

fn is_valid_tenant_id(id: &str) -> bool {
    !id.is_empty()
        && id.len() <= 64
        && id
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_')
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::net::TcpListener;
    use tokio::sync::Mutex;

    static ENV_LOCK: Mutex<()> = Mutex::const_new(());

    async fn spawn_test_server(state: Arc<ControlPlaneState>) -> String {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let app = build_router(state);
        tokio::spawn(async move {
            axum::serve(listener, app).await.unwrap();
        });
        format!("http://{addr}")
    }

    #[tokio::test]
    async fn production_mode_fails_closed_without_jwt_secret_and_disables_dev_seed() {
        let _guard = ENV_LOCK.lock().await;

        std::env::set_var("CLOUD_STORAGE_MODE", "production");
        std::env::remove_var("CLOUD_JWT_SECRET");
        std::env::remove_var("CLOUD_DEV_SEED");
        std::env::remove_var("CLOUD_WEBHOOK_SECRET");

        let err = match ControlPlaneState::try_from_env().await {
            Ok(_) => panic!("production without CLOUD_JWT_SECRET must fail closed"),
            Err(e) => e,
        };
        assert!(err.contains("CLOUD_JWT_SECRET"), "unexpected error: {err}");

        // Too-short secret must also fail closed
        std::env::set_var("CLOUD_JWT_SECRET", "short");
        assert!(ControlPlaneState::try_from_env().await.is_err());

        // Valid secret succeeds, and dev@loomgate.dev is NOT seeded
        std::env::set_var("CLOUD_JWT_SECRET", "prod-secret-at-least-16-chars");
        let prod_state = ControlPlaneState::try_from_env()
            .await
            .expect("valid production config should initialize");
        assert!(!prod_state.users.contains_key("dev@loomgate.dev"));
        assert!(prod_state.webhook_secret.is_none());

        // Cleanup env vars
        std::env::remove_var("CLOUD_STORAGE_MODE");
        std::env::remove_var("CLOUD_JWT_SECRET");
    }

    #[tokio::test]
    async fn register_rbac_members_billing_webhook_idempotency_and_metrics() {
        let state = ControlPlaneState::with_default_seed();
        let base = spawn_test_server(state.clone()).await;
        let client = reqwest::Client::new();

        // 1. Default seeded dev@loomgate.dev login works with Argon2id + stateless lgc1 token
        let login_res = client
            .post(format!("{base}/api/v1/auth/login"))
            .json(&json!({
                "email": "dev@loomgate.dev",
                "password": "loomgate-dev-password"
            }))
            .send()
            .await
            .unwrap();
        assert_eq!(login_res.status(), 200);
        let login_json: Value = login_res.json().await.unwrap();
        assert_eq!(login_json["role"], "owner");
        assert!(login_json["token"].as_str().unwrap().starts_with("lgc1."));

        // 2. Self-serve tenant registration
        let reg_res = client
            .post(format!("{base}/api/v1/auth/register"))
            .json(&json!({
                "email": "founder@acme.io",
                "password": "correct-horse-battery",
                "tenant_id": "tenant-acme",
                "tenant_name": "Acme AI"
            }))
            .send()
            .await
            .unwrap();
        assert_eq!(reg_res.status(), 201);
        let reg_json: Value = reg_res.json().await.unwrap();
        assert_eq!(reg_json["role"], "owner");
        assert_eq!(reg_json["tenant_id"], "tenant-acme");
        let owner_token = reg_json["token"].as_str().unwrap().to_string();

        // 3. Owner creates a non-admin member; member is forbidden from /api/v1/admin/members
        let create_member_res = client
            .post(format!("{base}/api/v1/admin/members"))
            .bearer_auth(&owner_token)
            .json(&json!({
                "email": "dev@acme.io",
                "password": "member-password-123",
                "role": "member"
            }))
            .send()
            .await
            .unwrap();
        assert_eq!(create_member_res.status(), 201);

        let member_login: Value = client
            .post(format!("{base}/api/v1/auth/login"))
            .json(&json!({
                "email": "dev@acme.io",
                "password": "member-password-123"
            }))
            .send()
            .await
            .unwrap()
            .json()
            .await
            .unwrap();
        let member_token = member_login["token"].as_str().unwrap();

        let forbidden_res = client
            .get(format!("{base}/api/v1/admin/members"))
            .bearer_auth(member_token)
            .send()
            .await
            .unwrap();
        assert_eq!(forbidden_res.status(), 403);

        let owner_members_res = client
            .get(format!("{base}/api/v1/admin/members"))
            .bearer_auth(&owner_token)
            .send()
            .await
            .unwrap();
        assert_eq!(owner_members_res.status(), 200);
        let members_json: Value = owner_members_res.json().await.unwrap();
        assert_eq!(members_json["members"].as_array().unwrap().len(), 2);

        // 4. Signed billing webhook: invalid signature rejected, valid signature credits once, duplicate event_id is idempotent
        let webhook_body = br#"{"event_id":"evt_topup_001","event_type":"payment.succeeded","tenant_id":"tenant-acme","credit_micros":5000000,"plan":"pro"}"#;
        let bad_wh = client
            .post(format!("{base}/api/v1/billing/webhook"))
            .header("X-LoomGate-Signature", "sha256=0000000000000000000000000000000000000000000000000000000000000000")
            .body(webhook_body.to_vec())
            .send()
            .await
            .unwrap();
        assert_eq!(bad_wh.status(), 401);

        let sig = auth::compute_webhook_signature(DEFAULT_DEV_WEBHOOK_SECRET, webhook_body);
        let wh_1 = client
            .post(format!("{base}/api/v1/billing/webhook"))
            .header("X-LoomGate-Signature", format!("sha256={sig}"))
            .body(webhook_body.to_vec())
            .send()
            .await
            .unwrap();
        assert_eq!(wh_1.status(), 200);
        let wh_1_json: Value = wh_1.json().await.unwrap();
        assert_eq!(wh_1_json["deduplicated"], false);
        assert_eq!(wh_1_json["plan"], "pro");
        assert_eq!(wh_1_json["balance"]["available_micros"], 5_000_000);

        // Second delivery of the exact same event_id MUST NOT double-credit
        let wh_2 = client
            .post(format!("{base}/api/v1/billing/webhook"))
            .header("X-LoomGate-Signature", sig)
            .body(webhook_body.to_vec())
            .send()
            .await
            .unwrap();
        assert_eq!(wh_2.status(), 200);
        let wh_2_json: Value = wh_2.json().await.unwrap();
        assert_eq!(wh_2_json["deduplicated"], true);
        assert_eq!(wh_2_json["balance"]["available_micros"], 5_000_000);

        // 5. Prometheus /metrics endpoint exposes counters & gauges
        let metrics_res = client
            .get(format!("{base}/metrics"))
            .send()
            .await
            .unwrap();
        assert_eq!(metrics_res.status(), 200);
        let metrics_text = metrics_res.text().await.unwrap();
        assert!(metrics_text.contains("loomgate_cloud_up 1"));
        assert!(metrics_text.contains(r#"loomgate_cloud_billing_webhooks_total{outcome="applied"} 1"#));
        assert!(metrics_text.contains(r#"loomgate_cloud_billing_webhooks_total{outcome="deduplicated"} 1"#));
        assert!(metrics_text.contains(r#"loomgate_cloud_billing_webhooks_total{outcome="rejected"} 1"#));
    }
}

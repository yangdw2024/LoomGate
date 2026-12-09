use axum::{
    body::Body,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, HeaderName, HeaderValue, StatusCode, Uri},
    middleware::{self, Next},
    response::{IntoResponse, Response},
    routing::{delete, get, post},
    Json, Router,
};
use gateway_core::{
    discover_local_providers, AuthSettings, ChannelConfig, CliTakeoverManager,
    DiscoveredLocalProvider, EditReplayRequest, GatewayConfig, GatewayEngine, GatewayError,
    GatewayResponse, RouteMode, UpstreamProtocol,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::path::{Component, Path as StdPath, PathBuf};
use std::sync::Arc;
use tracing::{error, info};

#[derive(Clone)]
struct AppState {
    engine: Arc<GatewayEngine>,
    takeover: Arc<CliTakeoverManager>,
    bind_addr: String,
    web_dist: Option<PathBuf>,
}

#[derive(Deserialize)]
struct SetRouteModeRequest {
    mode: String,
}

#[derive(Deserialize)]
struct ForkRequest {
    target_model: String,
}

#[derive(Deserialize)]
struct ExportEvalQuery {
    #[serde(default)]
    session_id: Option<String>,
    #[serde(default = "default_eval_limit")]
    limit: usize,
    #[serde(default = "default_true")]
    redact: bool,
}

fn default_eval_limit() -> usize {
    200
}

#[derive(Deserialize)]
struct ExportDiffRequest {
    original_step_id: String,
    forked_step_id: String,
    #[serde(default = "default_true")]
    redact_secrets: bool,
}

fn default_true() -> bool {
    true
}

#[derive(Deserialize)]
struct McpCallRequest {
    tool: String,
    #[serde(default)]
    arguments: Value,
}

#[derive(Deserialize)]
struct CloudLoginRequest {
    control_plane_url: String,
    email: String,
    password: String,
}

#[derive(Deserialize)]
struct ToggleChannelRequest {
    enabled: bool,
}

#[derive(Deserialize)]
struct KillSwitchRequest {
    active: bool,
}

#[derive(Deserialize)]
struct ActivateLicenseRequest {
    license_key: String,
}

#[derive(Deserialize)]
struct DiscoverLocalQuery {
    #[serde(default)]
    ports: Option<String>,
}

#[derive(Deserialize)]
struct ImportLocalRequest {
    provider: DiscoveredLocalProvider,
    #[serde(default)]
    channel_id: Option<String>,
    #[serde(default)]
    offline_fallback: bool,
}

#[derive(Deserialize)]
struct SavingsQuery {
    #[serde(default = "default_savings_days")]
    days: u32,
}

#[derive(Deserialize)]
struct InspectorQuery {
    #[serde(default = "default_inspector_limit")]
    limit: usize,
}

fn default_inspector_limit() -> usize {
    50
}

fn default_savings_days() -> u32 {
    30
}

fn extract_admin_credential(headers: &HeaderMap) -> Option<&str> {
    if let Some(p) = headers.get("x-admin-password").and_then(|v| v.to_str().ok()) {
        return Some(p);
    }
    headers
        .get("authorization")
        .and_then(|v| v.to_str().ok())
        .and_then(|s| s.strip_prefix("Bearer "))
}

fn extract_authority_host(authority: &str) -> Option<String> {
    let s = authority.trim();
    if s.is_empty() { return None; }
    if let Some(rest) = s.strip_prefix('[') {
        let end = rest.find(']')?;
        let host = &rest[..end];
        if host.is_empty() { return None; }
        let after = &rest[end + 1..];
        if !after.is_empty() {
            let port = after.strip_prefix(':')?;
            port.parse::<u16>().ok()?;
        }
        return Some(format!("[{}]", host.to_ascii_lowercase()));
    }
    if s.matches(':').count() > 1 { return None; }
    if let Some((host, port)) = s.split_once(':') {
        if host.is_empty() || port.parse::<u16>().is_err() { return None; }
        Some(host.to_ascii_lowercase())
    } else {
        Some(s.to_ascii_lowercase())
    }
}

fn is_loopback_host(host: &str) -> bool {
    matches!(host, "127.0.0.1" | "localhost" | "::1" | "[::1]")
}

fn is_bind_addr_loopback(bind_addr: &str) -> bool {
    extract_authority_host(bind_addr).is_some_and(|h| is_loopback_host(&h))
}

fn validate_admin_host_and_origin(headers: &HeaderMap, uri_auth: Option<&str>, admin_pw_configured: bool) -> Result<(), (StatusCode, &'static str, &'static str)> {
    let mut req_host_raw: Option<String> = None;
    let mut req_host_only: Option<String> = None;
    if let Some(raw_hv) = headers.get("host") {
        let raw_str = raw_hv.to_str().map_err(|_| (StatusCode::BAD_REQUEST, "invalid_host_header", "Host header is not valid ASCII"))?;
        let parsed = extract_authority_host(raw_str).ok_or((StatusCode::BAD_REQUEST, "invalid_host_header", "malformed Host header"))?;
        req_host_raw = Some(raw_str.trim().to_ascii_lowercase());
        req_host_only = Some(parsed);
    } else if let Some(ua) = uri_auth {
        if let Some(parsed) = extract_authority_host(ua) {
            req_host_raw = Some(ua.trim().to_ascii_lowercase());
            req_host_only = Some(parsed);
        }
    }
    if !admin_pw_configured {
        match req_host_only.as_deref() {
            Some(h) if is_loopback_host(h) => {}
            _ => return Err((StatusCode::FORBIDDEN, "dns_rebinding_blocked", "non-loopback Host header rejected in passwordless local mode")),
        }
    }
    if let Some(orig_hv) = headers.get("origin") {
        let orig_raw = orig_hv.to_str().map_err(|_| (StatusCode::FORBIDDEN, "cross_origin_blocked", "invalid Origin header"))?.trim();
        let orig_lower = orig_raw.to_ascii_lowercase();
        if orig_lower == "null" || orig_lower.is_empty() {
            return Err((StatusCode::FORBIDDEN, "cross_origin_blocked", "null Origin header rejected on admin endpoint"));
        }
        let is_tauri = matches!(orig_lower.as_str(), "tauri://localhost" | "http://tauri.localhost" | "https://tauri.localhost");
        if !is_tauri {
            let rest = orig_lower.strip_prefix("http://").or_else(|| orig_lower.strip_prefix("https://")).ok_or((StatusCode::FORBIDDEN, "cross_origin_blocked", "unsupported Origin scheme"))?;
            let orig_auth = rest.split(['/', '?', '#']).next().unwrap_or("");
            let orig_host = extract_authority_host(orig_auth).ok_or((StatusCode::FORBIDDEN, "cross_origin_blocked", "malformed Origin authority"))?;
            let allowed = if !admin_pw_configured {
                is_loopback_host(&orig_host)
            } else {
                is_loopback_host(&orig_host) || req_host_raw.as_deref() == Some(orig_auth) || req_host_only.as_deref() == Some(orig_host.as_str())
            };
            if !allowed {
                return Err((StatusCode::FORBIDDEN, "cross_origin_blocked", "cross-site Origin rejected on admin endpoint"));
            }
        }
    }
    Ok(())
}

async fn require_admin_auth(
    State(state): State<AppState>,
    req: Request,
    next: Next,
) -> Response {
    let pw_set = state.engine.auth_settings().admin_password.is_some();
    if let Err((code, etype, msg)) = validate_admin_host_and_origin(req.headers(), req.uri().authority().map(|a| a.as_str()), pw_set) {
        return (code, Json(json!({ "error": { "type": etype, "message": msg } }))).into_response();
    }
    if !state
        .engine
        .verify_admin_auth(extract_admin_credential(req.headers()))
    {
        return (
            StatusCode::UNAUTHORIZED,
            Json(json!({
                "error": {
                    "type": "admin_authentication_error",
                    "message": "invalid or missing admin password (supply x-admin-password or Bearer token)"
                }
            })),
        )
            .into_response();
    }
    next.run(req).await
}

fn resolve_persist_path(loaded_config_path: &str) -> PathBuf {
    if let Ok(explicit) = std::env::var("GATEWAY_PERSIST_CONFIG") {
        if !explicit.trim().is_empty() {
            return PathBuf::from(explicit);
        }
    }
    let loaded = PathBuf::from(loaded_config_path);
    match loaded.parent() {
        Some(dir) if !dir.as_os_str().is_empty() => dir.join("config.local.toml"),
        _ => PathBuf::from("config.local.toml"),
    }
}

fn parse_cli_args() -> (String, Option<PathBuf>) {
    let mut config_arg: Option<String> = None;
    let mut web_dist_arg: Option<PathBuf> = None;

    let mut args = std::env::args().skip(1);
    while let Some(arg) = args.next() {
        if arg == "-V" || arg == "--version" {
            println!("gateway-daemon {}", env!("CARGO_PKG_VERSION"));
            std::process::exit(0);
        } else if arg == "-h" || arg == "--help" {
            println!("gateway-daemon {}\nUsage: gateway-daemon [CONFIG_PATH] [--config <PATH>] [--web-dist <DIR>]", env!("CARGO_PKG_VERSION"));
            std::process::exit(0);
        } else if arg == "--config" {
            if let Some(val) = args.next() { if !val.trim().is_empty() { config_arg = Some(val); } }
        } else if let Some(val) = arg.strip_prefix("--config=") {
            if !val.trim().is_empty() { config_arg = Some(val.to_string()); }
        } else if arg == "--web-dist" {
            if let Some(val) = args.next() { if !val.trim().is_empty() { web_dist_arg = Some(PathBuf::from(val)); } }
        } else if let Some(val) = arg.strip_prefix("--web-dist=") {
            if !val.trim().is_empty() { web_dist_arg = Some(PathBuf::from(val)); }
        } else if !arg.starts_with('-') && config_arg.is_none() {
            config_arg = Some(arg);
        } else {
            eprintln!("error: unexpected argument '{}'. Run with --help for usage.", arg);
            std::process::exit(2);
        }
    }

    let config_path = config_arg
        .or_else(|| std::env::var("GATEWAY_CONFIG").ok())
        .unwrap_or_else(|| "config.example.toml".to_string());

    let web_dist = web_dist_arg.or_else(|| {
        std::env::var("LOOMGATE_WEB_DIST")
            .ok()
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .map(PathBuf::from)
    });

    (config_path, web_dist)
}

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| "gateway_daemon=info,gateway_core=info".into()),
        )
        .init();

    let (config_path, raw_web_dist) = parse_cli_args();
    let web_dist = raw_web_dist.and_then(|p| std::fs::canonicalize(&p).ok().or(Some(p)));

    let db_path = std::env::var("GATEWAY_DB_PATH")
        .unwrap_or_else(|_| ".edge-gateway/trajectory.db".to_string());

    let mut config = GatewayConfig::from_file(&config_path)?;
    if let Ok(override_bind) = std::env::var("GATEWAY_BIND_ADDR") {
        if !override_bind.trim().is_empty() {
            config.server.bind_addr = override_bind.trim().to_string();
        }
    }
    if let Ok(env_key) = std::env::var("GATEWAY_API_KEY") { if !env_key.trim().is_empty() { config.server.api_key = Some(env_key.trim().to_string()); } }
    if let Ok(env_pw) = std::env::var("GATEWAY_ADMIN_PASSWORD") { if !env_pw.trim().is_empty() { config.server.admin_password = Some(env_pw.trim().to_string()); } }
    let allow_unauth_remote = std::env::var("GATEWAY_ALLOW_UNAUTHENTICATED_REMOTE").map(|v| matches!(v.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes")).unwrap_or(false);
    if !is_bind_addr_loopback(&config.server.bind_addr) && config.server.effective_admin_password().is_none() && !allow_unauth_remote {
        eprintln!("Refusing to bind LoomGate admin API to non-loopback address '{}' without admin_password or GATEWAY_ADMIN_PASSWORD.", config.server.bind_addr);
        std::process::exit(2);
    }
    let bind_addr = config.server.bind_addr.clone();
    let gateway_url = format!("http://{}", bind_addr);
    let engine = Arc::new(GatewayEngine::new_with_sqlite(config, &db_path)?);
    engine.set_persist_config_path(resolve_persist_path(&config_path));

    let takeover = Arc::new(
        CliTakeoverManager::new(gateway_url)
            .unwrap_or_else(|_| CliTakeoverManager::with_home_dir(PathBuf::from("."), "http://127.0.0.1:8787")),
    );
    let state = AppState {
        engine,
        takeover,
        bind_addr: bind_addr.clone(),
        web_dist: web_dist.clone(),
    };

    let admin_routes = Router::new()
        .route("/__admin/reset", post(admin_reset))
        .route("/api/status", get(api_status))
        .route("/api/route-mode", post(set_route_mode))
        .route("/api/emergency/kill-switch", get(get_kill_switch).post(set_kill_switch))
        .route("/api/sessions", get(list_sessions))
        .route("/api/sessions/export-eval", get(export_eval_jsonl))
        .route("/api/sessions/:session_id/steps", get(get_session_steps))
        .route("/api/steps/:step_id/fork", post(fork_step))
        .route("/api/steps/:step_id/replay", post(replay_step))
        .route("/api/steps/export-diff", post(export_diff))
        .route("/api/middleware", get(list_middleware))
        .route("/api/mcp/call", post(call_mcp_tool))
        .route("/api/cloud/status", get(cloud_status))
        .route("/api/cloud/login", post(cloud_login))
        .route("/api/cloud/sync", post(cloud_sync))
        .route("/api/cloud/logout", post(cloud_logout))
        .route("/api/channels", get(list_channels).post(upsert_channel))
        .route("/api/channels/test", post(test_channel))
        .route("/api/channels/:id", delete(delete_channel))
        .route("/api/channels/:id/toggle", post(toggle_channel))
        .route("/api/local/discover", get(local_discover))
        .route("/api/local/import", post(local_import))
        .route("/api/analytics/savings", get(analytics_savings))
        .route("/api/inspector", get(list_inspector).delete(clear_inspector))
        .route("/api/inspector/:request_id", get(get_inspector_entry))
        .route("/api/clients", get(list_clients))
        .route("/api/clients/:id/takeover", post(takeover_client))
        .route("/api/clients/:id/restore", post(restore_client))
        .route("/api/auth/settings", get(get_auth_settings).post(set_auth_settings))
        .route("/api/license", get(get_license).delete(delete_license))
        .route("/api/license/activate", post(activate_license))
        .route_layer(middleware::from_fn_with_state(
            state.clone(),
            require_admin_auth,
        ));

    let mut app = Router::new()
        .route("/healthz", get(healthz))
        .route("/metrics", get(prometheus_metrics))
        .route("/metrics/channels", get(channel_metrics))
        .route("/v1/messages", post(handle_anthropic))
        .route("/v1/messages/count_tokens", post(handle_anthropic_count_tokens))
        .route("/v1/chat/completions", post(handle_openai))
        .route("/v1/responses", post(handle_openai_responses))
        .route("/v1beta/models/:model_action", post(handle_gemini))
        .merge(admin_routes);

    if web_dist.is_some() {
        app = app.fallback(serve_web_dist);
    }
    let app = app.with_state(state);

    let listener = tokio::net::TcpListener::bind(&bind_addr).await?;
    info!(
        bind_addr = %bind_addr,
        db = %db_path,
        web_dist = ?web_dist,
        "LoomGate local daemon listening"
    );
    axum::serve(listener, app)
        .with_graceful_shutdown(shutdown_signal())
        .await?;
    Ok(())
}

async fn healthz(State(state): State<AppState>) -> impl IntoResponse {
    Json(json!({
        "status": "ok",
        "version": env!("CARGO_PKG_VERSION"),
        "kernel": "gateway-core",
        "bind_addr": state.bind_addr,
        "route_mode": match state.engine.active_route_mode() {
            RouteMode::Lock => "lock",
            RouteMode::StageAware => "stage_aware",
        },
        "admin_auth_required": state.engine.auth_settings().admin_password.is_some(),
        "web_console_enabled": state.web_dist.is_some(),
        "kill_switch_active": state.engine.emergency_kill_switch_active(),
    }))
}

async fn api_status(State(state): State<AppState>) -> impl IntoResponse {
    Json(json!({
        "bind_addr": state.bind_addr,
        "route_mode": match state.engine.active_route_mode() {
            RouteMode::Lock => "lock",
            RouteMode::StageAware => "stage_aware",
        },
        "channels": state.engine.channel_snapshots(),
    }))
}

async fn get_kill_switch(State(state): State<AppState>) -> impl IntoResponse {
    Json(json!({ "active": state.engine.emergency_kill_switch_active() }))
}

async fn prometheus_metrics(State(state): State<AppState>) -> impl IntoResponse {
    (
        StatusCode::OK,
        [(
            axum::http::header::CONTENT_TYPE,
            "text/plain; version=0.0.4; charset=utf-8",
        )],
        state.engine.render_prometheus_metrics(),
    )
}

async fn get_license(State(state): State<AppState>) -> impl IntoResponse {
    Json(state.engine.license_status())
}

async fn activate_license(
    State(state): State<AppState>,
    Json(req): Json<ActivateLicenseRequest>,
) -> impl IntoResponse {
    match state.engine.activate_license(&req.license_key) {
        Ok(status) => Json(status).into_response(),
        Err(e) => (
            StatusCode::BAD_REQUEST,
            Json(json!({ "error": e })),
        )
            .into_response(),
    }
}

async fn delete_license(State(state): State<AppState>) -> impl IntoResponse {
    match state.engine.clear_license() {
        Ok(status) => Json(status).into_response(),
        Err(e) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({ "error": e })),
        )
            .into_response(),
    }
}

async fn set_kill_switch(
    State(state): State<AppState>,
    Json(req): Json<KillSwitchRequest>,
) -> impl IntoResponse {
    state.engine.set_emergency_kill_switch(req.active);
    Json(json!({ "ok": true, "active": state.engine.emergency_kill_switch_active() }))
}

async fn set_route_mode(
    State(state): State<AppState>,
    Json(req): Json<SetRouteModeRequest>,
) -> impl IntoResponse {
    let parsed = match req.mode.as_str() {
        "lock" => RouteMode::Lock,
        "stage_aware" => RouteMode::StageAware,
        other => {
            return (
                StatusCode::BAD_REQUEST,
                Json(json!({ "ok": false, "error": format!("unsupported route mode: {}", other) })),
            )
                .into_response();
        }
    };
    state.engine.set_route_mode(parsed);
    Json(json!({ "ok": true, "mode": req.mode })).into_response()
}

async fn channel_metrics(State(state): State<AppState>) -> impl IntoResponse {
    Json(json!({ "channels": state.engine.channel_snapshots() }))
}

async fn admin_reset(State(state): State<AppState>) -> impl IntoResponse {
    state.engine.reset_runtime_state();
    Json(json!({ "ok": true }))
}

async fn list_channels(State(state): State<AppState>) -> impl IntoResponse {
    Json(json!({
        "snapshots": state.engine.channel_snapshots(),
        "configs": state.engine.list_channel_configs(),
    }))
}

async fn upsert_channel(
    State(state): State<AppState>,
    Json(cfg): Json<ChannelConfig>,
) -> impl IntoResponse {
    match state.engine.upsert_channel(cfg) {
        Ok(snap) => Json(json!({ "ok": true, "channel": snap })).into_response(),
        Err(e) => (
            StatusCode::BAD_REQUEST,
            Json(json!({ "ok": false, "error": e.to_string() })),
        )
            .into_response(),
    }
}

async fn delete_channel(
    State(state): State<AppState>,
    Path(id): Path<String>,
) -> impl IntoResponse {
    match state.engine.delete_channel(&id) {
        Ok(deleted) => Json(json!({ "ok": true, "deleted": deleted })).into_response(),
        Err(e) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({ "ok": false, "error": e.to_string() })),
        )
            .into_response(),
    }
}

async fn toggle_channel(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Json(req): Json<ToggleChannelRequest>,
) -> impl IntoResponse {
    match state.engine.set_channel_enabled(&id, req.enabled) {
        Ok(snap) => Json(json!({ "ok": true, "channel": snap })).into_response(),
        Err(e) => (
            StatusCode::NOT_FOUND,
            Json(json!({ "ok": false, "error": e.to_string() })),
        )
            .into_response(),
    }
}

async fn test_channel(
    State(state): State<AppState>,
    Json(cfg): Json<ChannelConfig>,
) -> impl IntoResponse {
    let result = state.engine.test_channel_connection(cfg).await;
    Json(result)
}

async fn local_discover(Query(q): Query<DiscoverLocalQuery>) -> impl IntoResponse {
    let custom_ports: Vec<u16> = q
        .ports
        .unwrap_or_default()
        .split(',')
        .filter_map(|s| s.trim().parse::<u16>().ok())
        .collect();
    let providers = discover_local_providers(&custom_ports).await;
    Json(json!({ "providers": providers }))
}

async fn local_import(
    State(state): State<AppState>,
    Json(req): Json<ImportLocalRequest>,
) -> impl IntoResponse {
    match state
        .engine
        .import_local_provider(&req.provider, req.channel_id, req.offline_fallback)
    {
        Ok(channel) => Json(json!({ "ok": true, "channel": channel })).into_response(),
        Err(e) => (
            StatusCode::BAD_REQUEST,
            Json(json!({ "ok": false, "error": e.to_string() })),
        )
            .into_response(),
    }
}

async fn list_inspector(
    State(state): State<AppState>,
    Query(q): Query<InspectorQuery>,
) -> impl IntoResponse {
    Json(json!({ "entries": state.engine.list_traffic(q.limit) }))
}

async fn get_inspector_entry(
    State(state): State<AppState>,
    Path(request_id): Path<String>,
) -> impl IntoResponse {
    match state.engine.get_traffic(&request_id) {
        Some(entry) => Json(entry).into_response(),
        None => (
            StatusCode::NOT_FOUND,
            Json(json!({ "error": format!("traffic entry '{}' not found", request_id) })),
        )
            .into_response(),
    }
}

async fn clear_inspector(State(state): State<AppState>) -> impl IntoResponse {
    state.engine.clear_traffic();
    Json(json!({ "ok": true }))
}

async fn analytics_savings(
    State(state): State<AppState>,
    Query(q): Query<SavingsQuery>,
) -> impl IntoResponse {
    match state.engine.get_savings_summary(q.days) {
        Ok(summary) => Json(summary).into_response(),
        Err(e) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({ "error": e.to_string() })),
        )
            .into_response(),
    }
}

async fn list_clients(State(state): State<AppState>) -> impl IntoResponse {
    let api_key = state.engine.auth_settings().api_key;
    Json(json!({
        "profiles": state.takeover.list_profiles(api_key.as_deref())
    }))
}

async fn takeover_client(
    State(state): State<AppState>,
    Path(id): Path<String>,
) -> impl IntoResponse {
    let api_key = state.engine.auth_settings().api_key;
    match state.takeover.takeover_by_id(&id, api_key.as_deref()) {
        Ok(profile) => Json(json!({ "ok": true, "profile": profile })).into_response(),
        Err(e) => (
            StatusCode::BAD_REQUEST,
            Json(json!({ "ok": false, "error": e.to_string() })),
        )
            .into_response(),
    }
}

async fn restore_client(
    State(state): State<AppState>,
    Path(id): Path<String>,
) -> impl IntoResponse {
    let api_key = state.engine.auth_settings().api_key;
    match state.takeover.restore_by_id(&id, api_key.as_deref()) {
        Ok(profile) => Json(json!({ "ok": true, "profile": profile })).into_response(),
        Err(e) => (
            StatusCode::BAD_REQUEST,
            Json(json!({ "ok": false, "error": e.to_string() })),
        )
            .into_response(),
    }
}

async fn get_auth_settings(State(state): State<AppState>) -> impl IntoResponse {
    Json(state.engine.auth_settings())
}

async fn set_auth_settings(
    State(state): State<AppState>,
    Json(req): Json<AuthSettings>,
) -> impl IntoResponse {
    match state
        .engine
        .set_auth_settings(req.api_key, req.admin_password)
    {
        Ok(updated) => Json(json!({ "ok": true, "auth": updated })).into_response(),
        Err(e) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({ "ok": false, "error": e.to_string() })),
        )
            .into_response(),
    }
}

async fn list_sessions(State(state): State<AppState>) -> impl IntoResponse {
    match state.engine.list_sessions(50) {
        Ok(sessions) => Json(json!({ "sessions": sessions })).into_response(),
        Err(e) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({ "error": e.to_string() })),
        )
            .into_response(),
    }
}

async fn get_session_steps(
    State(state): State<AppState>,
    Path(session_id): Path<String>,
) -> impl IntoResponse {
    match state.engine.get_session_steps(&session_id) {
        Ok(steps) => Json(json!({ "steps": steps })).into_response(),
        Err(e) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({ "error": e.to_string() })),
        )
            .into_response(),
    }
}

async fn fork_step(
    State(state): State<AppState>,
    Path(step_id): Path<String>,
    Json(req): Json<ForkRequest>,
) -> impl IntoResponse {
    match state
        .engine
        .fork_and_diff_step(&step_id, req.target_model)
        .await
    {
        Ok(diff) => Json(diff).into_response(),
        Err(e) => (
            StatusCode::BAD_REQUEST,
            Json(json!({ "error": e.to_string() })),
        )
            .into_response(),
    }
}

async fn replay_step(
    State(state): State<AppState>,
    Path(step_id): Path<String>,
    Json(req): Json<EditReplayRequest>,
) -> impl IntoResponse {
    match state.engine.edit_and_replay_step(&step_id, req).await {
        Ok(diff) => Json(diff).into_response(),
        Err(e) => (
            StatusCode::BAD_REQUEST,
            Json(json!({ "error": e.to_string() })),
        )
            .into_response(),
    }
}

async fn export_eval_jsonl(
    State(state): State<AppState>,
    Query(q): Query<ExportEvalQuery>,
) -> impl IntoResponse {
    match state
        .engine
        .export_eval_jsonl(q.session_id.as_deref(), q.limit, q.redact)
    {
        Ok(exported) => Json(exported).into_response(),
        Err(e) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({ "error": e.to_string() })),
        )
            .into_response(),
    }
}

async fn export_diff(
    State(state): State<AppState>,
    Json(req): Json<ExportDiffRequest>,
) -> impl IntoResponse {
    match state.engine.export_fork_diff_markdown(
        &req.original_step_id,
        &req.forked_step_id,
        req.redact_secrets,
    ) {
        Ok(exported) => Json(exported).into_response(),
        Err(e) => (
            StatusCode::BAD_REQUEST,
            Json(json!({ "error": e.to_string() })),
        )
            .into_response(),
    }
}

async fn list_middleware(State(state): State<AppState>) -> impl IntoResponse {
    Json(json!({
        "layers": state.engine.middleware_layers(),
        "mcp_tools": state.engine.mcp_bridge().aggregated_tools(),
    }))
}

async fn call_mcp_tool(
    State(state): State<AppState>,
    Json(req): Json<McpCallRequest>,
) -> impl IntoResponse {
    match state
        .engine
        .mcp_bridge()
        .call_tool(&req.tool, req.arguments)
        .await
    {
        Ok(result) => Json(json!({ "ok": true, "result": result })).into_response(),
        Err(e) => (
            StatusCode::BAD_GATEWAY,
            Json(json!({ "ok": false, "error": e })),
        )
            .into_response(),
    }
}

async fn cloud_status(State(state): State<AppState>) -> impl IntoResponse {
    Json(state.engine.cloud_status())
}

async fn cloud_login(
    State(state): State<AppState>,
    Json(req): Json<CloudLoginRequest>,
) -> impl IntoResponse {
    match state
        .engine
        .cloud_login(&req.control_plane_url, &req.email, &req.password)
        .await
    {
        Ok(status) => Json(json!({ "ok": true, "cloud": status })).into_response(),
        Err(e) => (
            StatusCode::UNAUTHORIZED,
            Json(json!({ "ok": false, "error": e })),
        )
            .into_response(),
    }
}

async fn cloud_sync(State(state): State<AppState>) -> impl IntoResponse {
    match state.engine.cloud_sync_team_pool().await {
        Ok(status) => Json(json!({ "ok": true, "cloud": status })).into_response(),
        Err(e) => (
            StatusCode::BAD_REQUEST,
            Json(json!({ "ok": false, "error": e })),
        )
            .into_response(),
    }
}

async fn cloud_logout(State(state): State<AppState>) -> impl IntoResponse {
    state.engine.cloud_logout();
    Json(json!({ "ok": true, "cloud": state.engine.cloud_status() }))
}

async fn handle_anthropic(
    State(state): State<AppState>,
    headers: HeaderMap,
    Json(payload): Json<Value>,
) -> Response {
    dispatch(state, UpstreamProtocol::Anthropic, headers, payload).await
}

async fn handle_anthropic_count_tokens(
    State(state): State<AppState>,
    headers: HeaderMap,
    Json(payload): Json<Value>,
) -> Response {
    if !state.engine.verify_api_auth(extract_inbound_token(&headers)) {
        let body = state.engine.format_error(
            UpstreamProtocol::Anthropic,
            "authentication_error",
            "invalid or missing local gateway API key",
        );
        return (StatusCode::UNAUTHORIZED, Json(body)).into_response();
    }
    match state.engine.count_tokens(payload).await {
        Ok(res) => Json(res).into_response(),
        Err(e) => (
            StatusCode::BAD_REQUEST,
            Json(state.engine.format_error(
                UpstreamProtocol::Anthropic,
                "invalid_request_error",
                &e.to_string(),
            )),
        )
            .into_response(),
    }
}

async fn handle_openai(
    State(state): State<AppState>,
    headers: HeaderMap,
    Json(payload): Json<Value>,
) -> Response {
    dispatch(state, UpstreamProtocol::OpenAi, headers, payload).await
}

async fn handle_openai_responses(
    State(state): State<AppState>,
    headers: HeaderMap,
    Json(payload): Json<Value>,
) -> Response {
    dispatch(state, UpstreamProtocol::OpenAiResponses, headers, payload).await
}

async fn handle_gemini(
    State(state): State<AppState>,
    Path(model_action): Path<String>,
    headers: HeaderMap,
    Json(mut payload): Json<Value>,
) -> Response {
    let Some((model, action)) = model_action.rsplit_once(':') else {
        let body = state.engine.format_error(
            UpstreamProtocol::Gemini,
            "invalid_request_error",
            &format!(
                "invalid Gemini endpoint '{}': expected '<model>:generateContent' or '<model>:streamGenerateContent'",
                model_action
            ),
        );
        return (StatusCode::BAD_REQUEST, Json(body)).into_response();
    };
    let stream = match action {
        "generateContent" => false,
        "streamGenerateContent" => true,
        other => {
            let body = state.engine.format_error(
                UpstreamProtocol::Gemini,
                "invalid_request_error",
                &format!("unsupported Gemini action '{}'", other),
            );
            return (StatusCode::BAD_REQUEST, Json(body)).into_response();
        }
    };
    if let Some(obj) = payload.as_object_mut() {
        obj.insert("model".into(), json!(model));
        obj.insert("stream".into(), json!(stream));
    }
    dispatch(state, UpstreamProtocol::Gemini, headers, payload).await
}

fn extract_inbound_token(headers: &HeaderMap) -> Option<&str> {
    if let Some(k) = headers.get("x-api-key").and_then(|v| v.to_str().ok()) {
        return Some(k);
    }
    if let Some(k) = headers.get("x-goog-api-key").and_then(|v| v.to_str().ok()) {
        return Some(k);
    }
    headers
        .get("authorization")
        .and_then(|v| v.to_str().ok())
        .and_then(|s| s.strip_prefix("Bearer "))
}

async fn dispatch(
    state: AppState,
    protocol: UpstreamProtocol,
    headers: HeaderMap,
    payload: Value,
) -> Response {
    if !state.engine.verify_api_auth(extract_inbound_token(&headers)) {
        let body = state.engine.format_error(
            protocol,
            "authentication_error",
            "invalid or missing local gateway API key",
        );
        return (StatusCode::UNAUTHORIZED, Json(body)).into_response();
    }

    let session_id = headers
        .get("x-session-id")
        .and_then(|v| v.to_str().ok())
        .map(String::from);
    let task_stage = headers
        .get("x-gateway-task-stage")
        .and_then(|v| v.to_str().ok())
        .map(String::from);
    let override_mode = headers
        .get("x-gateway-route-mode")
        .and_then(|v| v.to_str().ok())
        .and_then(|s| match s {
            "lock" => Some(RouteMode::Lock),
            "stage_aware" => Some(RouteMode::StageAware),
            _ => None,
        });

    match state
        .engine
        .handle_request(protocol, payload, session_id, task_stage, override_mode)
        .await
    {
        Ok(GatewayResponse::Streaming { meta, stream }) => {
            let mut builder = Response::builder()
                .status(StatusCode::OK)
                .header("content-type", "text/event-stream")
                .header("cache-control", "no-cache");

            for (k, v) in meta.to_headers() {
                if let (Ok(hn), Ok(hv)) = (
                    HeaderName::from_bytes(k.as_bytes()),
                    HeaderValue::from_str(&v),
                ) {
                    builder = builder.header(hn, hv);
                }
            }

            builder
                .body(Body::from_stream(stream))
                .unwrap_or_else(|_| StatusCode::INTERNAL_SERVER_ERROR.into_response())
        }
        Ok(GatewayResponse::Json { meta, body }) => {
            let mut resp = Json(body).into_response();
            for (k, v) in meta.to_headers() {
                if let (Ok(hn), Ok(hv)) = (
                    HeaderName::from_bytes(k.as_bytes()),
                    HeaderValue::from_str(&v),
                ) {
                    resp.headers_mut().insert(hn, hv);
                }
            }
            resp
        }
        Err(err) => {
            error!(error = %err, "request failed");
            match err {
                GatewayError::UpstreamError { status, body, tier } => {
                    let code = StatusCode::from_u16(status).unwrap_or(StatusCode::BAD_GATEWAY);
                    let err_type = if status == 400 || status == 422 {
                        "invalid_request_error"
                    } else {
                        "api_error"
                    };
                    let mut resp = (
                        code,
                        Json(state.engine.format_error(protocol, err_type, &body)),
                    )
                        .into_response();
                    if let Ok(hv) = HeaderValue::from_str(&format!("{:?}", tier)) {
                        resp.headers_mut()
                            .insert(HeaderName::from_static("x-gateway-error-tier"), hv);
                    }
                    resp
                }
                GatewayError::MiddlewareRejected {
                    status,
                    error_type,
                    message,
                    middleware,
                } => {
                    let code = StatusCode::from_u16(status).unwrap_or(StatusCode::FORBIDDEN);
                    let mut resp = (
                        code,
                        Json(state.engine.format_error(protocol, &error_type, &message)),
                    )
                        .into_response();
                    if let Ok(hv) = HeaderValue::from_str(middleware) {
                        resp.headers_mut()
                            .insert(HeaderName::from_static("x-gateway-middleware"), hv);
                    }
                    resp
                }
                GatewayError::NoAvailableChannel(model) => (
                    StatusCode::SERVICE_UNAVAILABLE,
                    Json(state.engine.format_error(
                        protocol,
                        "overloaded_error",
                        &format!("no healthy channel for model {}", model),
                    )),
                )
                    .into_response(),
                other => (
                    StatusCode::BAD_REQUEST,
                    Json(state.engine.format_error(
                        protocol,
                        "invalid_request_error",
                        &other.to_string(),
                    )),
                )
                    .into_response(),
            }
        }
    }
}

fn guess_mime_type(path: &StdPath) -> &'static str {
    match path
        .extension()
        .and_then(|e| e.to_str())
        .map(|s| s.to_ascii_lowercase())
        .as_deref()
    {
        Some("html") | Some("htm") => "text/html; charset=utf-8",
        Some("js") | Some("mjs") => "application/javascript; charset=utf-8",
        Some("css") => "text/css; charset=utf-8",
        Some("json") => "application/json; charset=utf-8",
        Some("svg") => "image/svg+xml",
        Some("png") => "image/png",
        Some("ico") => "image/x-icon",
        Some("woff2") => "font/woff2",
        Some("woff") => "font/woff",
        _ => "application/octet-stream",
    }
}

fn resolve_safe_static_path(root: &StdPath, req_path: &str) -> Option<PathBuf> {
    let rel = req_path.trim_start_matches('/');
    let mut candidate = root.to_path_buf();
    for comp in StdPath::new(rel).components() {
        match comp {
            Component::Normal(seg) => candidate.push(seg),
            Component::CurDir => {}
            _ => return None, // Reject `..`, root dir, Windows drive prefixes
        }
    }
    if candidate.is_file() {
        Some(candidate)
    } else {
        None
    }
}

async fn serve_web_dist(State(state): State<AppState>, uri: Uri) -> Response {
    let path = uri.path();
    // Never mask API / protocol 404s with SPA index.html
    if path.starts_with("/v1/")
        || path.starts_with("/v1beta/")
        || path.starts_with("/api/")
        || path.starts_with("/__admin/")
    {
        return (
            StatusCode::NOT_FOUND,
            Json(json!({ "error": format!("endpoint not found: {}", path) })),
        )
            .into_response();
    }

    let Some(ref root) = state.web_dist else {
        return StatusCode::NOT_FOUND.into_response();
    };

    let target = if path == "/" || path.is_empty() {
        Some(root.join("index.html"))
    } else {
        resolve_safe_static_path(root, path).or_else(|| {
            // SPA fallback only for extensionless navigation routes
            if !path.rsplit('/').next().unwrap_or("").contains('.') {
                Some(root.join("index.html"))
            } else {
                None
            }
        })
    };

    let Some(file_path) = target else {
        return StatusCode::NOT_FOUND.into_response();
    };

    match tokio::fs::read(&file_path).await {
        Ok(bytes) => {
            let mime = guess_mime_type(&file_path);
            Response::builder()
                .status(StatusCode::OK)
                .header("content-type", mime)
                .header("cache-control", "no-cache")
                .header("content-security-policy", "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; frame-ancestors 'none'")
                .header("x-content-type-options", "nosniff")
                .header("x-frame-options", "DENY")
                .header("referrer-policy", "no-referrer")
                .body(Body::from(bytes))
                .unwrap_or_else(|_| StatusCode::INTERNAL_SERVER_ERROR.into_response())
        }
        Err(_) => StatusCode::NOT_FOUND.into_response(),
    }
}

async fn shutdown_signal() {
    let _ = tokio::signal::ctrl_c().await;
    info!("received Ctrl+C, shutting down LoomGate daemon cleanly");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn static_path_resolver_blocks_traversal_and_resolves_assets() {
        let dir = std::env::temp_dir().join(format!("lg_web_dist_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(dir.join("assets")).unwrap();
        std::fs::write(dir.join("index.html"), "<html>ok</html>").unwrap();
        std::fs::write(dir.join("assets/app.js"), "console.log(1)").unwrap();

        assert!(resolve_safe_static_path(&dir, "/../Cargo.toml").is_none());
        assert!(resolve_safe_static_path(&dir, "/assets/../../secret").is_none());
        let js = resolve_safe_static_path(&dir, "/assets/app.js").unwrap();
        assert_eq!(guess_mime_type(&js), "application/javascript; charset=utf-8");

        let _ = std::fs::remove_dir_all(&dir);
    }
    #[test]
    fn host_and_origin_guard_blocks_rebinding_and_csrf() {
        let mut h = HeaderMap::new();
        h.insert("host", HeaderValue::from_static("["));
        assert_eq!(validate_admin_host_and_origin(&h, None, false).unwrap_err().0, StatusCode::BAD_REQUEST);
        let mut h2 = HeaderMap::new();
        h2.insert("host", HeaderValue::from_static("evil.rebind:8787"));
        assert_eq!(validate_admin_host_and_origin(&h2, None, false).unwrap_err().0, StatusCode::FORBIDDEN);
        let mut h3 = HeaderMap::new();
        h3.insert("host", HeaderValue::from_static("127.0.0.1:8787"));
        h3.insert("origin", HeaderValue::from_static("https://evil.example"));
        assert_eq!(validate_admin_host_and_origin(&h3, None, false).unwrap_err().0, StatusCode::FORBIDDEN);
        let mut h4 = HeaderMap::new();
        h4.insert("host", HeaderValue::from_static("127.0.0.1:8787"));
        h4.insert("origin", HeaderValue::from_static("tauri://localhost"));
        assert!(validate_admin_host_and_origin(&h4, None, false).is_ok());
    }
}

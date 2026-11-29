pub mod cli_takeover;
pub mod cloud_sync;
pub mod codec;
pub mod config;
pub mod engine;
pub mod error_gov;
pub mod inspector;
pub mod ir;
pub mod license;
pub mod local_discovery;
pub mod metrics;
pub mod middleware;
pub mod router;
pub mod signature_cache;
pub mod sse_fsm;
pub mod trajectory;

pub use cli_takeover::{
    AtomicTakeoverSpec, CliIntegrationStatus, CliTakeoverManager, CliTool, ClientProfile,
    ClientProfileStatus, ConfigFormat, IntegrationKind, SetupWizardSpec, TakeoverError,
};
pub use cloud_sync::{
    CloudSessionStatus, CloudSyncClient, CloudTenantPolicy, SanitizedTelemetryUpload,
};
pub use config::{
    normalize_base_url, ChannelConfig, GatewayConfig, MiddlewareConfig, ModelPricing, RouteMode,
    ServerConfig, UpstreamProtocol,
};
pub use engine::{
    AuthSettings, ChannelTestResult, GatewayEngine, GatewayError, GatewayResponse, ResponseMetadata,
};
pub use error_gov::ErrorTier;
pub use inspector::{LiveTrafficInspector, TrafficInspectEntry, DEFAULT_INSPECTOR_CAPACITY};
pub use ir::{CanonicalRequest, CanonicalStreamEvent, CanonicalUsage};
pub use license::{
    sign_license_with_key, verify_license_key, LicenseClaims, LicenseStatus, LicenseTier,
    DEFAULT_LICENSE_PUBLIC_KEY_B64,
};
pub use local_discovery::{
    build_local_channel_config, discover_local_providers, DiscoveredLocalProvider, LocalProbeSpec,
    LocalProviderKind,
};
pub use metrics::{render_prometheus_metrics, PrometheusMetricsSnapshot};
pub use middleware::{
    guardrail::StreamGuardrailChecker,
    mcp_bridge::{McpServerConfig, McpTransport},
    Middleware, MiddlewareContext, MiddlewarePipeline, MiddlewareRejection,
};
pub use router::{ChannelHealth, ChannelSnapshot};
pub use trajectory::{
    apply_edit_replay_overrides, render_fork_diff_markdown, EditReplayRequest, EvalExportResult,
    ForkDiffExport, ForkDiffResult, ModelSavingsRow, SavingsSummary, SessionSummary,
    TrajectoryError, TrajectoryStep, TrajectoryStore,
};

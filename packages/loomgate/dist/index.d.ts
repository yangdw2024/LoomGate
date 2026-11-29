export interface LoomGateClientOptions {
  /** Base URL of the local LoomGate daemon or Tauri embedded proxy (default: http://127.0.0.1:8787). */
  baseUrl?: string;
  /** Optional local inbound auth token (sent as Authorization: Bearer / x-api-key). */
  token?: string;
  /** Optional custom fetch implementation. */
  fetchImpl?: typeof fetch;
}

export interface RequestMetaOptions {
  sessionId?: string;
  taskStage?: string;
  routeMode?: "lock" | "stage_aware";
  headers?: Record<string, string>;
}

export interface GatewayHealth {
  status: string;
  version?: string;
  kernel?: string;
  embedded?: string;
  route_mode: "lock" | "stage_aware";
}

export interface ChannelSnapshot {
  id: string;
  protocol: string;
  health: "healthy" | "cooldown" | "quarantined";
  inflight: number;
  ewma_ttft_ms: number | null;
  total_requests: number;
}

export interface SessionSummary {
  session_id: string;
  workspace: string;
  step_count: number;
  fork_count: number;
  total_cache_read_tokens: number;
  total_input_tokens: number;
  last_model: string;
  updated_at_ms: number;
}

export interface TrajectoryStep {
  step_id: string;
  session_id: string;
  parent_step_id: string | null;
  turn_index: number;
  channel_id: string;
  actual_model: string;
  route_mode: string;
  sticky_hit: boolean;
  ttft_ms: number;
  input_tokens: number;
  cache_read_tokens: number;
  output_tokens: number;
  status: string;
  response_text: string;
}

export interface ForkDiffResult {
  original: TrajectoryStep;
  forked: TrajectoryStep;
  ttft_delta_ms: number;
  output_tokens_delta: number;
  cache_hit_ratio_delta: number;
}

export interface CloudSessionStatus {
  connected: boolean;
  control_plane_url: string | null;
  email: string | null;
  tenant_id: string | null;
  synced_channels: number;
  available_micros: number | null;
  telemetry_uploaded: number;
  last_sync_ms: number | null;
}

export interface MiddlewareOverview {
  layers: string[];
  mcp_tools: Array<{
    name: string;
    description?: string;
    parameters: Record<string, unknown>;
    strict: boolean;
  }>;
}

export interface DiscoveredLocalProvider {
  kind: "ollama" | "lm_studio" | "vllm" | "custom_openai";
  display_name: string;
  suggested_channel_id: string;
  base_url: string;
  port: number;
  models: string[];
  latency_ms: number;
}

export interface ModelSavingsRow {
  model: string;
  requests: number;
  input_tokens: number;
  cache_read_tokens: number;
  output_tokens: number;
  cache_hit_ratio: number;
  aborted_count: number;
  estimated_actual_cost_usd: number;
  estimated_cache_savings_usd: number;
}

export interface SavingsSummary {
  window_days: number;
  total_requests: number;
  completed_requests: number;
  aborted_by_client_count: number;
  sticky_hit_count: number;
  total_input_tokens: number;
  total_cache_read_tokens: number;
  total_output_tokens: number;
  avg_cache_hit_ratio: number;
  estimated_actual_cost_usd: number;
  estimated_cache_savings_usd: number;
  estimated_stop_loss_savings_usd: number;
  by_model: ModelSavingsRow[];
}

export interface ForkDiffExport {
  original_step_id: string;
  forked_step_id: string;
  original_model: string;
  forked_model: string;
  redacted: boolean;
  redactions_applied: number;
  sanitized_original_text: string;
  sanitized_forked_text: string;
  markdown: string;
}

export interface EditReplayRequest {
  target_model: string;
  override_system?: string;
  override_last_user?: string;
  trim_messages_before?: number;
  override_request_json?: Record<string, unknown>;
}

export interface EvalExportResult {
  count: number;
  redacted: boolean;
  redactions_applied: number;
  jsonl: string;
}

export interface CacheBenchGroupMetrics {
  turns: number;
  sticky_hits: number;
  cache_read_tokens: number;
  input_tokens: number;
  avg_cache_hit_ratio: number;
  avg_ttft_ms: number;
  p95_ttft_ms: number;
  latencies_ms: number[];
}

export interface CacheBenchReport {
  model: string;
  protocol: "anthropic" | "openai" | "responses";
  turns: number;
  control: CacheBenchGroupMetrics;
  treatment: CacheBenchGroupMetrics;
  cache_hit_lift_pp: number;
}

export interface TrafficInspectEntry {
  request_id: string;
  ts_ms: number;
  downstream_protocol: string;
  upstream_protocol: string;
  requested_model: string;
  actual_model: string;
  channel_id: string;
  route_mode: string;
  sticky_hit: boolean;
  stream: boolean;
  ttft_ms: number;
  status: string;
  input_tokens: number;
  cache_read_tokens: number;
  output_tokens: number;
  guardrail_redactions: number;
  blocked_reason: string | null;
  inbound_preview: string;
  canonical_ir_summary: string;
  upstream_preview: string;
  sse_events: string[];
}

export type LicenseTier = "community" | "pro" | "team" | "enterprise";

export interface LicenseStatus {
  active: boolean;
  tier: LicenseTier;
  license_id: string | null;
  holder: string | null;
  seats: number;
  expires_at_unix: number | null;
  features: string[];
  source: string;
  error: string | null;
}

export interface GatewayCallResult<T = unknown> {
  status: number;
  headers: Record<string, string>;
  data: T;
}

export class LoomGateClient {
  readonly baseUrl: string;
  readonly token?: string;
  private readonly fetchImpl: typeof fetch;

  constructor(options?: LoomGateClientOptions);

  health(): Promise<GatewayHealth>;
  channels(): Promise<ChannelSnapshot[]>;
  middleware(): Promise<MiddlewareOverview>;
  sessions(): Promise<SessionSummary[]>;
  sessionSteps(sessionId: string): Promise<TrajectoryStep[]>;
  forkStep(stepId: string, targetModel: string): Promise<ForkDiffResult>;
  editAndReplayStep(stepId: string, edit: EditReplayRequest): Promise<ForkDiffResult>;
  exportEvalJsonl(opts?: {
    sessionId?: string;
    limit?: number;
    redact?: boolean;
  }): Promise<EvalExportResult>;
  runCacheBenchmark(opts?: {
    model?: string;
    turns?: number;
    protocol?: "anthropic" | "openai" | "responses";
  }): Promise<CacheBenchReport>;
  exportForkDiff(
    originalStepId: string,
    forkedStepId: string,
    redactSecrets?: boolean
  ): Promise<ForkDiffExport>;
  callMcpTool(tool: string, args?: Record<string, unknown>): Promise<{ ok: boolean; result?: unknown; error?: string }>;

  cloudStatus(): Promise<CloudSessionStatus>;
  cloudLogin(controlPlaneUrl: string, email: string, password: string): Promise<CloudSessionStatus>;
  cloudSync(): Promise<CloudSessionStatus>;
  cloudLogout(): Promise<CloudSessionStatus>;

  /** Local Prompt Caching & Ctrl+C stop-loss savings summary over the trailing `days` (0 = all time). */
  savings(days?: number): Promise<SavingsSummary>;
  /** Parallel <=400ms scan for local Ollama / LM Studio / vLLM / custom OpenAI-compatible servers. */
  discoverLocal(customPorts?: number[]): Promise<DiscoveredLocalProvider[]>;
  /** One-click import of a discovered local provider into the live P2C pool. */
  importLocal(
    provider: DiscoveredLocalProvider,
    opts?: { channelId?: string; offlineFallback?: boolean }
  ): Promise<ChannelSnapshot>;

  /** Anthropic Messages API (/v1/messages) routed through LoomGate lossless Canonical IR. */
  messages<T = Record<string, unknown>>(payload: Record<string, unknown>, opts?: RequestMetaOptions): Promise<GatewayCallResult<T>>;
  /** OpenAI Chat Completions API (/v1/chat/completions) routed through LoomGate lossless Canonical IR. */
  chatCompletions<T = Record<string, unknown>>(payload: Record<string, unknown>, opts?: RequestMetaOptions): Promise<GatewayCallResult<T>>;
  /** Gemini Native API (/v1beta/models/<model>:generateContent) routed through LoomGate lossless Canonical IR. */
  generateContent<T = Record<string, unknown>>(model: string, payload: Record<string, unknown>, opts?: RequestMetaOptions): Promise<GatewayCallResult<T>>;
  /** OpenAI Responses API (/v1/responses) routed through LoomGate lossless Canonical IR. */
  responses<T = Record<string, unknown>>(payload: Record<string, unknown>, opts?: RequestMetaOptions): Promise<GatewayCallResult<T>>;
  /** Query recent sanitized entries from the Live Traffic Inspector ring buffer. */
  inspector(limit?: number): Promise<TrafficInspectEntry[]>;
  /** Clear the Live Traffic Inspector ring buffer. */
  clearInspector(): Promise<{ ok: boolean }>;
  /** Query current commercial license status (Community by default). */
  license(): Promise<LicenseStatus>;
  /** Activate an Ed25519-signed LoomGate commercial license key (LG1.<payload>.<sig>). */
  activateLicense(licenseKey: string): Promise<LicenseStatus>;
  /** Clear the active commercial license and revert to Community tier. */
  clearLicense(): Promise<LicenseStatus>;
  /** Fetch Prometheus exposition metrics text from /metrics. */
  metrics(): Promise<string>;
}

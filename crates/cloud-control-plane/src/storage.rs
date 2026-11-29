use crate::billing::{BillingOpResult, TenantPolicy, REDIS_BILLING_LUA};
use crate::telemetry::SanitizedTelemetryEvent;
use std::time::Duration;
use tokio::sync::mpsc;
use tracing::{info, warn};

const CLICKHOUSE_CHANNEL_CAPACITY: usize = 1024;
const CLICKHOUSE_BATCH_SIZE: usize = 50;
const CLICKHOUSE_FLUSH_INTERVAL_MS: u64 = 250;

#[derive(Debug, Clone)]
pub struct StorageConfig {
    pub storage_mode: String,
    pub database_url: Option<String>,
    pub redis_url: Option<String>,
    pub clickhouse_url: Option<String>,
    pub clickhouse_table: String,
}

impl StorageConfig {
    pub fn from_env() -> Self {
        let storage_mode = match std::env::var("CLOUD_STORAGE_MODE")
            .unwrap_or_else(|_| "memory".into())
            .to_lowercase()
            .as_str()
        {
            "production" => "production".to_string(),
            _ => "memory".to_string(),
        };
        let database_url = std::env::var("DATABASE_URL")
            .ok()
            .filter(|s| !s.trim().is_empty());
        let redis_url = std::env::var("REDIS_URL")
            .ok()
            .filter(|s| !s.trim().is_empty());
        let clickhouse_url = std::env::var("CLICKHOUSE_URL")
            .ok()
            .filter(|s| !s.trim().is_empty());
        let clickhouse_table = std::env::var("CLICKHOUSE_TABLE")
            .ok()
            .filter(|s| !s.trim().is_empty())
            .unwrap_or_else(|| "sanitized_trajectories".into());

        Self {
            storage_mode,
            database_url,
            redis_url,
            clickhouse_url,
            clickhouse_table,
        }
    }
}

/// Production Redis Lua two-phase billing executor backed by `deploy/redis_billing.lua`.
pub struct RedisLuaBilling {
    client: redis::Client,
    script: redis::Script,
}

impl RedisLuaBilling {
    pub fn new(redis_url: &str) -> Result<Self, String> {
        let client =
            redis::Client::open(redis_url).map_err(|e| format!("redis client open failed: {e}"))?;
        let script = redis::Script::new(REDIS_BILLING_LUA);
        Ok(Self { client, script })
    }

    pub async fn reserve(
        &self,
        tenant_id: &str,
        reservation_id: &str,
        estimated_micros: u64,
        ttl_seconds: u64,
    ) -> Result<BillingOpResult, String> {
        self.exec_op(
            tenant_id,
            reservation_id,
            "RESERVE",
            estimated_micros,
            ttl_seconds,
        )
        .await
    }

    pub async fn settle(
        &self,
        tenant_id: &str,
        reservation_id: &str,
        actual_micros: u64,
    ) -> Result<BillingOpResult, String> {
        self.exec_op(tenant_id, reservation_id, "SETTLE", actual_micros, 600)
            .await
    }

    pub async fn release(
        &self,
        tenant_id: &str,
        reservation_id: &str,
    ) -> Result<BillingOpResult, String> {
        self.exec_op(tenant_id, reservation_id, "RELEASE", 0, 600)
            .await
    }

    pub async fn credit(&self, tenant_id: &str, amount_micros: u64) -> Result<u64, String> {
        let mut conn = self
            .client
            .get_multiplexed_async_connection()
            .await
            .map_err(|e| format!("redis connection failed: {e}"))?;
        let avail_key = format!("billing:avail:{tenant_id}");
        let next: i64 = redis::cmd("INCRBY")
            .arg(&avail_key)
            .arg(amount_micros)
            .query_async(&mut conn)
            .await
            .map_err(|e| format!("redis INCRBY failed: {e}"))?;
        Ok(next.max(0) as u64)
    }

    async fn exec_op(
        &self,
        tenant_id: &str,
        reservation_id: &str,
        op: &str,
        amount_micros: u64,
        ttl_seconds: u64,
    ) -> Result<BillingOpResult, String> {
        let mut conn = self
            .client
            .get_multiplexed_async_connection()
            .await
            .map_err(|e| format!("redis connection failed: {e}"))?;

        let avail_key = format!("billing:avail:{tenant_id}");
        let reserved_key = format!("billing:reserved:{tenant_id}");
        let resv_key = format!("billing:resv:{reservation_id}");

        let (ok_flag, avail_after, code): (i64, i64, String) = self
            .script
            .key(&avail_key)
            .key(&reserved_key)
            .key(&resv_key)
            .arg(op)
            .arg(amount_micros)
            .arg(ttl_seconds)
            .invoke_async(&mut conn)
            .await
            .map_err(|e| format!("redis EVALSHA failed: {e}"))?;

        let reserved_after: i64 = redis::cmd("GET")
            .arg(&reserved_key)
            .query_async::<Option<i64>>(&mut conn)
            .await
            .unwrap_or(None)
            .unwrap_or(0);

        Ok(BillingOpResult {
            ok: ok_flag == 1,
            code,
            available_micros: avail_after.max(0) as u64,
            reserved_micros: reserved_after.max(0) as u64,
            downgrade_to_model: None,
        })
    }
}

/// Production PostgreSQL policy store applying `deploy/postgres_schema.sql` idempotently
/// and persisting/loading full `TenantPolicy` JSON records.
pub struct PostgresPolicyStore {
    client: tokio_postgres::Client,
}

impl PostgresPolicyStore {
    pub async fn connect(database_url: &str) -> Result<Self, String> {
        let (client, connection) = tokio_postgres::connect(database_url, tokio_postgres::NoTls)
            .await
            .map_err(|e| format!("postgres connect failed: {e}"))?;

        tokio::spawn(async move {
            if let Err(e) = connection.await {
                warn!(error = %e, "postgres connection task terminated");
            }
        });

        client
            .batch_execute(crate::POSTGRES_SCHEMA_SQL)
            .await
            .map_err(|e| format!("postgres schema init failed: {e}"))?;

        client
            .batch_execute(
                "CREATE TABLE IF NOT EXISTS tenant_policy_configs (
                    tenant_id   TEXT PRIMARY KEY,
                    policy_json TEXT NOT NULL,
                    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );",
            )
            .await
            .map_err(|e| format!("postgres policy table init failed: {e}"))?;

        info!("PostgreSQL policy store initialized");
        Ok(Self { client })
    }

    pub async fn save_policy(
        &self,
        tenant_id: &str,
        policy: &TenantPolicy,
    ) -> Result<(), String> {
        let json = serde_json::to_string(policy)
            .map_err(|e| format!("serialize tenant policy failed: {e}"))?;
        self.client
            .execute(
                "INSERT INTO tenant_policy_configs (tenant_id, policy_json, updated_at)
                 VALUES ($1, $2, NOW())
                 ON CONFLICT (tenant_id)
                 DO UPDATE SET policy_json = EXCLUDED.policy_json, updated_at = NOW()",
                &[&tenant_id, &json],
            )
            .await
            .map_err(|e| format!("postgres save_policy failed: {e}"))?;
        Ok(())
    }

    pub async fn load_policy(&self, tenant_id: &str) -> Result<Option<TenantPolicy>, String> {
        let row = self
            .client
            .query_opt(
                "SELECT policy_json FROM tenant_policy_configs WHERE tenant_id = $1",
                &[&tenant_id],
            )
            .await
            .map_err(|e| format!("postgres load_policy failed: {e}"))?;

        match row {
            Some(r) => {
                let raw: String = r.get(0);
                let policy: TenantPolicy = serde_json::from_str(&raw)
                    .map_err(|e| format!("deserialize tenant policy failed: {e}"))?;
                Ok(Some(policy))
            }
            None => Ok(None),
        }
    }

    pub async fn load_all_policies(&self) -> Result<Vec<(String, TenantPolicy)>, String> {
        let rows = self
            .client
            .query(
                "SELECT tenant_id, policy_json FROM tenant_policy_configs",
                &[],
            )
            .await
            .map_err(|e| format!("postgres load_all_policies failed: {e}"))?;

        let mut out = Vec::with_capacity(rows.len());
        for row in rows {
            let tenant_id: String = row.get(0);
            let raw: String = row.get(1);
            if let Ok(policy) = serde_json::from_str::<TenantPolicy>(&raw) {
                out.push((tenant_id, policy));
            }
        }
        Ok(out)
    }
}

/// Bounded async ClickHouse JSONEachRow batch sink (batches up to 50 events or every 250ms).
#[derive(Clone)]
pub struct ClickHouseBatchSink {
    tx: mpsc::Sender<SanitizedTelemetryEvent>,
}

impl ClickHouseBatchSink {
    pub fn new(clickhouse_url: String, table: String) -> Self {
        let (tx, mut rx) = mpsc::channel::<SanitizedTelemetryEvent>(CLICKHOUSE_CHANNEL_CAPACITY);
        let endpoint = format!(
            "{}/?query=INSERT%20INTO%20{}%20FORMAT%20JSONEachRow",
            clickhouse_url.trim_end_matches('/'),
            table
        );
        let client = reqwest::Client::builder()
            .timeout(Duration::from_secs(5))
            .build()
            .unwrap_or_else(|_| reqwest::Client::new());

        tokio::spawn(async move {
            let mut batch: Vec<SanitizedTelemetryEvent> = Vec::with_capacity(CLICKHOUSE_BATCH_SIZE);
            let mut ticker =
                tokio::time::interval(Duration::from_millis(CLICKHOUSE_FLUSH_INTERVAL_MS));
            ticker.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);

            loop {
                tokio::select! {
                    maybe_ev = rx.recv() => {
                        match maybe_ev {
                            Some(ev) => {
                                batch.push(ev);
                                if batch.len() >= CLICKHOUSE_BATCH_SIZE {
                                    flush_batch(&client, &endpoint, &mut batch).await;
                                }
                            }
                            None => {
                                if !batch.is_empty() {
                                    flush_batch(&client, &endpoint, &mut batch).await;
                                }
                                break;
                            }
                        }
                    }
                    _ = ticker.tick() => {
                        if !batch.is_empty() {
                            flush_batch(&client, &endpoint, &mut batch).await;
                        }
                    }
                }
            }
        });

        Self { tx }
    }

    pub fn enqueue(&self, ev: SanitizedTelemetryEvent) -> bool {
        match self.tx.try_send(ev) {
            Ok(()) => true,
            Err(e) => {
                warn!(error = %e, "ClickHouseBatchSink channel full or closed; dropping event");
                false
            }
        }
    }
}

async fn flush_batch(
    client: &reqwest::Client,
    endpoint: &str,
    batch: &mut Vec<SanitizedTelemetryEvent>,
) {
    let mut body = String::new();
    for ev in batch.drain(..) {
        match serde_json::to_string(&ev) {
            Ok(line) => {
                body.push_str(&line);
                body.push('\n');
            }
            Err(e) => {
                warn!(error = %e, "failed to serialize SanitizedTelemetryEvent for ClickHouse");
            }
        }
    }
    if body.is_empty() {
        return;
    }

    match client
        .post(endpoint)
        .header("content-type", "application/x-ndjson")
        .body(body)
        .send()
        .await
    {
        Ok(resp) if resp.status().is_success() => {}
        Ok(resp) => {
            warn!(status = %resp.status(), endpoint = %endpoint, "ClickHouse batch insert returned non-2xx");
        }
        Err(e) => {
            warn!(error = %e, endpoint = %endpoint, "ClickHouse batch insert HTTP request failed");
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    use tokio::net::TcpListener;

    #[tokio::test]
    async fn clickhouse_batch_sink_posts_json_each_row_without_raw_prompt_fields() {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();

        let server = tokio::spawn(async move {
            let (mut socket, _) = listener.accept().await.unwrap();
            let mut buf = Vec::new();
            let mut chunk = [0u8; 4096];
            // Read until we have the full HTTP headers and Content-Length body
            let mut content_length: Option<usize> = None;
            let mut header_end: Option<usize> = None;
            loop {
                let n = socket.read(&mut chunk).await.unwrap();
                if n == 0 {
                    break;
                }
                buf.extend_from_slice(&chunk[..n]);
                if header_end.is_none() {
                    if let Some(pos) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
                        header_end = Some(pos + 4);
                        let headers_str = String::from_utf8_lossy(&buf[..pos]);
                        for line in headers_str.lines() {
                            if let Some((k, v)) = line.split_once(':') {
                                if k.eq_ignore_ascii_case("content-length") {
                                    content_length = v.trim().parse::<usize>().ok();
                                }
                            }
                        }
                    }
                }
                if let (Some(h_end), Some(cl)) = (header_end, content_length) {
                    if buf.len() >= h_end + cl {
                        break;
                    }
                }
            }

            let response = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok";
            let _ = socket.write_all(response).await;
            String::from_utf8(buf).unwrap()
        });

        let sink = ClickHouseBatchSink::new(
            format!("http://{}", addr),
            "sanitized_trajectories".into(),
        );

        for idx in 0..2 {
            assert!(sink.enqueue(SanitizedTelemetryEvent {
                tenant_id: "team-ch".into(),
                edge_node_id: "node-ch-1".into(),
                session_hash: "b".repeat(64),
                step_id: format!("step_{idx}"),
                protocol: "anthropic".into(),
                channel_id: "chan-1".into(),
                actual_model: "claude-sonnet-4-20250514".into(),
                route_mode: "lock".into(),
                sticky_hit: true,
                ttft_ms: 95,
                input_tokens: 200,
                cache_read_tokens: 800,
                output_tokens: 60,
                cost_micros: 1500,
                status: "completed".into(),
                ts_ms: 1_700_000_000_000 + idx,
            }));
        }

        // Drop sink to trigger immediate flush on channel close (or within 250ms tick)
        drop(sink);

        let raw_http = tokio::time::timeout(Duration::from_secs(5), server)
            .await
            .expect("mock ClickHouse server timed out")
            .expect("mock ClickHouse server task panicked");

        assert!(
            raw_http.starts_with(
                "POST /?query=INSERT%20INTO%20sanitized_trajectories%20FORMAT%20JSONEachRow HTTP/1.1"
            ),
            "unexpected request line: {}",
            raw_http.lines().next().unwrap_or("")
        );

        let body = raw_http
            .split_once("\r\n\r\n")
            .map(|(_, b)| b)
            .expect("HTTP body missing");
        let lines: Vec<&str> = body.lines().filter(|l| !l.trim().is_empty()).collect();
        assert_eq!(lines.len(), 2, "expected 2 JSONEachRow lines, got: {body}");

        let forbidden = [
            "prompt",
            "messages",
            "system",
            "response_text",
            "content",
            "request_json",
            "tool_calls_json",
        ];
        for line in lines {
            let v: serde_json::Value = serde_json::from_str(line).unwrap();
            let obj = v.as_object().unwrap();
            assert_eq!(obj.get("tenant_id").and_then(|x| x.as_str()), Some("team-ch"));
            for field in forbidden {
                assert!(
                    !obj.contains_key(field),
                    "forbidden raw field '{field}' leaked into ClickHouse batch"
                );
            }
        }
    }
}

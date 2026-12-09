use crate::config::RouteMode;
use crate::license::LicenseStatus;
use crate::trajectory::SavingsSummary;
use std::fmt::Write;

const LOOMGATE_INFO_VERSION: &str = "2.1.1";

#[derive(Debug, Clone)]
pub struct PrometheusMetricsSnapshot<'a> {
    pub route_mode: RouteMode,
    pub kill_switch_active: bool,
    pub channels_total: usize,
    pub channels_healthy: usize,
    pub savings: &'a SavingsSummary,
    pub inspector_buffered_entries: usize,
    pub license: &'a LicenseStatus,
}

fn escape_label_value(raw: &str) -> String {
    let mut out = String::with_capacity(raw.len());
    for ch in raw.chars() {
        match ch {
            '\\' => out.push_str("\\\\"),
            '"' => out.push_str("\\\""),
            '\n' => out.push_str("\\n"),
            other => out.push(other),
        }
    }
    out
}

fn route_mode_label(mode: RouteMode) -> &'static str {
    match mode {
        RouteMode::Lock => "lock",
        RouteMode::StageAware => "stage_aware",
    }
}

pub fn render_prometheus_metrics(snapshot: &PrometheusMetricsSnapshot<'_>) -> String {
    let mut out = String::with_capacity(1536);

    let route_mode = route_mode_label(snapshot.route_mode);
    let tier = snapshot.license.tier.as_str();

    let _ = writeln!(
        out,
        "# HELP loomgate_info LoomGate edge gateway build and routing mode info."
    );
    let _ = writeln!(out, "# TYPE loomgate_info gauge");
    let _ = writeln!(
        out,
        "loomgate_info{{version=\"{}\",route_mode=\"{}\"}} 1",
        escape_label_value(LOOMGATE_INFO_VERSION),
        escape_label_value(route_mode)
    );

    let _ = writeln!(
        out,
        "# HELP loomgate_kill_switch_active Whether the emergency kill-switch is active (1 = active, 0 = inactive)."
    );
    let _ = writeln!(out, "# TYPE loomgate_kill_switch_active gauge");
    let _ = writeln!(
        out,
        "loomgate_kill_switch_active {}",
        if snapshot.kill_switch_active { 1 } else { 0 }
    );

    let _ = writeln!(
        out,
        "# HELP loomgate_channels_total Total configured upstream channels."
    );
    let _ = writeln!(out, "# TYPE loomgate_channels_total gauge");
    let _ = writeln!(out, "loomgate_channels_total {}", snapshot.channels_total);

    let _ = writeln!(
        out,
        "# HELP loomgate_channels_healthy Enabled upstream channels currently in healthy state."
    );
    let _ = writeln!(out, "# TYPE loomgate_channels_healthy gauge");
    let _ = writeln!(out, "loomgate_channels_healthy {}", snapshot.channels_healthy);

    let _ = writeln!(
        out,
        "# HELP loomgate_requests_total Total inference requests recorded in local trajectory store."
    );
    let _ = writeln!(out, "# TYPE loomgate_requests_total counter");
    let _ = writeln!(
        out,
        "loomgate_requests_total {}",
        snapshot.savings.total_requests
    );

    let _ = writeln!(
        out,
        "# HELP loomgate_requests_completed_total Total completed inference requests."
    );
    let _ = writeln!(out, "# TYPE loomgate_requests_completed_total counter");
    let _ = writeln!(
        out,
        "loomgate_requests_completed_total {}",
        snapshot.savings.completed_requests
    );

    let _ = writeln!(
        out,
        "# HELP loomgate_streams_aborted_total Total streaming requests aborted by client disconnect."
    );
    let _ = writeln!(out, "# TYPE loomgate_streams_aborted_total counter");
    let _ = writeln!(
        out,
        "loomgate_streams_aborted_total {}",
        snapshot.savings.aborted_by_client_count
    );

    let _ = writeln!(
        out,
        "# HELP loomgate_sticky_hits_total Total requests routed via prefix-sticky affinity hit."
    );
    let _ = writeln!(out, "# TYPE loomgate_sticky_hits_total counter");
    let _ = writeln!(
        out,
        "loomgate_sticky_hits_total {}",
        snapshot.savings.sticky_hit_count
    );

    let _ = writeln!(
        out,
        "# HELP loomgate_cache_hit_ratio Average KV prompt cache read hit ratio (0.0 - 1.0)."
    );
    let _ = writeln!(out, "# TYPE loomgate_cache_hit_ratio gauge");
    let _ = writeln!(
        out,
        "loomgate_cache_hit_ratio {:.6}",
        snapshot.savings.avg_cache_hit_ratio
    );

    let _ = writeln!(
        out,
        "# HELP loomgate_tokens_input_total Total non-cached input tokens processed."
    );
    let _ = writeln!(out, "# TYPE loomgate_tokens_input_total counter");
    let _ = writeln!(
        out,
        "loomgate_tokens_input_total {}",
        snapshot.savings.total_input_tokens
    );

    let _ = writeln!(
        out,
        "# HELP loomgate_tokens_cache_read_total Total prompt cache read tokens served."
    );
    let _ = writeln!(out, "# TYPE loomgate_tokens_cache_read_total counter");
    let _ = writeln!(
        out,
        "loomgate_tokens_cache_read_total {}",
        snapshot.savings.total_cache_read_tokens
    );

    let _ = writeln!(
        out,
        "# HELP loomgate_tokens_output_total Total output tokens generated."
    );
    let _ = writeln!(out, "# TYPE loomgate_tokens_output_total counter");
    let _ = writeln!(
        out,
        "loomgate_tokens_output_total {}",
        snapshot.savings.total_output_tokens
    );

    let _ = writeln!(
        out,
        "# HELP loomgate_estimated_cache_savings_usd Estimated USD saved from prompt cache hits."
    );
    let _ = writeln!(out, "# TYPE loomgate_estimated_cache_savings_usd gauge");
    let _ = writeln!(
        out,
        "loomgate_estimated_cache_savings_usd {:.6}",
        snapshot.savings.estimated_cache_savings_usd
    );

    let _ = writeln!(
        out,
        "# HELP loomgate_estimated_stop_loss_savings_usd Estimated USD saved from client stream abort propagation."
    );
    let _ = writeln!(out, "# TYPE loomgate_estimated_stop_loss_savings_usd gauge");
    let _ = writeln!(
        out,
        "loomgate_estimated_stop_loss_savings_usd {:.6}",
        snapshot.savings.estimated_stop_loss_savings_usd
    );

    let _ = writeln!(
        out,
        "# HELP loomgate_inspector_buffered_entries Current number of entries buffered in the live traffic inspector."
    );
    let _ = writeln!(out, "# TYPE loomgate_inspector_buffered_entries gauge");
    let _ = writeln!(
        out,
        "loomgate_inspector_buffered_entries {}",
        snapshot.inspector_buffered_entries
    );

    let _ = writeln!(
        out,
        "# HELP loomgate_license_active Whether a commercial LoomGate license is active (1 = active, 0 = community/inactive)."
    );
    let _ = writeln!(out, "# TYPE loomgate_license_active gauge");
    let _ = writeln!(
        out,
        "loomgate_license_active{{tier=\"{}\"}} {}",
        escape_label_value(tier),
        if snapshot.license.active { 1 } else { 0 }
    );

    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::license::LicenseTier;

    #[test]
    fn renders_valid_prometheus_exposition_format() {
        let savings = SavingsSummary {
            window_days: 0,
            total_requests: 42,
            completed_requests: 40,
            aborted_by_client_count: 2,
            sticky_hit_count: 35,
            total_input_tokens: 12000,
            total_cache_read_tokens: 48000,
            total_output_tokens: 3400,
            avg_cache_hit_ratio: 0.8,
            estimated_actual_cost_usd: 0.123,
            estimated_cache_savings_usd: 0.456,
            estimated_stop_loss_savings_usd: 0.024,
            by_model: Vec::new(),
        };
        let license = LicenseStatus {
            active: true,
            tier: LicenseTier::Pro,
            license_id: Some("lic_123".into()),
            holder: Some("Acme".into()),
            seats: 5,
            expires_at_unix: Some(2_000_000_000),
            features: vec!["priority_support".into()],
            source: "sqlite_kv".into(),
            error: None,
        };
        let snapshot = PrometheusMetricsSnapshot {
            route_mode: RouteMode::StageAware,
            kill_switch_active: true,
            channels_total: 4,
            channels_healthy: 3,
            savings: &savings,
            inspector_buffered_entries: 17,
            license: &license,
        };

        let body = render_prometheus_metrics(&snapshot);
        assert!(body.ends_with('\n'));

        let expected_lines = [
            "# TYPE loomgate_info gauge",
            "loomgate_info{version=\"2.1.1\",route_mode=\"stage_aware\"} 1",
            "loomgate_kill_switch_active 1",
            "loomgate_channels_total 4",
            "loomgate_channels_healthy 3",
            "loomgate_requests_total 42",
            "loomgate_requests_completed_total 40",
            "loomgate_streams_aborted_total 2",
            "loomgate_sticky_hits_total 35",
            "loomgate_cache_hit_ratio 0.800000",
            "loomgate_tokens_input_total 12000",
            "loomgate_tokens_cache_read_total 48000",
            "loomgate_tokens_output_total 3400",
            "loomgate_estimated_cache_savings_usd 0.456000",
            "loomgate_estimated_stop_loss_savings_usd 0.024000",
            "loomgate_inspector_buffered_entries 17",
            "loomgate_license_active{tier=\"pro\"} 1",
        ];

        for expected in expected_lines {
            assert!(
                body.contains(expected),
                "missing expected Prometheus line: {expected}\nfull body:\n{body}"
            );
        }

        // Verify every non-empty line is either a # HELP/# TYPE comment or a valid metric sample
        for line in body.lines() {
            if line.is_empty() {
                continue;
            }
            if line.starts_with("# HELP ") || line.starts_with("# TYPE ") {
                continue;
            }
            assert!(
                line.starts_with("loomgate_"),
                "unexpected metric line: {line}"
            );
            assert!(
                line.rsplit_once(' ').is_some(),
                "metric line missing value separator: {line}"
            );
        }
    }
}

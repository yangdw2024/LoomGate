use cloud_control_plane::{build_router, ControlPlaneState};
use tracing::{error, info};

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    for arg in std::env::args().skip(1) {
        if arg == "-V" || arg == "--version" {
            println!("cloud-control-plane {}", env!("CARGO_PKG_VERSION"));
            return Ok(());
        } else if arg == "-h" || arg == "--help" {
            println!("cloud-control-plane {}\nUsage: cloud-control-plane (configured via CLOUD_BIND_ADDR / CLOUD_STORAGE_MODE)", env!("CARGO_PKG_VERSION"));
            return Ok(());
        }
    }
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| "cloud_control_plane=info".into()),
        )
        .init();

    let bind_addr = std::env::var("CLOUD_BIND_ADDR").unwrap_or_else(|_| "127.0.0.1:8790".into());
    let state = match ControlPlaneState::try_from_env().await {
        Ok(s) => s,
        Err(e) => {
            error!(error = %e, "Cloud Control Plane startup aborted by configuration/security guard");
            return Err(e.into());
        }
    };
    let app = build_router(state);

    let listener = tokio::net::TcpListener::bind(&bind_addr).await?;
    info!(bind_addr = %bind_addr, "LoomGate Cloud Control Plane listening");
    axum::serve(listener, app)
        .with_graceful_shutdown(async {
            let _ = tokio::signal::ctrl_c().await;
            info!("Cloud Control Plane shutting down cleanly");
        })
        .await?;
    Ok(())
}

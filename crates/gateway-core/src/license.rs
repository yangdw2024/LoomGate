use base64::engine::general_purpose::{STANDARD, STANDARD_NO_PAD, URL_SAFE, URL_SAFE_NO_PAD};
use base64::Engine as _;
use ed25519_dalek::{Signature, Signer, SigningKey, Verifier, VerifyingKey};
use serde::{Deserialize, Serialize};
use std::time::{SystemTime, UNIX_EPOCH};

/// Embedded official LoomGate default Ed25519 verifying key (32-byte compressed point, base64url).
/// Can be overridden at runtime via the `LOOMGATE_LICENSE_PUBLIC_KEY` environment variable.
pub const DEFAULT_LICENSE_PUBLIC_KEY_B64: &str = "IDxocvObblQ_XJscBbtjtwgLUKpUdkQpXijjethSrzM";

const LICENSE_PREFIX: &str = "LG1";

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum LicenseTier {
    Community,
    Pro,
    Team,
    Enterprise,
}

impl LicenseTier {
    pub fn as_str(self) -> &'static str {
        match self {
            LicenseTier::Community => "community",
            LicenseTier::Pro => "pro",
            LicenseTier::Team => "team",
            LicenseTier::Enterprise => "enterprise",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct LicenseClaims {
    pub license_id: String,
    pub tier: LicenseTier,
    pub holder: String,
    pub seats: u32,
    pub issued_at_unix: u64,
    pub expires_at_unix: u64,
    #[serde(default)]
    pub features: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct LicenseStatus {
    pub active: bool,
    pub tier: LicenseTier,
    pub license_id: Option<String>,
    pub holder: Option<String>,
    pub seats: u32,
    pub expires_at_unix: Option<u64>,
    pub features: Vec<String>,
    pub source: String,
    pub error: Option<String>,
}

impl LicenseStatus {
    pub fn community(source: impl Into<String>, error: Option<String>) -> Self {
        Self {
            active: false,
            tier: LicenseTier::Community,
            license_id: None,
            holder: None,
            seats: 0,
            expires_at_unix: None,
            features: Vec::new(),
            source: source.into(),
            error,
        }
    }
}

pub fn current_unix_secs() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

pub fn parse_verifying_key_b64(encoded: &str) -> Result<VerifyingKey, String> {
    let trimmed = encoded.trim();
    if trimmed.is_empty() {
        return Err("verifying key is empty".into());
    }
    let decoded = URL_SAFE_NO_PAD
        .decode(trimmed)
        .or_else(|_| URL_SAFE.decode(trimmed))
        .or_else(|_| STANDARD_NO_PAD.decode(trimmed))
        .or_else(|_| STANDARD.decode(trimmed))
        .map_err(|e| format!("invalid base64 verifying key: {e}"))?;
    let bytes: [u8; 32] = decoded
        .try_into()
        .map_err(|v: Vec<u8>| format!("expected 32-byte Ed25519 public key, got {} bytes", v.len()))?;
    VerifyingKey::from_bytes(&bytes).map_err(|e| format!("invalid Ed25519 public key: {e}"))
}

pub fn resolve_verifying_key() -> Result<VerifyingKey, String> {
    if let Ok(env_key) = std::env::var("LOOMGATE_LICENSE_PUBLIC_KEY") {
        let trimmed = env_key.trim();
        if !trimmed.is_empty() {
            return parse_verifying_key_b64(trimmed);
        }
    }
    parse_verifying_key_b64(DEFAULT_LICENSE_PUBLIC_KEY_B64)
}

pub fn sign_license_with_key(
    claims: &LicenseClaims,
    signing_key: &SigningKey,
) -> Result<String, String> {
    if claims.license_id.trim().is_empty() {
        return Err("license_id cannot be empty".into());
    }
    let json_bytes =
        serde_json::to_vec(claims).map_err(|e| format!("failed to serialize license claims: {e}"))?;
    let payload_b64 = URL_SAFE_NO_PAD.encode(&json_bytes);
    let signing_input = format!("{LICENSE_PREFIX}.{payload_b64}");
    let sig: Signature = signing_key.sign(signing_input.as_bytes());
    let sig_b64 = URL_SAFE_NO_PAD.encode(sig.to_bytes());
    Ok(format!("{LICENSE_PREFIX}.{payload_b64}.{sig_b64}"))
}

pub fn verify_license_key(
    key: &str,
    verifying_key: &VerifyingKey,
    now_unix: u64,
) -> Result<LicenseClaims, String> {
    let trimmed = key.trim();
    let mut parts = trimmed.split('.');
    let prefix = parts.next().unwrap_or("");
    let payload_b64 = parts.next().unwrap_or("");
    let sig_b64 = parts.next().unwrap_or("");
    if parts.next().is_some() || prefix != LICENSE_PREFIX || payload_b64.is_empty() || sig_b64.is_empty() {
        return Err("invalid license key format: expected LG1.<claims>.<signature>".into());
    }

    let sig_raw = URL_SAFE_NO_PAD
        .decode(sig_b64)
        .map_err(|e| format!("invalid license signature encoding: {e}"))?;
    let sig_bytes: [u8; 64] = sig_raw
        .try_into()
        .map_err(|v: Vec<u8>| format!("invalid Ed25519 signature length: {} bytes", v.len()))?;
    let signature = Signature::from_bytes(&sig_bytes);

    let signed_msg = format!("{LICENSE_PREFIX}.{payload_b64}");
    verifying_key
        .verify(signed_msg.as_bytes(), &signature)
        .map_err(|_| "license signature verification failed".to_string())?;

    let payload_raw = URL_SAFE_NO_PAD
        .decode(payload_b64)
        .map_err(|e| format!("invalid license payload encoding: {e}"))?;
    let claims: LicenseClaims = serde_json::from_slice(&payload_raw)
        .map_err(|e| format!("invalid license claims JSON: {e}"))?;

    if claims.license_id.trim().is_empty() {
        return Err("license_id cannot be empty".into());
    }
    if now_unix >= claims.expires_at_unix {
        return Err(format!(
            "license '{}' expired at unix {}",
            claims.license_id, claims.expires_at_unix
        ));
    }

    Ok(claims)
}

pub fn evaluate_license_status(
    key: Option<&str>,
    source: &str,
    now_unix: u64,
) -> LicenseStatus {
    let Some(raw_key) = key.map(str::trim).filter(|s| !s.is_empty()) else {
        return LicenseStatus::community("none", None);
    };

    let verifying_key = match resolve_verifying_key() {
        Ok(vk) => vk,
        Err(err) => return LicenseStatus::community(source, Some(err)),
    };

    match verify_license_key(raw_key, &verifying_key, now_unix) {
        Ok(claims) => LicenseStatus {
            active: true,
            tier: claims.tier,
            license_id: Some(claims.license_id),
            holder: Some(claims.holder),
            seats: claims.seats,
            expires_at_unix: Some(claims.expires_at_unix),
            features: claims.features,
            source: source.to_string(),
            error: None,
        },
        Err(err) => LicenseStatus::community(source, Some(err)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn test_signing_key() -> SigningKey {
        SigningKey::from_bytes(&[
            17, 42, 99, 128, 5, 200, 77, 13, 88, 19, 251, 64, 33, 144, 72, 111, 9, 61, 180, 222,
            14, 95, 131, 47, 76, 169, 212, 30, 62, 118, 205, 81,
        ])
    }

    fn sample_claims(expires_at_unix: u64) -> LicenseClaims {
        LicenseClaims {
            license_id: "lic_team_001".into(),
            tier: LicenseTier::Team,
            holder: "Acme AI Labs".into(),
            seats: 25,
            issued_at_unix: 1_700_000_000,
            expires_at_unix,
            features: vec!["audit_export".into(), "sso_oidc".into()],
        }
    }

    #[test]
    fn default_verifying_key_is_valid_ed25519() {
        parse_verifying_key_b64(DEFAULT_LICENSE_PUBLIC_KEY_B64)
            .expect("embedded DEFAULT_LICENSE_PUBLIC_KEY_B64 must be a valid Ed25519 public key");
    }

    #[test]
    fn sign_and_verify_valid_license() {
        let sk = test_signing_key();
        let vk = sk.verifying_key();
        let claims = sample_claims(2_000_000_000);
        let key = sign_license_with_key(&claims, &sk).unwrap();
        assert!(key.starts_with("LG1."));

        let verified = verify_license_key(&key, &vk, 1_750_000_000).unwrap();
        assert_eq!(verified, claims);
    }

    #[test]
    fn tampered_payload_is_rejected() {
        let sk = test_signing_key();
        let vk = sk.verifying_key();
        let claims = sample_claims(2_000_000_000);
        let key = sign_license_with_key(&claims, &sk).unwrap();

        let mut parts: Vec<String> = key.split('.').map(String::from).collect();
        let mut tampered_claims = claims.clone();
        tampered_claims.tier = LicenseTier::Enterprise;
        tampered_claims.seats = 9999;
        parts[1] = URL_SAFE_NO_PAD.encode(serde_json::to_vec(&tampered_claims).unwrap());
        let tampered_key = parts.join(".");

        let err = verify_license_key(&tampered_key, &vk, 1_750_000_000).unwrap_err();
        assert!(err.contains("signature verification failed"));
    }

    #[test]
    fn expired_license_is_rejected() {
        let sk = test_signing_key();
        let vk = sk.verifying_key();
        let claims = sample_claims(1_750_000_000);
        let key = sign_license_with_key(&claims, &sk).unwrap();

        let err = verify_license_key(&key, &vk, 1_800_000_000).unwrap_err();
        assert!(err.contains("expired"));
    }

    #[test]
    fn missing_license_defaults_to_community() {
        let status = evaluate_license_status(None, "none", 1_750_000_000);
        assert!(!status.active);
        assert_eq!(status.tier, LicenseTier::Community);
        assert_eq!(status.source, "none");
        assert!(status.error.is_none());
    }
}

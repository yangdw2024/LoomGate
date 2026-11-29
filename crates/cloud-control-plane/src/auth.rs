use argon2::{
    password_hash::{rand_core::OsRng, PasswordHash, PasswordHasher, PasswordVerifier, SaltString},
    Argon2,
};
use base64::{engine::general_purpose::URL_SAFE_NO_PAD, Engine as _};
use hmac::{Hmac, Mac};
use serde::{Deserialize, Serialize};
use sha2::Sha256;
use std::time::{SystemTime, UNIX_EPOCH};

type HmacSha256 = Hmac<Sha256>;

const TOKEN_VERSION: &str = "lgc1";

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct TokenClaims {
    pub email: String,
    pub tenant_id: String,
    pub role: String,
    pub iat: u64,
    pub exp: u64,
}

pub fn now_unix_secs() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

/// Hashes a plaintext password using Argon2id with a fresh cryptographic random salt.
pub fn hash_password(plain: &str) -> Result<String, String> {
    let salt = SaltString::generate(&mut OsRng);
    Argon2::default()
        .hash_password(plain.as_bytes(), &salt)
        .map(|h| h.to_string())
        .map_err(|e| format!("argon2id hash failed: {e}"))
}

/// Verifies a plaintext password against a stored PHC Argon2id hash string.
pub fn verify_password(plain: &str, hash: &str) -> bool {
    let Ok(parsed) = PasswordHash::new(hash) else {
        return false;
    };
    Argon2::default()
        .verify_password(plain.as_bytes(), &parsed)
        .is_ok()
}

/// Issues a stateless HMAC-SHA256 signed token: `lgc1.<b64_claims>.<b64_hmac_sha256>`.
pub fn issue_token(
    secret: &[u8],
    email: &str,
    tenant_id: &str,
    role: &str,
    ttl_secs: u64,
) -> Result<String, String> {
    issue_token_at(secret, email, tenant_id, role, now_unix_secs(), ttl_secs)
}

pub fn issue_token_at(
    secret: &[u8],
    email: &str,
    tenant_id: &str,
    role: &str,
    iat: u64,
    ttl_secs: u64,
) -> Result<String, String> {
    if secret.is_empty() {
        return Err("JWT signing secret must not be empty".into());
    }
    let claims = TokenClaims {
        email: email.to_string(),
        tenant_id: tenant_id.to_string(),
        role: role.to_string(),
        iat,
        exp: iat.saturating_add(ttl_secs),
    };
    let claims_json =
        serde_json::to_vec(&claims).map_err(|e| format!("serialize token claims failed: {e}"))?;
    let claims_b64 = URL_SAFE_NO_PAD.encode(claims_json);
    let signing_input = format!("{TOKEN_VERSION}.{claims_b64}");

    let mut mac =
        HmacSha256::new_from_slice(secret).map_err(|e| format!("hmac init failed: {e}"))?;
    mac.update(signing_input.as_bytes());
    let sig_b64 = URL_SAFE_NO_PAD.encode(mac.finalize().into_bytes());

    Ok(format!("{signing_input}.{sig_b64}"))
}

/// Verifies an `lgc1.<b64_claims>.<b64_hmac_sha256>` token using constant-time HMAC verification
/// and enforces `now_unix < claims.exp`.
pub fn verify_token(secret: &[u8], token: &str, now_unix: u64) -> Option<TokenClaims> {
    if secret.is_empty() {
        return None;
    }
    let mut parts = token.split('.');
    let version = parts.next()?;
    let claims_b64 = parts.next()?;
    let sig_b64 = parts.next()?;
    if parts.next().is_some() || version != TOKEN_VERSION {
        return None;
    }

    let sig_bytes = URL_SAFE_NO_PAD.decode(sig_b64).ok()?;
    let signing_input = format!("{TOKEN_VERSION}.{claims_b64}");

    let mut mac = HmacSha256::new_from_slice(secret).ok()?;
    mac.update(signing_input.as_bytes());
    mac.verify_slice(&sig_bytes).ok()?;

    let claims_bytes = URL_SAFE_NO_PAD.decode(claims_b64).ok()?;
    let claims: TokenClaims = serde_json::from_slice(&claims_bytes).ok()?;
    if now_unix >= claims.exp {
        return None;
    }
    Some(claims)
}

/// Computes lowercase hex HMAC-SHA256 signature over raw webhook body bytes.
pub fn compute_webhook_signature(secret: &[u8], body: &[u8]) -> String {
    let mut mac = HmacSha256::new_from_slice(secret).expect("HMAC accepts any key length");
    mac.update(body);
    let digest = mac.finalize().into_bytes();
    let mut out = String::with_capacity(digest.len() * 2);
    for b in digest {
        use std::fmt::Write as _;
        let _ = write!(out, "{b:02x}");
    }
    out
}

/// Verifies `X-LoomGate-Signature` (accepting either `sha256=<hex>` or raw `<hex>`)
/// in constant time via `hmac::Mac::verify_slice`.
pub fn verify_webhook_signature(secret: &[u8], body: &[u8], signature_header: &str) -> bool {
    if secret.is_empty() {
        return false;
    }
    let trimmed = signature_header.trim();
    let hex_part = trimmed
        .strip_prefix("sha256=")
        .or_else(|| trimmed.strip_prefix("SHA256="))
        .unwrap_or(trimmed);

    let Some(sig_bytes) = decode_hex_32(hex_part) else {
        return false;
    };

    let Ok(mut mac) = HmacSha256::new_from_slice(secret) else {
        return false;
    };
    mac.update(body);
    mac.verify_slice(&sig_bytes).is_ok()
}

fn decode_hex_32(hex: &str) -> Option<[u8; 32]> {
    if hex.len() != 64 {
        return None;
    }
    let bytes = hex.as_bytes();
    let mut out = [0u8; 32];
    for i in 0..32 {
        let hi = hex_nibble(bytes[i * 2])?;
        let lo = hex_nibble(bytes[i * 2 + 1])?;
        out[i] = (hi << 4) | lo;
    }
    Some(out)
}

fn hex_nibble(b: u8) -> Option<u8> {
    match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn argon2id_hash_and_verify_roundtrip() {
        let hash = hash_password("loomgate-dev-password").expect("hash succeeds");
        assert!(hash.starts_with("$argon2id$"));
        assert!(verify_password("loomgate-dev-password", &hash));
        assert!(!verify_password("wrong-password", &hash));
        assert!(!verify_password("loomgate-dev-password", "not-a-phc-hash"));
    }

    #[test]
    fn hmac_token_issue_verify_tamper_and_expiry() {
        let secret = b"super-secret-jwt-key-123456";
        let token =
            issue_token_at(secret, "owner@acme.io", "tenant-acme", "owner", 1_000, 600)
                .expect("issue token");
        assert!(token.starts_with("lgc1."));

        // Valid inside window
        let claims = verify_token(secret, &token, 1_599).expect("token valid before exp");
        assert_eq!(claims.email, "owner@acme.io");
        assert_eq!(claims.tenant_id, "tenant-acme");
        assert_eq!(claims.role, "owner");

        // Expired at exp
        assert!(verify_token(secret, &token, 1_600).is_none());

        // Wrong secret fails
        assert!(verify_token(b"wrong-secret", &token, 1_100).is_none());

        // Tampered claims segment fails signature check
        let parts: Vec<&str> = token.split('.').collect();
        let forged_claims = URL_SAFE_NO_PAD.encode(
            br#"{"email":"owner@acme.io","tenant_id":"other","role":"owner","iat":1000,"exp":99999}"#,
        );
        let tampered = format!("{}.{}.{}", parts[0], forged_claims, parts[2]);
        assert!(verify_token(secret, &tampered, 1_100).is_none());
    }

    #[test]
    fn webhook_signature_verification_handles_prefix_and_tampering() {
        let secret = b"whsec_test_123456";
        let body = br#"{"event_id":"evt_1","event_type":"topup","tenant_id":"t1","credit_micros":5000000}"#;
        let hex_sig = compute_webhook_signature(secret, body);
        assert_eq!(hex_sig.len(), 64);

        assert!(verify_webhook_signature(secret, body, &hex_sig));
        assert!(verify_webhook_signature(
            secret,
            body,
            &format!("sha256={hex_sig}")
        ));
        assert!(!verify_webhook_signature(secret, b"tampered", &hex_sig));
        assert!(!verify_webhook_signature(b"wrong-secret", body, &hex_sig));
        assert!(!verify_webhook_signature(secret, body, "sha256=deadbeef"));
    }
}

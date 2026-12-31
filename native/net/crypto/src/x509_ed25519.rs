//! Deterministic DER X.509v3 self-signed Ed25519 transport certificate and PKCS#8 builder/parser.
//!
//! No CA or hostname hierarchy is used: the certificate proves possession of the device's
//! `tls_pub` private key during TLS 1.3 handshake; cryptographic identity comes exclusively
//! from the subsequent `cubby.auth/1` or `cubby.pair-auth/1` binding frame.

use aws_lc_rs::signature::{ED25519, Ed25519KeyPair, KeyPair, UnparsedPublicKey};
use rustls::pki_types::{CertificateDer, PrivateKeyDer, PrivatePkcs8KeyDer};

use crate::canonical::sha256;
use crate::keys::CryptoError;

/// RFC 8410 Ed25519 AlgorithmIdentifier (`SEQUENCE { OID 1.3.101.112 }`).
const ED25519_ALG_ID: &[u8] = &[0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70];

fn encode_der_len(len: usize, out: &mut Vec<u8>) {
    if len < 0x80 {
        out.push(len as u8);
    } else if len <= 0xff {
        out.push(0x81);
        out.push(len as u8);
    } else {
        out.push(0x82);
        out.push((len >> 8) as u8);
        out.push((len & 0xff) as u8);
    }
}

fn wrap_der(tag: u8, content: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(4 + content.len());
    out.push(tag);
    encode_der_len(content.len(), &mut out);
    out.extend_from_slice(content);
    out
}

/// Builds RFC 8410 PKCS#8 v1 Ed25519 PrivateKeyInfo DER (48 bytes) from a 32-byte seed.
pub fn build_ed25519_pkcs8_der(tls_seed: &[u8; 32]) -> PrivateKeyDer<'static> {
    let mut inner = Vec::with_capacity(46);
    inner.extend_from_slice(&[0x02, 0x01, 0x00]); // version = 0
    inner.extend_from_slice(ED25519_ALG_ID);
    let curve_priv = wrap_der(0x04, tls_seed);
    let priv_octet = wrap_der(0x04, &curve_priv);
    inner.extend_from_slice(&priv_octet);
    let seq = wrap_der(0x30, &inner);
    PrivateKeyDer::Pkcs8(PrivatePkcs8KeyDer::from(seq))
}

/// Deterministically builds a self-signed X.509v3 Ed25519 certificate DER from `tls_seed`.
pub fn build_self_signed_ed25519_cert(
    tls_seed: &[u8; 32],
) -> Result<(CertificateDer<'static>, [u8; 32]), CryptoError> {
    let keypair = Ed25519KeyPair::from_seed_unchecked(tls_seed)
        .map_err(|_| CryptoError::Internal("Ed25519 keypair init failed".to_owned()))?;
    let mut tls_pub = [0u8; 32];
    tls_pub.copy_from_slice(keypair.public_key().as_ref());

    // Deterministic positive 16-byte serial number derived from SHA-256(tls_pub).
    let digest = sha256(&tls_pub);
    let mut serial_bytes = [0u8; 16];
    serial_bytes[0] = (digest[0] & 0x7f) | 0x01;
    serial_bytes[1..].copy_from_slice(&digest[1..16]);

    // Name: RDN CN=cubby-device (OID 2.5.4.3 = 55 04 03)
    let mut atv = Vec::new();
    atv.extend_from_slice(&[0x06, 0x03, 0x55, 0x04, 0x03]);
    atv.extend_from_slice(&wrap_der(0x0c, b"cubby-device"));
    let rdn_set = wrap_der(0x31, &wrap_der(0x30, &atv));
    let name_der = wrap_der(0x30, &rdn_set);

    // Validity: GeneralizedTime 20250101000000Z .. 20991231235959Z
    let mut validity_inner = Vec::new();
    validity_inner.extend_from_slice(&wrap_der(0x18, b"20250101000000Z"));
    validity_inner.extend_from_slice(&wrap_der(0x18, b"20991231235959Z"));
    let validity_der = wrap_der(0x30, &validity_inner);

    // SubjectPublicKeyInfo: SEQUENCE { ED25519_ALG_ID, BIT STRING (0x00 || tls_pub) }
    let mut bit_str = Vec::with_capacity(33);
    bit_str.push(0x00);
    bit_str.extend_from_slice(&tls_pub);
    let mut spki_inner = Vec::with_capacity(42);
    spki_inner.extend_from_slice(ED25519_ALG_ID);
    spki_inner.extend_from_slice(&wrap_der(0x03, &bit_str));
    let spki_der = wrap_der(0x30, &spki_inner);

    // TBSCertificate
    let mut tbs_inner = Vec::with_capacity(180);
    tbs_inner.extend_from_slice(&[0xa0, 0x03, 0x02, 0x01, 0x02]); // [0] EXPLICIT v3 (2)
    tbs_inner.extend_from_slice(&wrap_der(0x02, &serial_bytes));
    tbs_inner.extend_from_slice(ED25519_ALG_ID);
    tbs_inner.extend_from_slice(&name_der);
    tbs_inner.extend_from_slice(&validity_der);
    tbs_inner.extend_from_slice(&name_der);
    tbs_inner.extend_from_slice(&spki_der);
    let tbs_der = wrap_der(0x30, &tbs_inner);

    let sig = keypair.sign(&tbs_der);
    let mut sig_bits = Vec::with_capacity(65);
    sig_bits.push(0x00);
    sig_bits.extend_from_slice(sig.as_ref());

    let mut cert_inner = Vec::with_capacity(tbs_der.len() + 80);
    cert_inner.extend_from_slice(&tbs_der);
    cert_inner.extend_from_slice(ED25519_ALG_ID);
    cert_inner.extend_from_slice(&wrap_der(0x03, &sig_bits));
    let cert_der = wrap_der(0x30, &cert_inner);

    Ok((CertificateDer::from(cert_der), tls_pub))
}

type DerTlvSlices<'a> = (u8, &'a [u8], &'a [u8], &'a [u8]);

fn read_der_tlv(input: &[u8]) -> Result<DerTlvSlices<'_>, CryptoError> {
    if input.len() < 2 {
        return Err(CryptoError::InvalidProof("truncated DER TLV".to_owned()));
    }
    let tag = input[0];
    let first_len = input[1];
    let (hdr_len, content_len) = if first_len < 0x80 {
        (2usize, first_len as usize)
    } else if first_len == 0x81 {
        if input.len() < 3 {
            return Err(CryptoError::InvalidProof("truncated DER len".to_owned()));
        }
        let len = input[2] as usize;
        if len < 0x80 {
            return Err(CryptoError::InvalidProof(
                "non-canonical DER len".to_owned(),
            ));
        }
        (3usize, len)
    } else if first_len == 0x82 {
        if input.len() < 4 {
            return Err(CryptoError::InvalidProof("truncated DER len".to_owned()));
        }
        let len = ((input[2] as usize) << 8) | (input[3] as usize);
        if len <= 0xff {
            return Err(CryptoError::InvalidProof(
                "non-canonical DER len".to_owned(),
            ));
        }
        (4usize, len)
    } else {
        return Err(CryptoError::InvalidProof(
            "unsupported DER length encoding".to_owned(),
        ));
    };
    let end = hdr_len
        .checked_add(content_len)
        .ok_or_else(|| CryptoError::InvalidProof("DER length overflow".to_owned()))?;
    if input.len() < end {
        return Err(CryptoError::InvalidProof(
            "DER element exceeds buffer".to_owned(),
        ));
    }
    let full_element = &input[..end];
    let value = &input[hdr_len..end];
    let rest = &input[end..];
    Ok((tag, value, full_element, rest))
}

/// Parses and validates a self-signed X.509v3 Ed25519 certificate DER and returns
/// its raw 32-byte Ed25519 `tls_pub`.
pub fn extract_and_verify_ed25519_cert(cert_der: &[u8]) -> Result<[u8; 32], CryptoError> {
    let (outer_tag, cert_body, _, outer_rest) = read_der_tlv(cert_der)?;
    if outer_tag != 0x30 || !outer_rest.is_empty() {
        return Err(CryptoError::InvalidProof(
            "certificate must be a single DER SEQUENCE".to_owned(),
        ));
    }
    let (tbs_tag, mut tbs_cursor, tbs_full, rest1) = read_der_tlv(cert_body)?;
    if tbs_tag != 0x30 {
        return Err(CryptoError::InvalidProof(
            "missing TBSCertificate".to_owned(),
        ));
    }
    let (_, _, sig_alg_full, rest2) = read_der_tlv(rest1)?;
    if sig_alg_full != ED25519_ALG_ID {
        return Err(CryptoError::InvalidProof(
            "certificate signatureAlgorithm is not Ed25519".to_owned(),
        ));
    }
    let (sig_tag, sig_val, _, rest3) = read_der_tlv(rest2)?;
    if sig_tag != 0x03 || !rest3.is_empty() || sig_val.len() != 65 || sig_val[0] != 0x00 {
        return Err(CryptoError::InvalidProof(
            "invalid Ed25519 certificate signature BIT STRING".to_owned(),
        ));
    }
    let cert_sig = &sig_val[1..];

    // Parse TBSCertificate fields: [0] v3, serial, sigAlg, issuer, validity, subject, spki
    let (v_tag, v_val, _, next) = read_der_tlv(tbs_cursor)?;
    if v_tag != 0xa0 || v_val != [0x02, 0x01, 0x02] {
        return Err(CryptoError::InvalidProof(
            "certificate must be X.509v3".to_owned(),
        ));
    }
    tbs_cursor = next;

    let (ser_tag, _, _, next) = read_der_tlv(tbs_cursor)?;
    if ser_tag != 0x02 {
        return Err(CryptoError::InvalidProof("missing serialNumber".to_owned()));
    }
    tbs_cursor = next;

    let (_, _, tbs_alg_full, next) = read_der_tlv(tbs_cursor)?;
    if tbs_alg_full != ED25519_ALG_ID {
        return Err(CryptoError::InvalidProof(
            "TBS signature algorithm is not Ed25519".to_owned(),
        ));
    }
    tbs_cursor = next;

    for expected_field in ["issuer", "validity", "subject"] {
        let (tag, _, _, next) = read_der_tlv(tbs_cursor)?;
        if tag != 0x30 {
            return Err(CryptoError::InvalidProof(format!(
                "invalid {expected_field} SEQUENCE"
            )));
        }
        tbs_cursor = next;
    }

    let (spki_tag, spki_body, _, _after_spki) = read_der_tlv(tbs_cursor)?;
    if spki_tag != 0x30 {
        return Err(CryptoError::InvalidProof("missing SPKI".to_owned()));
    }
    let (_, _, spki_alg_full, spki_rest) = read_der_tlv(spki_body)?;
    if spki_alg_full != ED25519_ALG_ID {
        return Err(CryptoError::InvalidProof(
            "SPKI algorithm is not Ed25519".to_owned(),
        ));
    }
    let (pk_tag, pk_bits, _, pk_rest) = read_der_tlv(spki_rest)?;
    if pk_tag != 0x03 || !pk_rest.is_empty() || pk_bits.len() != 33 || pk_bits[0] != 0x00 {
        return Err(CryptoError::InvalidProof(
            "invalid Ed25519 SPKI BIT STRING".to_owned(),
        ));
    }
    let mut tls_pub = [0u8; 32];
    tls_pub.copy_from_slice(&pk_bits[1..]);

    UnparsedPublicKey::new(&ED25519, &tls_pub)
        .verify(tbs_full, cert_sig)
        .map_err(|_| {
            CryptoError::InvalidProof(
                "self-signed Ed25519 certificate signature invalid".to_owned(),
            )
        })?;

    Ok(tls_pub)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn deterministic_cert_roundtrips_and_rejects_tampering() {
        let seed = [0x33u8; 32];
        let (cert1, pub1) = build_self_signed_ed25519_cert(&seed).expect("cert1");
        let (cert2, pub2) = build_self_signed_ed25519_cert(&seed).expect("cert2");
        assert_eq!(cert1.as_ref(), cert2.as_ref());
        assert_eq!(pub1, pub2);

        let extracted = extract_and_verify_ed25519_cert(cert1.as_ref()).expect("verify");
        assert_eq!(extracted, pub1);

        let mut corrupted = cert1.as_ref().to_vec();
        let last = corrupted.len() - 5;
        corrupted[last] ^= 0xff;
        assert!(extract_and_verify_ed25519_cert(&corrupted).is_err());
    }
}

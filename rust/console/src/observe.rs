//! Operator-side adapter. A signature authenticates an operator's observation
//! of a Sentinel response. It does not certify consensus or node ownership.
use anyhow::{anyhow, bail, ensure, Context, Result};
use ed25519_dalek::{Signature, Signer, SigningKey, VerifyingKey};
use rand_core::OsRng;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    fs::{File, OpenOptions},
    io::{Read, Write},
    os::unix::fs::{OpenOptionsExt, PermissionsExt},
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use url::Url;
use weil_wallet::{
    contract::ContractId,
    transaction::{TransactionResult, TransactionStatus},
    WeilClient,
};

const POLICY: &str = "payments.acme & release.treasury & !hold.compliance";
const DOMAIN: &[u8] = b"writ-console/receipt-observation/v1\0";
const FLAGS: [&str; 6] = [
    "--sentinel",
    "--contract",
    "--case",
    "--name",
    "--key",
    "--wallet",
];

#[derive(Deserialize, Serialize, Debug, PartialEq)]
#[serde(deny_unknown_fields)]
struct Receipt {
    case_id: String,
    invoice_id: String,
    cents: u64,
    currency: String,
    caller: String,
    origin: String,
    txn_id: String,
    block_height: u64,
    policy: String,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Body {
    name: String,
    sentinel: String,
    contract: String,
    case_id: String,
    receipt: Receipt,
    observed_at_ms: u64,
    mode: String,
}

pub(super) fn now_ms() -> Result<u64> {
    Ok(SystemTime::now()
        .duration_since(UNIX_EPOCH)?
        .as_millis()
        .try_into()?)
}

pub(super) fn check_args(
    name: &str,
    sentinel: &str,
    contract: &str,
    id: &str,
) -> Result<ContractId> {
    ensure!(
        !name.is_empty()
            && name.len() <= 100
            && name.trim() == name
            && !name.chars().any(char::is_control),
        "Invalid operator name"
    );
    ensure!(
        (1..=64).contains(&id.len())
            && id
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || c == b'-' || c == b'_'),
        "Invalid case ID"
    );
    let url = Url::parse(sentinel).map_err(|_| anyhow!("Invalid Sentinel origin"))?;
    ensure!(
        url.scheme() == "https"
            && url.host_str().is_some_and(|host| !host.ends_with('.'))
            && url.username().is_empty()
            && url.password().is_none()
            && url.query().is_none()
            && url.fragment().is_none()
            && url.path() == "/"
            && sentinel.trim_end_matches('/') == url.origin().ascii_serialization(),
        "Use a canonical HTTPS Sentinel origin without credentials, query or path"
    );
    ensure!(contract.len() == 58, "Invalid applet ID");
    contract.parse().map_err(|_| anyhow!("Invalid applet ID"))
}

pub fn validate_receipt(val: &Value, id: &str) -> Result<()> {
    check_receipt(
        &serde_json::from_value(val.clone()).context("Missing or invalid receipt")?,
        id,
    )
}

fn check_receipt(r: &Receipt, id: &str) -> Result<()> {
    ensure!(
        r.case_id == id
            && r.invoice_id == "INV-123"
            && r.cents == 4_825_000
            && r.currency == "USD"
            && r.policy == POLICY,
        "Receipt does not match the synthetic invoice and policy"
    );
    ensure!(
        r.caller == r.origin && !r.caller.trim().is_empty() && !r.txn_id.trim().is_empty(),
        "Missing transaction ID or invalid direct caller"
    );
    Ok(())
}

fn decode(result: TransactionResult, id: &str) -> Result<Receipt> {
    ensure!(
        result.status == TransactionStatus::Finalized,
        "Sentinel did not report Finalized"
    );
    ensure!(result.txn_result.len() <= 32_768, "Oversized response");
    let mut payload: Value = serde_json::from_str(&result.txn_result)?;
    // The platform returns an Ok envelope; the payload may itself be
    // JSON-encoded. release() also has an application-level Result.
    ensure!(
        payload.get("Ok").is_some(),
        "Missing successful transaction envelope"
    );
    for _ in 0..4 {
        match payload {
            Value::String(s) => payload = serde_json::from_str(&s)?,
            Value::Object(mut map) if map.len() == 1 && map.contains_key("Ok") => {
                payload = map.remove("Ok").unwrap();
            }
            Value::Null => bail!("No recorded release for this case"),
            _ => break,
        }
    }
    let receipt =
        serde_json::from_value(payload).context("Invalid or unsuccessful applet response")?;
    check_receipt(&receipt, id)?;
    Ok(receipt)
}

async fn execute(
    client: &WeilClient,
    contract: &ContractId,
    method: &str,
    id: &str,
) -> Result<Receipt> {
    let args = json!({"case_id": id}).to_string();
    let result = tokio::time::timeout(
        Duration::from_secs(65),
        client.execute(
            contract.clone(),
            method.to_string(),
            args,
            Some(false),
            Some(false),
        ),
    )
    .await
    .context("Sentinel timeout")?
    .map_err(|_| anyhow!("Sentinel request failed for {method}"))?;
    decode(result, id)
}

fn keygen(path: &str) -> Result<String> {
    let key = SigningKey::generate(&mut OsRng);
    let mut file = OpenOptions::new()
        .create_new(true)
        .write(true)
        .mode(0o600)
        .open(path)
        .context("Unable to create new operator key. Existing keys are never replaced")?;
    file.write_all(&key.to_bytes())?;
    file.sync_all()?;
    Ok(hex::encode(key.verifying_key().to_bytes()))
}

fn read_key(path: &str) -> Result<SigningKey> {
    let mut file = File::open(path).context("Open operator key")?;
    let meta = file.metadata()?;
    ensure!(
        meta.is_file() && meta.len() == 32 && meta.permissions().mode() & 0o077 == 0,
        "Expected a private 32-byte key file created by keygen (mode 0600)"
    );
    let mut bytes = [0; 32];
    file.read_exact(&mut bytes)?;
    Ok(SigningKey::from_bytes(&bytes))
}

fn message(body: &Body) -> Result<Vec<u8>> {
    let mut bytes = DOMAIN.to_vec();
    serde_json::to_writer(&mut bytes, body)?;
    Ok(bytes)
}

fn sign(key: &SigningKey, body: &Body) -> Result<Value> {
    let sig = key.sign(&message(body)?);
    Ok(json!({"body":body, "signature":hex::encode(sig.to_bytes()),
        "public_key":hex::encode(key.verifying_key().to_bytes())}))
}

#[cfg(test)]
pub(super) fn sign_fixture(key: &SigningKey, body: Value) -> Value {
    sign(key, &serde_json::from_value(body).unwrap()).unwrap()
}

/// Caller pins the operator identity independently of this envelope.
pub fn verify(record: &Value, pinned: &str) -> Result<Value> {
    ensure!(
        record.as_object().is_some_and(|obj| obj.len() == 3),
        "Malformed operator envelope"
    );
    let pin: [u8; 32] = hex::decode(pinned)?
        .try_into()
        .map_err(|_| anyhow!("Invalid public key"))?;
    let public = VerifyingKey::from_bytes(&pin)?;
    ensure!(
        record["public_key"] == hex::encode(pin),
        "Observation key does not match operator pin"
    );
    let sig = record["signature"].as_str().context("Missing signature")?;
    let signature = Signature::from_slice(&hex::decode(sig)?)?;
    let body: Body = serde_json::from_value(record["body"].clone())?;
    public
        .verify_strict(&message(&body)?, &signature)
        .context("Invalid operator signature")?;
    check_args(&body.name, &body.sentinel, &body.contract, &body.case_id)?;
    ensure!(
        matches!(body.mode.as_str(), "observe" | "submit"),
        "Invalid observation mode"
    );
    ensure!(
        body.observed_at_ms > 0 && body.observed_at_ms <= now_ms()? + 60_000,
        "Invalid observation time"
    );
    check_receipt(&body.receipt, &body.case_id)?;
    Ok(serde_json::to_value(body)?)
}

fn options(args: &[String]) -> Result<HashMap<&str, &str>> {
    ensure!(
        args.len() == 2 * FLAGS.len(),
        "Required flags: {}",
        FLAGS.join(", ")
    );
    let mut opts = HashMap::new();
    for pair in args.as_chunks::<2>().0 {
        let (k, v) = (pair[0].as_str(), pair[1].as_str());
        ensure!(
            FLAGS.contains(&k)
                && !v.is_empty()
                && !v.starts_with("--")
                && opts.insert(k, v).is_none(),
            "Invalid or duplicate flag"
        );
    }
    Ok(opts)
}

/// No network calls from key generation or verification. The applet query
/// uses WADK's signed transaction transport even though receipt() is a view.
pub async fn cli(args: &[String]) -> Result<()> {
    let mode = args
        .first()
        .context("Specify keygen, observe or submit")?
        .as_str();
    if mode == "keygen" {
        ensure!(args.len() == 2, "Usage: writ-console keygen PATH");
        println!("{}", keygen(&args[1])?);
        return Ok(());
    }
    ensure!(
        matches!(mode, "observe" | "submit"),
        "Expected observe or submit"
    );
    let opts = options(&args[1..])?;
    let (name, origin, id) = (opts["--name"], opts["--sentinel"], opts["--case"]);
    let contract = check_args(name, origin, opts["--contract"], id)?;
    let key = read_key(opts["--key"])?;
    let client = WeilClient::from_wallet_file(opts["--wallet"], Some(1))
        .map_err(|_| anyhow!("Cannot initialize WeilClient with the supplied local wallet"))?
        .with_sentinel_host(origin);
    let release = if mode == "submit" {
        let receipt = execute(&client, &contract, "release", id).await.context(
            "Release not confirmed. Observe this case before considering another submission",
        )?;
        ensure!(
            receipt.caller == client.current_address(),
            "Unexpected release caller"
        );
        Some(receipt)
    } else {
        None
    };
    let receipt = execute(&client, &contract, "receipt", id)
        .await
        .context("Readback failed. Retry observe only")?;
    ensure!(
        release.as_ref().is_none_or(|r| r == &receipt),
        "Release and readback disagree"
    );
    let body = Body {
        name: name.to_owned(),
        sentinel: origin.trim_end_matches('/').to_owned(),
        contract: contract.to_string(),
        case_id: id.to_owned(),
        receipt,
        observed_at_ms: now_ms()?,
        mode: mode.to_owned(),
    };
    let record = sign(&key, &body)?;
    verify(&record, &hex::encode(key.verifying_key().to_bytes()))?;
    println!("{record}");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    fn sample() -> Body {
        Body {
            name: "Finance".into(),
            sentinel: "https://finance.example".into(),
            case_id: "sample-1".into(),
            contract: "a".repeat(58),
            mode: "observe".into(),
            observed_at_ms: now_ms().unwrap(),
            receipt: Receipt {
                case_id: "sample-1".into(),
                invoice_id: "INV-123".into(),
                cents: 4_825_000,
                currency: "USD".into(),
                caller: "tester".into(),
                origin: "tester".into(),
                txn_id: "txn1".into(),
                block_height: 82,
                policy: POLICY.into(),
            },
        }
    }

    #[test]
    fn signing_with_a_pinned_key_and_strict_receipt_fields() {
        let signer = SigningKey::generate(&mut OsRng);
        let pin = hex::encode(signer.verifying_key().to_bytes());
        let mut b = sample();
        let mut envelope = sign(&signer, &b).unwrap();
        assert_eq!(verify(&envelope, &pin).unwrap(), envelope["body"]);
        assert!(verify(&envelope, &"ab".repeat(32)).is_err());
        envelope["body"]["name"] = json!("Other");
        assert!(verify(&envelope, &pin).is_err());
        b.receipt.cents += 1;
        assert!(verify(&sign(&signer, &b).unwrap(), &pin).is_err());
    }

    #[test]
    fn recorded_sentinel_response_matches_the_rust_client_decoder() {
        let example: Value =
            serde_json::from_str(include_str!("../evidence/recovery.json")).unwrap();
        let receipt = &example["receipt"];
        let query = &example["proof"]["query"];
        let result = TransactionResult {
            status: TransactionStatus::Finalized,
            txn_result: query["txn_result"].as_str().unwrap().to_owned(),
            ..Default::default()
        };
        assert_eq!(
            serde_json::to_value(decode(result, example["case_id"].as_str().unwrap()).unwrap())
                .unwrap(),
            *receipt
        );
    }

    #[test]
    fn transaction_envelopes() {
        let b = sample();
        let mut result = TransactionResult {
            status: TransactionStatus::Finalized,
            txn_result: json!({"Ok":json!({"Ok":b.receipt}).to_string()}).to_string(),
            ..Default::default()
        };
        assert_eq!(decode(result.clone(), &b.case_id).unwrap(), b.receipt);
        result.txn_result = json!({"Ok":b.receipt}).to_string();
        assert!(decode(result.clone(), "unrelated").is_err());
        result.status = TransactionStatus::Confirmed;
        assert!(decode(result.clone(), &b.case_id).is_err());
        result.status = TransactionStatus::Finalized;
        for value in [
            json!({"Err":"denied"}),
            json!({"Ok":"null"}),
            json!({"Ok":null}),
            json!({"Ok":{"Err":"denied"}}),
        ] {
            result.txn_result = value.to_string();
            assert!(decode(result.clone(), &b.case_id).is_err());
        }
    }

    #[test]
    fn private_key_file_is_created_once() {
        let path = std::env::temp_dir().join(format!("writ-key-{}", uuid::Uuid::new_v4()));
        let name = path.to_str().unwrap();
        let public = keygen(name).unwrap();
        assert!(keygen(name).is_err());
        assert_eq!(
            public,
            hex::encode(read_key(name).unwrap().verifying_key().to_bytes())
        );
        assert_eq!(
            std::fs::metadata(&path).unwrap().permissions().mode() & 0o777,
            0o600
        );
        std::fs::remove_file(path).unwrap();
    }

    #[test]
    fn rejects_unsafe_endpoints_and_case_ids_before_wallet_load() {
        let b = sample();
        for url in [
            "http://host",
            "https://user:pass@host",
            "https://host/?x=1",
            "https://host/subpath",
            "https://host.",
            "https://HOST",
            "https://host:443",
        ] {
            assert!(check_args(&b.name, url, &b.contract, &b.case_id).is_err());
        }
        assert!(check_args(&b.name, &b.sentinel, &b.contract, "bad/case").is_err());
        assert!(check_args(&b.name, &b.sentinel, &b.contract, "valid-case_1").is_ok());
    }
}

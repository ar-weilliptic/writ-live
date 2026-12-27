//! Local evidence recovery exercise. The Wasm decides authorization. The files
//! test application-level retention on this machine, with no network or wallet.
use anyhow::{ensure, Context, Result};
use ed25519_dalek::{Signature, Signer, SigningKey, VerifyingKey};
use rand_core::OsRng;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs::{self, DirBuilder, OpenOptions},
    io::{ErrorKind, Write},
    os::unix::fs::{DirBuilderExt, OpenOptionsExt},
    path::Path,
    process::{Command, Stdio},
};
use uuid::Uuid;

const WASM: &str = "rust/applet/target/wasm32-unknown-unknown/release/writ_invoice.wasm";
const HOST: &str = "rust/applet/target/release/writ-host";
const DOMAIN: &[u8] = b"writ-console/local-recovery/v1\0";
const NAMES: [&str; 3] = ["Copy 1", "Copy 2", "Copy 3"];

pub fn digest() -> Result<String> {
    let bytes = fs::read(WASM).context("Build the writ-invoice Wasm before running the drill")?;
    Ok(hex::encode(Sha256::digest(bytes)))
}

fn execute(input: &Value) -> Result<Value> {
    let mut child = Command::new(HOST)
        .arg(WASM)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .context("Build the release writ-host binary before running the drill")?;
    let sent = serde_json::to_writer(child.stdin.take().context("Missing host input")?, input);
    let output = child.wait_with_output()?;
    sent?;
    ensure!(
        output.status.success(),
        "Wasm host failed to execute the applet"
    );
    let result: Value = serde_json::from_slice(&output.stdout)?;
    ensure!(result["mode"] == "local-wasm", "Unexpected host response");
    Ok(result)
}

// Each host process starts with empty collections. A successful release also
// triggers a duplicate attempt and a fresh receipt() read in that same process.
fn authorize(id: &str) -> Result<(Vec<Value>, Vec<Value>, Value)> {
    let scenarios = [
        (
            "Both grants active",
            true,
            false,
            false,
            "Released once. A second transaction for the same case was rejected.",
        ),
        (
            "Compliance hold",
            true,
            true,
            false,
            "Compliance placed a hold before execution.",
        ),
        (
            "Compliance offline",
            true,
            false,
            true,
            "The applet could not verify that the hold was absent.",
        ),
        (
            "Treasury revoked",
            false,
            false,
            false,
            "Treasury's release grant was absent at execution.",
        ),
    ];
    let mut tests = Vec::new();
    let mut traces = Vec::new();
    let mut receipt = Value::Null;
    for (name, treasury, hold, offline, reason) in scenarios {
        let mut grants = vec!["payments.acme"];
        if treasury {
            grants.push("release.treasury");
        }
        if hold {
            grants.push("hold.compliance");
        }
        let input = json!({
            "case_id":id, "caller":"demo-agent", "grants":grants,
            "offline":if offline { vec!["compliance"] } else { vec![] },
            "txn_id":format!("local-{id}"), "block_height":1
        });
        let output = execute(&input).with_context(|| format!("Unable to run {name}"))?;
        let checks = output["checks"]
            .as_array()
            .context("Missing SDK key checks")?;
        let attempted = |key: &str, expected: bool| {
            checks
                .iter()
                .any(|c| c["key"] == key && c["purpose"] == "Execution" && c["matched"] == expected)
        };
        ensure!(
            attempted("payments_demo-agent", true) && attempted("release_demo-agent", treasury),
            "Missing payment or treasury check for {name}"
        );
        if offline {
            ensure!(
                output["logs"]
                    .as_array()
                    .is_some_and(|logs| logs.iter().any(|v| v
                        .as_str()
                        .is_some_and(|s| s.contains("identity::compliance")))),
                "Missing compliance lookup error"
            );
        } else if treasury {
            ensure!(
                attempted("hold_demo-agent", hold),
                "Missing hold check for {name}"
            );
        }
        let allowed = output["allowed"]
            .as_bool()
            .context("Missing Wasm decision")?;
        ensure!(
            allowed == (treasury && !hold && !offline),
            "Unexpected decision for {name}"
        );
        if allowed {
            ensure!(
                output["replay_blocked"] == true && output["error"].is_null(),
                "Duplicate release was not blocked"
            );
            receipt = output["receipt"].clone();
            ensure!(
                receipt
                    == json!({
                        "case_id":id, "invoice_id":"INV-123", "cents":4_825_000,
                        "currency":"USD", "caller":input["caller"], "origin":input["caller"],
                        "txn_id":input["txn_id"], "block_height":input["block_height"],
                        "policy":"payments.acme & release.treasury & !hold.compliance"
                    }),
                "Unexpected receipt for {name}"
            );
        } else {
            ensure!(
                output["receipt"].is_null()
                    && output["replay_blocked"].is_null()
                    && output["error"] == "sender address not authorized",
                "Unexpected denial for {name}"
            );
        }
        tests.push(json!({"name":name, "allowed":allowed, "reason":reason,
            "checks":checks.len(), "replay_blocked":output["replay_blocked"],
            "receipt":output["receipt"]}));
        traces.push(json!({"name":name, "input":input, "output":output}));
    }
    ensure!(!receipt.is_null(), "No release to preserve");
    Ok((tests, traces, receipt))
}

fn message(body: &Value) -> Result<Vec<u8>> {
    let mut canonical = body.clone();
    canonical.sort_all_objects();
    let mut bytes = DOMAIN.to_vec();
    serde_json::to_writer(&mut bytes, &canonical)?;
    Ok(bytes)
}

fn sign(body: &Value) -> Result<(VerifyingKey, Value)> {
    let key = SigningKey::generate(&mut OsRng);
    let public = key.verifying_key();
    let signature = key.sign(&message(body)?);
    Ok((
        public,
        json!({"body":body, "public_key":hex::encode(public.as_bytes()),
         "signature":hex::encode(signature.to_bytes())}),
    ))
}

fn verify(record: &Value, pin: &VerifyingKey, expected: &Value) -> Result<()> {
    ensure!(
        record.as_object().is_some_and(|map| map.len() == 3)
            && record["public_key"] == hex::encode(pin.as_bytes()),
        "Wrong signing key"
    );
    let raw = record["signature"].as_str().context("Missing signature")?;
    let sig = Signature::from_slice(&hex::decode(raw)?)?;
    pin.verify_strict(&message(&record["body"])?, &sig)
        .context("Invalid receipt signature")?;
    ensure!(
        &record["body"] == expected,
        "Receipt differs from the original case"
    );
    Ok(())
}

fn create(path: &Path, bytes: &[u8]) -> Result<()> {
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(path)?;
    file.write_all(bytes)?;
    file.sync_all()?;
    Ok(())
}

fn recover(dir: &Path, hash: &str, receipt: &Value) -> Result<(Vec<Value>, Value)> {
    let paths = ["copy-1.json", "copy-2.json", "copy-3.json"].map(|p| dir.join(p));
    let expected = NAMES.map(|name| {
        json!({
            "mode":"local-wasm", "name":name, "digest":hash, "receipt":receipt
        })
    });
    let mut pins = Vec::new();
    for (body, path) in expected.iter().zip(&paths) {
        let (pin, record) = sign(body)?;
        ensure!(!pins.contains(&pin), "Duplicate signing key");
        create(path, &serde_json::to_vec(&record)?)?;
        verify(&serde_json::from_slice(&fs::read(path)?)?, &pin, body)?;
        pins.push(pin);
    }

    // Damage only files just created by this run. Never replace a previous run.
    fs::remove_file(&paths[0])?;
    let mut changed: Value = serde_json::from_slice(&fs::read(&paths[1])?)?;
    let cents = receipt["cents"].as_u64().context("Missing amount")?;
    changed["body"]["receipt"]["cents"] = json!(cents + 100_000);
    fs::write(&paths[1], serde_json::to_vec(&changed)?)?;

    let mut copies = Vec::new();
    let mut evidence = Vec::new();
    let mut survivor = None;
    for (i, path) in paths.iter().enumerate() {
        let (record, valid) = match fs::read(path) {
            Err(e) if e.kind() == ErrorKind::NotFound => (Value::Null, false),
            Err(e) => return Err(e.into()),
            Ok(bytes) => {
                let record: Value = serde_json::from_slice(&bytes)?;
                let valid = verify(&record, &pins[i], &expected[i]).is_ok();
                if valid {
                    survivor = Some((i, bytes));
                }
                (record, valid)
            }
        };
        let available = !record.is_null();
        let detail = if !available {
            "File deleted. This copy cannot establish the release."
        } else if !valid {
            "Amount changed to $49,250. The original signature failed verification."
        } else {
            "Signature and original case matched. Restored to a separate file."
        };
        copies
            .push(json!({"name":NAMES[i], "available":available, "valid":valid, "detail":detail}));
        evidence.push(
            json!({"name":NAMES[i], "pinned_key":hex::encode(pins[i].as_bytes()),
                             "record":record}),
        );
    }

    let (i, source) = survivor.context("No valid signed receipt survived")?;
    ensure!(
        i == 2
            && copies[0]["available"] == false
            && copies[1]["available"] == true
            && copies[1]["valid"] == false,
        "Unexpected recovery outcome"
    );
    let path = dir.join("recovered.json");
    create(&path, &source)?;
    let restored = fs::read(&path)?;
    ensure!(
        restored == source,
        "Restored bytes differ from the verified file"
    );
    let record = serde_json::from_slice(&restored)?;
    verify(&record, &pins[i], &expected[i])?;
    Ok((
        copies,
        json!({
            "algorithm":"Ed25519", "domain_hex":hex::encode(DOMAIN),
            "signed_bytes":"Domain bytes followed by compact UTF-8 JSON of body with recursively sorted keys.",
            "files":evidence, "source":NAMES[i], "restored":record,
            "restored_sha256":hex::encode(Sha256::digest(&restored))
        }),
    ))
}

pub fn run() -> Result<Value> {
    let id = Uuid::new_v4().to_string();
    let hash = digest()?;
    let (tests, traces, receipt) = authorize(&id)?;
    ensure!(digest()? == hash, "The Wasm changed during the drill");
    let root = Path::new(".runs/rust");
    fs::create_dir_all(root)?;
    let dir = root.join(&id);
    DirBuilder::new().mode(0o700).create(&dir)?;
    let (copies, proof) = recover(&dir, &hash, &receipt)?;
    let recovered = proof["restored"]["body"]["receipt"] == receipt;
    ensure!(recovered, "Restored receipt failed case verification");
    let mut result = json!({"id":id, "digest":hash, "tests":tests,
        "copies":copies, "recovered":recovered, "receipt":receipt});
    let mut report = result.clone();
    report["mode"] = json!("local-wasm");
    report["traces"] = json!(traces);
    report["proof"] = proof;
    report["comparison"] = json!({
        "single_copy_after_deletion":{"available":copies[0]["available"]},
        "self_run_sdk_with_signed_backups":{"recovered":recovered},
        "managed_service":{"tested":false,"recovered":null},
        "scope":"The self-run SDK applet and local backup process achieved this recovery. A service would need to demonstrate independent custody and recovery separately. All three temporary keys and files were on one machine."
    });
    result["report"] = report;
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_replaced_signer_altered_amount_and_different_case() {
        let body = json!({"receipt":{"case_id":"case-1","cents":4_825_000}});
        let (pin, mut signed) = sign(&body).unwrap();
        let (_, substituted) = sign(&body).unwrap();
        verify(&signed, &pin, &body).unwrap();
        assert!(verify(&substituted, &pin, &body).is_err());
        let other = json!({"receipt":{"case_id":"case-2","cents":4_825_000}});
        assert!(verify(&signed, &pin, &other).is_err());
        signed["body"]["receipt"]["cents"] = json!(1);
        assert!(verify(&signed, &pin, &body).is_err());
    }

    #[test]
    fn reads_backup_from_disk_and_leaves_original_damage_intact() {
        let dir = std::env::temp_dir().join(format!("writ-drill-{}", Uuid::new_v4()));
        DirBuilder::new().mode(0o700).create(&dir).unwrap();
        let receipt = json!({"case_id":"test","cents":4_825_000});
        let (copies, proof) = recover(&dir, "test", &receipt).unwrap();
        assert_eq!(copies[0]["available"], false);
        assert_eq!(copies[1]["valid"], false);
        assert_eq!(copies[2]["valid"], true);
        assert_eq!(proof["restored"]["body"]["receipt"], receipt);
        assert_eq!(
            proof["files"][1]["record"]["body"]["receipt"]["cents"],
            4_925_000
        );
        assert_eq!(
            fs::read(dir.join("copy-3.json")).unwrap(),
            fs::read(dir.join("recovered.json")).unwrap()
        );
        assert!(recover(&dir, "again", &receipt).is_err());
        fs::remove_dir_all(dir).unwrap();
    }
}

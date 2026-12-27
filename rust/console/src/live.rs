//! Fixed, local-only test network. User-provided endpoints and credentials
//! are never sent through the loopback web server.
use crate::{drill, observe};
use anyhow::{ensure, Context, Result};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{fs, time::Duration};
use tokio::process::Command;
use uuid::Uuid;

const PIN: &str = ".runs/rust/deployment.json";
const SAVED: &str = ".runs/rust/live.json";
static ACTIVE: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());

#[derive(Deserialize, PartialEq)]
#[serde(rename_all = "lowercase")]
pub enum Action {
    Release,
    Reread,
}

#[derive(Deserialize)]
struct Deployment {
    digest: String,
    contract: String,
    caller: String,
}

fn pin(hash: &str) -> Result<Deployment> {
    let p: Deployment =
        serde_json::from_slice(&fs::read(PIN).context("No local deployment configured")?)?;
    ensure!(
        hash.len() == 64
            && p.digest == hash
            && p.contract.len() == 58
            && p.contract
                .bytes()
                .all(|v| v.is_ascii_lowercase() || (b'2'..=b'7').contains(&v))
            && p.caller.len() == 72
            && p.caller.bytes().all(|v| v.is_ascii_hexdigit()),
        "The local deployment pin does not match the applet"
    );
    Ok(p)
}
pub fn configured(hash: &str) -> bool {
    pin(hash).is_ok()
}

fn decode(tx: &Value, p: &Deployment, case: &str, kind: &str) -> Result<Value> {
    ensure!(tx["status"]=="Finalized" && tx["method_kind"]==kind,"The chain did not finalize this action. Check the local grants and inspect the transaction before retrying.");
    let mut val: Value = serde_json::from_str(
        tx["txn_result"]
            .as_str()
            .context("Missing transaction result")?,
    )?;
    ensure!(val.get("Ok").is_some(), "The applet rejected this action");
    for _ in 0..4 {
        if let Some(s) = val.as_str() {
            val = serde_json::from_str(s)?;
        } else if let Some(v) = val.get("Ok") {
            val = v.clone();
        } else {
            break;
        }
    }
    observe::validate_receipt(&val, case)?;
    ensure!(
        val["caller"] == p.caller && val["block_height"].as_u64().is_some_and(|v| v > 0),
        "Unexpected test wallet or block height"
    );
    if kind == "Mutate" {
        ensure!(
            tx["txn_ticket"] == val["txn_id"],
            "Release ticket differs from the applet receipt"
        );
    }
    Ok(val)
}

pub async fn execute(action: Action) -> Result<Value> {
    let _active = ACTIVE
        .try_lock()
        .context("A local transaction is in progress")?;
    let pin = pin(&drill::digest()?)?;
    let mut saved: Value = Value::Null;
    let (method, case) = if action == Action::Release {
        ("release", format!("writ-{}", Uuid::new_v4().simple()))
    } else {
        saved = serde_json::from_slice(&fs::read(SAVED).context("No previous receipt to check")?)?;
        ensure!(
            saved["contract"] == pin.contract && saved["digest"] == pin.digest,
            "Receipt belongs to another deployment"
        );
        (
            "reread",
            saved["receipt"]["case_id"]
                .as_str()
                .context("Missing case ID")?
                .to_owned(),
        )
    };
    ensure!(
        case.len() <= 64
            && case.starts_with("writ-")
            && case.bytes().all(|v| v.is_ascii_alphanumeric() || v == b'-'),
        "Unexpected case ID"
    );
    let records = transact(&pin, method, &case).await?;
    ensure!(
        records.len() == if action == Action::Release { 2 } else { 1 },
        "Missing transaction or readback for {case}"
    );
    let readback = records.last().unwrap();
    let receipt = if action == Action::Release {
        decode(&records[0], &pin, &case, "Mutate")?
    } else {
        saved["receipt"].clone()
    };
    ensure!(
        decode(readback, &pin, &case, "Query")? == receipt,
        "Sentinel returned a different release for {case}"
    );
    let mut result = if action == Action::Release {
        json!({"contract":pin.contract,"digest":pin.digest,"receipt":receipt,"release":records[0],
           "source":"Local evaluation chain, writ namespace, single administrator"})
    } else {
        saved
    };
    result["query"] = readback.clone();
    result["checked_at_ms"] = json!(observe::now_ms()?);
    let path = format!(".runs/rust/{case}.json");
    fs::write(&path, serde_json::to_vec_pretty(&result)?)?;
    fs::copy(&path, format!("{SAVED}.tmp"))?;
    fs::rename(format!("{SAVED}.tmp"), SAVED)?;
    Ok(result)
}

async fn transact(pin: &Deployment, method: &str, case: &str) -> Result<Vec<Value>> {
    let mut cmd = Command::new("multipass");
    cmd.args([
        "exec",
        "weilliptic-poc",
        "--",
        "/home/ubuntu/writ-rs-lab/transact",
        method,
        &pin.contract,
        case,
    ])
    .kill_on_drop(true);
    let output = tokio::time::timeout(Duration::from_secs(108), cmd.output())
        .await
        .with_context(|| {
            format!("Timeout. Check case {case} through Sentinel before retrying.")
        })??;
    ensure!(
        output.status.success(),
        "Sentinel unavailable for {case}. Check the VM and deployed applet."
    );
    let records: Vec<Value> = String::from_utf8(output.stdout)?
        .lines()
        .map(serde_json::from_str)
        .collect::<Result<_, _>>()?;
    Ok(records)
}

/// After this scope ends the processor retains only a lookup ID and digest.
/// The public receipt must come back via a different wallet and gateway.
pub async fn recover() -> Result<Value> {
    use sha2::{Digest, Sha256};
    let _active = ACTIVE
        .try_lock()
        .context("A local transaction is in progress")?;
    let pin = pin(&drill::digest()?)?;
    let case = format!("writ-loss-{}", Uuid::new_v4().simple());
    let path = std::path::Path::new(".runs/rust").join(&case);
    fs::create_dir(&path)?;
    let temp = path.join("processor.json");
    let expected = {
        let response = transact(&pin, "release", &case).await?;
        ensure!(response.len() == 2, "Incomplete release");
        let receipt = decode(&response[0], &pin, &case, "Mutate")?;
        ensure!(
            receipt == decode(&response[1], &pin, &case, "Query")?,
            "Primary readback differs"
        );
        fs::write(&temp, serde_json::to_vec(&receipt)?)?;
        let hash = hex::encode(Sha256::digest(fs::read(&temp)?));
        fs::write(
            path.join("lookup.json"),
            serde_json::to_vec(&json!({"case_id":case,"contract":pin.contract,"hash":hash}))?,
        )?;
        fs::remove_file(&temp)?;
        ensure!(!temp.try_exists()?, "Local file still present");
        hash
    };
    let started = std::time::Instant::now();
    let response = transact(&pin, "audit", &case).await?;
    ensure!(response.len() == 2, "No audit wallet and readback");
    let auditor = response[0]["auditor"].as_str().context("Missing auditor")?;
    ensure!(
        auditor.len() == 72 && auditor != pin.caller,
        "Audit query requires a different wallet"
    );
    let receipt = decode(&response[1], &pin, &case, "Query")?;
    let bytes = serde_json::to_vec(&receipt)?;
    let actual = hex::encode(Sha256::digest(&bytes));
    ensure!(
        expected == actual,
        "Recovered receipt differs from the original"
    );
    fs::write(path.join("restored.json"), &bytes)?;
    ensure!(
        fs::read(path.join("restored.json"))? == bytes,
        "Could not restore the receipt"
    );
    let result = json!({
        "case_id":case,"contract":pin.contract,"receipt":receipt,
        "primary":"sentinel-us-west1-0-0","standby":"sentinel-us-west1-1-0","auditor":auditor,
        "deleted":true,"recovered":true,"elapsed_ms":started.elapsed().as_millis(),
        "read_ticket":response[1]["txn_ticket"],"proof":{"original_sha256":expected,"restored_sha256":actual,
        "query":response[1],"wasm_sha256":pin.digest,"vm":"weilliptic-poc","namespace":"writ",
        "scope":"One administrator. The primary remained online. The audit process used a second Sentinel and a separate wallet."}
    });
    fs::write(
        path.join("result.json"),
        serde_json::to_vec_pretty(&result)?,
    )?;
    fs::copy(path.join("result.json"), ".runs/rust/recovery.json")?;
    Ok(result)
}

fn evaluate_policy(records: &[Value], p: &Deployment) -> Result<Value> {
    let rules = [
        ("Both grants active", "Allowed"),
        ("Duplicate release", "Duplicate rejected"),
        ("Compliance hold", "Denied"),
        ("Treasury grant revoked", "Denied"),
        ("Grants restored", "Allowed"),
    ];
    ensure!(records.len() == rules.len(), "Missing policy test results");
    let mut tests = vec![];
    let mut first = Value::Null;
    for ((name, expected), pair) in rules.iter().zip(records) {
        let tx = &pair["release"];
        let query = &pair["query"];
        ensure!(
            tx["method_kind"] == "Mutate"
                && query["method_kind"] == "Query"
                && query["status"] == "Finalized",
            "Invalid transaction pair"
        );
        let result: Value =
            serde_json::from_str(tx["txn_result"].as_str().context("Missing transaction")?)?;
        let read: Value =
            serde_json::from_str(query["txn_result"].as_str().context("Missing query")?)?;
        let allowed = tx["status"] == "Finalized";
        let error = &result["Err"]["FunctionReturnedWithError"]["err_msg"];
        let valid = match *expected {
            "Allowed" => {
                let receipt: Value =
                    serde_json::from_str(read["Ok"].as_str().context("Missing recorded release")?)?;
                let case = receipt["case_id"].as_str().context("Missing case")?;
                let released = decode(tx, p, case, "Mutate")?;
                if first.is_null() {
                    first = receipt.clone();
                }
                allowed && receipt == released
            }
            "Duplicate rejected" => {
                let case = first["case_id"].as_str().context("No initial release")?;
                tx["status"] == "Failed"
                    && error == "case already released"
                    && decode(query, p, case, "Query")? == first
            }
            _ => {
                tx["status"] == "Failed"
                    && error == "sender address not authorized"
                    && read["Ok"] == "null"
            }
        };
        ensure!(valid, "Unexpected result for {name}");
        tests.push(
            json!({"name":name,"expected":expected,"allowed":allowed,"release":tx,"query":query}),
        );
    }
    Ok(
        json!({"tests":tests,"digest":p.digest,"contract":p.contract,"checked_at_ms":observe::now_ms()?,
      "scope":"Disposable single-administrator WeilChain. Test labels and key changes are recorded by the harness."}),
    )
}

pub async fn policy() -> Result<Value> {
    let _active = ACTIVE
        .try_lock()
        .context("A local transaction is in progress")?;
    let p = pin(&drill::digest()?)?;
    let mut cmd = Command::new("multipass");
    cmd.args([
        "exec",
        "weilliptic-poc",
        "--",
        "/home/ubuntu/writ-rs-lab/policy-test",
        "--json",
        &p.contract,
    ]);
    let output = tokio::time::timeout(Duration::from_secs(168), cmd.output())
        .await
        .context(
            "Policy tests timed out. Check the test agent's grants before another release.",
        )??;
    ensure!(
        output.status.success(),
        "The chain did not confirm all test cases. Check the agent grants before retrying."
    );
    let records: Vec<Value> = String::from_utf8(output.stdout)?
        .lines()
        .map(serde_json::from_str)
        .collect::<Result<_, _>>()?;
    let report = evaluate_policy(&records, &p)?;
    fs::write(
        ".runs/rust/policy.json",
        serde_json::to_vec_pretty(&report)?,
    )?;
    Ok(report)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn saved_local_chain_results_require_matching_readback_and_rejection_reasons() {
        let evidence: Value =
            serde_json::from_str(include_str!("../evidence/policy.json")).unwrap();
        let proof: Value = serde_json::from_str(include_str!("../evidence/recovery.json")).unwrap();
        let pin = Deployment {
            contract: evidence["contract"].as_str().unwrap().into(),
            digest: evidence["digest"].as_str().unwrap().into(),
            caller: proof["receipt"]["caller"].as_str().unwrap().into(),
        };
        let mut records = evidence["tests"].as_array().unwrap().clone();
        assert_eq!(
            evaluate_policy(&records, &pin).unwrap()["tests"],
            evidence["tests"]
        );
        assert!(evaluate_policy(&records[..4], &pin).is_err());
        records[1]["query"] = records[4]["query"].clone();
        assert!(evaluate_policy(&records, &pin).is_err());
        records[1] = evidence["tests"][1].clone();
        records[2]["release"]["txn_result"] = json!("{\"Err\":\"service unavailable\"}");
        assert!(evaluate_policy(&records, &pin).is_err());
    }

    #[test]
    fn recorded_audit_read_matches_the_issued_receipt() {
        use sha2::{Digest, Sha256};
        let run: Value = serde_json::from_str(include_str!("../evidence/recovery.json")).unwrap();
        let receipt = &run["receipt"];
        let pin = Deployment {
            contract: run["contract"].as_str().unwrap().into(),
            digest: run["proof"]["wasm_sha256"].as_str().unwrap().into(),
            caller: receipt["caller"].as_str().unwrap().into(),
        };
        assert_ne!(run["auditor"], pin.caller);
        assert_ne!(run["primary"], run["standby"]);
        assert_eq!(
            decode(
                &run["proof"]["query"],
                &pin,
                run["case_id"].as_str().unwrap(),
                "Query"
            )
            .unwrap(),
            *receipt
        );
        let hash = hex::encode(Sha256::digest(serde_json::to_vec(receipt).unwrap()));
        assert_eq!(hash, run["proof"]["original_sha256"]);
        assert_eq!(hash, run["proof"]["restored_sha256"]);
    }
}

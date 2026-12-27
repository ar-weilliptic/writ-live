//! Trust pins are read locally, never enrolled from submitted evidence.
//! Agreement proves matching signed observations, not consensus or independent ownership.
use crate::observe;
use anyhow::{anyhow, ensure, Context, Result};
use ed25519_dalek::VerifyingKey;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{collections::HashSet, fs, io::ErrorKind, path::Path};

const FRESH_MS: u64 = 10 * 60 * 1000;

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Operator {
    name: String,
    public_key: String,
    sentinel: String,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Roster {
    contract: String,
    case_id: String,
    operators: Vec<Operator>,
}

impl Roster {
    fn validate(mut self) -> Result<Self> {
        ensure!(self.operators.len() >= 2, "Pin at least two operators");
        let mut names = HashSet::new();
        let mut keys = HashSet::new();
        let mut origins = HashSet::new();
        for op in &mut self.operators {
            observe::check_args(&op.name, &op.sentinel, &self.contract, &self.case_id)?;
            op.sentinel = op.sentinel.trim_end_matches('/').to_owned();
            ensure!(
                names.insert(op.name.to_lowercase()),
                "Duplicate operator name"
            );
            ensure!(
                origins.insert(op.sentinel.clone()),
                "Duplicate Sentinel origin"
            );
            let pin: [u8; 32] = hex::decode(&op.public_key)?
                .try_into()
                .map_err(|_| anyhow!("Expected a 32-byte operator public key"))?;
            let vk = VerifyingKey::from_bytes(&pin)?;
            ensure!(!vk.is_weak(), "Invalid operator public key");
            ensure!(keys.insert(pin), "Duplicate operator public key");
            op.public_key = hex::encode(pin);
        }
        Ok(self)
    }
}

pub fn load(path: &Path) -> Result<Value> {
    match fs::read(path) {
        Ok(data) => {
            // Decode to typed fields first so duplicate JSON field names are rejected.
            let roster: Roster =
                serde_json::from_slice(&data).context("Invalid operator roster")?;
            Ok(serde_json::to_value(roster.validate()?)?)
        }
        Err(err) if err.kind() == ErrorKind::NotFound => {
            Ok(json!({"contract":"","case_id":"","operators":[]}))
        }
        Err(err) => Err(err).context("Read operator roster"),
    }
}

fn validate_report(record: &Value, roster: &Roster, op: &Operator, now: u64) -> Result<Value> {
    let body = observe::verify(record, &op.public_key)?;
    ensure!(
        body["name"] == op.name && body["sentinel"] == op.sentinel,
        "Operator name or Sentinel differs from the local pin"
    );
    ensure!(
        body["contract"] == roster.contract && body["case_id"] == roster.case_id,
        "Unexpected applet or case"
    );
    let observed = body["observed_at_ms"]
        .as_u64()
        .context("Missing timestamp")?;
    ensure!(observed <= now, "Observation is in the future");
    ensure!(
        now - observed <= FRESH_MS,
        "Observation is older than ten minutes"
    );
    Ok(body["receipt"].clone())
}

pub fn verify(roster: &Value, records: &[Value]) -> Value {
    let pins: Result<Roster> = serde_json::from_value::<Roster>(roster.clone())
        .map_err(anyhow::Error::from)
        .and_then(Roster::validate);
    let (Ok(pins), Ok(now)) = (pins, observe::now_ms()) else {
        return json!({"matched":false,"results":[],"count":0,"required":2,
            "message":"Verification requires at least two distinct local operator pins and a valid clock.",
            "receipt":null});
    };
    let required = pins.operators.len();
    let mut results = Vec::new();
    let mut seen = HashSet::new();
    let mut receipts = Vec::new();
    for op in &pins.operators {
        let mut matches = records
            .iter()
            .enumerate()
            .filter(|(_, record)| record["body"]["name"] == op.name);
        let result = match matches.next() {
            None => Err(anyhow!("Missing observation")),
            Some((index, record)) => {
                seen.insert(index);
                if let Some((other, _)) = matches.next() {
                    seen.insert(other);
                    seen.extend(matches.map(|(i, _)| i));
                    Err(anyhow!("Duplicate observations from one operator"))
                } else {
                    validate_report(record, &pins, op, now)
                }
            }
        };
        match result {
            Ok(receipt) => {
                receipts.push(receipt);
                results.push(
                    json!({"name":op.name,"valid":true,"reason":"Verified signed observation"}),
                );
            }
            Err(err) => {
                results.push(json!({"name":op.name,"valid":false,"reason":err.to_string()}))
            }
        }
    }
    let foreign = seen.len() != records.len();
    if foreign {
        results.push(json!({"name":"Unrecognized report","valid":false,
            "reason":"At least one observation is malformed or outside the pinned roster"}));
    }
    let conflict = receipts.windows(2).any(|pair| pair[0] != pair[1]);
    if conflict {
        for row in &mut results {
            if row["valid"] == true {
                row["valid"] = json!(false);
                row["reason"] = json!("Valid signature, conflicting payment receipt");
            }
        }
    }
    let count = if conflict { 0 } else { receipts.len() };
    let matched = !foreign && count == required && records.len() == required;
    let message = if matched {
        "All pinned operators signed the same receipt within ten minutes. Operator independence must be confirmed separately."
    } else if conflict {
        "Signed payment receipts disagree. No receipt accepted."
    } else if foreign {
        "Unrecognized report. Supply exactly one observation for each pinned operator."
    } else {
        "A fresh, valid observation is required from every pinned operator."
    };
    let receipt = if matched { receipts.pop() } else { None };
    json!({"matched":matched,"results":results,"count":count,"required":required,
        "message":message,"receipt":receipt})
}

#[cfg(test)]
mod tests {
    use super::*;
    use ed25519_dalek::SigningKey;

    fn key(i: usize) -> SigningKey {
        SigningKey::from_bytes(&[i as u8 + 1; 32])
    }
    fn pins() -> Value {
        let operators: Vec<Value> = ["Vendor", "Treasury"]
            .iter()
            .enumerate()
            .map(|(i, name)| {
                json!({
                    "name":name,"sentinel":format!("https://{}.example",name.to_lowercase()),
                    "public_key":hex::encode(key(i).verifying_key().to_bytes())
                })
            })
            .collect();
        json!({"contract":"a".repeat(58),"case_id":"case-3","operators":operators})
    }
    fn report(i: usize) -> Value {
        let p = pins();
        let op = &p["operators"][i];
        observe::sign_fixture(
            &key(i),
            json!({
                "name":op["name"],"sentinel":op["sentinel"],"contract":p["contract"],"case_id":"case-3",
                "observed_at_ms":observe::now_ms().unwrap(),"mode":"observe",
                "receipt":{"caller":"agent","origin":"agent","case_id":"case-3","invoice_id":"INV-123",
                    "cents":4825000,"currency":"USD","txn_id":"tx-45","block_height":21,
                    "policy":"payments.acme & release.treasury & !hold.compliance"}
            }),
        )
    }
    fn reject(p: &Value, records: &[Value]) {
        let outcome = verify(p, records);
        assert_eq!(outcome["matched"], false, "{outcome}");
        assert!(outcome["receipt"].is_null());
    }

    #[test]
    fn pins_load_and_honor_only_the_configured_operators() {
        let file = std::env::temp_dir().join(format!("writ-roster-{}", uuid::Uuid::new_v4()));
        let empty = load(&file).unwrap();
        let reports = [report(1), report(0)];
        reject(&empty, &reports);
        let source = pins();
        fs::write(&file, source.to_string()).unwrap();
        let p = load(&file).unwrap();
        let result = verify(&p, &reports);
        assert_eq!(result["matched"], true, "{result}");
        assert_eq!(result["count"], 2);
        assert_eq!(result["receipt"], reports[0]["body"]["receipt"]);
        for (field, alias) in [
            ("name", json!("VENDOR")),
            ("sentinel", json!("https://vendor.example/")),
            (
                "public_key",
                json!(hex::encode_upper(key(0).verifying_key().to_bytes())),
            ),
        ] {
            let mut duplicate = source.clone();
            duplicate["operators"][1][field] = alias;
            fs::write(&file, duplicate.to_string()).unwrap();
            assert!(load(&file).is_err());
        }
        fs::write(&file, b"{}").unwrap();
        assert!(load(&file).is_err());
        fs::remove_file(file).unwrap();
    }

    #[test]
    fn missing_duplicate_bad_or_extra_reports_fail_closed() {
        let p = pins();
        reject(&p, &[report(0)]);
        reject(&p, &[report(0), report(0), report(1)]);
        reject(&p, &[report(0), report(1), json!({})]);
        let mut bad = report(1);
        bad["body"]["receipt"]["txn_id"] = json!("other");
        reject(&p, &[report(0), bad]);
        let wrong_key = observe::sign_fixture(&key(1), report(0)["body"].clone());
        reject(&p, &[wrong_key, report(1)]);
    }

    #[test]
    fn valid_signatures_are_insufficient_without_fresh_matching_facts() {
        let p = pins();
        let now = observe::now_ms().unwrap();
        for (path, change) in [
            ("/sentinel", json!("https://other.example")),
            ("/contract", json!(format!("b{}", "a".repeat(57)))),
            ("/observed_at_ms", json!(now - FRESH_MS - 1)),
            ("/observed_at_ms", json!(now + 30_000)),
            ("/receipt/block_height", json!(22)),
            ("/receipt/txn_id", json!("disputed")),
        ] {
            let mut body = report(1)["body"].clone();
            *body.pointer_mut(path).unwrap() = change;
            reject(&p, &[report(0), observe::sign_fixture(&key(1), body)]);
        }
        let mut other = p.clone();
        other["case_id"] = json!("another");
        reject(&other, &[report(0), report(1)]);
    }
}

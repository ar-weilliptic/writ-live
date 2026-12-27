//! Synthetic invoice release. This applet only records an authorized action.
//! Each case ID represents a separate copy of the same test invoice.
use serde::{Deserialize, Serialize};
use weil_macros::{constructor, mutate, query, secured_user, smart_contract, WeilType};
use weil_rs::{
    collections::{map::WeilMap, WeilId},
    runtime::Runtime,
};

#[derive(Clone, Debug, Serialize, Deserialize, WeilType)]
pub struct Receipt {
    pub case_id: String,
    pub invoice_id: String,
    pub cents: u64,
    pub currency: String,
    pub caller: String,
    pub origin: String,
    pub txn_id: String,
    pub block_height: u64,
    pub policy: String,
}

#[derive(Serialize, Deserialize, WeilType)]
pub struct WritInvoice {
    receipts: WeilMap<String, Receipt>,
}

fn valid_case(id: &str) -> bool {
    (1..=64).contains(&id.len())
        && id
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || c == b'-' || c == b'_')
}

#[smart_contract]
impl WritInvoice {
    #[constructor]
    pub fn new() -> Result<Self, String> {
        Ok(Self {
            receipts: WeilMap::new(WeilId(0)),
        })
    }

    /// The WADK macro checks the transaction origin. Require a direct call so
    /// this demo never attributes a delegated action to an unverified caller.
    #[mutate]
    #[secured_user("payments.acme" & "release.treasury" & !"hold.compliance")]
    pub fn release(&mut self, case_id: String) -> Result<Receipt, String> {
        let caller = Runtime::sender();
        let origin = Runtime::origin();
        if caller.is_empty() || caller != origin {
            return Err("direct wallet call required".to_string());
        }
        if !valid_case(&case_id) {
            return Err("invalid case ID".to_string());
        }
        if self.receipts.get(&case_id).is_some() {
            return Err("case already released".to_string());
        }
        let result = Receipt {
            case_id: case_id.clone(),
            invoice_id: "INV-123".to_string(),
            cents: 4_825_000,
            currency: "USD".to_string(),
            caller,
            origin,
            txn_id: Runtime::get_txn_id(),
            block_height: Runtime::block_height(),
            policy: "payments.acme & release.treasury & !hold.compliance".to_string(),
        };
        self.receipts.insert(case_id, result.clone())?;
        Ok(result)
    }

    /// Public readback of synthetic receipts. Empty means no recorded release.
    #[query]
    pub fn receipt(&self, case_id: String) -> Option<Receipt> {
        if !valid_case(&case_id) {
            return None;
        }
        self.receipts.get(&case_id)
    }
}

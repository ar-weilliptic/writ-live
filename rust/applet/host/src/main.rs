//! Small local ABI fixture for the compiled Rust applet. This process supplies
//! synthetic identity responses and collection storage, never a chain or bank.
//! All access decisions, writes and replay checks execute in the Wasm module.
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    io::{self, Read},
};
use wasmi::{Caller, Config, Engine, Error, Extern, Linker, Memory, Module, Store};

type HostResult<T> = Result<T, Error>;
type Vm<'a> = Caller<'a, Host>;
const MAX_FRAME: usize = 64 * 1024;

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
struct Scenario {
    case_id: String,
    caller: String,
    grants: BTreeSet<String>,
    #[serde(default)]
    offline: BTreeSet<String>,
    txn_id: Option<String>,
    block_height: Option<u64>,
    // Synthetic cross-contract callers can be tested without changing the origin.
    sender: Option<String>,
}

#[derive(Default, Serialize)]
struct Trace {
    checks: Vec<Value>,
    lookups: Vec<String>,
    logs: Vec<String>,
}

#[derive(Clone, Default, PartialEq, Debug)]
struct State {
    contract: String,
    rows: BTreeMap<String, String>,
}

struct Host {
    input: Scenario,
    state: State,
    trace: Trace,
    result: Option<Result<Value, String>>,
}

fn vm_error(e: impl std::fmt::Display) -> Error {
    Error::new(e.to_string())
}

fn memory(vm: &Vm<'_>) -> HostResult<Memory> {
    vm.get_export("memory")
        .and_then(Extern::into_memory)
        .ok_or_else(|| Error::new("missing guest memory"))
}

// WADK frames use a one-byte error flag and a little-endian u32 byte count.
fn read(vm: &Vm<'_>, p: i32) -> HostResult<(bool, String)> {
    let mut header = [0u8; 5];
    let addr = p as u32 as usize;
    let mem = memory(vm)?;
    mem.read(vm, addr, &mut header).map_err(vm_error)?;
    let size = u32::from_le_bytes([header[1], header[2], header[3], header[4]]) as usize;
    if size > MAX_FRAME || header[0] > 1 {
        return Err(Error::new("invalid guest frame"));
    }
    let mut body = vec![0; size];
    mem.read(vm, addr + 5, &mut body).map_err(vm_error)?;
    Ok((header[0] == 1, String::from_utf8(body).map_err(vm_error)?))
}

fn arg(vm: &Vm<'_>, p: i32) -> HostResult<String> {
    let (err, body) = read(vm, p)?;
    if err {
        return Err(Error::new(body));
    }
    Ok(body)
}

fn reply(mut vm: Vm<'_>, value: String, error: bool) -> HostResult<i32> {
    if value.len() > MAX_FRAME {
        return Err(Error::new("response too large"));
    }
    let mut bytes = vec![u8::from(error)];
    bytes.extend((value.len() as u32).to_le_bytes());
    bytes.extend(value.as_bytes());
    let alloc = vm
        .get_export("__new")
        .and_then(Extern::into_func)
        .ok_or_else(|| Error::new("no guest allocator"))?
        .typed::<(i32, i32), i32>(&vm)?;
    // Each instance is discarded after one call, including guest allocations.
    let p = alloc.call(&mut vm, (bytes.len() as i32, 0))?;
    memory(&vm)?
        .write(&mut vm, p as u32 as usize, &bytes)
        .map_err(vm_error)?;
    Ok(p)
}

fn lookup(mut vm: Vm<'_>, ptr: i32) -> HostResult<i32> {
    let name = arg(&vm, ptr)?;
    vm.data_mut().trace.lookups.push(name.clone());
    let org = name
        .strip_prefix("identity::")
        .ok_or_else(|| Error::new("expected IdentityToken"))?;
    if vm.data().input.offline.contains(org) {
        return reply(
            vm,
            json!({"GenericError":"local directory offline"}).to_string(),
            true,
        );
    }
    reply(vm, name, false)
}

#[derive(Deserialize)]
struct Call {
    id: String,
    method_name: String,
    method_args: String,
}

fn call_contract(mut vm: Vm<'_>, ptr: i32) -> HostResult<i32> {
    let call: Call = serde_json::from_str(&arg(&vm, ptr)?).map_err(vm_error)?;
    let args: Value = serde_json::from_str(&call.method_args).map_err(vm_error)?;
    if let Some(org) = call.id.strip_prefix("identity::") {
        if call.method_name != "get_data" || args["key"] != "key_management_addr" {
            return Err(Error::new("unexpected identity call"));
        }
        return reply(vm, json!(format!("keys::{org}")).to_string(), false);
    }
    let org = call
        .id
        .strip_prefix("keys::")
        .ok_or_else(|| Error::new("expected key manager"))?;
    if call.method_name != "key_has_purpose" {
        return Err(Error::new("unexpected key manager call"));
    }
    let key = args["key"]
        .as_str()
        .ok_or_else(|| Error::new("missing key"))?;
    let purpose = args["purpose"]
        .as_str()
        .ok_or_else(|| Error::new("missing purpose"))?;
    let request = &vm.data().input;
    // Only group-scoped Execution grants are modeled. No wildcard root grants.
    let qualified = key.strip_suffix(&format!("_{}", request.caller));
    let matched = purpose == "Execution"
        && qualified.is_some_and(|group| request.grants.contains(&format!("{group}.{org}")));
    vm.data_mut().trace.checks.push(json!({
        "org":org, "key":key, "purpose":purpose, "matched":matched,
    }));
    reply(vm, matched.to_string(), false)
}

fn linker(engine: &Engine) -> HostResult<Linker<Host>> {
    let mut link = Linker::new(engine);
    link.func_wrap("env", "get_state_and_args", |vm: Vm<'_>| {
        let host = vm.data();
        let data = json!({"state":host.state.contract, "args":json!({"case_id":host.input.case_id}).to_string()});
        reply(vm, data.to_string(), false)
    })?;
    link.func_wrap(
        "env",
        "set_state_and_result",
        |mut vm: Vm<'_>, ptr: i32| -> HostResult<()> {
            let (err, raw) = read(&vm, ptr)?;
            let data: Value = serde_json::from_str(&raw).map_err(vm_error)?;
            let host = vm.data_mut();
            host.result = Some(if err {
                Err(data["FunctionReturnedWithError"]["err_msg"]
                    .as_str()
                    .unwrap_or(&raw)
                    .to_owned())
            } else {
                if let Some(next) = data["state"].as_str() {
                    host.state.contract = next.to_owned();
                }
                let s = data["value"]
                    .as_str()
                    .ok_or_else(|| Error::new("no guest result"))?;
                Ok(serde_json::from_str(s).map_err(vm_error)?)
            });
            Ok(())
        },
    )?;
    link.func_wrap("env", "read_collection", |vm: Vm<'_>, ptr: i32| {
        let key = arg(&vm, ptr)?;
        match vm.data().state.rows.get(&key).cloned() {
            Some(value) => reply(vm, value, false),
            None => reply(vm, json!({"KeyNotFoundInCollection":key}).to_string(), true),
        }
    })?;
    link.func_wrap(
        "env",
        "write_collection",
        |mut vm: Vm<'_>, k: i32, v: i32| -> HostResult<()> {
            let key = arg(&vm, k)?;
            let value = arg(&vm, v)?;
            vm.data_mut().state.rows.insert(key, value);
            Ok(())
        },
    )?;
    link.func_wrap("env", "get_sender", |vm: Vm<'_>| {
        let req = &vm.data().input;
        let value = req.sender.as_ref().unwrap_or(&req.caller).clone();
        reply(vm, value, false)
    })?;
    link.func_wrap("env", "get_txn_instantiator_addr", |vm: Vm<'_>| {
        let value = vm.data().input.caller.clone();
        reply(vm, value, false)
    })?;
    link.func_wrap("env", "get_txn_id", |vm: Vm<'_>| {
        let input = &vm.data().input;
        let value = input
            .txn_id
            .clone()
            .unwrap_or_else(|| format!("local-{}", input.case_id));
        reply(vm, value, false)
    })?;
    link.func_wrap("env", "get_block_height", |vm: Vm<'_>| {
        let height = vm.data().input.block_height.unwrap_or(1);
        reply(vm, height.to_string(), false)
    })?;
    link.func_wrap(
        "env",
        "debug_log",
        |mut vm: Vm<'_>, ptr: i32| -> HostResult<()> {
            let msg = arg(&vm, ptr)?;
            vm.data_mut().trace.logs.push(msg);
            Ok(())
        },
    )?;
    link.func_wrap("env", "applet_addr_for_name", lookup)?;
    link.func_wrap("env", "call_contract", call_contract)?;
    Ok(link)
}

struct Fixture {
    module: Module,
    link: Linker<Host>,
    state: State,
}

impl Fixture {
    fn new(wasm: &[u8]) -> HostResult<Self> {
        let mut config = Config::default();
        config.consume_fuel(true);
        let engine = Engine::new(&config);
        Ok(Self {
            module: Module::new(&engine, wasm)?,
            link: linker(&engine)?,
            state: State::default(),
        })
    }

    fn call(
        &mut self,
        method: &str,
        input: &Scenario,
    ) -> HostResult<(Result<Value, String>, Trace)> {
        let mut store = Store::new(
            self.module.engine(),
            Host {
                input: input.clone(),
                state: self.state.clone(),
                trace: Trace::default(),
                result: None,
            },
        );
        store.set_fuel(50_000_000)?;
        let instance = self.link.instantiate_and_start(&mut store, &self.module)?;
        instance
            .get_typed_func::<(), ()>(&store, method)?
            .call(&mut store, ())?;
        let host = store.into_data();
        let result = host
            .result
            .ok_or_else(|| Error::new("no applet response"))?;
        if result.is_ok() && method != "receipt" {
            self.state = host.state;
        } else if host.state != self.state {
            return Err(Error::new("unexpected mutation by query or rejected call"));
        }
        Ok((result, host.trace))
    }

    fn exercise(&mut self, input: &Scenario) -> HostResult<Value> {
        self.call("init", input)?.0.map_err(vm_error)?;
        let (attempt, trace) = self.call("release", input)?;
        let replay_blocked = if attempt.is_ok() {
            let mut duplicate = input.clone();
            duplicate.txn_id = Some(format!("local-replay-{}", input.case_id));
            let replay = self.call("release", &duplicate)?.0;
            Some(
                replay
                    .as_ref()
                    .err()
                    .is_some_and(|e| e == "case already released"),
            )
        } else {
            None
        };
        let receipt = self.call("receipt", input)?.0.map_err(vm_error)?;
        if attempt.as_ref().ok().unwrap_or(&Value::Null) != &receipt {
            return Err(Error::new("guest release and fresh read disagree"));
        }
        Ok(json!({
            "allowed":attempt.is_ok(),"error":attempt.err(),"receipt":receipt,
            "replay_blocked":replay_blocked,"checks":trace.checks,"lookups":trace.lookups,
            "logs":trace.logs,"mode":"local-wasm"
        }))
    }
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let path = std::env::args_os()
        .nth(1)
        .ok_or("usage: writ-host writ_invoice.wasm")?;
    let input: Scenario = serde_json::from_reader(io::stdin().take(MAX_FRAME as u64))?;
    let result = Fixture::new(&fs::read(path)?)?.exercise(&input)?;
    println!("{result}");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    fn fixture() -> Fixture {
        let path = std::env::var_os("WRIT_WASM")
            .map(PathBuf::from)
            .unwrap_or_else(|| {
                PathBuf::from(env!("CARGO_MANIFEST_DIR"))
                    .join("../target/wasm32-unknown-unknown/release/writ_invoice.wasm")
            });
        let wasm = fs::read(path).expect("build the writ-invoice release Wasm before testing");
        Fixture::new(&wasm).unwrap()
    }

    fn scenario() -> Scenario {
        serde_json::from_value(json!({
            "case_id":"demo-7", "caller":"alice", "txn_id":"demo-tx",
            "block_height":42, "grants":["payments.acme","release.treasury"]
        }))
        .unwrap()
    }

    #[test]
    fn executes_all_eight_group_combinations_and_rejects_replays() {
        let roles = ["payments.acme", "release.treasury", "hold.compliance"];
        for mask in 0..8 {
            let mut input = scenario();
            input.grants = roles
                .iter()
                .enumerate()
                .filter(|(i, _)| mask & (1 << i) != 0)
                .map(|(_, key)| key.to_string())
                .collect();
            let result = fixture().exercise(&input).unwrap();
            let allowed = mask == 0b011;
            assert_eq!(result["allowed"], allowed, "mask {mask}");
            if !allowed {
                assert_eq!(result["error"], "sender address not authorized");
                assert!(result["receipt"].is_null());
                assert!(result["replay_blocked"].is_null());
                continue;
            }
            assert_eq!(result["replay_blocked"], true);
            assert_eq!(
                result["receipt"],
                json!({
                    "case_id":"demo-7","invoice_id":"INV-123","cents":4_825_000,"currency":"USD",
                    "caller":"alice","origin":"alice","txn_id":"demo-tx","block_height":42,
                    "policy":"payments.acme & release.treasury & !hold.compliance"
                })
            );
            assert!(result["checks"]
                .as_array()
                .unwrap()
                .iter()
                .any(|check| check["key"] == "hold_alice" && check["matched"] == false));
        }
    }

    #[test]
    fn fails_closed_when_any_org_cannot_be_resolved_including_compliance() {
        for org in ["acme", "treasury", "compliance"] {
            let mut input = scenario();
            input.offline.insert(org.to_string());
            let result = fixture().exercise(&input).unwrap();
            assert_eq!(result["allowed"], false, "org {org}");
            assert!(result["receipt"].is_null());
            assert!(result["logs"]
                .as_array()
                .unwrap()
                .iter()
                .any(|msg| msg.as_str().unwrap().contains(org)));
        }
    }

    #[test]
    fn rejects_delegation_and_invalid_case_ids() {
        let mut input = scenario();
        input.sender = Some("relay".to_string());
        let result = fixture().exercise(&input).unwrap();
        assert_eq!(result["error"], "direct wallet call required");
        input.sender = None;
        for id in ["", "bad-id!", "with space", &"X".repeat(65)] {
            input.case_id = id.to_string();
            let result = fixture().exercise(&input).unwrap();
            assert_eq!(result["error"], "invalid case ID");
        }
    }

    #[test]
    fn separate_invocations_see_revocation_and_preserve_previous_receipts() {
        let mut vm = fixture();
        let first = scenario();
        vm.call("init", &first).unwrap().0.unwrap();
        let original = vm.call("release", &first).unwrap().0.unwrap();
        let mut next = first.clone();
        next.case_id = "demo-8".to_string();
        next.txn_id = Some("next-tx".to_string());
        next.grants.insert("hold.compliance".to_string());
        assert!(vm.call("release", &next).unwrap().0.is_err());
        assert!(vm.call("receipt", &next).unwrap().0.unwrap().is_null());
        next.grants.remove("hold.compliance");
        let recorded = vm.call("release", &next).unwrap().0.unwrap();
        assert_eq!(recorded["txn_id"], "next-tx");
        assert_eq!(vm.call("receipt", &next).unwrap().0.unwrap(), recorded);
        assert_eq!(vm.call("receipt", &first).unwrap().0.unwrap(), original);
    }
}

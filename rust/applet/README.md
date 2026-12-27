# Writ invoice applet

A direct wallet call can record one release per case ID for a synthetic copy of
INV-123 (USD 48,250). No banking operation or external payment takes place.
A new case ID starts a separate test invoice. This prevents duplicate releases
within a case only. A production system would need a canonical invoice ID and
an idempotent settlement boundary.

## Build and run the local test

Use stable Rust 1.89 or newer in this directory. Cargo.lock pins the Rust WADK
revision and the Wasmi interpreter.

```sh
rustup target add wasm32-unknown-unknown
export CARGO_TARGET_DIR="$PWD/target"
cargo build --locked --release --target wasm32-unknown-unknown -p writ-invoice
cargo build --locked --release -p writ-host
cargo test --locked -p writ-host

wasm=target/wasm32-unknown-unknown/release/writ_invoice.wasm
echo '{"case_id":"demo-7","caller":"alice","grants":["payments.acme","release.treasury"]}' |
  target/release/writ-host "$wasm"
```

Expect `allowed` and `replay_blocked` to be true. Add `"hold.compliance"` to
`grants`, or add `"offline":["compliance"]` to the request. Both return
`allowed: false` and no receipt. Optional fields `txn_id`, `block_height` and
`sender` override synthetic host values. The tests cover all eight group
combinations, failed lookups, a different immediate caller, invalid IDs,
duplicate submission and readback across cases.

The local host runs the compiled applet with simulated identity responses,
transaction metadata and storage. Each CLI invocation starts with empty state.
It invokes the constructor and first release, retries a successful release with
a second transaction ID and queries the recorded result in fresh Wasm
instances. Local traces show the SDK's actual key checks. These runs supply
no evidence of node independence, consensus, signatures or durable storage.

## Run on an operator test network

Use one test WeilPod where the applet can resolve `identity::acme`,
`identity::treasury` and `identity::compliance`. Each authority must have its
own key manager. Operators control their own credentials. Three names alone
cannot establish independent operation.

Grant the test origin subgroup-scoped Execution keys `payments_<origin>` in
Acme and `release_<origin>` in Treasury. The Compliance key
`hold_<origin>` must be absent for a release. To exercise the veto, add that
key before the next case. The WADK macro accepts Management as a superset of
Execution. It also accepts organization-wide grants and skips the expression
for an origin privileged in every organization. Keep the test origin free of
organization-wide grants. The local fixture models only subgroup Execution
keys.

Preview the commands for the June CLI. Replace the example pod with the test
pod ID and the last argument with the operator's derived account index.

```sh
./deploy.sh sentinel-local.unweil.me example-pod 0
```

The preview needs no wallet. To submit a new deployment on the operator host,
place `deploy.sh`, `writ_invoice.widl` and the compiled `writ_invoice.wasm`
together, or run from the built checkout. Use an absolute test wallet directory
in `WC_PATH` and the June `cli` on PATH (or its absolute path in `WEIL_CLI`).
Prepend `--apply` before the host to run the printed REPL commands.
The helper requests a new unnamed contract and never provisions identities.
Check the CLI response for acceptance and the new applet address. The CLI
exit code alone cannot confirm a committed transaction.

Invoke `release` on that address with `{"case_id":"demo-7"}`. A case ID
contains 1–64 ASCII letters, digits, underscores or hyphens. For independent
readback, have each operator query `receipt` against the same address and
case ID through their own Sentinel. Compare the finalized results including
the original transaction ID, caller and block height. A null receipt means
there is no recorded release for the case. It cannot establish why an attempt
failed or whether anyone attempted it.

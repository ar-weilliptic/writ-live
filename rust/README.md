# Writ on WeilChain

A payment processor has to answer a bank's dispute after losing its own approval record. Each run is a separate test copy of invoice INV-123 for USD 48,250. The Rust applet records a release decision. It has no payment rail.

## Start the Rust console

Follow the [clone and build instructions](../README.md#quickstart-without-a-wallet-or-evaluation-vm) or run the following commands from an existing checkout's root on macOS or Linux. Use stable Rust with the Wasm target. The tested toolchain was Rust 1.100.1. Cargo downloads dependencies on the first build.

```sh
rustup target add wasm32-unknown-unknown
./"Run Writ Rust.command" --test
./"Run Writ Rust.command" --no-open
```

`--test` builds the console, Wasm applet and Wasmi harness, runs both test suites and exits. `--no-open` starts the console at [127.0.0.1:8817](http://127.0.0.1:8817/) on loopback. On macOS you can also double-click **Run Writ Rust.command** to build, start and open the browser. The earlier Python demo runs separately on port 8816.

Stop the console with **Ctrl+C** after any running test finishes. This leaves the evaluation VM and its workload lifetimes unchanged. To relaunch with no network access, run `rust/target/debug/writ-console serve` from the repository root. To repeat the tests with the downloaded dependencies cached, run `CARGO_NET_OFFLINE=true ./"Run Writ Rust.command" --test`.

## Present without a wallet or VM

1. Open [Dispute drill](http://127.0.0.1:8817/#drill) and select **Run dispute drill**. Wasmi runs the compiled applet with simulated authorities and storage. The valid case succeeds once. Replay, an active hold, an unavailable compliance lookup and a revoked grant are rejected. Three ephemeral signing keys protect separate local copies. After deletion and tampering, the drill restores the surviving valid copy.
2. Open [Second Sentinel recovery](http://127.0.0.1:8817/#recovery-test). Compare the original and restored fingerprints in the **Saved** result. Inspect [On-chain permission tests](http://127.0.0.1:8817/#policy-test) for the historical release, duplicate, hold, revocation and restoration results. These files record a previous single-administrator chain run. The offline drill submits no transactions.
3. Open [Why pay?](http://127.0.0.1:8817/#decision). Count the cost of independent operators, key rotation, on-call support and dispute response on both sides. For an illustrative $120,000 annual self-run cost and $40,000 of work retained by the buyer, the break-even service fee is $80,000. Use a real quote and evidence of comparable coverage for a buying decision. The demo assumes no service guarantee.

## Check the network selected in WAuth

Open [Check the network in WAuth](http://127.0.0.1:8817/wallet) in Chrome. Select **Read WAuth settings** to display the HTTPS Sentinel origin, then **Check network** to request WeilPod membership. The browser calls `wallet_getSettings` and sends an unsigned `GetPodInfo` request directly to that Sentinel. It never requests a signature or switches networks. DNS, VPN access and browser cross-origin restrictions can all affect the lookup.

Active node counts alone cannot establish separate administration. The console's live actions still target the local evaluation VM. Use [operator observations](#verify-observations-from-other-operators) for a separate test network.

## Run against the local evaluation chain

The [disposable lab](#provision-the-disposable-evaluation-network) provides real WeilChain nodes, the deployed applet and test wallets. After installation, click **Refresh** in [Live network](http://127.0.0.1:8817/#network). Wait for a completed operation before starting the next one.

1. **Release test invoice** makes a new case and calls the deployed applet through the local evaluation CLI. **Read again via Sentinel** compares the full returned receipt with the saved release without resubmitting the mutation. A finalized query may briefly return null, so the adapter polls the query only.
2. **Test recovery via second Sentinel** submits another fresh case. The processor writes and deletes its temporary receipt file, retaining a case ID and fingerprint. A second wallet asks a different Sentinel for that case. The server compares the SHA-256 hashes of the serialized receipts and writes the recovered file. The timer covers the audit read and restore. Both endpoints stay online. Both share the same administrator. This tests local file loss. Operator outages and independent custody require separate tests.
3. Select **Run live permission tests** to apply and remove a compliance hold, then revoke and restore Treasury's grant. Use the dedicated test agent only. Avoid concurrent changes to this wallet. The harness reads each subgroup key back before continuing. In this evaluation build a successful CLI removal response did not reliably remove the prefixed key, so the harness uses the key-management applet's exact key and verifies `key_has_purpose`. Inspect the release and subsequent query for each test. These exported CLI responses alone cannot establish independent control.

The local chain and all test wallets belong to one evaluation VM. The second Sentinel is a gateway into the same WeilPod. Kubernetes readiness is not a count of independent operators or a finality check. Saved examples in [console/evidence](console/evidence) contain only synthetic transaction results from this local chain. They preserve the observed tests when the VM is offline. Chain timestamps use the VM clock, which drifted from the Mac clock during the session. Do not infer performance from cross-machine timestamps. New local output is under `.runs/rust` and is excluded from Git.

## Provision the disposable evaluation network

These optional steps require the compiled Wasm applet and a running Multipass test VM named `weilliptic-poc`. The scripts target the June ARM64 evaluation image, user `ubuntu`, region `us-west1`, MicroK8s and the original 14 StatefulSet templates in the default namespace. They require the evaluation package, its CLI and its cached platform container. Leave sufficient free space for a second set of nodes. Run `rust/lab/start.sh` only against a fresh lab. It refuses to replace a `writ` namespace or an existing lab directory.

The official installer removes its deployer image after setup. If it is absent, load the matching licensed deployer using Docker in the VM. The sample below uses the original package archive on macOS. This image stays local and is excluded from this repository.

```sh
scratch=$(mktemp -d)
tar -xzOf "$HOME/Downloads/weilliptic-poc-arm64.tar.gz" weilliptic-poc/images/weilliptic-deployer.tar > "$scratch/deployer.tar"
multipass transfer "$scratch/deployer.tar" weilliptic-poc:/home/ubuntu/writ-deployer.tar
multipass exec weilliptic-poc -- sudo docker load -i /home/ubuntu/writ-deployer.tar
rust/lab/start.sh
```

[bootstrap.sh](lab/bootstrap.sh) creates isolated pods with empty volumes and a six-hour lifetime. It registers the Senate and WeilPod and checks transaction status. The deployer gets only a static list of the lab's pods through a short-lived loopback server. Its container has no host wallet or cluster credentials. The VM helper resolves the test Sentinel in a private mount namespace. The default chain data, persistent volumes and system hosts file are left alone. The script generates disposable operator, execution and audit wallets in `~/writ-rs-lab` in the VM. Only the applet address, public caller, pod and Wasm digest are returned to the Mac. The host shell provisions the VM and invokes its June CLI. The web server, verification, contract and offline Wasm runtime are Rust.

The lifetime starts separately for each pod. When expired, expect saved evidence and the offline drill only. A fresh test network needs another fresh lab installation. Never run the original POC cleanup against an evaluation VM holding data you want to retain.

## Verify observations from other operators

For a separate network, follow [the applet instructions](applet/README.md) on the authorized test WeilPod. Confirm the contract, organization grants, subgroup-only execution wallet, deployed binary and actual separation of operator control outside the console. A privileged identity with rights in every organization can bypass the SDK group expression. Keep the execution wallet separate from administrators.

Each operator runs the Rust binary on its own system. It uses the pinned WADK `WeilClient` and an operator-provided wallet on that host. Use a trusted HTTPS origin with a valid certificate. The query transport uses a signed transaction. Keep wallets, operator keys, recovery material and secrets out of the repository. Run `keygen` once and exchange the **public** output over an authenticated channel.

```sh
bin=rust/target/debug/writ-console
"$bin" keygen /private/path/operator.key
"$bin" observe --name Bank --sentinel "$BANK_SENTINEL" --contract "$TEST_CONTRACT" \
  --case "$CASE_ID" --wallet "$TEST_WALLET" --key /private/path/operator.key > bank-report.json
```

Use `submit` in place of `observe` once for the authorized initiator to release and read back a new case. If the outcome is uncertain, check with `observe` first. Other operators use `observe`. Store agreed pins in `operators.local.json` in the repository root and restart the server. Substitute actual values for the placeholders.

```json
{
  "contract": "<58-character applet ID>",
  "case_id": "bank-dispute-01",
  "operators": [
    {"name":"Bank","sentinel":"https://bank.example","public_key":"<64 hex characters>"},
    {"name":"Processor","sentinel":"https://processor.example","public_key":"<64 hex characters>"}
  ]
}
```

Import the signed JSON reports in **Operator reports**. All configured operators must submit exactly one recent report within ten minutes of the verifier clock. The console requires matching contract, case, complete receipt, pinned origin and key. An altered signature, unexpected report, stale time or disagreement fails verification. A match establishes that the pinned keys signed the same observation. Confirm who controls the validators separately. The observation reports alone cannot prove consensus. The report importer requires only signed JSON and public pins. Wallets remain with their operators.

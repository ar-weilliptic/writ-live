# Writ payment comparison

## Rust operator demo

Run **Run Writ Rust.command** and open [the Rust console](http://127.0.0.1:8817/). The live test records an invoice authorization on WeilChain, loses the processor’s copy and retrieves it through a second Sentinel. Both local gateways share one administrator. The [Rust setup and operating guide](rust/README.md) covers the real chain, local Wasm drill and separately signed operator reports.

## Earlier Python comparison

Run the same invoice through a reusable custom guard and the Python Weilliptic Applet Development Kit (WADK). Compare the actual payment and notice outcomes, inspect the code that ran, then evaluate a hypothetical service fee against both custom code and a self-managed SDK.

## Start locally

Use Python 3.12 and Git. From this repository, create the environment and install the dependencies once.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

On macOS, double-click **Run Build or Buy.command**. The equivalent terminal command is below.

```sh
.venv/bin/python ap_server.py --port 8816 --lab --open
```

Open [Build or buy](http://127.0.0.1:8816/build) or [Invoice demo](http://127.0.0.1:8816/) on the same server. If the port is busy, use the address printed by the server. The original refund experiment runs separately with `.venv/bin/python demo.py --open`. Its gateway checks only at admission. Use the invoice demo for execution-time rechecks.

## What to try

1. Select **Run six checks**. The common gateway verifies an agent and an operator. Two new SQLite ledgers per case isolate the downstream controls. A hold, an unavailable hold lookup and a withdrawn release grant should all stop payment. A simulated publisher failure should leave an otherwise authorized payment in both ledgers with only two of three notices. SDK log messages about the unavailable services are expected in these two tests.
2. Select an amount or result to see the actual decisions, service lookups, notices and signed local ledger. **Export run** saves the suite, including a separately signed evidence bundle per case. Only those inner bundles are signed. Both keys reside on the same host.
3. **Code you maintain** displays the actual functions from [build_lab.py](build_lab.py). The custom implementation supports the required and forbidden groups used here. The real SDK handles its broader rule language. Both have application-specific integration work.
4. **Break-even price** compares the paid model against the lower total cost of the other two options. All costs are editable assumptions. No vendor quote, measured labor savings or hosted service is included.
5. In **Invoice demo**, compare a queued payment, internal operations of an approved tool and independently administered gateways. **Demo plan** covers direct calls, revocation, an explicit operator check and an outage.

## Integration boundary

[requirements.txt](requirements.txt) pins the MIT-licensed [Weilliptic WADK](https://github.com/weilliptic-public/wadk/tree/28d8b34c5df7c6ea1fc0a5e9906972a53f3a5ac4) Python packages. [authority.py](authority.py) signs and verifies test requests. The Writ path in [build_lab.py](build_lab.py) binds the caller with `set_current_wallet_addr` and applies `secured_user` to the actual payment callback. [lab_sentinel.py](lab_sentinel.py) serves simulated memberships and captures SDK publications on loopback. The custom adapter gets the same conditions through local HTTP endpoints.

No Rust process, live WeilChain nodes, external gateway, real customer identity or financial service participates. This experiment does not establish consensus, availability, production audit durability or a service guarantee. All data and signing keys stay in the ignored `.runs/` directory unless exported.

## Tests

```sh
.venv/bin/python -m pytest -q
```

The tests include real SDK execution against the local fixture, independent ledger reads, per-run signature checks, gateway parity, simulated outages, cost calculations and the HTTP API. Icons are distributed under [LUCIDE-LICENSE](LUCIDE-LICENSE).

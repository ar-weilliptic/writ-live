#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
root=$PWD
if ! command -v cargo >/dev/null && [[ -f ../../vai-weilliptic/_sandbox/rust-env ]]; then
  cd ../../vai-weilliptic
  source _sandbox/rust-env
  cd "$root"
fi
if ! command -v cargo >/dev/null; then
  echo 'Install the Rust toolchain and wasm32-unknown-unknown target to build this demo.' >&2
  exit 1
fi
(
  cd rust/applet
  export CARGO_TARGET_DIR="$PWD/target"
  cargo build --locked --release --target wasm32-unknown-unknown -p writ-invoice
  cargo build --locked --release -p writ-host
  if [[ ${1:-} == --test ]]; then cargo test --locked -p writ-host; fi
)
export CARGO_TARGET_DIR="$root/rust/target"
cargo build --locked --manifest-path rust/console/Cargo.toml
if [[ ${1:-} == --test ]]; then
  cargo test --locked --manifest-path rust/console/Cargo.toml
  exit
fi
if [[ $(uname) == Darwin && ${1:-} != --no-open ]]; then
  (sleep 1; open http://127.0.0.1:8817/) &
fi
exec rust/target/debug/writ-console serve

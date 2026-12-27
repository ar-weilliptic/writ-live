#!/bin/bash
# Opt-in installation on a compatible June evaluation VM.
set -euo pipefail
cd "$(dirname "$0")/../.."
vm=weilliptic-poc
dest=/home/ubuntu/writ-rs-lab
wasm=rust/applet/target/wasm32-unknown-unknown/release/writ_invoice.wasm
[[ -s $wasm ]] || { echo 'Build the applet first.' >&2; exit 1; }
multipass exec "$vm" -- bash -ec '
  if sudo -n microk8s kubectl get namespace writ >/dev/null 2>&1 || [[ -e "$HOME/writ-rs-lab" ]]; then
    echo "Existing writ namespace or lab directory. No changes made." >&2
    exit 1
  fi
  sudo -n docker image inspect weilliptic-deployer:latest >/dev/null
  mkdir -m700 "$HOME/writ-rs-lab"
'
multipass transfer rust/lab/{bootstrap.sh,deploy-pin,deploy-system,discover,ids,install,policy-test,register,resolve,run,standby,transact,wallets} "$wasm" rust/applet/writ_invoice.widl "$vm:$dest/"
multipass exec "$vm" -- bash "$dest/install"
mkdir -p .runs/rust
multipass transfer "$vm:$dest/deployment.json" .runs/rust/deployment.json

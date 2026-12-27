#!/bin/sh
# Invoke only on an operator's machine with the June CLI and a disposable test pod.
# The default prints commands without running the CLI or touching the wallet.
set -eu

usage() {
    echo 'usage: ./deploy.sh [--apply] SENTINEL_HOST WEILPOD [DERIVED_ACCOUNT]' >&2
    exit 2
}

apply=false
if [ "${1:-}" = --apply ]; then
    apply=true
    shift
fi
[ "$#" -eq 2 ] || [ "$#" -eq 3 ] || usage
host=$1
pod=$2
account=${3:-0}
case "$host" in ''|-*|*[!a-zA-Z0-9.:-]*) usage ;; esac
case "$pod" in ''|-*|*[!a-zA-Z0-9._-]*) usage ;; esac
case "$account" in ''|*[!0-9]*) usage ;; esac

# Relative paths are deliberate. They work in a checkout containing spaces.
cd "$(dirname "$0")"
wasm=./target/wasm32-unknown-unknown/release/writ_invoice.wasm
if [ ! -f "$wasm" ] && [ -f ./writ_invoice.wasm ]; then
    # A staged copy beside this helper can be used on the operator host.
    wasm=./writ_invoice.wasm
fi
widl=./writ_invoice.widl

commands() {
    printf 'connect -h %s\n' "$host"
    printf 'wallet select-account --derived %s\n' "$account"
    printf 'deploy --file-path %s --widl-file %s --weilpod %s\n' "$wasm" "$widl" "$pod"
}

if [ "$apply" = false ]; then
    commands
    exit 0
fi

case "${WC_PATH:-}" in
    /*) ;;
    *) echo 'Set WC_PATH to the absolute directory of the operator test wallet.' >&2; exit 2 ;;
esac
[ -d "$WC_PATH" ] && [ -s "$wasm" ] && [ -s "$widl" ] || {
    echo 'Missing wallet directory, Wasm or WIDL file.' >&2
    exit 2
}
# A successful REPL exit does not establish a committed deployment. Inspect the
# returned transaction and use the resulting contract address for readback.
{ commands; echo exit; } | "${WEIL_CLI:-cli}"

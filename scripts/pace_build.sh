#!/usr/bin/env bash
# Build every relay the PACE matrix needs. Run on a compute node from the repo root:
#   salloc --nodes=1 --ntasks=1 --cpus-per-task=8 --mem=16G --time=01:00:00
#   bash scripts/pace_build.sh
#
# Produces:
#   .local/ice-stock/release/moq-relay-ietf   unmodified relay (open-link M cases)
#   .local/ice-0005.json                      our relay + the load client used by every run
#   .local/ice-0001.json                      stock + egress cap only (bandwidth B baseline)
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

rustc +1.90.0 --version
python3 --version
openssl version
test "$(git -C vendor/moq-rs rev-parse HEAD)" = 3b2b584b47e4a18f3a6bf48dc9a665c736743443
git -C vendor/moq-rs diff --quiet HEAD --
mkdir -p .local logs results

cargo +1.90.0 build --manifest-path vendor/moq-rs/Cargo.toml \
  --release --locked -p moq-relay-ietf --features metrics-prometheus \
  --target-dir "$PWD/.local/ice-stock"

build() {  # build() NAME PATCH [--build-client]
  local name=$1 patch=$2; shift 2
  python3 scripts/build_variant.py --patch "$patch" --target-dir ".local/ice-$name" "$@" \
    | tee ".local/ice-$name-build.log"
  # Cargo test output precedes the helper's final JSON manifest.
  sed -n '/^{$/,$p' ".local/ice-$name-build.log" > ".local/ice-$name.json"
  python3 -m json.tool ".local/ice-$name.json" > /dev/null
}
build 0005 patches/0005-live-group-admission.patch --build-client
build 0001 patches/0001-egress-cap-and-subgroup-timeout.patch

echo
echo "Built:"
echo "  stock: .local/ice-stock/release/moq-relay-ietf"
for name in 0005 0001; do
  python3 -c 'import json,sys; m=json.load(open(sys.argv[1])); print("  %s: %s  patch %s" % (sys.argv[2], m["binary"], m["patch_sha256"][:12]))' \
    ".local/ice-$name.json" "$name"
done

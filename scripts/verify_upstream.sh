#!/usr/bin/env bash
# Linux verification of one upstream tag, mirroring the build job in
# .github/workflows/build.yml: clone, patch, Python and Rust tests, build, smoke.
# Meant for a Linux host or sandbox (`boatparty run verify v0.45.1`), not the Mac.
# The tag's tree lives in target/verify/<tag>; reruns reset it to the pristine
# tag but keep its Cargo target and node_modules, so they rebuild incrementally.
set -euo pipefail

tag=${1:?usage: verify_upstream.sh vX.Y.Z}
[[ "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "not a stable tag: $tag" >&2; exit 2; }
repo=$(cd "$(dirname "$0")/.." && pwd)
tree="$repo/target/verify/$tag"

if [[ -d "$tree/.git" ]]; then
  git -C "$tree" checkout -q --force "$tag"
  git -C "$tree" clean -qfdx -e cli/target -e node_modules
else
  mkdir -p "$(dirname "$tree")"
  git clone --quiet --depth 1 --branch "$tag" --single-branch \
    https://github.com/vercel-labs/agent-browser.git "$tree"
fi
grep -q "^version = \"${tag#v}\"" "$tree/cli/Cargo.toml" || { echo "tag/manifest mismatch" >&2; exit 1; }

cd "$repo"
command -v rustfmt >/dev/null || rustup component add rustfmt
rustfmt --edition 2021 --check scripts/browse.rs
python3 scripts/patch_upstream.py "$tree"
cargo fmt --manifest-path "$tree/cli/Cargo.toml" --all
cargo fmt --manifest-path "$tree/cli/Cargo.toml" --all -- --check
PATCHED_UPSTREAM_ROOT="$tree" python3 -m unittest discover -s scripts -p 'test_*.py'

pnpm --dir "$tree" install --frozen-lockfile --filter dashboard
pnpm --dir "$tree" --filter dashboard build
cargo build --manifest-path "$tree/cli/Cargo.toml" --locked --profile ci --jobs "${CARGO_JOBS:-4}"
python3 scripts/run_upstream_tests.py "$tree"

if ! command -v google-chrome-stable >/dev/null && ! command -v google-chrome >/dev/null; then
  echo "verify: installing Google Chrome stable for the smoke test" >&2
  curl -fsSLo /tmp/google-chrome.deb https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb
  sudo apt-get install -y -qq /tmp/google-chrome.deb >/dev/null
fi
python3 scripts/smoke.py "$tree/cli/target/ci/agent-browser" --version "${tag#v}"
echo "verify: $tag passed"

#!/bin/bash
# Install the isolated Linux x86_64 browse build without changing agent-browser.
set -euo pipefail
umask 077
REQUEST="${1:-}"
BASE="${XDG_DATA_HOME:-$HOME/.local/share}/agent-browser-browse"
BIN_DIR="${XDG_BIN_HOME:-$HOME/.local/bin}"
ASSET=agent-browser-browse-linux-x86_64.tar.gz
[ "$(uname -s)" = Linux ] && [ "$(uname -m)" = x86_64 ] || { echo 'Linux x86_64 required' >&2; exit 1; }

log() { printf '[browse-install] %s\n' "$*"; }
fail() { log "ERROR: $*" >&2; exit 1; }

# A release is an upstream version, optionally followed by a browse revision (0.45.0-1).
RELEASE_PATTERN='^[0-9]+\.[0-9]+\.[0-9]+(-[1-9][0-9]{0,2})?$'
[[ "$REQUEST" =~ $RELEASE_PATTERN ]] || fail "Invalid version: $REQUEST"
case "$BASE" in /*) ;; *) fail 'Install paths must be absolute';; esac
case "$BIN_DIR" in /*) ;; *) fail 'Install paths must be absolute';; esac
VERSIONS="$BASE/versions"
CURRENT="$BASE/current"
CONFIG="$BASE/empty-config.json"
WRAPPER="$BIN_DIR/agent-browser-browse"
[ ! -L "$BASE" ] && [ ! -L "$VERSIONS" ] || fail 'Install directories must not be symlinks'
mkdir -p "$VERSIONS" "$BIN_DIR"
lock="$BASE/.install-lock"
mkdir "$lock" 2>/dev/null || fail 'Another installer is running; retry when idle'
stage=""
wrapper_tmp=""
cleanup() {
  [ -z "$stage" ] || rm -rf "$stage"
  [ -z "$wrapper_tmp" ] || rm -f "$wrapper_tmp"
  rmdir "$lock" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
stage="$(mktemp -d "$BASE/.stage.XXXXXXXX")"

# Refuse to replace custom launchers, config links, or unrelated current links.
[ ! -L "$WRAPPER" ] || fail 'The browsing command is a custom symlink'
[ ! -L "$CONFIG" ] || fail 'The browse config is a symlink; leaving it untouched'
[ ! -e "$CONFIG" ] || [ -f "$CONFIG" ] || fail 'The browse config is not a file'
cat > "$stage/wrapper" <<'WRAPPER'
#!/bin/sh
set -eu
export AGENT_BROWSER_NAMESPACE="${AGENT_BROWSER_NAMESPACE:-abb}"
export AGENT_BROWSER_CONFIG="${AGENT_BROWSER_CONFIG:-${XDG_DATA_HOME:-$HOME/.local/share}/agent-browser-browse/empty-config.json}"
exec "${XDG_DATA_HOME:-$HOME/.local/share}/agent-browser-browse/current/agent-browser-browse-native" "$@"
WRAPPER
if [ -e "$WRAPPER" ]; then
  [ -f "$WRAPPER" ] && cmp -s "$stage/wrapper" "$WRAPPER" || fail 'The browsing command is customized; leaving it untouched'
fi
if [ -L "$CURRENT" ]; then
  python3 -I - "$CURRENT" "$VERSIONS" <<'PY' || fail 'Current installation points outside the managed versions'
import pathlib, re, sys
current, versions = map(pathlib.Path, sys.argv[1:])
target = current.resolve(strict=True)
assert target.parent == versions.resolve(strict=True)
assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(-[1-9][0-9]{0,2})?", target.name)
assert target.is_dir() and not (versions / target.name).is_symlink()
PY
elif [ -e "$CURRENT" ]; then
  fail 'Current installation is not a managed symlink'
fi

check_sessions() {
  if [ -L "$CURRENT" ]; then
    existing="$CURRENT/agent-browser-browse-native"
    [ -x "$existing" ] || fail 'Existing binary cannot inspect browsing sessions'
    python3 -I - "$existing" "$CONFIG" <<'PY' || fail 'Browsing sessions are active or status is invalid; retry when idle'
import json, os, subprocess, sys
env = {key: value for key, value in os.environ.items() if not key.startswith("AGENT_BROWSER_")}
env.update(AGENT_BROWSER_NAMESPACE="abb", AGENT_BROWSER_CONFIG=sys.argv[2])
result = subprocess.run([sys.argv[1], "session", "list", "--json"], env=env, text=True, capture_output=True, timeout=30, check=True)
data = json.loads(result.stdout)
assert data.get("success") is True and isinstance(data["data"]["sessions"], list) and not data["data"]["sessions"]
PY
  fi
}
check_sessions

# The repository is private, so releases need the owner's GitHub login. Naming the
# account keeps this working when gh has another account active. The token is
# passed only to gh, never to the downloaded binary.
REPO=amxv/agent-browser-browse
command -v gh >/dev/null || fail 'GitHub CLI (gh) is required to download private releases'
gh_token="$(gh auth token --hostname github.com --user amxv)" && [ -n "$gh_token" ] ||
  fail 'gh is not signed in as amxv; run: gh auth login'
github() {
  local seconds="$1"
  shift
  GH_TOKEN="$gh_token" GH_HOST=github.com GH_PROMPT_DISABLED=1 python3 -I -c '
import subprocess, sys
try:
    sys.exit(subprocess.run(["gh", *sys.argv[2:]], stdin=subprocess.DEVNULL, timeout=int(sys.argv[1])).returncode)
except subprocess.TimeoutExpired:
    sys.exit("gh timed out")
' "$seconds" "$@"
}

# A bare upstream version installs its newest published browse revision, so the
# daily updater, which only knows the upstream version, never downgrades one.
if [[ "$REQUEST" == *-* ]]; then
  RELEASE="$REQUEST"
else
  github 60 api "repos/$REPO/releases?per_page=100" > "$stage/releases.json" ||
    fail 'Release lookup failed; keeping installed binary'
  RELEASE="$(python3 -I - "$stage/releases.json" "$REQUEST" <<'PY'
import json, re, sys
releases, version = json.load(open(sys.argv[1])), sys.argv[2]
pattern = re.compile("v" + re.escape(version) + r"(?:-([1-9][0-9]{0,2}))?")
found = [int(m.group(1) or 0) for r in releases
         if not r["draft"] and not r["prerelease"] and (m := pattern.fullmatch(r["tag_name"]))]
if not found:
    sys.exit("no published release for this version")
best = max(found)
print(version if best == 0 else f"{version}-{best}")
PY
)" || fail "No published browse release for $REQUEST; keeping installed binary"
fi
[[ "$RELEASE" =~ $RELEASE_PATTERN ]] || fail 'Invalid resolved release'
VERSION="${RELEASE%%-*}"
log "Fetching patched v$RELEASE"
github 300 release download "v$RELEASE" --repo "$REPO" --pattern "$ASSET" --dir "$stage" ||
  fail 'Release download failed; keeping installed binary'
github 60 release download "v$RELEASE" --repo "$REPO" --pattern SHA256SUMS --dir "$stage" ||
  fail 'Checksum download failed; keeping installed binary'

# A multi-platform manifest is valid. Require exactly one checksum for this asset.
# Extract only the five regular files that this project packages, never links.
python3 -I - "$stage" "$ASSET" "$VERSION" <<'PY' || fail 'Release checksum, archive, or provenance validation failed'
import hashlib, pathlib, re, sys, tarfile
stage = pathlib.Path(sys.argv[1])
asset, version = sys.argv[2:]
rows = [line.split() for line in (stage / "SHA256SUMS").read_text().splitlines()]
rows = [row for row in rows if len(row) >= 2 and row[1] == asset]
assert len(rows) == 1 and len(rows[0]) == 2 and re.fullmatch(r"[a-fA-F0-9]{64}", rows[0][0]), "missing/duplicate checksum"
assert hashlib.sha256((stage / asset).read_bytes()).hexdigest() == rows[0][0].lower(), "checksum mismatch"
names = {"agent-browser-browse-native", "LICENSE.upstream", "UPSTREAM_VERSION", "UPSTREAM_COMMIT", "PATCH_SHA256"}
unpacked = stage / "unpacked"
unpacked.mkdir()
seen = set()
with tarfile.open(stage / asset, "r:gz") as archive:
    for member in archive:
        name = member.name.removeprefix("./")
        if name in ("", ".") and member.isdir():
            continue
        assert name in names and name not in seen and member.isfile(), "unexpected/duplicate/nonregular archive member"
        assert 0 <= member.size <= (512 * 1024 * 1024 if name == "agent-browser-browse-native" else 1024 * 1024), "oversized archive member"
        seen.add(name)
        stream = archive.extractfile(member)
        assert stream is not None
        with (unpacked / name).open("xb") as output:
            while chunk := stream.read(1024 * 1024):
                output.write(chunk)
assert seen == names, "missing archive member"
assert (unpacked / "UPSTREAM_VERSION").read_text().strip() == version, "version mismatch"
assert re.fullmatch(r"[a-fA-F0-9]{40}", (unpacked / "UPSTREAM_COMMIT").read_text().strip()), "invalid source commit"
assert re.fullmatch(r"[a-fA-F0-9]{64}", (unpacked / "PATCH_SHA256").read_text().strip()), "invalid patch hash"
PY
new_binary="$stage/unpacked/agent-browser-browse-native"
python3 -I - "$new_binary" <<'PY' || fail 'Downloaded binary is not Linux x86_64 ELF'
import pathlib, struct, sys
with pathlib.Path(sys.argv[1]).open("rb") as stream:
    header = stream.read(20)
assert len(header) == 20 and header[:7] == b"\x7fELF\x02\x01\x01" and struct.unpack_from("<H", header, 18)[0] == 62
PY
chmod 755 "$new_binary"
[ "$("$new_binary" --version)" = "agent-browser $VERSION" ] || fail 'Compiled binary version mismatch'

# Never activate an old, unverified directory just because its version matches.
version_dir="$VERSIONS/$RELEASE"
if [ -e "$version_dir" ] || [ -L "$version_dir" ]; then
  [ -d "$version_dir" ] && [ ! -L "$version_dir" ] || fail 'Existing version is not a managed directory'
  python3 -I - "$stage/unpacked" "$version_dir" <<'PY' || fail 'Existing version differs from the verified release; leaving it untouched'
import pathlib, sys
new, old = map(pathlib.Path, sys.argv[1:])
assert {p.name for p in new.iterdir()} == {p.name for p in old.iterdir()}
for source in new.iterdir():
    target = old / source.name
    assert target.is_file() and not target.is_symlink() and source.read_bytes() == target.read_bytes()
assert (old / "agent-browser-browse-native").stat().st_mode & 0o111
PY
else
  # Staging under BASE keeps this rename on the same filesystem.
  mv "$stage/unpacked" "$version_dir"
fi
check_sessions

# The wrapper is constant across versions. Preserve any existing regular config.
if [ ! -e "$CONFIG" ]; then
  (set -o noclobber; printf '{}\n' > "$CONFIG") || fail 'Could not create browse config'
fi
if [ ! -e "$WRAPPER" ]; then
  wrapper_tmp="$(mktemp "$BIN_DIR/.agent-browser-browse.XXXXXXXX")"
  cat "$stage/wrapper" > "$wrapper_tmp"
  chmod 755 "$wrapper_tmp"
  # Hard-linking is atomic and refuses an unrelated file created concurrently.
  ln "$wrapper_tmp" "$WRAPPER" || fail 'Browsing command appeared during installation'
  rm "$wrapper_tmp"
  wrapper_tmp=""
fi
ln -s "$version_dir" "$stage/current"
python3 -I - "$stage/current" "$CURRENT" <<'PY' || fail 'Could not activate verified release'
import os, sys
os.replace(sys.argv[1], sys.argv[2])
PY
log "Installed patched browse CLI v$RELEASE (previous version retained)"

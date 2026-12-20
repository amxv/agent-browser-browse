#!/usr/bin/env python3
"""Strict, fail-closed patch of an upstream agent-browser tagged checkout.

Never silently apply only some patches. Upstream refactors must be reviewed.
The official agent-browser executable is not modified.

Browse behavior lives in scripts/browse.rs, copied into the tree as
cli/src/native/browse.rs. The edits to upstream files below are small hooks
into it, each anchored on text that must match exactly once.
"""
import hashlib
from pathlib import Path
import re
import shutil
import sys

SCRIPTS = Path(__file__).resolve().parent
BROWSE_MODULE = SCRIPTS / "browse.rs"

# Upstream call sites the browse behaviors depend on, counted per file in the
# non-test code of the pristine tag. Anchors catch upstream code that changed or
# went away; these counts catch code upstream added. When a count changes,
# review every site against the reason, patch it if needed, then update it.
REVIEWED_SITES = {
    '"Runtime.enable"': (
        {"native/actions.rs": 1, "native/browser.rs": 3, "native/state.rs": 1},
        "each must be followed by Runtime.disable, except browser.rs frame_execution_context "
        "(eval --main-world inside a same-process iframe)",
    ),
    '"Target.setAutoAttach"': (
        {"native/actions.rs": 1, "native/browser.rs": 2},
        "attached targets must get Runtime.disable and restored client hints",
    ),
    '"Emulation.setUserAgentOverride"': (
        {"native/actions.rs": 1, "native/browser.rs": 2},
        "an upstream override can replace the restored client hints",
    ),
    "launch_chrome(": (
        {"native/browser.rs": 1, "native/cdp/chrome.rs": 3},
        "Chrome must launch through launch_chrome, where browse::launch_options applies",
    ),
    "Command::new(chrome_path)": (
        {"native/cdp/chrome.rs": 1},
        "the only Chrome spawn; it goes through browse::chrome_command (owned launcher)",
    ),
    "--disable-popup-blocking": (
        {"native/cdp/chrome.rs": 1},
        "the default argument is removed; a new one would re-enable popups",
    ),
    '"evaluate" =>': (
        {"native/actions.rs": 1, "native/bidi/actions.rs": 1, "native/webdriver/actions.rs": 1},
        "the CDP evaluate action must route through handle_evaluate's isolated world",
    ),
    "handle_evaluate(": (
        {"native/actions.rs": 2},
        "the CDP evaluate action has one handler",
    ),
    "evaluate_remote_object(": (
        {"native/actions.rs": 1, "native/browser.rs": 2},
        "page-world evaluation; in actions.rs only handle_evaluate's --main-world path",
    ),
    "evaluate_remote_object_in(": (
        {"native/actions.rs": 3, "native/browser.rs": 2},
        "page-world evaluation; actions.rs: handle_evaluate's dedicated frame session and the "
        "wait-scope predicate evaluator, which upstream runs in the page world",
    ),
    "kill(-": (
        {"native/bidi/firefox.rs": 1, "native/browser_process.rs": 1, "native/cdp/chrome.rs": 4},
        "every process-group signal needs an unreaped child (try_wait Ok(None)); "
        "chrome.rs's signal-0 exit check needs none",
    ),
}

# While patch() runs, mismatches are collected so one run reports every anchor
# and site count an upstream release broke. patch() still fails on any of them.
_failures = None  # list of messages while patch() runs


def _mismatch(message: str) -> None:
    if _failures is None:
        raise RuntimeError(message)
    _failures.append(message)


def patch_digest() -> str:
    """SHA-256 over every input that defines the patch, recorded in packages."""
    digest = hashlib.sha256()
    for path in (Path(__file__).resolve(), BROWSE_MODULE):
        digest.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def replace_once(path: Path, before: str, after: str) -> None:
    if not path.is_file():
        _mismatch(f"Patch target missing: {path}")
        return
    original = path.read_text()
    count = original.count(before)
    if count != 1:
        _mismatch(f"Patch mismatch {path}: expected 1 anchor, found {count}: {before[:100]!r}")
        return
    path.write_text(original.replace(before, after, 1))


def replace_once_across(paths: list, before: str, after: str) -> None:
    """Allow a reviewed upstream move, but require exactly one matching definition."""
    matches = []
    for path in paths:
        if path.is_file():
            matches.extend([path] * path.read_text().count(before))
    if len(matches) != 1:
        _mismatch(
            f"Patch mismatch across {', '.join(map(str, paths))}: "
            f"expected 1 anchor, found {len(matches)}: {before[:100]!r}"
        )
        return
    replace_once(matches[0], before, after)


_TEST_ATTRIBUTE = re.compile(r"^(\s*)#\[cfg\((?:test|all\(test\b[^\]]*\))\)\]\s*$")
_TEST_FILES = {"tests.rs", "e2e_tests.rs", "test_utils.rs"}


def non_test_source(text: str) -> str:
    """Drop items behind #[cfg(test)] or #[cfg(all(test, ...))].

    Relies on rustfmt layout, which upstream enforces: a skipped block ends at
    the first closing brace with the attribute's indentation.
    """
    lines = text.split("\n")
    kept = []
    index = 0
    while index < len(lines):
        found = _TEST_ATTRIBUTE.match(lines[index])
        if not found:
            kept.append(lines[index])
            index += 1
            continue
        indent = found.group(1)
        index += 1
        while index < len(lines) and lines[index].strip().startswith("#["):
            index += 1
        if index < len(lines) and lines[index].rstrip().endswith("{"):
            index += 1
            while index < len(lines) and lines[index] != indent + "}":
                index += 1
        index += 1
    return "\n".join(kept)


def site_counts(source_root: Path, pattern: str) -> dict:
    counts = {}
    for path in sorted(source_root.rglob("*.rs")):
        if path.name in _TEST_FILES or "tests" in path.relative_to(source_root).parts[:-1]:
            continue
        count = non_test_source(path.read_text()).count(pattern)
        if count:
            counts[path.relative_to(source_root).as_posix()] = count
    return counts


def check_reviewed_sites(source: Path, reviewed: dict = REVIEWED_SITES) -> None:
    root = source / "cli/src"
    for pattern, (expected, reason) in reviewed.items():
        found = site_counts(root, pattern)
        if found != expected:
            changed = sorted(name for name in set(found) | set(expected)
                             if found.get(name) != expected.get(name))
            detail = ", ".join(f"{name} {expected.get(name, 0)} -> {found.get(name, 0)}" for name in changed)
            _mismatch(f"Unreviewed upstream sites for {pattern!r}: {detail}. Review them ({reason}), "
                      "patch if needed, then update REVIEWED_SITES.")


def install_browse_module(source: Path) -> None:
    target = source / "cli/src/native/browse.rs"
    if target.exists():
        _mismatch(f"Upstream already has {target}; rename the browse module")
    elif target.parent.is_dir():
        shutil.copyfile(BROWSE_MODULE, target)
    else:
        _mismatch(f"Patch target missing: {target.parent}")
    replace_once(source / "cli/src/native/mod.rs",
                 "pub(crate) mod browser_process;\n",
                 "pub(crate) mod browser_process;\npub(crate) mod browse;\n")


def guard_group_cleanup(source: Path) -> None:
    # try_wait(None) proves the direct child has not been reaped. With the
    # exclusive Child handle it will retain its PID even if it now exits.
    # Some or an observation error supplies no authority to signal a group.
    chrome = source / "cli/src/native/cdp/chrome.rs"
    for path, signature, child in [
        (chrome, "    pub fn kill(&mut self) {", "self.child"),
        (chrome, "fn terminate_launched_chrome(child: &mut Child) {", "child"),
        # v0.45.1 shares one tree kill across Lightpanda, Obscura and WebDriver.
        (source / "cli/src/native/browser_process.rs",
         "#[cfg(unix)]\npub(crate) fn kill_process_tree(child: &mut Child) {", "child"),
        (source / "cli/src/native/bidi/firefox.rs", "pub(crate) fn kill_tree(child: &mut Child) {", "child"),
    ]:
        replace_once(path, signature, signature + f"""
    if !matches!({child}.try_wait(), Ok(None)) {{
        return;
    }}""")
    # v0.45.1 kill_and_wait signals the group even after reaping the child.
    # Without ownership it sends no signal; the signal-0 exit check still runs,
    # so a retry cannot report a live group as gone.
    replace_once(chrome,
                 """        // A child that already exited is reaped below. Its process group can
        // still hold helper processes, so the group checks run either way.
        // `try_wait` errors are not read as "exited".
        match self.child.try_wait() {
            Ok(Some(_)) | Ok(None) => {}
            Err(error) => errors.push(format!("could not check the browser process: {error}")),
        }

        #[cfg(unix)]
        if let Some(pgid) = self.pgid {
            // SAFETY: the group id comes from our own spawned child.
""",
                 """        // Browse build: only a child that is not yet reaped proves the group
        // ID is still ours, so only then is the group signaled.
        // `try_wait` errors are not read as "exited".
        #[cfg_attr(not(unix), allow(unused_variables))]
        let browse_owns_group = match self.child.try_wait() {
            Ok(None) => true,
            Ok(Some(_)) => false,
            Err(error) => {
                errors.push(format!("could not check the browser process: {error}"));
                false
            }
        };

        #[cfg(unix)]
        if let Some(pgid) = self.pgid.filter(|_| browse_owns_group) {
            // SAFETY: the group id comes from our own spawned child.
""")


def patch(source: Path) -> None:
    global _failures
    _failures = []
    try:
        _patch(source)
    finally:
        failures, _failures = _failures, None
    if failures:
        raise RuntimeError(f"{len(failures)} patch check(s) failed:\n" + "\n".join(failures))
    print("Applied the browse module, its hooks and Runtime.disable in 4 locations")


def _patch(source: Path) -> None:
    if not (source / "cli" / "Cargo.toml").exists():
        raise RuntimeError(f"Not an agent-browser Rust source tree: {source}")
    check_reviewed_sites(source)
    native = source / "cli/src/native"
    browser = native / "browser.rs"
    actions = native / "actions.rs"
    state = native / "state.rs"
    chrome = native / "cdp/chrome.rs"
    commands = source / "cli/src/commands.rs"
    output = source / "cli/src/output.rs"

    install_browse_module(source)
    guard_group_cleanup(source)

    # Owned launcher hook and its protocol probe.
    replace_once(chrome, "    let mut cmd = Command::new(chrome_path);\n", """    let mut cmd = match crate::native::browse::chrome_command(chrome_path) {
        Ok(cmd) => cmd,
        Err(error) => {
            cleanup_temp_dir(&temp_user_data_dir);
            return Err(error);
        }
    };
""")
    replace_once(source / "cli/src/main.rs", "fn main() {\n", """fn main() {
    if native::browse::owned_launch_protocol_probe() {
        return;
    }
""")

    for path, anchor in [
        (browser, '            .send_command_no_params("Runtime.enable", Some(session_id))\n            .await?;'),
        (browser, '            .send_command_no_params("Runtime.enable", None)\n            .await?;'),
        (actions, '        .send_command_no_params("Runtime.enable", Some(session_id))\n        .await?;'),
        (state, '        .send_command_no_params("Runtime.enable", Some(temp_session))\n        .await?;'),
    ]:
        disable = anchor.replace('"Runtime.enable"', '"Runtime.disable"')
        client = '        self.client\n' if path == browser else '    client\n'
        if path == browser:
            # Domain initialization enables Page first. Frame context lookup
            # also enables Runtime since v0.45.0 and keeps upstream behavior.
            page_enable = anchor.replace('"Runtime.enable"', '"Page.enable"')
            anchor = page_enable + '\n' + client + anchor
        replace_once(path, anchor, anchor + '\n' + client + disable)

    # Restore the client hints blanked by the headless --user-agent switch on
    # every page and cross-origin iframe target before it resumes.
    for session in ['Some(session_id)', 'None']:
        anchor = f'            .send_command_no_params("Runtime.disable", {session})\n            .await?;\n'
        replace_once(browser, anchor,
                     anchor + f'        super::browse::restore_client_hints(&self.client, {session}).await;\n')

    # Prefer stable Chrome on the supported hosts over cached Chrome for Testing.
    replace_once(chrome,
        '        None => find_chrome().ok_or_else(|| {',
        '        None => crate::native::browse::default_chrome().or_else(find_chrome).ok_or_else(|| {')

    # Restore Chrome's normal popup policy. Explicit caller arguments can still
    # opt into disabling it; arbitrary page scripts should not open popups.
    replace_once(chrome, '        "--disable-popup-blocking".to_string(),\n', '')

    # Launch defaults at the actual Chrome launch, not the CLI parser, so every
    # launch path keeps them. Explicit arguments and user agents still win.
    effective = '    let effective_options = resolved_options.as_ref().unwrap_or(options);\n'
    replace_once(chrome, effective,
                 effective + '    let browse_options = crate::native::browse::launch_options(effective_options, &chrome_path);\n')
    replace_once(chrome,
        '        match try_launch_chrome(&chrome_path, effective_options, budget) {',
        '        match try_launch_chrome(&chrome_path, &browse_options, budget) {')

    # Upstream v0.41.2 moved the constant from daemon.rs to session_settings.
    # Preserve its newer idle-shutdown exemptions and override semantics.
    replace_once_across([native / "daemon.rs", source / "cli/src/session_settings/running.rs"],
        'pub const DEFAULT_IDLE_TIMEOUT_MS: u64 = 60 * 60 * 1000;',
        'pub const DEFAULT_IDLE_TIMEOUT_MS: u64 = 15 * 60 * 1000;')

    # Run `eval` in an isolated world by default so page scripts cannot observe
    # it. `eval --main-world` keeps upstream's page-world evaluation.
    replace_once(commands,
        '        "eval" => {\n            // Check for flags: -b/--base64 or --stdin\n',
        '        "eval" => {\n'
        '            let (browse_main_world, rest) = crate::native::browse::take_main_world_flag(&rest);\n'
        '            // Check for flags: -b/--base64 or --stdin\n')
    replace_once(commands,
        '            Ok(json!({ "id": id, "action": "evaluate", "script": script }))\n',
        '''            let mut browse_cmd = json!({ "id": id, "action": "evaluate", "script": script });
            if browse_main_world {
                browse_cmd["mainWorld"] = json!(true);
            }
            Ok(browse_cmd)
''')
    replace_once(output,
        'Options:\n  -b, --base64         Decode script from base64 (avoids shell escaping issues)\n',
        'Options:\n'
        '  --main-world         Run in the page\'s own JavaScript world (browse build default:\n'
        '                       an isolated world that shares the DOM but not page globals).\n'
        '                       Must come first, e.g. eval --main-world -b <base64>\n'
        '  -b, --base64         Decode script from base64 (avoids shell escaping issues)\n')
    # Frame scope covers every CDP engine since v0.45.1; browse::wants_isolated_eval
    # keeps the isolated world Chrome-only.
    frame_filter = ('    let frame_id = state\n        .active_frame_id\n        .clone()\n'
                    '        .filter(|_| state.supports_frame_scope());\n    let (result, origin) = match frame_id {\n')
    replace_once(actions, frame_filter,
                 '    let browse_isolated = super::browse::wants_isolated_eval(cmd, &state.engine);\n' + frame_filter)
    replace_once(actions,
        '            let result = if host.is_dedicated_session {\n',
        '''            let result = if browse_isolated {
                let mgr = state.browser.as_ref().ok_or("Browser not launched")?;
                super::browse::isolated_evaluate_in_frame(mgr, &host.session_id, &frame_id, script)
                    .await?
            } else if host.is_dedicated_session {
''')
    replace_once(actions,
        '            let result = mgr.evaluate_remote_object(script).await?;\n            let url = mgr.get_url().await.unwrap_or_default();\n',
        '''            let result = if browse_isolated {
                super::browse::isolated_evaluate(mgr, script).await?
            } else {
                mgr.evaluate_remote_object(script).await?
            };
            let url = mgr.get_url().await.unwrap_or_default();
''')


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit('Usage: patch_upstream.py /path/to/upstream-source')
    try:
        patch(Path(sys.argv[1]).resolve())
    except Exception as error:
        sys.exit(f'FAIL CLOSED: {error}')

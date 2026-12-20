"""Regression tests for the strict upstream patch and timeout relocation."""
import os
from pathlib import Path
import tempfile
import unittest

from patch_upstream import patch, replace_once_across


OLD = "pub const DEFAULT_IDLE_TIMEOUT_MS: u64 = 60 * 60 * 1000;"
NEW = "pub const DEFAULT_IDLE_TIMEOUT_MS: u64 = 15 * 60 * 1000;"


class TimeoutPatchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.daemon = root / "daemon.rs"
        self.running = root / "running.rs"

    def test_legacy_definition(self):
        self.daemon.write_text(OLD)
        self.running.write_text("// absent in older upstream")
        replace_once_across([self.daemon, self.running], OLD, NEW)
        self.assertEqual(self.daemon.read_text(), NEW)
        self.assertNotIn(NEW, self.running.read_text())

    def test_relocated_definition(self):
        self.daemon.write_text("use crate::session_settings::DEFAULT_IDLE_TIMEOUT_MS;")
        self.running.write_text(OLD)
        replace_once_across([self.daemon, self.running], OLD, NEW)
        self.assertEqual(self.running.read_text(), NEW)
        self.assertNotIn(NEW, self.daemon.read_text())

    def test_missing_definition_fails_without_writing(self):
        self.daemon.write_text("// refactored")
        self.running.write_text("// refactored")
        with self.assertRaisesRegex(RuntimeError, "expected 1 anchor, found 0"):
            replace_once_across([self.daemon, self.running], OLD, NEW)
        self.assertEqual(self.daemon.read_text(), "// refactored")

    def test_duplicate_definitions_fail_without_writing(self):
        self.daemon.write_text(OLD)
        self.running.write_text(OLD)
        with self.assertRaisesRegex(RuntimeError, "expected 1 anchor, found 2"):
            replace_once_across([self.daemon, self.running], OLD, NEW)
        self.assertEqual(self.daemon.read_text(), OLD)
        self.assertEqual(self.running.read_text(), OLD)


class FailClosedTests(unittest.TestCase):
    def test_every_mismatch_is_reported_and_patch_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "cli/src/native").mkdir(parents=True)
            (root / "cli/Cargo.toml").write_text("[package]\n")
            (root / "cli/src/main.rs").write_text("// refactored\n")
            with self.assertRaisesRegex(RuntimeError, r"patch anchor\(s\) did not match") as caught:
                patch(root)
            lines = str(caught.exception).splitlines()[1:]
            self.assertGreater(len(lines), 10)
            self.assertTrue(any("cli/src/main.rs: expected 1 anchor, found 0" in line for line in lines))
            self.assertTrue(any("Patch target missing" in line for line in lines))

    def test_outside_patch_a_mismatch_raises_at_once(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "a.rs"
            path.write_text("// refactored")
            with self.assertRaisesRegex(RuntimeError, "expected 1 anchor, found 0"):
                replace_once_across([path], OLD, NEW)


class PatchedSourceTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("PATCHED_UPSTREAM_ROOT"), "No patched tree")
    def test_expected_patches_remain_present(self):
        root = Path(os.environ["PATCHED_UPSTREAM_ROOT"]) / "cli/src"
        daemon = (root / "native/daemon.rs").read_text()
        running = (root / "session_settings/running.rs")
        timeout_sources = [daemon, running.read_text() if running.exists() else ""]
        self.assertEqual(sum(text.count(NEW) for text in timeout_sources), 1)
        self.assertEqual(sum(text.count(OLD) for text in timeout_sources), 0)
        self.assertIn("DEFAULT_IDLE_TIMEOUT_MS", daemon)

        for name, session in [
            ("browser.rs", "Some(session_id)"),
            ("browser.rs", "None"),
            ("actions.rs", "Some(session_id)"),
            ("state.rs", "Some(temp_session)"),
        ]:
            content = (root / "native" / name).read_text()
            client = "self.client" if name == "browser.rs" else "client"
            def call(method):
                return f'{client} .send_command_no_params("{method}", {session}) .await?;'

            calls = [call("Runtime.enable"), call("Runtime.disable")]
            normalized = " ".join(content.split())
            self.assertEqual(normalized.count(" ".join(calls)), 1, (name, session))
            if name == "browser.rs":
                self.assertIn(" ".join([call("Page.enable"), *calls]), normalized)

        chrome = (root / "native/cdp/chrome.rs").read_text()
        self.assertRegex(chrome, r"browse_default_chrome\(\)\s*\.or_else\(find_chrome\)")
        for preserved in [
            "let mut browse_options = effective_options.clone();",
            "browse_options.effectively_headless()",
            "browse_options.user_agent.is_none()",
            "try_launch_chrome(&chrome_path, &browse_options, budget)",
        ]:
            self.assertIn(preserved, chrome)
        self.assertIn("browse_set_launch_user_agent(browse_launch_ua);", chrome)
        self.assertIn("const BROWSE_VERSION_PROBE_TIMEOUT: Duration", chrome)
        self.assertIn("fn test_browse_version_probe_is_bounded()", chrome)

        browser = " ".join((root / "native/browser.rs").read_text().split())
        self.assertEqual(browser.count("super::cdp::chrome::browse_user_agent_override(&self.client)"), 2)

        commands = (root / "commands.rs").read_text()
        self.assertIn('rest.first() == Some(&"--main-world")', commands)
        self.assertIn('browse_cmd["mainWorld"] = json!(true);', commands)
        actions = " ".join((root / "native/actions.rs").read_text().split())
        self.assertIn("browse_isolated_evaluate(mgr, script)", actions)
        self.assertIn("&& engine_has_chrome_extensions(&state.engine);", actions)
        self.assertEqual(actions.count("let result = if browse_isolated {"), 2)

        # Process-group cleanup signals only while the direct child is unreaped.
        guard = "if !matches!(child.try_wait(), Ok(None)) { return; }"
        chrome_flat = " ".join(chrome.split())
        self.assertIn("pub fn kill(&mut self) { if !matches!(self.child.try_wait(), Ok(None)) { return; }",
                      chrome_flat)
        self.assertIn("fn terminate_launched_chrome(child: &mut Child) { " + guard, chrome_flat)
        self.assertIn("if let Some(pgid) = self.pgid.filter(|_| browse_owns_group) {", chrome)
        self.assertIn("fn reaped_chrome_process_kill_and_wait_cannot_signal_a_reused_group_id()", chrome)
        for name, signature in [("native/browser_process.rs", "pub(crate) fn kill_process_tree(child: &mut Child) {"),
                                ("native/bidi/firefox.rs", "pub(crate) fn kill_tree(child: &mut Child) {")]:
            flat = " ".join((root / name).read_text().split())
            self.assertIn(signature + " " + guard, flat, name)
        self.assertIn('std::env::var_os("AGENT_BROWSER_OWNED_LAUNCHER")', chrome)
        self.assertIn('println!("owned-launch-v1");', (root / "main.rs").read_text())


if __name__ == "__main__":
    unittest.main()

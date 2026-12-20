"""Regression tests for the strict upstream patch and timeout relocation."""
import os
from pathlib import Path
import tempfile
import unittest

from patch_upstream import (BROWSE_MODULE, check_reviewed_sites, non_test_source, patch,
                            patch_digest, replace_once_across)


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
            with self.assertRaisesRegex(RuntimeError, r"patch check\(s\) failed") as caught:
                patch(root)
            lines = str(caught.exception).splitlines()[1:]
            self.assertGreater(len(lines), 10)
            self.assertTrue(any("cli/src/main.rs: expected 1 anchor, found 0" in line for line in lines))
            self.assertTrue(any("Patch target missing" in line for line in lines))
            self.assertTrue(any("Unreviewed upstream sites for '\"Runtime.enable\"'" in line for line in lines))

    def test_outside_patch_a_mismatch_raises_at_once(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "a.rs"
            path.write_text("// refactored")
            with self.assertRaisesRegex(RuntimeError, "expected 1 anchor, found 0"):
                replace_once_across([path], OLD, NEW)


class ReviewedSiteTests(unittest.TestCase):
    def test_test_only_items_are_not_counted(self):
        source = "\n".join([
            'fn real() { send("Runtime.enable"); }',
            "#[cfg(test)]",
            "mod tests {",
            '    fn fake() { send("Runtime.enable"); }',
            "}",
            "impl X {",
            "    #[cfg(all(test, unix))]",
            "    pub fn for_test() {",
            '        send("Runtime.enable");',
            "    }",
            "}",
            "#[cfg(test)]",
            "mod extra;",
            'fn tail() { send("Runtime.enable"); }',
        ])
        kept = non_test_source(source)
        self.assertEqual(kept.count('"Runtime.enable"'), 2)
        self.assertIn("fn tail()", kept)

    def test_a_new_upstream_site_fails_with_its_file(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            native = root / "cli/src/native"
            native.mkdir(parents=True)
            (native / "browser.rs").write_text('send("Runtime.enable");\n')
            (native / "fresh.rs").write_text('send("Runtime.enable");\n#[cfg(test)]\nmod tests {\n    x("Runtime.enable");\n}\n')
            (native / "tests.rs").write_text('send("Runtime.enable");\n')
            reviewed = {'"Runtime.enable"': ({"native/browser.rs": 1}, "needs Runtime.disable")}
            with self.assertRaisesRegex(RuntimeError, r"native/fresh.rs 0 -> 1\. Review them \(needs Runtime.disable\)"):
                check_reviewed_sites(root, reviewed)
            (native / "fresh.rs").unlink()
            check_reviewed_sites(root, reviewed)

    def test_package_digest_covers_the_browse_module(self):
        self.assertTrue(BROWSE_MODULE.is_file())
        self.assertRegex(patch_digest(), r"^[0-9a-f]{64}$")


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

        native = root / "native"
        self.assertEqual((native / "browse.rs").read_text(), BROWSE_MODULE.read_text())
        self.assertIn("pub(crate) mod browse;", (native / "mod.rs").read_text())

        chrome = (native / "cdp/chrome.rs").read_text()
        self.assertRegex(chrome, r"crate::native::browse::default_chrome\(\)\s*\.or_else\(find_chrome\)")
        self.assertRegex(chrome, r"let browse_options =\s*crate::native::browse::launch_options\(effective_options, &chrome_path\);")
        self.assertIn("try_launch_chrome(&chrome_path, &browse_options, budget)", chrome)
        self.assertNotIn('"--disable-popup-blocking".to_string(),', chrome)
        self.assertRegex(chrome, r"let mut cmd = match crate::native::browse::chrome_command\(chrome_path\)")

        browser = " ".join((native / "browser.rs").read_text().split())
        for session in ["Some(session_id)", "None"]:
            self.assertIn(f"super::browse::restore_client_hints(&self.client, {session}).await;", browser)

        commands = " ".join((root / "commands.rs").read_text().split())
        self.assertIn("let (browse_main_world, rest) = crate::native::browse::take_main_world_flag(&rest);", commands)
        self.assertIn('browse_cmd["mainWorld"] = json!(true);', commands)
        actions = " ".join((native / "actions.rs").read_text().split())
        self.assertIn("let browse_isolated = super::browse::wants_isolated_eval(cmd, &state.engine);", actions)
        self.assertEqual(actions.count("let result = if browse_isolated {"), 2)
        self.assertIn("super::browse::isolated_evaluate(mgr, script)", actions)
        self.assertIn("super::browse::isolated_evaluate_in_frame(", actions)
        self.assertIn("native::browse::owned_launch_protocol_probe()", (root / "main.rs").read_text())

        # Process-group cleanup signals only while the direct child is unreaped.
        guard = "if !matches!(child.try_wait(), Ok(None)) { return; }"
        chrome_flat = " ".join(chrome.split())
        self.assertIn("pub fn kill(&mut self) { if !matches!(self.child.try_wait(), Ok(None)) { return; }",
                      chrome_flat)
        self.assertIn("fn terminate_launched_chrome(child: &mut Child) { " + guard, chrome_flat)
        self.assertIn("if let Some(pgid) = self.pgid.filter(|_| browse_owns_group) {", chrome)
        for name, signature in [("browser_process.rs", "pub(crate) fn kill_process_tree(child: &mut Child) {"),
                                ("bidi/firefox.rs", "pub(crate) fn kill_tree(child: &mut Child) {")]:
            flat = " ".join((native / name).read_text().split())
            self.assertIn(signature + " " + guard, flat, name)

if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Exercise the embedded Flatpak bootstrap offline with persistent stub state."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
APPS = ["app.zen_browser.zen", "com.github.tchx84.Flatseal", "io.github.kolunmi.Bazaar"]


def heredoc(destination):
    return re.search(r"COPY <<-'EOF' " + re.escape(destination) + r"\n(.*?)\nEOF",
                     (ROOT / "desktop/Containerfile").read_text(), re.DOTALL).group(1)


class FlatpakBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.work = Path(self.temporary.name)
        tools = self.work / "bin"
        tools.mkdir()
        stub = tools / "flatpak"
        stub.write_text('''#!/usr/bin/env python3
import json, os
from pathlib import Path
import sys
state = Path(os.environ['TEST_STATE'])
installed = set(json.loads(state.read_text())) if state.exists() else set()
args = sys.argv[1:]
with open(os.environ['TEST_LOG'], 'a') as log:
    log.write(json.dumps(args) + '\\n')
action = args[0]
failed = Path(os.environ['TEST_FAILED'])
match = os.environ.get('FAIL_MATCH', '')
if match and action != 'info' and match in ' '.join(args) and not failed.exists():
    failed.touch()
    sys.exit(1)
if action == 'info':
    sys.exit(0 if args[-1] in installed else 1)
if action == 'install' and args[-1] != os.environ.get('SKIP_RECORD'):
    installed.add(args[-1])
    state.write_text(json.dumps(sorted(installed)))
''')
        stub.chmod(0o755)
        self.state = self.work / "installed.json"
        self.log = self.work / "commands.jsonl"
        self.marker = self.work / "bootsy/flatpak-defaults-v1.complete"
        self.environment = dict(os.environ, PATH=f"{tools}:{os.environ['PATH']}",
                                TEST_STATE=str(self.state), TEST_LOG=str(self.log),
                                TEST_FAILED=str(self.work / "failed-once"))

    def run_bootstrap(self, failure=""):
        script = heredoc("/usr/local/bin/bootstrap-flatpak.sh").replace(
            "/var/lib/bootsy", str(self.work / "bootsy"))
        return subprocess.run(["bash", "-c", script],
                              env=dict(self.environment, FAIL_MATCH=failure),
                              capture_output=True, text=True, timeout=5)

    def installed(self):
        return set(json.loads(self.state.read_text())) if self.state.exists() else set()

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def test_fresh_install_marks_completion_only_after_all_apps(self):
        result = self.run_bootstrap()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.installed(), set(APPS))
        self.assertTrue(self.marker.exists())
        for call in self.calls():
            self.assertIn("--system", call)
        self.assertEqual(self.calls()[-1], ["info", "--system", APPS[-1]])

    def test_zen_already_present_does_not_skip_remaining_apps(self):
        self.state.write_text(json.dumps([APPS[0]]))
        self.assertEqual(self.run_bootstrap().returncode, 0)
        self.assertEqual(self.installed(), set(APPS))
        self.assertTrue(self.marker.exists())
        installs = [call[-1] for call in self.calls() if call[0] == "install"]
        self.assertEqual(installs, APPS[1:])

    def test_partial_install_retries_without_reinstalling_completed_apps(self):
        result = self.run_bootstrap(APPS[1])
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.installed(), {APPS[0]})
        result = self.run_bootstrap(APPS[1])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.marker.exists())
        self.assertEqual(self.installed(), set(APPS))
        self.assertEqual(sum(call[0] == "install" and call[-1] == APPS[0]
                             for call in self.calls()), 1)

    def test_success_exit_without_installed_app_does_not_mark_completion(self):
        self.environment["SKIP_RECORD"] = APPS[1]
        self.assertNotEqual(self.run_bootstrap().returncode, 0)
        self.assertFalse(self.marker.exists())
        del self.environment["SKIP_RECORD"]
        self.assertEqual(self.run_bootstrap().returncode, 0)
        self.assertTrue(self.marker.exists())

    def test_remote_failure_leaves_no_marker_and_is_retryable(self):
        self.assertNotEqual(self.run_bootstrap("remote-add").returncode, 0)
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.installed(), set())
        self.assertEqual(self.run_bootstrap("remote-add").returncode, 0)
        self.assertTrue(self.marker.exists())

    def test_all_apps_present_without_marker_can_complete(self):
        self.state.write_text(json.dumps(APPS))
        self.assertEqual(self.run_bootstrap().returncode, 0)
        self.assertTrue(self.marker.exists())
        self.assertFalse(any(call[0] == "install" for call in self.calls()))

    def test_completed_provisioning_does_not_undo_user_removals(self):
        self.assertEqual(self.run_bootstrap().returncode, 0)
        self.state.write_text("[]")
        before = self.calls()
        self.assertEqual(self.run_bootstrap().returncode, 0)
        self.assertEqual(self.calls(), before)
        self.assertEqual(self.installed(), set())

    def test_service_uses_versioned_marker_and_bounded_retries(self):
        unit = heredoc("/usr/lib/systemd/system/flatpak-bootstrap.service")
        self.assertIn("ConditionPathExists=!/var/lib/bootsy/flatpak-defaults-v1.complete", unit)
        self.assertNotIn("zen.desktop", unit)
        self.assertIn("StartLimitIntervalSec=1h", unit)
        self.assertIn("StartLimitBurst=3", unit)
        self.assertIn("Restart=on-failure", unit)
        self.assertIn("RestartSec=30s", unit)
        self.assertIn("TimeoutStartSec=15min", unit)

    def test_embedded_script_has_valid_shell_syntax(self):
        result = subprocess.run(["bash", "-n"],
                                input=heredoc("/usr/local/bin/bootstrap-flatpak.sh"),
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()

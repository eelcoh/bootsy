#!/usr/bin/env python3
"""Run the actual Containerfile heredoc scripts with offline command stubs."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def heredoc(destination):
    text = (ROOT / "server/Containerfile").read_text()
    return re.search(r"COPY <<-'EOF' " + re.escape(destination) +
                     r"\n(.*?)\nEOF", text, re.DOTALL).group(1)


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.work = Path(self.temporary.name)
        self.tools = self.work / "bin"
        self.tools.mkdir()
        self.log = self.work / "commands.jsonl"
        self.version = self.work / "version"
        self.version.write_text("v1.0.0")
        self.source = self.work / "source"
        (self.source / "hack").mkdir(parents=True)
        stub = '''#!/usr/bin/env python3
import json, os
from pathlib import Path
import sys
name = Path(sys.argv[0]).name
args = sys.argv[1:]
with open(os.environ['TEST_LOG'], 'a') as log:
    log.write(json.dumps([name] + args) + '\\n')
# Simulate a partial install or a transient readiness failure once.
match = os.environ.get('FAIL_MATCH', '')
failed = Path(os.environ['FAIL_MARKER'])
if match and match in ' '.join([name] + args) and not failed.exists():
    failed.touch()
    sys.exit(1)
'''
        for path in [self.tools / "kubectl", self.tools / "curl",
                     self.tools / "go", self.tools / "sleep",
                     self.source / "hack/install-ate.sh", self.source / "hack/ko.sh"]:
            path.write_text(stub)
            path.chmod(0o755)
        self.environment = dict(os.environ, PATH=f"{self.tools}:{os.environ['PATH']}",
                                TEST_LOG=str(self.log),
                                FAIL_MARKER=str(self.work / "failed-once"))

    def run_bootstrap(self, kind, failure=""):
        script = heredoc(f"/usr/local/bin/bootstrap-{kind}.sh")
        script = script.replace("/etc/kubevirt-version", str(self.version))
        script = script.replace("/etc/agent-substrate-version", str(self.version))
        script = script.replace("/var/lib/agent-substrate", str(self.work / "state"))
        script = script.replace("/opt/agent-substrate", str(self.source))
        environment = dict(self.environment, FAIL_MATCH=failure)
        return subprocess.run(["bash", "-c", script], env=environment,
                              capture_output=True, text=True, timeout=10)

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def commands(self):
        return [" ".join(call) for call in self.calls()]

    def test_kubevirt_existing_namespace_still_reconciles_and_waits(self):
        result = self.run_bootstrap("kubevirt")
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = self.commands()
        operator = next(i for i, call in enumerate(commands)
                        if "apply" in call and "kubevirt-operator.yaml" in call)
        established = next(i for i, call in enumerate(commands)
                           if "condition=Established" in call)
        custom = next(i for i, call in enumerate(commands)
                      if "apply" in call and "kubevirt-cr.yaml" in call)
        available = next(i for i, call in enumerate(commands)
                         if "condition=Available" in call)
        self.assertLess(operator, established)
        self.assertLess(established, custom)
        self.assertLess(custom, available)
        self.assertTrue(all("create -f" not in call for call in commands))
        self.assertIn("v1.0.0/kubevirt-operator.yaml", commands[operator])
        observed = next(i for i, call in enumerate(commands)
                        if "observedKubeVirtVersion}=v1.0.0" in call)
        self.assertLess(custom, observed)
        self.assertLess(observed, available)

    def test_kubevirt_partial_failures_are_retried_not_skipped(self):
        for failure in ["kubevirt-operator.yaml", "condition=Established",
                        "deployment/virt-operator", "kubevirt-cr.yaml",
                        "observedKubeVirtVersion", "condition=Available"]:
            with self.subTest(failure=failure):
                (self.work / "failed-once").unlink(missing_ok=True)
                result = self.run_bootstrap("kubevirt", failure)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("bootstrap complete", result.stdout)
                result = self.run_bootstrap("kubevirt", failure)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("bootstrap complete", result.stdout)

    def test_kubevirt_new_image_version_reconciles_new_manifests(self):
        self.assertEqual(self.run_bootstrap("kubevirt").returncode, 0)
        self.version.write_text("v2.0.0")
        self.assertEqual(self.run_bootstrap("kubevirt").returncode, 0)
        self.assertTrue(any("v2.0.0/kubevirt-operator.yaml" in c for c in self.commands()))

    def test_substrate_existing_namespace_reconciles_crds_and_workloads(self):
        result = self.run_bootstrap("agent-substrate")
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = self.commands()
        generated = commands.index("go generate ./api/v1alpha1 ./internal/controllers")
        applied = commands.index("ko.sh apply -f manifests/ate-install/generated")
        installed = commands.index("install-ate.sh --deploy-ate-system")
        self.assertLess(generated, applied)
        self.assertLess(applied, installed)
        for name in ["deployment/ate-api-server-deployment", "deployment/ate-controller",
                     "deployment/atenet-router", "deployment/dns",
                     "daemonset/atelet", "statefulset/valkey-cluster"]:
            self.assertTrue(any("rollout status " + name in call for call in commands), name)
        self.assertTrue(any("condition=complete job/valkey-cluster-init" in call
                            for call in commands))
        self.assertTrue((self.work / "state/v1.0.0/.source-ready").exists())

    def test_substrate_partial_failures_are_retried(self):
        for failure in ["ko.sh apply", "install-ate.sh --deploy-ate-system",
                        "rollout status deployment/ate-api-server-deployment"]:
            with self.subTest(failure=failure):
                (self.work / "failed-once").unlink(missing_ok=True)
                result = self.run_bootstrap("agent-substrate", failure)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("control plane ready", result.stdout)
                result = self.run_bootstrap("agent-substrate", failure)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("control plane ready", result.stdout)

    def test_substrate_repeated_runs_and_version_changes(self):
        self.assertEqual(self.run_bootstrap("agent-substrate").returncode, 0)
        self.assertEqual(self.run_bootstrap("agent-substrate").returncode, 0)
        self.version.write_text("v2.0.0")
        self.assertEqual(self.run_bootstrap("agent-substrate").returncode, 0)
        self.assertTrue((self.work / "state/v2.0.0/.source-ready").exists())
        self.assertEqual(self.commands().count("install-ate.sh --deploy-ate-system"), 3)

    def test_embedded_shell_scripts_are_valid(self):
        for kind in ["kubevirt", "agent-substrate"]:
            result = subprocess.run(["bash", "-n"],
                                    input=heredoc(f"/usr/local/bin/bootstrap-{kind}.sh"),
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_services_allow_rollouts_but_retry_failed_attempts(self):
        for kind in ["kubevirt", "agent-substrate"]:
            unit = heredoc(f"/usr/lib/systemd/system/{kind}-bootstrap.service")
            self.assertIn("Restart=on-failure", unit)
            self.assertIn("RestartSec=30s", unit)
            self.assertRegex(unit, r"TimeoutStartSec=[1-9][0-9]*min")
            self.assertNotIn("TimeoutStartSec=0", unit)


if __name__ == "__main__":
    unittest.main()

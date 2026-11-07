#!/usr/bin/env python3
"""Offline regression checks; no root, container runtime, or disk writes needed."""
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class BackupTests(unittest.TestCase):
    def test_example_config_reaches_backup_and_retention(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            config = work / "backup.conf"
            config.write_text((ROOT / "server/config/backup.conf.example").read_text())
            tools = work / "bin"
            tools.mkdir()
            # Do not invoke postgres, contact a repository, or prune real data.
            (tools / "runuser").write_text("#!/bin/bash\nprintf 'test database dump\\n'\n")
            (tools / "restic").write_text(
                "#!/usr/bin/env python3\n"
                "import json, os, sys\n"
                "with open(os.environ['TEST_LOG'], 'a') as log:\n"
                "    log.write(json.dumps({'args': sys.argv[1:], 'repo': "
                "os.environ.get('RESTIC_REPOSITORY'), 'password': "
                "os.environ.get('RESTIC_PASSWORD_FILE')}) + '\\n')\n"
            )
            for tool in tools.iterdir():
                tool.chmod(0o755)
            # Only redirect fixed host paths; execute the production script body.
            script = (ROOT / "server/bin/bootsy-backup").read_text().replace(
                "config=/etc/bootsy/backup.conf", f"config={config}"
            ).replace("dump_dir=/var/lib/bootsy-backup", f"dump_dir={work / 'dump'}")
            environment = {key: value for key, value in os.environ.items()
                           if not key.startswith("RESTIC_")}
            environment.update(PATH=f"{tools}:{os.environ['PATH']}",
                               TEST_LOG=str(work / "calls.jsonl"))
            subprocess.run(["bash", "-c", script], env=environment, check=True,
                           capture_output=True, text=True)
            calls = [json.loads(line) for line in
                     (work / "calls.jsonl").read_text().splitlines()]
            self.assertEqual([call["args"][0] for call in calls], ["backup", "forget"])
            for call in calls:
                self.assertEqual(call["repo"], "sftp:user@backup-host:/srv/restic/bootsy")
                self.assertEqual(call["password"], "/etc/bootsy/restic-password")


class KubeconfigTests(unittest.TestCase):
    @staticmethod
    def profile():
        containerfile = (ROOT / "server/Containerfile").read_text()
        return re.search(
            r"COPY <<-'EOF' /etc/profile.d/k3s-kubeconfig.sh\n(.*?)\nEOF",
            containerfile, re.DOTALL).group(1)

    def test_admin_kubeconfig_is_created_root_only(self):
        containerfile = (ROOT / "server/Containerfile").read_text()
        self.assertIn("--write-kubeconfig-mode=600", containerfile)
        self.assertNotIn("--write-kubeconfig-mode=644", containerfile)

    def test_profile_only_sets_admin_kubeconfig_for_root(self):
        for uid, initial, expected in [
                (0, None, "/etc/rancher/k3s/k3s.yaml"),
                (1000, None, "unset"),
                (1000, "/home/user/scoped.yaml", "/home/user/scoped.yaml")]:
            with self.subTest(uid=uid, initial=initial):
                environment = dict(os.environ)
                environment.pop("KUBECONFIG", None)
                if initial is not None:
                    environment["KUBECONFIG"] = initial
                script = (f'id() {{ printf "{uid}\\n"; }}\n' + self.profile()
                          + '\nprintenv KUBECONFIG || printf "unset\\n"\n')
                result = subprocess.run(["bash", "-c", script], env=environment,
                                        check=True, capture_output=True, text=True)
                self.assertEqual(result.stdout.strip(), expected)

    def test_health_check_explicitly_uses_local_admin_config(self):
        with tempfile.TemporaryDirectory() as temporary:
            tools = Path(temporary)
            for name in ["systemctl", "curl"]:
                (tools / name).write_text("#!/bin/bash\nexit 0\n")
            (tools / "kubectl").write_text(
                '#!/bin/bash\nprintf "%s\\n" "$KUBECONFIG" > "$TEST_LOG"\n')
            for tool in tools.iterdir():
                tool.chmod(0o755)
            environment = dict(os.environ,
                               PATH=f"{tools}:{os.environ['PATH']}",
                               KUBECONFIG="/unrelated/cluster.yaml",
                               TEST_LOG=str(tools / "config-used"))
            subprocess.run(["bash", str(ROOT / "server/bin/bootsy-health")],
                           env=environment, check=True, capture_output=True, text=True)
            self.assertEqual((tools / "config-used").read_text().strip(),
                             "/etc/rancher/k3s/k3s.yaml")


class CockpitTests(unittest.TestCase):
    def test_socket_resets_inherited_listeners_and_binds_only_loopback(self):
        dropin = ROOT / "server/systemd/cockpit.socket.d/10-loopback.conf"
        listeners = [line.split("=", 1)[1].strip()
                     for line in dropin.read_text().splitlines()
                     if line.startswith("ListenStream=")]
        self.assertEqual(listeners, ["", "127.0.0.1:9090", "[::1]:9090"])
        self.assertIn("[Socket]", dropin.read_text())
        self.assertIn("BindIPv6Only=ipv6-only", dropin.read_text())
        self.assertIn("COPY server/systemd/ /usr/lib/systemd/system/",
                      (ROOT / "server/Containerfile").read_text())


if __name__ == "__main__":
    unittest.main()

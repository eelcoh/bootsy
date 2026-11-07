#!/usr/bin/env python3
"""Installer configuration round trips and secret handling, without disk access."""
import base64
import ctypes
import ctypes.util
import importlib.util
import json
import os
from pathlib import Path
import shlex
import struct
import subprocess
import sys
import tempfile
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts/lib/installer_config.py"


def public_key(comment="test key"):
    kind = b"ssh-ed25519"
    blob = struct.pack(">I", len(kind)) + kind + struct.pack(">I", 32) + bytes(range(32))
    return "ssh-ed25519 " + base64.b64encode(blob).decode() + " " + comment


class InstallerConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("installer_config", HELPER)
        cls.config = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.config)

    def test_toml_strings_round_trip(self):
        for value in ['quote " and backslash \\', "line\n\ttab\rreturn", "'''",
                      "emoji \U0001f642 and café", "\x00\x1f\x7f"]:
            with self.subTest(value=value):
                text = "value = " + self.config.toml_string(value)
                self.assertEqual(tomllib.loads(text)["value"], value)

    def test_password_hash_preserves_special_characters(self):
        for password in ['quote"and\\backslash', "  space\tinside  ", "café\U0001f642", "'''", "-leading"]:
            with self.subTest(password=password):
                hashed = self.config.hash_password(password)
                self.assertTrue(hashed.startswith("$6$"))
                salt = "$".join(hashed.split("$")[2:-1])
                verified = subprocess.run(["openssl", "passwd", "-6", "-salt", salt, "-stdin"],
                                          input=password.encode(), check=True,
                                          capture_output=True).stdout.decode().strip()
                self.assertEqual(hashed, verified)
                different = subprocess.run(["openssl", "passwd", "-6", "-salt", salt, "-stdin"],
                                           input=(password + "x").encode(), check=True,
                                           capture_output=True).stdout.decode().strip()
                self.assertNotEqual(hashed, different)

    def test_hash_matches_system_crypt_at_input_length_boundary(self):
        library = ctypes.util.find_library("crypt")
        if not library:
            self.skipTest("system libcrypt is unavailable")
        crypt = ctypes.CDLL(library).crypt
        crypt.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
        crypt.restype = ctypes.c_char_p
        for password in ["x" * 255, "é" * 127, '  quotes"\\and spaces\t  ']:
            with self.subTest(length=len(password.encode())):
                hashed = self.config.hash_password(password)
                self.assertEqual(crypt(password.encode(), hashed.encode()), hashed.encode())
                self.assertNotEqual(crypt((password + "x").encode(), hashed.encode()), hashed.encode())

    def test_password_hashes_use_random_salt(self):
        self.assertNotEqual(self.config.hash_password("same password"),
                            self.config.hash_password("same password"))

    def test_unsafe_or_unsupported_passwords_are_rejected(self):
        for password in ["", "first\nsecond", "first\rsecond", "nul\0byte", "x" * 256, "é" * 128]:
            with self.subTest(length=len(password)):
                with self.assertRaises(ValueError):
                    self.config.hash_password(password)

    def test_default_and_kickstart_store_only_the_hash(self):
        password = '  secret"\\with tabs\tand café  '
        hashed = self.config.hash_password(password)
        for hostname, timezone in [("", ""), ("mybox.example", "Europe/Amsterdam"),
                                   ("", "UTC"), ("mybox", "")]:
            with self.subTest(hostname=hostname, timezone=timezone):
                text = self.config.render_config("eelco", hashed, hostname, timezone,
                                                 public_key('quotes " and apostrophe \' and \\'))
                data = tomllib.loads(text)
                self.assertNotIn(password, text)
                if hostname or timezone:
                    body = data["customizations"]["installer"]["kickstart"]["contents"]
                    user = next(shlex.split(line) for line in body.splitlines()
                                if line.startswith("user "))
                    self.assertIn("--iscrypted", user)
                    self.assertIn("--password=" + hashed, user)
                    ssh = next(shlex.split(line) for line in body.splitlines()
                               if line.startswith("sshkey "))
                    self.assertEqual(ssh[2], " ".join(public_key().split()[:2]))
                else:
                    user = data["customizations"]["user"][0]
                    self.assertEqual(user["password"], hashed)
                    self.assertEqual(user["groups"], ["wheel"])

    def test_invalid_metadata_is_rejected(self):
        for username, hostname, timezone in [
                ("root", "", ""), ("-bad", "", ""), ("a\nrootpw --plaintext x", "", ""),
                ("a" * 33, "", ""), ("eelco", "bad..host", ""),
                ("eelco", "-host", ""), ("eelco", "bad\nhost", ""),
                ("eelco", "", "UTC\nrootpw x"), ("eelco", "", "../../etc/passwd"),
                ("eelco", "", "Not/A_Timezone")]:
            with self.subTest(username=username, hostname=hostname, timezone=timezone):
                with self.assertRaises(ValueError):
                    self.config.validate_options(username, hostname, timezone)

    def test_invalid_root_filesystem_is_rejected(self):
        with self.assertRaises(ValueError):
            self.config.validate_options("eelco", rootfs="ext4\\nrootpw x")

    def test_public_key_validation(self):
        canonical = " ".join(public_key().split()[:2])
        self.assertEqual(self.config.normalize_public_key(public_key() + "\n"), canonical)
        for key in ["ssh-ed25519 invalid!", public_key() + "\nrootpw x",
                    public_key().replace("ssh-ed25519 ", "ssh-rsa ", 1)]:
            with self.assertRaises(ValueError):
                self.config.normalize_public_key(key)

    def test_cli_takes_password_on_stdin_and_validates_before_output(self):
        password = 'not-an-argument"\\'
        result = subprocess.run(["python3", str(HELPER), "--username", "eelco",
                                 "--hostname", "testbox"], input=password,
                                capture_output=True, text=True, check=True)
        self.assertNotIn(password, result.stdout + result.stderr)
        tomllib.loads(result.stdout)
        for extra, secret in [(["--timezone", "../../etc/passwd"], password),
                              ([], "line1\nline2")]:
            result = subprocess.run(["python3", str(HELPER), "--username", "eelco", *extra],
                                    input=secret, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")
            self.assertNotIn(secret, result.stderr)

    def test_cli_validate_only_does_not_need_a_password(self):
        with tempfile.TemporaryDirectory() as temporary:
            key = Path(temporary) / "key.pub"
            key.write_text(public_key())
            result = subprocess.run(["python3", str(HELPER), "--username", "eelco",
                                     "--ssh-key-file", str(key), "--validate-only"],
                                    input="", capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "")

    def test_shell_secret_transport_does_not_leak_into_trace_args_or_environment(self):
        script = (ROOT / "scripts/make-installer-usb.sh").read_text()
        password_reads = script[script.index("# Never trace secret expansions"):
                                script.index('mkdir -p "$OUTPUT_DIR"')]
        generate = next(line for line in script.splitlines()
                        if line.startswith("printf '%s' \"$USER_PASSWORD\" |"))
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            wrapper = work / "python3"
            wrapper.write_text(
                f"#!{sys.executable}\n"
                "import json, os, sys\n"
                "from pathlib import Path\n"
                "Path(os.environ['TEST_LOG']).write_text(json.dumps({"
                "'args': sys.argv[1:], 'password': os.environ.get('USER_PASSWORD'), "
                "'confirmation': os.environ.get('USER_PASSWORD_CONFIRM')}))\n"
                "os.execv(sys.executable, [sys.executable, *sys.argv[1:]])\n")
            wrapper.chmod(0o755)
            config = work / "config.toml"
            password = '  unique secret"\\\\with whitespace  '
            shell = (f"CONFIG_GENERATOR={shlex.quote(str(HELPER))}\n"
                     f"CONFIG_FILE={shlex.quote(str(config))}\n"
                     "CONFIG_ARGS=(--username eelco)\nUSERNAME=eelco\n"
                     + password_reads + generate + "\nunset USER_PASSWORD\n")
            environment = dict(os.environ, PATH=f"{work}:{os.environ['PATH']}",
                               USER_PASSWORD="inherited", USER_PASSWORD_CONFIRM="inherited",
                               TEST_LOG=str(work / "transport.json"))
            result = subprocess.run(["bash", "-eux", "-c", shell], env=environment,
                                    input=password + "\n" + password + "\n",
                                    capture_output=True, text=True, check=True)
            transport = (work / "transport.json").read_text()
            self.assertNotIn(password, result.stdout + result.stderr + transport + config.read_text())
            recorded = json.loads(transport)
            self.assertIsNone(recorded["password"])
            self.assertIsNone(recorded["confirmation"])
            hashed = tomllib.loads(config.read_text())["customizations"]["user"][0]["password"]
            salt = "$".join(hashed.split("$")[2:-1])
            verified = subprocess.run(["openssl", "passwd", "-6", "-salt", salt, "-stdin"],
                                      input=password.encode(), check=True,
                                      capture_output=True).stdout.decode().strip()
            self.assertEqual(hashed, verified)

    def test_shell_validates_before_unmount_and_uses_stdin(self):
        script = (ROOT / "scripts/make-installer-usb.sh").read_text()
        self.assertLess(script.index("--validate-only"), script.index('umount "/dev/$part"'))
        self.assertIn('printf \'%s\' "$USER_PASSWORD" | python3 "$CONFIG_GENERATOR"', script)
        self.assertNotIn('password = "$USER_PASSWORD"', script)
        self.assertNotIn('--password="${USER_PASSWORD}"', script)


if __name__ == "__main__":
    unittest.main()

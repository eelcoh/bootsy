#!/usr/bin/env python3
"""Validate installer metadata and emit TOML; read the password only on stdin.

The small TOML schema contains only strings and a fixed array. JSON basic-string
escaping is also valid TOML after escaping DEL; round-trip every result with
tomllib rather than interpolating user input into TOML or Kickstart syntax.
"""
import argparse
import base64
import binascii
import json
from pathlib import Path
import re
import secrets
import struct
import subprocess
import sys
import tomllib
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

HASH_PATTERN = r"\$6\$rounds=100000\$[./0-9A-Za-z]{16}\$[./0-9A-Za-z]{86}"


def toml_string(value):
    # Reject surrogate code points; TOML requires Unicode scalar values.
    value.encode("utf-8")
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007F")


def validate_options(username, hostname="", timezone="", rootfs="ext4"):
    if (not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", username)
            or username == "root"):
        raise ValueError("username must be a non-root, lowercase Linux account name (1-32 characters)")
    if hostname:
        labels = hostname.split(".")
        if len(hostname) > 253 or any(not re.fullmatch(
                r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
                for label in labels):
            raise ValueError("hostname must contain valid DNS labels (at most 253 characters)")
    if timezone:
        if not re.fullmatch(r"[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*", timezone):
            raise ValueError("timezone must be an installed IANA timezone name")
        try:
            ZoneInfo(timezone)
        except (ValueError, ZoneInfoNotFoundError) as error:
            raise ValueError("timezone must be an installed IANA timezone name") from error
    if rootfs not in {"ext4", "xfs", "btrfs"}:
        raise ValueError("root filesystem must be ext4, xfs, or btrfs")


def normalize_public_key(value):
    if not value:
        return ""
    lines = value.strip().splitlines()
    if len(lines) != 1:
        raise ValueError("SSH key file must contain exactly one public key")
    fields = lines[0].split(None, 2)
    if len(fields) < 2 or not re.fullmatch(r"(?:ssh-|ecdsa-|sk-)[A-Za-z0-9@._+-]+", fields[0]):
        raise ValueError("SSH key must be an OpenSSH public key")
    try:
        blob = base64.b64decode(fields[1], validate=True)
        length = struct.unpack(">I", blob[:4])[0]
        if length == 0 or len(blob) <= 4 + length or blob[4:4 + length].decode("ascii") != fields[0]:
            raise ValueError("invalid SSH key type")
    except (ValueError, binascii.Error, struct.error, UnicodeError) as error:
        raise ValueError("SSH key contains an invalid public-key blob") from error
    # Comments are not credentials. Drop them instead of embedding arbitrary
    # quotes/backslashes in Kickstart's sshkey argument.
    return f"{fields[0]} {fields[1]}"


def hash_password(password):
    encoded = password.encode("utf-8")
    # OpenSSL's stdin reader is line-based and has a bounded input buffer.
    # Refuse unsupported input rather than silently hashing a different value.
    if (not encoded or len(encoded) > 255
            or any(character in password for character in "\0\r\n")):
        raise ValueError("password must be a single nonempty line of at most 255 UTF-8 bytes (no NUL)")
    alphabet = "./0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
    salt = "rounds=100000$" + "".join(secrets.choice(alphabet) for _ in range(16))
    try:
        result = subprocess.run(["openssl", "passwd", "-6", "-salt", salt, "-stdin"],
                                input=encoded, capture_output=True, check=True, timeout=10)
        hashed = result.stdout.decode("ascii").strip()
    except (OSError, subprocess.SubprocessError, UnicodeError) as error:
        raise ValueError("password hashing failed; OpenSSL with SHA-512 crypt support is required") from error
    if not re.fullmatch(HASH_PATTERN, hashed):
        raise ValueError("OpenSSL returned an unsupported password hash")
    return hashed


def render_config(username, password_hash, hostname="", timezone="", ssh_key=""):
    validate_options(username, hostname, timezone)
    ssh_key = normalize_public_key(ssh_key)
    if not re.fullmatch(HASH_PATTERN, password_hash):
        raise ValueError("configuration requires a generated SHA-512 crypt password hash")
    if hostname or timezone:
        hostname_option = f" --hostname={hostname}" if hostname else ""
        lines = [
            "zerombr", "clearpart --all --initlabel", "autopart",
            "lang en_US.UTF-8", "keyboard us",
            "network --bootproto=dhcp --activate --onboot=on" + hostname_option,
            f"timezone {timezone or 'UTC'} --utc", "rootpw --lock",
            f"user --name={username} --password={password_hash} --iscrypted --groups=wheel",
        ]
        if ssh_key:
            # The canonical key has only a validated type and base64 payload.
            lines.append(f'sshkey --username={username} "{ssh_key}"')
        body = "\n".join(lines) + "\n"
        text = "[customizations.installer.kickstart]\ncontents = " + toml_string(body) + "\n"
        expected = {"customizations": {"installer": {"kickstart": {"contents": body}}}}
    else:
        user = {"name": username, "password": password_hash, "groups": ["wheel"]}
        text = ("[[customizations.user]]\nname = " + toml_string(username)
                + "\npassword = " + toml_string(password_hash) + '\ngroups = ["wheel"]\n')
        if ssh_key:
            user["key"] = ssh_key
            text += "key = " + toml_string(ssh_key) + "\n"
        expected = {"customizations": {"user": [user]}}
    if tomllib.loads(text) != expected:
        raise ValueError("installer configuration failed round-trip validation")
    return text


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--username", required=True)
    parser.add_argument("--hostname", default="")
    parser.add_argument("--timezone", default="")
    parser.add_argument("--rootfs", default="ext4")
    parser.add_argument("--ssh-key-file", default="")
    parser.add_argument("--validate-only", action="store_true")
    options = parser.parse_args()
    try:
        validate_options(options.username, options.hostname, options.timezone, options.rootfs)
        ssh_key = ""
        if options.ssh_key_file:
            ssh_key = normalize_public_key(Path(options.ssh_key_file).read_text(encoding="utf-8"))
            if not ssh_key:
                raise ValueError("SSH key file is empty")
        if options.validate_only:
            return 0
        # Read bytes explicitly so locale settings cannot alter UTF-8 passwords.
        password = sys.stdin.buffer.read().decode("utf-8")
        hashed = hash_password(password)
        text = render_config(options.username, hashed, options.hostname, options.timezone, ssh_key)
    except UnicodeError:
        print("error: installer inputs must be valid UTF-8", file=sys.stderr)
        return 1
    except OSError:
        print("error: unable to read the public SSH key file", file=sys.stderr)
        return 1
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())

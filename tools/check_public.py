#!/usr/bin/env python3
"""Check the public export; report locations, never the matched values."""
import argparse
import hashlib
import ipaddress
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
V4 = re.compile(r"(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?!\d)")
V6 = re.compile(r"(?<![\da-fA-F:])(?:[\da-fA-F]{0,4}:){2,7}[\da-fA-F]{0,4}(?![\da-fA-F:])")
UNICAST = ipaddress.IPv6Network((0x2000 << 112, 3))
REVIEWED_IMAGES = {
    "docs/images/console-demo.png": "8527c2c6cda2bec17a61817cdd3159f29d95fa8610a4038dd35daa0333e191ed",
}
RULES = {
    "deployment domain": re.compile(r"(?i)\b(?:[a-z0-9-]+\.)+space\b"),
    "cloud host": re.compile(r"\biZ[a-zA-Z0-9]{12,}\b"),
    "SSH identity": re.compile(r"\becs-(?:[\w-]+-)?99\b"),
    "personal path": re.compile(r"/home/(?!meshoperator(?:/|\b))[a-zA-Z0-9_-]+/"),
    "DNS record": re.compile(r'''["']recordId["']\s*:\s*["']?\d{12,}'''),
    "key material": re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|\b(?:LTAI\w{12,}|gh[pousr]_\w{30,}|github_pat_\w{26,})\b"),
}


def issues(line):
    for token in V4.findall(line.replace(r"\.", ".").replace("[.]", ".")) + V6.findall(line):
        try:
            address = ipaddress.ip_address(token)
        except ValueError:
            continue
        if address.is_global and not address.is_multicast and (address.version == 4 or address in UNICAST):
            yield "public IP"
    for label, pattern in RULES.items():
        if pattern.search(line):
            yield label


def entries(staged):
    # Respect Git's GIT_INDEX_FILE, including the temporary index for a partial commit.
    flags = ["--stage"] if staged else ["--cached", "--others", "--exclude-standard"]
    raw = subprocess.check_output(["git", "ls-files", "-z", *flags], cwd=ROOT)
    for entry in raw.decode().split("\0"):
        if not entry:
            continue
        if staged:
            metadata, name = entry.split("\t", 1)
            mode, oid, stage = metadata.split()
            yield name, stage == "0" and mode in ("100644", "100755"), oid
        else:
            path = ROOT / entry
            if path.is_symlink() or path.exists():
                yield entry, not path.is_symlink() and path.is_file(), None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--staged", action="store_true", help="scan the complete Git index instead of local files")
    args = parser.parse_args()
    errors = 0
    for name, regular, oid in entries(args.staged):
        if not regular or not name.isprintable() or any(issues(name)) or name.endswith((".key", ".pem", ".sops.yaml", ".bundle")):
            print("Disallowed path or file type (name withheld)")
            errors += 1
            continue
        if oid is not None:
            data = subprocess.check_output(["git", "--no-replace-objects", "cat-file", "blob", oid], cwd=ROOT)
        else:
            data = (ROOT / name).read_bytes()
        if b"\0" in data:
            if REVIEWED_IMAGES.get(name) != hashlib.sha256(data).hexdigest():
                print(f"{name}: unreviewed binary")
                errors += 1
            continue
        for number, line in enumerate(data.decode().splitlines(), 1):
            for label in set(issues(line)):
                print(f"{name}:{number}: {label}")
                errors += 1
    return int(errors > 0)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, UnicodeError, subprocess.CalledProcessError):
        sys.exit("Public source scan failed: unreadable file, Git object or encoding.")

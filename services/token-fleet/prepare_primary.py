#!/usr/bin/env python3
"""Render the independent 47 loopback pair only. No cloud, credentials or installation."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from prepare import load, render


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("hostname", "fingerprint", "ingress"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    render(load(), "p47", "edge-node1-demo", args.hostname, args.fingerprint, args.ingress, args.output, primary=True)
    print("Prepared token-p47, loopback only; no public listener or inventory changes.")


if __name__ == "__main__":
    main()

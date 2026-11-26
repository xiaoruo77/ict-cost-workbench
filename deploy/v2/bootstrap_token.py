"""Provision one scoped bearer for a new service instance on Linux."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets


def write_private(path, data):
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(data + "\n")


def bootstrap(destination, tenant, scopes):
    if os.name != "posix":
        raise ValueError("run this provisioning tool on Linux for mode 0700/0600 protection")
    if not re.fullmatch("[a-z0-9][a-z0-9_-]{0,62}", tenant):
        raise ValueError("tenant must be a lowercase ASCII identifier")
    destination.mkdir(mode=0o700)
    token = secrets.token_urlsafe(48)
    token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
    token_map = {token_hash: {"tenant": tenant, "scopes": sorted(set(scopes))}}
    write_private(destination / "token-hashes.json", json.dumps(token_map, indent=2))
    write_private(destination / "bearer.txt", token)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("tenant")
    parser.add_argument("scopes", nargs="+", choices=("read", "write", "export"))
    args = parser.parse_args()
    bootstrap(args.destination, args.tenant, args.scopes)

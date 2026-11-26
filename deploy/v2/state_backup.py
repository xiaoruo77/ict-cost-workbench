"""Archive stopped V2 state and restore it into a new, isolated directory."""

import argparse
import hashlib
import os
from pathlib import Path, PurePosixPath
import tarfile
import tempfile


def archive_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def backup(source, target):
    if source.is_symlink() or not source.is_dir() or source.resolve() == Path("/"):
        raise ValueError("choose the dedicated V2 state root")
    source = source.resolve()
    target = target.resolve()
    if target.is_relative_to(source) or target.exists():
        raise ValueError("choose an unused archive path outside the state to back up")
    entries = sorted(source.rglob("*"))
    for entry in entries:
        if entry.is_symlink() or not (entry.is_file() or entry.is_dir()):
            raise ValueError("V2 state contains a linked or special file")
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as handle:
            temporary_path = Path(handle.name)
            with tarfile.open(fileobj=handle, mode="w:gz") as archive:
                for entry in entries:
                    archive.add(entry, arcname=entry.relative_to(source).as_posix(), recursive=False)
        os.link(temporary_path, target)
    finally:
        if temporary_path is not None:
            temporary_path.unlink()
    return archive_digest(target)


def restore(archive_path, target, expected_digest):
    if archive_digest(archive_path) != expected_digest:
        raise ValueError("backup archive does not match the separately recorded SHA-256")
    with tarfile.open(archive_path, mode="r:gz") as archive:
        members = archive.getmembers()
        names = set()
        for member in members:
            name = PurePosixPath(member.name)
            if (not (member.isfile() or member.isdir()) or name.is_absolute()
                    or ".." in name.parts or not name.parts or name in names):
                raise ValueError("backup contains an unsupported, duplicate or unsafe entry")
            names.add(name)
        target.mkdir(mode=0o700)
        archive.extractall(path=target, members=members, filter="data")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    save = actions.add_parser("backup")
    save.add_argument("source", type=Path)
    save.add_argument("archive", type=Path)
    load = actions.add_parser("restore")
    load.add_argument("archive", type=Path)
    load.add_argument("destination", type=Path)
    load.add_argument("sha256")
    args = parser.parse_args()
    os.umask(0o077)
    if args.action == "backup":
        print(backup(args.source, args.archive))
    else:
        restore(args.archive, args.destination, args.sha256)

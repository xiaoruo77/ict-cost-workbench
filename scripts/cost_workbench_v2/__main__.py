"""Administrative command line for declarative plugins."""
import argparse
import json
from pathlib import Path
import sys

from .registry import PluginRegistry, read_manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("discover").add_argument("directory", type=Path)
    commands.add_parser("bootstrap").add_argument("directory", type=Path)
    commands.add_parser("install").add_argument("manifest", type=Path)
    for name in ("enable", "upgrade", "rollback", "disable"):
        command = commands.add_parser(name)
        command.add_argument("id")
        if name in ("enable", "upgrade"):
            command.add_argument("version")
    commands.add_parser("list")
    commands.add_parser("history")
    args = parser.parse_args()
    try:
        registry = PluginRegistry(args.root)
        if args.command in ("enable", "upgrade"):
            result = getattr(registry, args.command)(args.id, args.version)
        elif args.command in ("rollback", "disable"):
            result = getattr(registry, args.command)(args.id)
        elif args.command in ("discover", "bootstrap"):
            result = getattr(registry, args.command)(args.directory)
        elif args.command == "install":
            result = registry.install(read_manifest(args.manifest))
        elif args.command == "list":
            result = registry.list_plugins()
        else:
            result = registry.history()
    except (OSError, ValueError, KeyError) as exc:
        print(f"Plugin operation failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

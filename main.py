import argparse
import json
import sqlite3
import sys
from pathlib import Path

import psutil

from scripts import files, monitor, processes


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                          help="Print JSON; live monitoring prints one object per line.")
        self.add_argument("--history-db", type=Path, default=argparse.SUPPRESS,
                          metavar="PATH", help="Use a custom SQLite history database.")


def build_parser():
    parser = Parser(prog="pyos", description="Monitor resources, manage processes, and work with files.")
    parser.add_argument("--version", action="version", version="pyos 0.2.0")
    parser.set_defaults(json=False, history_db=None)
    commands = parser.add_subparsers(title="commands", dest="command", required=True)
    for module in (monitor, processes, files):
        module.register(commands)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return args.func(args) or 0
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130
    except BrokenPipeError:
        return 0
    except (OSError, ValueError, psutil.Error, sqlite3.Error) as exc:
        message = str(exc) or type(exc).__name__
        print(json.dumps({"error": message}) if args.json else f"Error: {message}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

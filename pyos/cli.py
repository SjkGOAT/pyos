import argparse
import json
import logging
import sqlite3
import sys
from importlib.metadata import entry_points
from pathlib import Path

import psutil

from . import api, automate, backup, config, diagnostics, disk, files, monitor, network, processes, system
from .common import History, __version__, output, positive_int, preview, printable

COMMANDS = (system, monitor, processes, disk, network, files, backup, automate, diagnostics, config, api)


class UsageError(SystemExit):
    def __init__(self, parser, message):
        super().__init__(2)
        self.parser = parser
        self.message = message


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)
        shared = self.add_argument_group("global options")
        shared.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                            help="Print JSON, one object per live sample.")
        for name, description in (
            ("config", "Read settings from a JSON file."),
            ("history-db", "Use a custom SQLite history database."),
            ("log-file", "Append command status to a log file."),
        ):
            shared.add_argument(f"--{name}", type=Path, default=argparse.SUPPRESS,
                                metavar="PATH", help=description)

    def error(self, message):
        raise UsageError(self, message)


def history(args):
    records = History(args.history_db).list(args.category, args.limit, before=args.before)
    output(records, args)


def build_parser():
    parser = Parser(prog="pyos", description="Inspect and manage your computer from the terminal.",
                    epilog="Run 'pyos COMMAND --help' for options and subcommands.")
    parser.add_argument("--version", action="version", version=f"pyos {__version__}")
    parser.set_defaults(json=False, config=None, history_db=None, log_file=None)
    commands = parser.add_subparsers(title="commands", dest="command", required=True, metavar="COMMAND")
    for module in COMMANDS:
        module.register(commands)
    records = commands.add_parser("history", help="Show recent actions and saved samples.")
    records.add_argument("category", nargs="?", help="Filter by category.")
    records.add_argument("--limit", type=positive_int, default=20)
    records.add_argument("--before", type=positive_int, metavar="ID", help="Show records older than this ID.")
    records.set_defaults(func=history)
    for plugin in entry_points(group="pyos.commands"):
        try:
            plugin.load()(commands)
        except Exception as exc:
            print(f"Could not load plugin {plugin.name!r}: {exc}", file=sys.stderr)
    return parser


def report_error(message, as_json):
    print(json.dumps({"error": message}) if as_json else f"Error: {printable(message)}", file=sys.stderr)


def enable_logging(args, logger):
    if not getattr(args, "log_file", None) or preview(args):
        return
    if hasattr(args, "diagnostic_action") or hasattr(args, "config_action"):
        return
    path = args.log_file.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    logger.addHandler(handler)
    logger.info("%s started", args.command)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in argv
    logger = logging.Logger("pyos", logging.INFO)
    try:
        args = build_parser().parse_args(argv or ["--help"])
        as_json = args.json
        config.configure(args)
        enable_logging(args, logger)
        if not callable(getattr(args, "func", None)):
            raise ValueError(f"Command {args.command!r} has no handler.")
        status = args.func(args) or 0
        logger.info("%s exited %s", getattr(args, "command", "pyos"), status)
        return status
    except UsageError as exc:
        if as_json:
            report_error(exc.message, True)
        else:
            exc.parser.print_usage(sys.stderr)
            report_error(exc.message, False)
        return 2
    except KeyboardInterrupt:
        logger.info("Interrupted")
        report_error("Interrupted.", as_json)
        return 130
    except BrokenPipeError:
        return 0
    except (OSError, ValueError, OverflowError, psutil.Error, sqlite3.Error) as exc:
        logger.info("Failed with %s", type(exc).__name__)
        report_error(str(exc) or type(exc).__name__, as_json)
        return 1
    finally:
        for handler in logger.handlers:
            handler.close()

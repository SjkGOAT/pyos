import os
import sqlite3
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

import psutil

from . import disk, system
from .common import History, output, percent, positive_int, write_json


def register(commands):
    parser = commands.add_parser("diagnostics", aliases=["doctor"], help="Check health and collect reports.")
    actions = parser.add_subparsers(dest="diagnostic_action", required=True)
    for name, description in (
        ("health", "Check resource use, configuration and permissions."),
        ("report", "Include system details, recent events and log lines."),
        ("config", "Validate configuration and explain any errors."),
        ("permissions", "Check access to a local file or directory."),
        ("disk", "Check disk capacity against a usage threshold."),
        ("logs", "Collect recent pyos events and command log lines."),
    ):
        command = actions.add_parser(name, help=description)
        if name in ("health", "report", "permissions", "disk"):
            command.add_argument("path", type=Path, nargs="?", default=Path.cwd())
        if name in ("health", "report", "disk"):
            command.add_argument("--disk-threshold", type=percent, help="Disk usage warning threshold (90).")
        if name in ("health", "report"):
            command.add_argument("--cpu-threshold", type=percent, help="CPU warning threshold (95).")
            command.add_argument("--memory-threshold", type=percent, help="RAM warning threshold (95).")
        if name in ("report", "logs"):
            command.add_argument("--limit", type=positive_int, default=20, help="Events and log lines (20).")
        command.add_argument("--output", type=Path, help="Also write JSON to a new file.")
    parser.set_defaults(func=run)


def configuration(args):
    result = {"path": str(args.config), "exists": args.config.exists(),
              "ok": not hasattr(args, "config_error")}
    if not result["ok"]:
        result["error"] = args.config_error
    return result


def permissions(path):
    path = path.expanduser().absolute()
    exists = path.exists()
    access = {"readable": os.access(path, os.R_OK), "writable": os.access(path, os.W_OK)}
    if path.is_dir():
        access["traversable"] = os.access(path, os.X_OK)
    return {"ok": exists and all(access.values()), "path": str(path), "exists": exists, **access}


def disk_check(path, threshold):
    threshold = 90 if threshold is None else threshold
    try:
        usage = disk.usage(path)
    except (OSError, psutil.Error) as exc:
        return {"ok": False, "path": str(path), "error": str(exc)}
    return {"ok": usage["percent"] < threshold, "threshold": threshold, **usage}


def health(args):
    checks = {"config": configuration(args), "permissions": permissions(args.path),
              "disk": disk_check(args.path, args.disk_threshold)}
    readers = {"cpu": lambda: psutil.cpu_percent(0.1), "memory": lambda: psutil.virtual_memory().percent}
    for name, read in readers.items():
        threshold = getattr(args, f"{name}_threshold")
        if threshold is None:
            threshold = 95
        try:
            used = read()
            checks[name] = {"ok": used < threshold, "percent": used, "threshold": threshold}
        except (OSError, psutil.Error, NotImplementedError) as exc:
            checks[name] = {"ok": False, "error": str(exc)}
    return {"ok": all(check["ok"] for check in checks.values()), "checks": checks}


def logs(args):
    result = {"ok": True, "events": [], "lines": []}
    try:
        for row in History(args.history_db).list(limit=args.limit):
            data = row["data"]
            event = {key: row[key] for key in ("id", "created_at", "category")}
            if isinstance(data, dict):
                event.update({key: data[key] for key in ("action", "operation", "status", "task")
                              if key in data})
            result["events"].append(event)
    except (OSError, ValueError, sqlite3.Error) as exc:
        result.update(ok=False, history_error=str(exc))
    if args.log_file:
        path = args.log_file.expanduser()
        result["log_file"] = str(path)
        try:
            with path.open(encoding="utf-8", errors="replace") as stream:
                result["lines"] = [line.rstrip() for line in deque(stream, maxlen=args.limit)]
        except OSError as exc:
            result.update(ok=False, log_error=str(exc))
    return result


def run(args):
    action = args.diagnostic_action
    if action == "config":
        result = configuration(args)
    elif action == "permissions":
        result = permissions(args.path)
    elif action == "disk":
        result = disk_check(args.path, args.disk_threshold)
    elif action == "logs":
        result = logs(args)
    else:
        result = health(args)
        if action == "report":
            try:
                result["system"] = system.info()
            except (OSError, psutil.Error, NotImplementedError) as exc:
                result.update(ok=False, system_error=str(exc))
            result["logs"] = logs(args)
            result["ok"] = result["ok"] and result["logs"]["ok"]
    result["timestamp"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if args.output:
        write_json(args.output, result)
    output(result, args)
    return int(not result["ok"])

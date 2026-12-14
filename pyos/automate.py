import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from string import Template

from . import backup
from .common import History, output, positive_float, positive_int, printable
from .config import relative_to_config, task_order


def register(commands):
    parser = commands.add_parser("automate", help="Run configured tasks and daily schedules.")
    actions = parser.add_subparsers(dest="task_action", required=True)
    actions.add_parser("list", help="List tasks, dependencies and schedules.")
    run = actions.add_parser("run", help="Run a task and its prerequisites.")
    run.add_argument("name")
    schedule = actions.add_parser("schedule", help="Run tasks due today, once per local day.")
    schedule.add_argument("--watch", action="store_true", help="Keep checking until interrupted.")
    schedule.add_argument("--interval", type=positive_float, default=30, help="Seconds between checks.")
    for command in (run, schedule):
        command.add_argument("--var", action="append", default=[], metavar="NAME=VALUE",
                             help="Override a variable.")
        command.add_argument("--dry-run", action="store_true", help="Show the plan without running tasks.")
    logs = actions.add_parser("logs", aliases=["history"], help="Show recent task results.")
    logs.add_argument("--limit", type=positive_int, default=20)
    parser.set_defaults(func=dispatch)


def variables(args):
    values = {"python": sys.executable, "config_dir": str(args.config.parent)}
    values.update(args.settings.get("variables", {}))
    for pair in args.var:
        key, separator, value = pair.partition("=")
        if not separator or not key.isidentifier():
            raise ValueError("Use --var NAME=VALUE.")
        values[key] = value
    return values


def plan(args, tasks, names, skip=()):
    values = variables(args)
    steps = []
    for name in task_order(tasks, names, skip):
        task = tasks[name]
        step = {"task": name, "retries": task.get("retries", 0), "depends_on": task.get("depends_on", [])}
        if "backup" in task:
            step["backup"] = backup.profile_options(args, task["backup"])
        else:
            try:
                step["command"] = [Template(arg).substitute(values) for arg in task["command"]]
                cwd = Template(task.get("cwd", ".")).substitute(values)
            except (ValueError, KeyError) as exc:
                raise ValueError(f"Invalid variable in task {name!r}: {exc}") from exc
            if not step["command"][0].strip() or not cwd.strip():
                raise ValueError(f"Task {name!r} has an empty executable or directory after expansion.")
            step["cwd"] = relative_to_config(cwd, args.config)
            if not step["cwd"].is_dir():
                raise NotADirectoryError(f"Task {name!r} requires a directory: {step['cwd']}")
        steps.append(step)
    return steps


def run_command(step, timeout):
    with tempfile.TemporaryFile() as log:
        try:
            result = subprocess.run(step["command"], cwd=step["cwd"], stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=subprocess.STDOUT, timeout=timeout)
            status = "completed" if result.returncode == 0 else "failed"
            details = {"status": status, "exit_code": result.returncode}
        except subprocess.TimeoutExpired:
            details = {"status": "failed", "error": f"Timed out after {timeout} seconds."}
        length = log.seek(0, os.SEEK_END)
        if length:
            log.seek(max(0, length - 8192))
            details["output"] = log.read().decode("utf-8", errors="replace").rstrip()
            details["truncated"] = length > 8192
        return details


def execute(step, task, history):
    attempts = []
    for attempt in range(step["retries"] + 1):
        if attempt:
            time.sleep(task.get("retry_delay", 1))
        started = time.monotonic()
        try:
            if "backup" in step:
                result = backup.create_backup(step["backup"], history)
                details = {"status": "completed", "archive": result["archive"]}
            else:
                details = run_command(step, task.get("timeout"))
        except (OSError, ValueError) as exc:
            details = {"status": "failed", "error": str(exc)}
        details["seconds"] = round(time.monotonic() - started, 3)
        attempts.append(details)
        if details["status"] == "completed":
            break
    return {"task": step["task"], "status": attempts[-1]["status"], "attempts": attempts}


def run_tasks(args, names, history, day=None, prior=None):
    tasks = args.settings.get("tasks", {})
    prior = prior or {}
    steps = plan(args, tasks, names, prior)
    if args.dry_run:
        return {"status": "preview", "steps": steps}
    scheduled = {step["task"] for step in steps if day and "schedule" in tasks[step["task"]]}
    if steps:
        history.prepare()
    if scheduled and not history.claim_schedules(args.config, scheduled, day):
        return {"status": "completed", "steps": []}
    results = []
    failed = {name for name, status in prior.items() if status != "completed"}
    for step in steps:
        name = step["task"]
        task = tasks[name]
        blocked = failed.intersection(step["depends_on"])
        if blocked:
            result = {"task": name, "status": "skipped", "blocked_by": sorted(blocked)}
        else:
            result = execute(step, task, history)
        if result["status"] != "completed":
            failed.add(name)
        if day:
            result["scheduled_for"] = day
        config = args.config if name in scheduled else None
        result["record_id"] = history.add("automate", result, schedule=config)
        if task.get("notify"):
            print(f"pyos {printable(name)} {result['status']}", file=sys.stderr, flush=True)
        results.append(result)
    success = all(result["status"] == "completed" for result in results)
    return {"status": "completed" if success else "failed", "steps": results}


def due_tasks(args, history, now):
    day = now.date().isoformat()
    current = now.strftime("%H:%M")
    tasks = args.settings.get("tasks", {})
    prior = history.scheduled_today(args.config, day)
    names = [name for name, task in tasks.items() if "schedule" in task and task["schedule"] <= current]
    running = {name for name, status in prior.items() if status == "running"}
    if running:
        for name in task_order(tasks, names, prior):
            if running.intersection(tasks[name].get("depends_on", [])):
                running.add(name)
        names = [name for name in names if name not in running]
    return run_tasks(args, names, history, day, prior)


def dispatch(args):
    history = History(args.history_db)
    tasks = args.settings.get("tasks", {})
    if args.task_action == "list":
        output([{"name": name, "type": "backup" if "backup" in task else "command",
                 "schedule": task.get("schedule"), "depends_on": task.get("depends_on", []),
                 "retries": task.get("retries", 0)} for name, task in tasks.items()], args)
        return 0
    if args.task_action in ("logs", "history"):
        output(history.list("automate", args.limit), args)
        return 0
    if args.task_action == "run":
        result = run_tasks(args, [args.name], history)
        output(result, args)
        return int(result["status"] == "failed")
    while True:
        result = due_tasks(args, history, datetime.now())
        if result["steps"] or not args.watch or args.dry_run:
            output(result, args)
        if not args.watch or args.dry_run:
            return int(result["status"] == "failed")
        time.sleep(args.interval)

import argparse
import os
import time

import psutil

from .common import History, confirmation, output, positive_float, positive_int, preview


def list_options(parser, search=False):
    if search:
        parser.add_argument("search", metavar="TERM", help="Match a name, command line or PID.")
    else:
        parser.add_argument("--search", default=argparse.SUPPRESS, help="Match a name, command line or PID.")
    parser.add_argument("--sort", choices=("cpu", "memory", "pid", "name"), default=argparse.SUPPRESS)
    parser.add_argument("--limit", type=positive_int, default=argparse.SUPPRESS, help="Maximum rows (20).")
    parser.add_argument("--interval", type=positive_float, default=argparse.SUPPRESS,
                        help="CPU sample duration in seconds (0.1).")


def register(subparsers):
    parser = subparsers.add_parser("process", aliases=["processes", "ps"],
                                   help="List, inspect and control processes.")
    list_options(parser)
    parser.set_defaults(func=list_processes, search="", sort="cpu", limit=20, interval=0.1)
    commands = parser.add_subparsers(dest="process_command")
    list_options(commands.add_parser("list", help="List running processes."))
    list_options(commands.add_parser("search", help="Find running processes."), search=True)
    inspect = commands.add_parser("inspect", help="Show details for one process.")
    inspect.add_argument("pid", type=positive_int)
    inspect.add_argument("--interval", type=positive_float, default=argparse.SUPPRESS)
    inspect.set_defaults(func=inspect_process)
    for action in ("terminate", "kill", "suspend", "resume"):
        control = commands.add_parser(action, help=f"Preview or {action} a process.")
        control.add_argument("pid", type=positive_int)
        confirmation(control)
        control.add_argument("--create-time", type=positive_float, help="Require this creation timestamp.")
        if action in ("terminate", "kill"):
            control.add_argument("--timeout", type=positive_float, default=3, help="Exit timeout in seconds.")
        control.set_defaults(func=control_process, action=action)
    history = commands.add_parser("history", help="Show recorded process actions.")
    history.add_argument("--limit", type=positive_int, default=argparse.SUPPRESS)
    history.set_defaults(func=process_history)


def prime_processes(targets=None):
    processes = []
    for process in psutil.process_iter() if targets is None else targets:
        if process.pid == 0:
            continue
        try:
            if targets is not None and not process.is_running():
                raise psutil.NoSuchProcess(process.pid)
            process.cpu_percent()
            processes.append(process)
        except (psutil.Error, OSError):
            if targets is not None:
                raise
            continue
    return processes


def list_processes(args):
    processes = prime_processes()
    time.sleep(args.interval)
    rows = []
    search = args.search.casefold()
    for process in processes:
        try:
            with process.oneshot():
                name = process.name() if search or args.sort == "name" else None
                if (search and search not in f"{process.pid} {name}".casefold()
                        and search not in " ".join(process.cmdline()).casefold()):
                    continue
                info = process.as_dict(attrs=["memory_info", "memory_percent"], ad_value=None)
                cpu = process.cpu_percent()
            memory = info["memory_info"]
            rows.append({"process": process, "pid": process.pid, "name": name, "status": None,
                         "cpu_percent": cpu, "memory_bytes": memory.rss if memory else None,
                         "memory_percent": info["memory_percent"]})
        except (psutil.Error, OSError):
            continue
    key = {"cpu": "cpu_percent", "memory": "memory_bytes", "pid": "pid", "name": "name"}[args.sort]
    if key == "name":
        rows.sort(key=lambda row: row["name"].casefold())
    else:
        rows.sort(key=lambda row: row[key] or 0, reverse=key != "pid")
    selected = []
    for row in rows:
        try:
            process = row.pop("process")
            details = process.as_dict(attrs=["name", "status"], ad_value=None)
            row.update(name=details["name"], status=details["status"])
            selected.append(row)
            if len(selected) == args.limit:
                break
        except (psutil.Error, OSError):
            continue
    output(selected, args)
    return 0


def inspect_process(args):
    process = psutil.Process(args.pid)
    cpu = process.cpu_percent(interval=args.interval)
    fields = ["pid", "ppid", "name", "status", "username", "create_time", "exe", "cwd", "cmdline",
              "num_threads", "nice", "memory_info", "memory_percent", "cpu_times"]
    info = process.as_dict(attrs=fields, ad_value=None)
    for field in ("memory_info", "cpu_times"):
        if info[field] is not None:
            info[field] = info[field]._asdict()
    info["cpu_percent"] = cpu
    output(info, args)
    return 0


def protected_pids():
    current = psutil.Process(os.getpid())
    protected = {0, 1, current.pid, *(process.pid for process in current.parents())}
    if os.name == "nt":
        protected.add(4)
    return protected


def control_process(args):
    if args.pid in protected_pids():
        raise ValueError("Cannot control protected system processes, this CLI, or its parent processes.")
    process = psutil.Process(args.pid)
    created = process.create_time()
    if args.create_time is not None and abs(created - args.create_time) > 0.000001:
        raise ValueError("Process creation time differs. Inspect the PID again.")
    result = {"action": args.action, "pid": args.pid, "name": process.name(),
              "create_time": created, "dry_run": preview(args)}
    if result["dry_run"]:
        result["status"] = "preview"
        result["hint"] = "Pass --yes to execute. Use --create-time to match this exact process."
        output(result, args)
        return 0
    history = History(args.history_db)
    history.prepare()
    process = psutil.Process(args.pid)
    if process.create_time() != created or not process.is_running():
        raise ValueError("Process changed or exited. Inspect the PID again.")
    getattr(process, args.action)()
    result["status"] = "completed"
    if args.action in ("terminate", "kill"):
        try:
            result["exit_code"] = process.wait(timeout=args.timeout)
            result["status"] = "exited"
        except psutil.TimeoutExpired:
            result["status"] = "timeout"
            result["message"] = "Process has not exited. No further action was taken."
    history.add("processes", result)
    output(result, args)
    return int(result["status"] == "timeout")


def process_history(args):
    output(History(args.history_db).list("processes", args.limit), args)
    return 0

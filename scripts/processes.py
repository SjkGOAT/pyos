import os
import time

import psutil

from scripts.common import History, output, positive_float, positive_int


def list_options(parser):
    parser.add_argument("--search", default="", help="Match a name, command line, or PID.")
    parser.add_argument("--sort", choices=("cpu", "memory", "pid", "name"), default="cpu")
    parser.add_argument("--limit", type=positive_int, default=20)
    parser.add_argument("--interval", type=positive_float, default=0.1, help="CPU sample duration in seconds.")


def register(subparsers):
    parser = subparsers.add_parser("process", aliases=["processes", "ps"], help="List, inspect, and control processes.")
    list_options(parser)
    parser.set_defaults(func=list_processes)
    commands = parser.add_subparsers(dest="process_command")
    listing = commands.add_parser("list", help="Search and sort running processes.")
    list_options(listing)
    listing.set_defaults(func=list_processes)
    inspect = commands.add_parser("inspect", help="Show details for one process.")
    inspect.add_argument("pid", type=positive_int)
    inspect.add_argument("--interval", type=positive_float, default=0.1)
    inspect.set_defaults(func=inspect_process)
    for action in ("terminate", "kill", "suspend", "resume"):
        control = commands.add_parser(action, help=f"Preview or {action} a process.")
        control.add_argument("pid", type=positive_int)
        control.add_argument("--yes", action="store_true", help="Execute the previewed action.")
        control.add_argument("--dry-run", action="store_true", help="Preview even when --yes is supplied.")
        control.add_argument("--create-time", type=positive_float, help="Require this process creation timestamp.")
        control.add_argument("--timeout", type=positive_float, default=3, help="Seconds to wait for exit.")
        control.set_defaults(func=control_process, action=action)
    history = commands.add_parser("history", help="Show recorded process actions.")
    history.add_argument("--limit", type=positive_int, default=20)
    history.set_defaults(func=process_history)


def list_processes(args):
    processes = []
    for process in psutil.process_iter():
        if process.pid == 0:
            continue
        try:
            process.cpu_percent()
            processes.append(process)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    time.sleep(args.interval)
    rows = []
    by_pid = {process.pid: process for process in processes}
    search = args.search.casefold()
    for process in processes:
        try:
            with process.oneshot():
                info = process.as_dict(attrs=["memory_info", "memory_percent"], ad_value=None)
                cpu = process.cpu_percent()
                name = process.name() if search or args.sort == "name" else None
            if search not in f"{process.pid} {name or ''}".casefold():
                if search not in " ".join(process.cmdline()).casefold():
                    continue
            memory = info["memory_info"]
            rows.append({"pid": process.pid, "name": name, "status": None,
                         "cpu_percent": cpu, "memory_bytes": memory.rss if memory else None,
                         "memory_percent": info["memory_percent"]})
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    key = {"cpu": "cpu_percent", "memory": "memory_bytes", "pid": "pid", "name": "name"}[args.sort]
    rows.sort(key=lambda row: (row[key] or "").casefold() if key == "name" else row[key] or 0, reverse=key in ("cpu_percent", "memory_bytes"))
    selected = []
    for row in rows[:args.limit]:
        try:
            details = by_pid[row["pid"]].as_dict(attrs=["name", "status"], ad_value=None)
            row["name"], row["status"] = details["name"], details["status"]
            selected.append(row)
        except psutil.NoSuchProcess:
            continue
    output(selected, args)
    return 0


def inspect_process(args):
    process = psutil.Process(args.pid)
    cpu = process.cpu_percent(interval=args.interval)
    with process.oneshot():
        info = process.as_dict(attrs=["pid", "ppid", "name", "status", "username", "create_time", "exe", "cwd", "cmdline", "num_threads", "nice", "memory_info", "memory_percent", "cpu_times"], ad_value=None)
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
        raise ValueError("Process creation time differs; inspect the PID again.")
    preview = args.dry_run or not args.yes
    result = {"action": args.action, "pid": args.pid, "name": process.name(), "create_time": created, "dry_run": preview}
    if preview:
        result["status"] = "preview"
        result["hint"] = "Pass --yes to execute; use --create-time to match this exact process."
        output(result, args)
        return 0
    history = History(args.history_db)
    history.prepare()
    process = psutil.Process(args.pid)
    if process.create_time() != created or not process.is_running():
        raise ValueError("Process changed or exited; inspect the PID again.")
    getattr(process, args.action)()
    result["status"] = "completed"
    if args.action in ("terminate", "kill"):
        try:
            result["exit_code"] = process.wait(timeout=args.timeout)
            result["status"] = "exited"
        except psutil.TimeoutExpired:
            result["status"] = "timeout"
            result["message"] = "Process has not exited; no further action was taken."
    history.add("processes", result)
    output(result, args)
    return int(result["status"] == "timeout")


def process_history(args):
    output(History(args.history_db).list("processes", args.limit), args)
    return 0

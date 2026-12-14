import sys
import time
from collections import defaultdict
from contextlib import nullcontext
from datetime import datetime, timezone
from itertools import count, islice
from pathlib import Path

import psutil

from . import dashboard
from .common import History, output, percent, positive_float, positive_int, write_json
from .disk import volume_path
from .processes import prime_processes


def register(subparsers):
    parser = subparsers.add_parser("monitor", help="Monitor resources, alerts and history.")
    parser.add_argument("--watch", action="store_true", help="Sample continuously until interrupted.")
    parser.add_argument("--tui", action="store_true", help="Refresh the terminal dashboard.")
    parser.add_argument("--interval", type=positive_float, help="Seconds per sample (default 1).")
    parser.add_argument("--count", type=positive_int, help="Stop after this many samples.")
    parser.add_argument("--disk", type=Path, default=Path.cwd(), help="Path on the disk to monitor.")
    targets = parser.add_mutually_exclusive_group()
    targets.add_argument("--processes", type=positive_int, default=0, metavar="N",
                         help="Include the top N processes by CPU usage.")
    targets.add_argument("--pid", type=positive_int, action="append", help="Track a PID. Repeatable.")
    parser.add_argument("--cpu-threshold", type=percent, help="Alert at this CPU percentage.")
    parser.add_argument("--memory-threshold", type=percent, help="Alert at this RAM percentage.")
    parser.add_argument("--disk-threshold", type=percent, help="Alert at this disk percentage.")
    parser.add_argument("--record", action="store_true", help="Save samples to SQLite history.")
    parser.set_defaults(func=system_monitor)
    actions = parser.add_subparsers(dest="monitor_action")
    history = actions.add_parser("history", help="Show saved monitoring samples.")
    history.add_argument("--limit", type=positive_int, default=20)
    history.set_defaults(func=monitor_history)
    alerts = actions.add_parser("alerts", help="Show threshold alerts from saved samples.")
    alerts.add_argument("--limit", type=positive_int, default=20, help="Maximum alerts (20).")
    alerts.add_argument("--resource", choices=("cpu", "memory", "disk"))
    alerts.set_defaults(func=monitor_alerts)
    report = actions.add_parser("report", help="Summarize saved monitoring samples.")
    report.add_argument("--limit", type=positive_int, default=1000)
    report.add_argument("--output", type=Path, help="Also save the report as JSON to a new file.")
    report.set_defaults(func=monitor_report)


def counters(reader):
    try:
        return reader()
    except (psutil.Error, OSError, NotImplementedError):
        return None


def rate(before, after, field, elapsed):
    if before is None or after is None:
        return None
    return round(max(0, getattr(after, field) - getattr(before, field)) / elapsed, 2)


def process_usage(processes, limit):
    measurements = []
    for process in processes:
        try:
            with process.oneshot():
                measurements.append((process, process.cpu_percent(), round(process.memory_percent(), 2)))
        except (psutil.Error, OSError):
            continue
    rows = []
    for process, cpu, memory in sorted(measurements, key=lambda item: (-item[1], -item[2], item[0].pid)):
        try:
            rows.append({"pid": process.pid, "name": process.name(), "cpu_percent": cpu,
                         "memory_percent": memory, "status": process.status(),
                         "create_time": process.create_time()})
            if len(rows) == limit:
                break
        except (psutil.Error, OSError):
            continue
    return rows


def sample(interval, disk_path, process_limit=0, thresholds=None, targets=None):
    processes = prime_processes(targets) if process_limit else []
    previous_disk = counters(psutil.disk_io_counters)
    previous_network = counters(psutil.net_io_counters)
    started = time.monotonic()
    cpu = psutil.cpu_percent(interval=interval)
    disk_io = counters(psutil.disk_io_counters)
    network = counters(psutil.net_io_counters)
    elapsed = max(time.monotonic() - started, 0.000001)
    memory = psutil.virtual_memory()
    disk = psutil.disk_usage(str(disk_path))
    values = {"cpu": cpu, "memory": memory.percent, "disk": disk.percent}
    alerts = [{"resource": resource, "percent": values[resource], "threshold": threshold}
              for resource, threshold in (thresholds or {}).items()
              if threshold is not None and values[resource] >= threshold]
    rows = process_usage(processes, process_limit)
    if targets is not None:
        measured = {row["pid"] for row in rows}
        for process in targets:
            if process.pid not in measured or not process.is_running():
                raise ValueError(f"Process {process.pid} exited or became unavailable during sampling.")
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "interval_seconds": round(elapsed, 3),
        "cpu_percent": cpu,
        "memory": {"percent": memory.percent, "total_bytes": memory.total,
                   "used_bytes": memory.used, "available_bytes": memory.available},
        "disk": {"path": str(disk_path), "percent": disk.percent, "total_bytes": disk.total,
                 "used_bytes": disk.used, "free_bytes": disk.free},
        "disk_io": {"read_bytes_per_second": rate(previous_disk, disk_io, "read_bytes", elapsed),
                    "write_bytes_per_second": rate(previous_disk, disk_io, "write_bytes", elapsed)},
        "network": {"sent_bytes_per_second": rate(previous_network, network, "bytes_sent", elapsed),
                    "received_bytes_per_second": rate(previous_network, network, "bytes_recv", elapsed),
                    "bytes_sent": network.bytes_sent if network else None,
                    "bytes_received": network.bytes_recv if network else None},
        "processes": rows,
        "alerts": alerts,
    }


def system_monitor(args):
    if args.tui and (args.json or not sys.stdout.isatty()):
        raise ValueError("--tui requires an interactive terminal with text output.")
    disk_path = volume_path(args.disk)
    thresholds = {resource: getattr(args, f"{resource}_threshold") for resource in ("cpu", "memory", "disk")}
    history = History(args.history_db) if args.record else None
    targets = [psutil.Process(pid) for pid in dict.fromkeys(args.pid)] if args.pid else None
    limit = len(targets) if targets else args.processes or (8 if args.tui else 0)
    samples = count() if args.watch or args.tui else range(1)
    if args.count:
        samples = range(args.count)
    with dashboard.terminal() if args.tui else nullcontext():
        for _ in samples:
            data = sample(args.interval or 1.0, disk_path, limit, thresholds, targets)
            if history is not None:
                history.add("monitor", data)
            if args.tui:
                dashboard.refresh(data)
            else:
                output(data, args)
    return 0


def monitor_history(args):
    output(History(args.history_db).list("monitor", args.limit), args)
    return 0


def saved_alerts(history, resource):
    before = None
    while rows := history.list("monitor", 100, before=before):
        for row in rows:
            data = row["data"]
            for alert in data.get("alerts", []):
                if resource is None or alert["resource"] == resource:
                    yield {"id": row["id"], "timestamp": data.get("timestamp", row["created_at"]), **alert}
        before = rows[-1]["id"]


def monitor_alerts(args):
    alerts = saved_alerts(History(args.history_db), args.resource)
    output(list(islice(alerts, args.limit)), args)


def statistics(values):
    values = [value for value in values if value is not None]
    return {"average": round(sum(values) / len(values), 2), "peak": max(values)} if values else None


def process_report(samples):
    groups = defaultdict(list)
    for sample in samples:
        for row in sample.get("processes", []):
            groups[row["pid"], row["name"], row.get("create_time")].append(row)
    results = []
    for (pid, name, created), rows in groups.items():
        results.append({
            "pid": pid, "name": name, "create_time": created, "samples": len(rows),
            "cpu_percent": statistics(row["cpu_percent"] for row in rows),
            "memory_percent": statistics(row["memory_percent"] for row in rows),
        })
    return sorted(results, key=lambda row: -row["cpu_percent"]["peak"])


def summarize(rows):
    if not rows:
        return {"samples": 0, "message": "No monitoring history found."}
    samples = [row["data"] for row in rows]
    report = {"samples": len(samples), "from": rows[-1]["created_at"], "to": rows[0]["created_at"],
              "cpu_percent": statistics(data["cpu_percent"] for data in samples),
              "memory_percent": statistics(data["memory"]["percent"] for data in samples),
              "disk_percent": statistics(data["disk"]["percent"] for data in samples),
              "alerts": sum(len(data.get("alerts", [])) for data in samples)}
    for section in ("disk_io", "network"):
        fields = {key for sample in samples for key in sample.get(section, {}) if key.endswith("_per_second")}
        report[section] = {field: statistics(data.get(section, {}).get(field) for data in samples)
                           for field in sorted(fields)}
    report["processes"] = process_report(samples)
    return report


def monitor_report(args):
    report = summarize(History(args.history_db).list("monitor", args.limit))
    if args.output is not None:
        write_json(args.output, report)
    output(report, args)
    return 0

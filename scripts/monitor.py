import sys
import time
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path

import psutil

from scripts import dashboard
from scripts.common import History, output, percent, positive_float, positive_int, write_json


def register(subparsers):
    parser = subparsers.add_parser("monitor", help="Monitor resources, alerts and history.")
    parser.add_argument("--watch", action="store_true", help="Sample continuously until interrupted.")
    parser.add_argument("--tui", action="store_true", help="Refresh a live terminal dashboard until interrupted.")
    parser.add_argument("--interval", type=positive_float, help="Seconds per sample (default 1).")
    parser.add_argument("--count", type=positive_int, help="Stop after this many samples.")
    parser.add_argument("--disk", type=Path, default=Path(Path.cwd().anchor), help="Path on the disk to monitor.")
    parser.add_argument("--processes", type=positive_int, default=0, metavar="N", help="Include the top N processes by CPU usage.")
    parser.add_argument("--cpu-threshold", type=percent, help="Alert at this CPU percentage.")
    parser.add_argument("--memory-threshold", type=percent, help="Alert at this RAM percentage.")
    parser.add_argument("--disk-threshold", type=percent, help="Alert at this disk percentage.")
    parser.add_argument("--record", action="store_true", help="Save samples to SQLite history.")
    parser.set_defaults(func=system_monitor)
    actions = parser.add_subparsers(dest="monitor_action")
    history = actions.add_parser("history", help="Show saved monitoring samples.")
    history.add_argument("--limit", type=positive_int, default=20)
    history.set_defaults(func=monitor_history)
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


def prime_processes():
    processes = []
    for process in psutil.process_iter():
        if process.pid == 0:
            continue
        try:
            process.cpu_percent()
            processes.append(process)
        except (psutil.Error, OSError):
            continue
    return processes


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
                         "memory_percent": memory, "status": process.status()})
            if len(rows) == limit:
                break
        except (psutil.Error, OSError):
            continue
    return rows


def sample(interval, disk_path, process_limit=0, thresholds=None):
    processes = prime_processes() if process_limit else []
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
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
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
        "processes": process_usage(processes, process_limit),
        "alerts": alerts,
    }


def system_monitor(args):
    if args.tui and (args.json or not sys.stdout.isatty()):
        raise ValueError("--tui requires an interactive terminal with text output.")
    disk_path = args.disk.expanduser().resolve(strict=True)
    thresholds = {resource: getattr(args, f"{resource}_threshold") for resource in ("cpu", "memory", "disk")}
    history = History(args.history_db) if args.record else None
    count = args.count if args.count is not None else (None if args.watch or args.tui else 1)
    limit = args.processes or (8 if args.tui else 0)
    completed = 0
    with dashboard.terminal() if args.tui else nullcontext():
        while count is None or completed < count:
            data = sample(args.interval or 1.0, disk_path, limit, thresholds)
            if history is not None:
                history.add("monitor", data)
            if args.tui:
                dashboard.refresh(data)
            else:
                output(data, args)
            completed += 1
    return 0


def monitor_history(args):
    output(History(args.history_db).list("monitor", args.limit), args)
    return 0


def statistics(values):
    values = [value for value in values if value is not None]
    return {"average": round(sum(values) / len(values), 2), "peak": max(values)} if values else None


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
        report[section] = {field: statistics(data.get(section, {}).get(field) for data in samples)
                           for field in samples[0].get(section, {}) if field.endswith("_per_second")}
    return report


def monitor_report(args):
    report = summarize(History(args.history_db).list("monitor", args.limit))
    if args.output is not None:
        write_json(args.output, report)
    output(report, args)
    return 0

import os
import platform
import time
from datetime import datetime, timezone

import psutil

from . import disk
from .common import output


def os_info():
    return {"system": platform.system(), "release": platform.release(), "version": platform.version(),
            "hostname": platform.node(), "architecture": platform.machine()}


def uptime():
    boot = psutil.boot_time()
    return {"booted_at": datetime.fromtimestamp(boot, timezone.utc).isoformat(),
            "uptime_seconds": max(0, int(time.time() - boot))}


def cpu():
    try:
        frequency = psutil.cpu_freq()
    except (OSError, NotImplementedError, psutil.Error):
        frequency = None
    return {
        "model": platform.processor() or platform.machine(),
        "physical_cores": psutil.cpu_count(logical=False), "logical_cores": psutil.cpu_count(),
        "frequency_mhz": frequency.current if frequency else None,
        "percent": psutil.cpu_percent(interval=0.1),
    }


def memory():
    ram = psutil.virtual_memory()
    swap = psutil.swap_memory()
    return {"total_bytes": ram.total, "available_bytes": ram.available, "used_bytes": ram.used,
            "percent": ram.percent, "swap_total_bytes": swap.total, "swap_used_bytes": swap.used}


def battery():
    try:
        power = psutil.sensors_battery()
    except (AttributeError, OSError, NotImplementedError, psutil.Error):
        power = None
    if power is None:
        return {"available": False}
    return {"available": True, "percent": power.percent, "plugged_in": power.power_plugged,
            "remaining_seconds": power.secsleft if power.secsleft >= 0 else None}


def hardware():
    return {"cpu": cpu(), "memory": memory(), "battery": battery(), "disks": disk.volumes()}


def info():
    return {"os": os_info(), **uptime(), **hardware()}


def environment(args):
    if args.name is None:
        output(sorted(os.environ, key=str.casefold), args)
    elif args.name in os.environ:
        output({"name": args.name, "value": os.environ[args.name]}, args)
    else:
        raise ValueError(f"Environment variable {args.name!r} is undefined.")


def register(commands):
    parser = commands.add_parser("system", help="Inspect the operating system and hardware.")
    actions = parser.add_subparsers(dest="system_action", required=True)
    for name, reader, description in (
        ("info", info, "Show a complete system summary."),
        ("os", os_info, "Show OS and host details."),
        ("uptime", uptime, "Show boot time and uptime."),
        ("hardware", hardware, "Summarize hardware and storage."),
        ("cpu", cpu, "Inspect processor count, frequency and load."),
        ("memory", memory, "Show RAM and swap usage."),
        ("battery", battery, "Show battery and charging status."),
        ("disks", disk.volumes, "List mounted volumes."),
    ):
        command = actions.add_parser(name, aliases=["ram"] if name == "memory" else [], help=description)
        command.set_defaults(func=show, reader=reader)
    env = actions.add_parser("env", help="List environment names or show one named value.")
    env.add_argument("name", nargs="?")
    env.set_defaults(func=environment)


def show(args):
    output(args.reader(), args)

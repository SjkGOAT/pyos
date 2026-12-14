from pathlib import Path

import psutil

from .common import output


def volume_path(path):
    path = Path(path).expanduser().resolve(strict=True)
    return path if path.is_dir() else path.parent


def usage(path):
    path = volume_path(path)
    space = psutil.disk_usage(str(path))
    return {
        "path": str(path), "total_bytes": space.total, "used_bytes": space.used,
        "free_bytes": space.free, "percent": space.percent,
    }


def volumes():
    rows = []
    for partition in psutil.disk_partitions():
        row = {"device": partition.device, "mount": partition.mountpoint, "filesystem": partition.fstype}
        try:
            space = usage(partition.mountpoint)
            space.pop("path")
            row.update(space)
        except (OSError, psutil.Error) as exc:
            row["error"] = str(exc)
        rows.append(row)
    return rows


def io_counters():
    return [{"device": name, "read_bytes": values.read_bytes, "write_bytes": values.write_bytes,
             "reads": values.read_count, "writes": values.write_count}
            for name, values in sorted((psutil.disk_io_counters(perdisk=True) or {}).items())]


def register(commands):
    parser = commands.add_parser("disk", help="Check storage space and disk activity.")
    actions = parser.add_subparsers(dest="disk_action", required=True)
    space = actions.add_parser("usage", help="Show space on the volume containing a path.")
    space.add_argument("path", nargs="?", default=".")
    actions.add_parser("list", help="List mounted volumes and their usage.")
    actions.add_parser("io", help="Show cumulative disk transfer counters.")
    parser.set_defaults(func=run)


def run(args):
    if args.disk_action == "usage":
        output(usage(args.path), args)
    else:
        output(volumes() if args.disk_action == "list" else io_counters(), args)

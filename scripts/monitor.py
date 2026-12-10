import os
import sys


def system_monitor():
    try:
        import psutil
    except ImportError:
        print(
            "The monitor command requires psutil. Install the project dependencies first.",
            file=sys.stderr,
        )
        return 1

    disk_path = os.path.abspath(os.sep)
    try:
        cpu_percent = psutil.cpu_percent(interval=1)
        memory_info = psutil.virtual_memory()
        disk_usage = psutil.disk_usage(disk_path)
    except (psutil.Error, OSError) as exc:
        print(f"Unable to read system resources: {exc}", file=sys.stderr)
        return 1

    print(f"CPU Usage: {cpu_percent}%")
    print(f"Memory Usage: {memory_info.percent}%")
    print(f"Disk Usage: {disk_usage.percent}%")
    print(f"Total Memory: {memory_info.total / (1024 ** 3):.2f} GiB")
    print(f"Available Memory: {memory_info.available / (1024 ** 3):.2f} GiB")
    print(f"Used Memory: {memory_info.used / (1024 ** 3):.2f} GiB")
    print(f"Total Disk Space: {disk_usage.total / (1024 ** 3):.2f} GiB")
    return 0

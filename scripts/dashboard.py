import os
import shutil
from contextlib import contextmanager

from scripts.common import display


@contextmanager
def terminal():
    if os.name == "nt":
        import ctypes

        console = ctypes.windll.kernel32
        handle = console.GetStdHandle(-11)
        mode = ctypes.c_ulong()
        if not console.GetConsoleMode(handle, ctypes.byref(mode)) or not console.SetConsoleMode(handle, mode.value | 4):
            raise OSError("This terminal does not support live updates.")
    try:
        print("\033[?1049h\033[?25l", end="", flush=True)
        yield
    finally:
        print("\033[?25h\033[?1049l", end="", flush=True)
        if os.name == "nt":
            console.SetConsoleMode(handle, mode.value)


def rate(section, key):
    field = f"{key}_bytes_per_second"
    return display(section[field], field)


def frame(data, width, height):
    width = max(1, min(width - 1, 90))
    bar_size = max(4, min(36, width - 17))
    alerts = {alert["resource"] for alert in data["alerts"]}
    lines = [f"pyos   {data['timestamp']}   Ctrl+C to stop", "-" * width]
    for key, label, value in (("cpu", "CPU", data["cpu_percent"]), ("memory", "RAM", data["memory"]["percent"]),
                              ("disk", "Disk", data["disk"]["percent"])):
        mark = "!" if key in alerts else " "
        filled = round(value * bar_size / 100)
        bar = "=" * filled + " " * (bar_size - filled)
        lines.append(f"{mark} {label:4} {value:5.1f}% [{bar}]")
    io, net = data["disk_io"], data["network"]
    lines.extend(("", f"Read  {rate(io, 'read'):>15}   Write  {rate(io, 'write'):>15}",
                  f"Down  {rate(net, 'received'):>15}   Up     {rate(net, 'sent'):>15}"))
    if alerts:
        lines.append("Alert  " + ", ".join(f"{a['resource']} >= {a['threshold']:g}%" for a in data["alerts"]))
    if data["processes"]:
        lines.extend(("", "     PID     CPU     RAM   PROCESS"))
        for row in data["processes"]:
            name = "".join(c if c.isprintable() else "?" for c in row["name"])
            lines.append(f"{row['pid']:8d}  {row['cpu_percent']:5.1f}%  {row['memory_percent']:5.1f}%   {name}")
    return "\n".join(line[:width] for line in lines[:max(1, height - 1)])


def refresh(data):
    width, height = shutil.get_terminal_size()
    print("\033[H" + frame(data, width, height).replace("\n", "\033[K\n") + "\033[J", end="", flush=True)

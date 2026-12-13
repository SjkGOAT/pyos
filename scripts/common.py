import argparse
import json
import math
import os
import shutil
import sqlite3
import stat
import sys
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

__version__ = "0.3.0"


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def positive_float(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("must be a finite positive number")
    return number


def percent(value):
    number = float(value)
    if not math.isfinite(number) or not 0 <= number <= 100:
        raise argparse.ArgumentTypeError("must be between 0 and 100")
    return number


def data_dir():
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "pyos"
    return Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / "pyos"


def is_link(path):
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def safe_path(path):
    path = Path(os.path.abspath(path.expanduser()))
    for part in (path, *path.parents):
        if os.path.lexists(part) and is_link(part):
            raise ValueError(f"Symbolic links and junctions are not allowed: {part}")
    return path


def write_json(path, data):
    payload = json.dumps(data, indent=2, allow_nan=False, default=str)
    with path.expanduser().open("x", encoding="utf-8") as stream:
        stream.write(payload + "\n")


def display(value, key=""):
    if value is None:
        return "unavailable"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (int, float)) and ("bytes" in key or key in {"size", "total_size", "reclaimable_size"}):
        for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
            if abs(value) < 1024 or unit == "PiB":
                return f"{value:.2f} {unit}" + ("/s" if key.endswith("_per_second") else "")
            value /= 1024
    if key == "create_time":
        return str(value)
    if key in ("uptime_seconds", "remaining_seconds"):
        return str(timedelta(seconds=value))
    if key == "percent" or key.endswith("_percent"):
        return f"{value:g}%" if isinstance(value, int) else f"{value:.2f}%"
    if isinstance(value, float):
        return f"{value:,.2f}"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=True, default=str)
    return printable(str(value))


def printable(value):
    if not value.isprintable():
        value = json.dumps(value, ensure_ascii=True)[1:-1]
    encoding = getattr(sys.stdout, "encoding", None)
    if encoding and not value.isascii():
        return value.encode(encoding, "backslashreplace").decode(encoding)
    return value


def label(key):
    names = {"cpu": "CPU", "os": "OS", "io": "I/O", "pid": "PID", "ppid": "PPID", "mhz": "MHz",
             "id": "ID", "mtu": "MTU", "ram": "RAM", "ok": "OK", "sha256": "SHA-256"}
    words = key.split("_")
    return printable(" ".join(names.get(word, word.capitalize() if i == 0 else word) for i, word in enumerate(words)))


def table(data, indent):
    prefix = " " * indent
    keys = list(dict.fromkeys(key for row in data for key in row))
    headers = [label(key).upper() for key in keys]
    rows = [[display(row.get(key), key) for key in keys] for row in data]
    widths = [max(map(len, column)) for column in zip(headers, *rows, strict=True)]
    if sum(widths) + 2 * (len(keys) - 1) + indent > shutil.get_terminal_size((120, 24)).columns:
        for index, row in enumerate(data):
            if index:
                print()
            render(row, indent)
        return
    for row in [headers, *rows]:
        print(prefix + "  ".join(value.ljust(width) for value, width in zip(row, widths, strict=True)).rstrip())


def render(data, indent=0):
    prefix = " " * indent
    if isinstance(data, list):
        if not data:
            print(f"{prefix}No results.")
        elif all(isinstance(row, dict) for row in data):
            table(data, indent)
        else:
            for value in data:
                print(prefix + display(value))
    elif isinstance(data, dict):
        for key, value in data.items():
            if key in ("warnings", "processes", "alerts") and not value:
                continue
            title = label(key)
            if isinstance(value, (dict, list)):
                print(f"{prefix}{title}:")
                render(value, indent + 2)
            else:
                print(f"{prefix}{title}: {display(value, key)}")
    else:
        print(prefix + display(data))


def output(data, args):
    if getattr(args, "json", False):
        print(json.dumps(data, ensure_ascii=True, default=str, allow_nan=False), flush=True)
    else:
        render(data)


class History:
    def __init__(self, path=None):
        self.path = Path(path).expanduser() if path is not None else data_dir() / "history.sqlite3"

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=10)
        try:
            connection.execute("CREATE TABLE IF NOT EXISTS history (id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, category TEXT NOT NULL, data TEXT NOT NULL)")
            connection.execute("CREATE INDEX IF NOT EXISTS history_category_id ON history (category, id)")
        except sqlite3.Error:
            connection.close()
            raise
        return connection

    def prepare(self):
        with closing(self._connect()) as connection, connection:
            connection.execute("SELECT id, created_at, category, data FROM history LIMIT 0")
            connection.execute("BEGIN IMMEDIATE")

    def claim_schedule(self, config, name, day):
        with closing(self._connect()) as connection, connection:
            connection.execute("CREATE TABLE IF NOT EXISTS schedules (config TEXT, task TEXT, day TEXT, "
                               "PRIMARY KEY (config, task))")
            cursor = connection.execute(
                "INSERT INTO schedules VALUES (?, ?, ?) ON CONFLICT(config, task) "
                "DO UPDATE SET day = excluded.day WHERE schedules.day < excluded.day",
                (str(config), name, day),
            )
            return bool(cursor.rowcount)

    def scheduled_today(self, config, day):
        if not self.path.exists():
            return set()
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schedules'").fetchone():
                return set()
            rows = connection.execute("SELECT task FROM schedules WHERE config = ? AND day >= ?", (str(config), day))
            return {row[0] for row in rows}

    def add(self, category, data):
        payload = json.dumps(data, default=str, allow_nan=False)
        created_at = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute("INSERT INTO history (created_at, category, data) VALUES (?, ?, ?)",
                                        (created_at, category, payload))
            return cursor.lastrowid

    def _read(self, query, values):
        if not self.path.exists():
            return []
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            rows = connection.execute(query, values).fetchall()
        return [{"id": row[0], "created_at": row[1], "category": row[2], "data": json.loads(row[3])} for row in rows]

    def list(self, category=None, limit=20):
        query = "SELECT id, created_at, category, data FROM history"
        values = ()
        if category:
            query += " WHERE category = ?"
            values = (category,)
        return self._read(query + " ORDER BY id DESC LIMIT ?", (*values, positive_int(limit)))

    def get(self, category, record_id):
        rows = self._read("SELECT id, created_at, category, data FROM history WHERE category = ? AND id = ?",
                          (category, record_id))
        return rows[0] if rows else None

import argparse
import json
import math
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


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
    if isinstance(value, float):
        return f"{value:,.2f}"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=True, default=str)
    return str(value)


def render(data, indent=0):
    prefix = " " * indent
    if isinstance(data, list):
        if not data:
            print(f"{prefix}No results.")
        elif all(isinstance(row, dict) for row in data):
            keys = list(dict.fromkeys(key for row in data for key in row))
            rows = [[display(row.get(key), key).replace("\n", " ").replace("\r", " ") for key in keys] for row in data]
            labels = [key.replace("_", " ").upper() for key in keys]
            widths = [min(80, max(len(label), *(len(row[i]) for row in rows))) for i, label in enumerate(labels)]
            for row in [labels, *rows]:
                print(prefix + "  ".join((value if len(value) <= width else value[:width - 3] + "...").ljust(width)
                                         for value, width in zip(row, widths)).rstrip())
        else:
            for value in data:
                print(prefix + display(value))
    elif isinstance(data, dict):
        for key, value in data.items():
            if key == "warnings" and not value:
                continue
            label = key.replace("_", " ").capitalize()
            if isinstance(value, (dict, list)):
                print(f"{prefix}{label}:")
                render(value, indent + 2)
            else:
                print(f"{prefix}{label}: {display(value, key)}")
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
        return [{"id": row[0], "created_at": row[1], "data": json.loads(row[2])} for row in rows]

    def list(self, category, limit=20):
        return self._read("SELECT id, created_at, data FROM history WHERE category = ? ORDER BY id DESC LIMIT ?",
                          (category, positive_int(limit)))

    def get(self, category, record_id):
        rows = self._read("SELECT id, created_at, data FROM history WHERE category = ? AND id = ?",
                          (category, record_id))
        return rows[0] if rows else None

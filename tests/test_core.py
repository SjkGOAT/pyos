import argparse
import io
import json
import math
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import MagicMock, patch

import pyos
from pyos.cli import build_parser, main
from pyos.common import History, percent, positive_float
from tests.support import CliTest


class CoreTests(unittest.TestCase):
    def test_shared_flags_work_at_each_command_level(self):
        for argv in (["--json", "files", "history"], ["files", "--json", "history"],
                     ["files", "history", "--json"]):
            with self.subTest(argv=argv):
                args = build_parser().parse_args(argv + ["--history-db", "custom.sqlite3"])
                self.assertTrue(args.json)
                self.assertEqual(args.history_db, Path("custom.sqlite3"))

    def test_invalid_sampling_values_are_rejected(self):
        for number in ("nan", "inf", "-inf", "0", "-1"):
            with self.subTest(number=number), self.assertRaises(argparse.ArgumentTypeError):
                positive_float(number)
        for number in ("nan", "inf", "-1", "101"):
            with self.subTest(number=number), self.assertRaises(argparse.ArgumentTypeError):
                percent(number)
        self.assertEqual(percent("0"), 0)
        self.assertEqual(percent("100"), 100)

    def test_errors_are_json_and_return_failure(self):
        args = argparse.Namespace(json=True, func=lambda args: Path("missing-pyos-file").read_text())
        with patch("pyos.cli.build_parser") as parser, redirect_stderr(io.StringIO()) as stderr:
            parser.return_value.parse_args.return_value = args
            self.assertEqual(main([]), 1)
        self.assertIn("error", json.loads(stderr.getvalue()))

    def test_interrupt_returns_130(self):
        args = argparse.Namespace(json=False, func=lambda args: (_ for _ in ()).throw(KeyboardInterrupt()))
        with patch("pyos.cli.build_parser") as parser, redirect_stderr(io.StringIO()):
            parser.return_value.parse_args.return_value = args
            self.assertEqual(main([]), 130)

    def test_history_is_persistent_ordered_and_scoped(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nested" / "history.sqlite3"
            history = History(path)
            self.assertEqual(history.list("files"), [])
            self.assertFalse(path.exists())
            first = history.add("files", {"path": "one"})
            history.add("monitor", {"cpu_percent": 1})
            last = history.add("files", {"path": "two"})
            reopened = History(path)
            self.assertEqual([row["id"] for row in reopened.list("files")], [last, first])
            self.assertEqual(reopened.get("files", first)["data"], {"path": "one"})
            self.assertEqual(len(reopened.list("files", limit=1)), 1)
            self.assertIsNone(reopened.get("monitor", first))
            with self.assertRaises(ValueError):
                history.add("monitor", {"cpu_percent": math.nan})
            self.assertEqual(len(history.list("monitor")), 1)


class CommandTests(CliTest):
    def test_module_entry_point(self):
        result = subprocess.check_output([sys.executable, "-m", "pyos", "--version"], text=True)
        self.assertEqual(result.strip(), f"pyos {pyos.__version__}")

    def test_plugins_use_global_options_and_history(self):
        def run(args):
            data = {"value": args.value}
            pyos.History(args.history_db).add("example", data)
            pyos.output(data, args)

        def register(commands):
            command = commands.add_parser("example")
            command.add_argument("value")
            command.set_defaults(func=run)

        plugin = MagicMock()
        plugin.load.return_value = register
        with patch("pyos.cli.entry_points", return_value=[plugin]) as plugins:
            self.assertEqual(self.cli("example", "ok", config=False), {"value": "ok"})
            plugins.assert_called_once_with(group="pyos.commands")
        self.assertEqual(self.cli("history", "example", config=False)[0]["data"], {"value": "ok"})

    def test_plugin_failure_leaves_builtin_commands_usable(self):
        broken = MagicMock()
        broken.load.side_effect = ImportError("package missing")
        with patch("pyos.cli.entry_points", return_value=[broken]):
            self.assertEqual(self.cli("history", config=False), [])
        self.assertIn("package missing", self.stderr)

    def test_process_list_keeps_options_from_parent(self):
        parser = build_parser()
        for argv in (["--search", "py", "--limit", "2", "list"], ["--limit", "2", "search", "py"],
                     ["list", "--search", "py", "--limit", "2"]):
            with self.subTest(args=argv):
                args = parser.parse_args(["process", "--sort", "name", *argv])
                self.assertEqual((args.search, args.limit, args.sort), ("py", 2, "name"))

    def test_implicit_previews_do_not_write_logs_or_history(self):
        self.settings(log_file="pyos.log")
        source = self.root / "test.txt"
        source.write_text("test")
        self.assertEqual(self.cli("files", "batch", "delete", source)["status"], "preview")
        self.assertFalse(self.log.exists())
        self.assertFalse(self.db.exists())
        self.assertTrue(source.exists())

    def test_history_cursor_is_exclusive_and_respects_category(self):
        history = History(self.db)
        earlier = history.add("files", {})
        history.add("automate", {})
        recent = history.add("files", {})
        rows = self.cli("history", "files", "--before", recent, config=False)
        self.assertEqual([row["id"] for row in rows], [earlier])


if __name__ == "__main__":
    unittest.main()

import argparse
import io
import json
import math
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from main import build_parser, main
from scripts.common import History, percent, positive_float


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
        with patch("main.build_parser") as parser, redirect_stderr(io.StringIO()) as stderr:
            parser.return_value.parse_args.return_value = args
            self.assertEqual(main([]), 1)
        self.assertIn("error", json.loads(stderr.getvalue()))

    def test_interrupt_returns_130(self):
        args = argparse.Namespace(json=False, func=lambda args: (_ for _ in ()).throw(KeyboardInterrupt()))
        with patch("main.build_parser") as parser, redirect_stderr(io.StringIO()):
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


if __name__ == "__main__":
    unittest.main()

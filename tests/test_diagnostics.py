import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import psutil

from pyos import disk, system
from pyos.common import History
from tests.support import CliTest


class SystemTests(CliTest):
    def test_environment_lists_names_and_reads_one_at_a_time(self):
        with patch.dict(os.environ, PYOS_TEST_VALUE="test-string"):
            names = self.cli("system", "env", config=False)
            self.assertIn("PYOS_TEST_VALUE", names)
            self.assertNotIn("test-string", names)
            value = self.cli("system", "env", "PYOS_TEST_VALUE", config=False)
            self.assertEqual(value["value"], "test-string")
        missing = self.cli("system", "env", "PYOS_UNKNOWN_ENV", code=1, config=False)
        self.assertIn("undefined", missing["error"])

    def test_system_summary_handles_missing_sensors(self):
        with (
            patch.object(psutil, "cpu_freq", side_effect=NotImplementedError),
            patch.object(psutil, "sensors_battery", return_value=None, create=True),
            patch.object(disk, "volumes", return_value=[]),
        ):
            result = self.cli("system", "info", config=False)
        self.assertIsNone(result["cpu"]["frequency_mhz"])
        self.assertFalse(result["battery"]["available"])
        self.assertGreater(result["memory"]["total_bytes"], 0)
        self.assertGreaterEqual(result["uptime_seconds"], 0)

    def test_disk_usage_accepts_a_file(self):
        self.settings()
        result = self.cli("disk", "usage", self.config)
        self.assertEqual(Path(result["path"]), self.root)
        self.assertGreater(result["total_bytes"], 0)

    def test_inaccessible_volumes_do_not_hide_available_ones(self):
        volumes = [SimpleNamespace(device=name, mountpoint=name, fstype="test") for name in ("one", "two")]
        with (
            patch.object(psutil, "disk_partitions", return_value=volumes),
            patch.object(disk, "usage", side_effect=[PermissionError(), {"path": "two", "percent": 50}]),
        ):
            rows = self.cli("system", "disks", config=False)
        self.assertIn("error", rows[0])
        self.assertEqual(rows[1]["percent"], 50)


class DiagnosticTests(CliTest):
    def test_report_includes_checks_even_when_a_measurement_fails(self):
        self.settings(monitor={"cpu_threshold": 0, "memory_threshold": 0, "disk_threshold": 0})
        target = self.root / "report.json"
        with (
            patch.object(psutil, "cpu_percent", return_value=35),
            patch.object(psutil, "virtual_memory", side_effect=OSError("memory unavailable")),
            patch.object(system, "info", side_effect=psutil.AccessDenied()),
        ):
            result = self.cli("doctor", "report", self.root, "--cpu-threshold", 80,
                              "--output", target, code=1)
        checks = result["checks"]
        self.assertTrue(checks["cpu"]["ok"])
        self.assertFalse(checks["disk"]["ok"])
        self.assertEqual(checks["memory"]["error"], "memory unavailable")
        self.assertIn("system_error", result)
        self.assertEqual(json.loads(target.read_text()), result)
        self.cli("doctor", "disk", self.root, "--output", target, code=1)
        self.assertEqual(json.loads(target.read_text()), result)

    def test_invalid_configuration_is_reported(self):
        self.config.write_text('{"tasks": {}, "tasks": {}}', encoding="utf-8")
        result = self.cli("diagnostics", "config", code=1)
        self.assertFalse(result["ok"])
        self.assertIn("Duplicate", result["error"])
        self.assertIn("Duplicate", self.cli("config", "check", code=1)["error"])

    def test_permission_checks_do_not_create_missing_paths(self):
        self.settings()
        path = self.root / "missing"
        self.assertFalse(self.cli("diagnostics", "permissions", path, code=1)["exists"])
        self.assertFalse(self.cli("doctor", "disk", path, code=1)["ok"])
        self.assertFalse(path.exists())

    def test_recent_logs_and_event_summaries(self):
        self.settings(log_file="pyos.log", history_db="history.sqlite3")
        History(self.db).add("automate", {"task": "build", "status": "failed", "output": "ignored"})
        self.cli("system", "uptime", history=False)
        logs = self.cli("doctor", "logs", "--limit", 1, history=False)
        self.assertTrue(logs["ok"])
        self.assertEqual(len(logs["lines"]), 1)
        self.assertIn("system exited 0", logs["lines"][0])
        self.assertEqual(logs["events"][0]["task"], "build")
        self.assertNotIn("output", logs["events"][0])
        self.db.write_bytes(b"invalid database")
        partial = self.cli("doctor", "logs", "--limit", 1, history=False, code=1)
        self.assertEqual(partial["lines"], logs["lines"])
        self.assertIn("history_error", partial)

    def test_log_cannot_corrupt_configuration_or_history(self):
        for name in (self.db.name, self.config.name):
            with self.subTest(name=name):
                self.settings(log_file=name)
                before = self.config.read_bytes()
                self.assertIn("separate", self.cli("system", "uptime", code=1)["error"])
                self.assertEqual(self.config.read_bytes(), before)
                self.assertFalse(self.db.exists())

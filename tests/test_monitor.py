import argparse
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import psutil

from pyos import dashboard, monitor
from pyos.common import History
from tests.support import CliTest


class MonitorTests(unittest.TestCase):
    def test_rates_use_measured_elapsed_time_and_handle_reset(self):
        before = SimpleNamespace(read_bytes=100)
        self.assertEqual(monitor.rate(before, SimpleNamespace(read_bytes=700), "read_bytes", 3), 200)
        self.assertEqual(monitor.rate(before, SimpleNamespace(read_bytes=20), "read_bytes", 3), 0)
        self.assertIsNone(monitor.rate(None, before, "read_bytes", 3))

    def test_sample_alerts_and_unavailable_counters(self):
        memory = SimpleNamespace(percent=75, total=1000, used=750, available=250)
        disk = SimpleNamespace(percent=40, total=1000, used=400, free=600)
        with patch.object(monitor.psutil, "disk_io_counters", side_effect=OSError), \
             patch.object(monitor.psutil, "net_io_counters", return_value=None), \
             patch.object(monitor.psutil, "cpu_percent", return_value=80), \
             patch.object(monitor.psutil, "virtual_memory", return_value=memory), \
             patch.object(monitor.psutil, "disk_usage", return_value=disk), \
             patch.object(monitor.time, "monotonic", side_effect=[10, 12]):
            data = monitor.sample(1, Path.cwd(), thresholds={"cpu": 80, "memory": 90, "disk": None})
        self.assertEqual(data["interval_seconds"], 2)
        self.assertEqual(data["alerts"], [{"resource": "cpu", "percent": 80, "threshold": 80}])
        self.assertIsNone(data["network"]["sent_bytes_per_second"])
        self.assertIsNone(data["disk_io"]["read_bytes_per_second"])

    def test_process_usage_skips_exited_processes_and_sorts(self):
        exited = MagicMock()
        exited.cpu_percent.side_effect = psutil.NoSuchProcess(1)
        idle = MagicMock(pid=2)
        busy = MagicMock(pid=3)
        for process, cpu in ((idle, 1), (busy, 80)):
            process.name.return_value = "worker"
            process.cpu_percent.return_value = cpu
            process.memory_percent.return_value = 5
            process.status.return_value = "running"
        rows = monitor.process_usage([idle, exited, busy], 1)
        self.assertEqual([row["pid"] for row in rows], [3])
        idle.name.assert_not_called()
        idle.status.assert_not_called()

    def test_prime_processes_excludes_system_idle(self):
        idle = MagicMock(pid=0)
        worker = MagicMock(pid=1)
        with patch.object(monitor.psutil, "process_iter", return_value=[idle, worker]):
            self.assertEqual(monitor.prime_processes(), [worker])
        idle.cpu_percent.assert_not_called()

    def test_count_records_each_sample_without_watch(self):
        parser = argparse.ArgumentParser()
        parser.set_defaults(history_db=None, json=True)
        monitor.register(parser.add_subparsers())
        args = parser.parse_args(["monitor", "--count", "2", "--record"])
        with patch.object(monitor, "sample", return_value={"cpu_percent": 12}) as sample, \
             patch.object(monitor, "History") as history, \
             patch.object(monitor, "output") as output:
            self.assertEqual(args.func(args), 0)
        self.assertEqual(sample.call_count, 2)
        self.assertEqual(output.call_count, 2)
        self.assertEqual(history.return_value.add.call_count, 2)

    def test_report_aggregates_alerts_and_missing_rates(self):
        rows = [{"created_at": f"time{value}", "data": {
            "cpu_percent": value, "memory": {"percent": 40}, "disk": {"percent": 60},
            "network": {"sent_bytes_per_second": rate}, "alerts": alerts}}
            for value, rate, alerts in ((80, None, ["cpu"]), (20, 100, []))]
        report = monitor.summarize(rows)
        self.assertEqual(report["cpu_percent"], {"average": 50, "peak": 80})
        self.assertEqual(report["network"]["sent_bytes_per_second"], {"average": 100, "peak": 100})
        self.assertEqual(report["alerts"], 1)
        self.assertEqual(report["from"], "time20")
        self.assertEqual(monitor.summarize([])["samples"], 0)

    def test_report_export_preserves_existing_files(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "report.json"
            target.write_text("existing report", encoding="utf-8")
            args = SimpleNamespace(history_db=Path(directory) / "history.db", limit=20,
                                   output=target, json=True)
            with self.assertRaises(FileExistsError):
                monitor.monitor_report(args)
            self.assertEqual(target.read_text(encoding="utf-8"), "existing report")

    def test_empty_history_report_export(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "report.json"
            args = SimpleNamespace(history_db=Path(directory) / "history.db", limit=20,
                                   output=target, json=True)
            with patch.object(monitor, "output"):
                self.assertEqual(monitor.monitor_report(args), 0)
            self.assertEqual(json.loads(target.read_text(encoding="utf-8"))["samples"], 0)
            self.assertFalse(args.history_db.exists())


class MonitorCommands(CliTest):
    def test_targeted_monitor_records_alerts_and_reports(self):
        self.settings(monitor={"interval": 0.02, "memory_threshold": 0})
        result = self.cli("monitor", "--pid", os.getpid(), "--record", "--cpu-threshold", 0)
        self.assertEqual([p["pid"] for p in result["processes"]], [os.getpid()])
        self.assertEqual(len(result["alerts"]), 2)
        self.assertIn("! CPU", dashboard.frame(result, 80, 24))
        compact = dashboard.frame(result, 25, 8).splitlines()
        self.assertEqual(len(compact), 7)
        self.assertTrue(all(len(row) < 25 for row in compact))
        report = self.cli("monitor", "report")
        self.assertEqual(report["processes"][0]["samples"], 1)
        self.assertEqual(report["alerts"], 2)
        self.assertIn("%", self.cli("monitor", "report", json_output=False))
        alerts = self.cli("monitor", "alerts", "--resource", "memory")
        self.assertEqual([row["resource"] for row in alerts], ["memory"])
        self.assertEqual(alerts[0]["timestamp"], result["timestamp"])

    def test_alert_limit_only_counts_matches(self):
        self.settings()
        history = History(self.db)
        alert = {"resource": "disk", "percent": 95, "threshold": 90}
        match = history.add("monitor", {"alerts": [alert]})
        history.add("monitor", {"alerts": []})
        alerts = self.cli("monitor", "alerts", "--limit", 1)
        self.assertEqual([row["id"] for row in alerts], [match])

    def test_pid_reuse_keeps_process_reports_separate(self):
        samples = [{"processes": [{"pid": 7, "name": "job", "cpu_percent": cpu,
                                   "memory_percent": 1, "create_time": created}]}
                   for cpu, created in [(50, 100), (30, 100), (80, 200)]]
        newer, older = monitor.process_report(samples)
        self.assertEqual(newer["samples"], 1)
        self.assertEqual(older["cpu_percent"], {"average": 40, "peak": 50})

    def test_dashboard_rejects_json(self):
        self.assertIn("interactive", self.cli("monitor", "--tui", config=False, code=1)["error"])
        self.assertFalse(self.db.exists())


if __name__ == "__main__":
    unittest.main()

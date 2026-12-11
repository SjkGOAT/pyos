import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import psutil

from scripts import processes


class ProcessTests(unittest.TestCase):
    def args(self, **values):
        defaults = dict(pid=42, action="terminate", yes=False, dry_run=False, create_time=None, timeout=1, history_db=None, json=True)
        return SimpleNamespace(**(defaults | values))

    def process(self, created=123.0):
        process = MagicMock()
        process.create_time.return_value = created
        process.name.return_value = "worker"
        process.is_running.return_value = True
        return process

    @patch.object(processes.os, "name", "posix")
    @patch.object(processes.psutil, "Process")
    def test_cli_and_ancestors_are_protected(self, factory):
        current = factory.return_value
        current.pid = 100
        current.parents.return_value = [SimpleNamespace(pid=10), SimpleNamespace(pid=20)]
        self.assertEqual(processes.protected_pids(), {0, 1, 100, 10, 20})

    @patch.object(processes.os, "name", "nt")
    @patch.object(processes.psutil, "Process")
    def test_windows_system_process_is_protected(self, factory):
        factory.return_value.pid = 100
        factory.return_value.parents.return_value = []
        self.assertEqual(processes.protected_pids(), {0, 1, 4, 100})

    @patch.object(processes, "output")
    @patch.object(processes, "History")
    @patch.object(processes, "protected_pids", return_value={0, 1, 2})
    @patch.object(processes.psutil, "Process")
    def test_control_requires_explicit_confirmation(self, factory, protected, history, output):
        process = factory.return_value = self.process()
        self.assertEqual(processes.control_process(self.args()), 0)
        process.terminate.assert_not_called()
        history.assert_not_called()
        self.assertTrue(output.call_args.args[0]["dry_run"])

    @patch.object(processes, "output")
    @patch.object(processes, "protected_pids", return_value=set())
    @patch.object(processes.psutil, "Process")
    def test_dry_run_overrides_confirmation(self, factory, protected, output):
        process = factory.return_value = self.process()
        processes.control_process(self.args(yes=True, dry_run=True))
        process.terminate.assert_not_called()

    @patch.object(processes, "protected_pids", return_value={0, 1, 42})
    @patch.object(processes.psutil, "Process")
    def test_protected_process_is_never_controlled(self, factory, protected):
        with self.assertRaises(ValueError):
            processes.control_process(self.args(yes=True))
        factory.assert_not_called()

    @patch.object(processes, "History")
    @patch.object(processes, "protected_pids", return_value=set())
    @patch.object(processes.psutil, "Process")
    def test_changed_pid_is_rejected(self, factory, protected, history):
        first, replacement = self.process(123), self.process(456)
        factory.side_effect = [first, replacement]
        with self.assertRaises(ValueError):
            processes.control_process(self.args(yes=True))
        first.terminate.assert_not_called()
        replacement.terminate.assert_not_called()

    @patch.object(processes, "protected_pids", return_value=set())
    @patch.object(processes.psutil, "Process")
    def test_expected_creation_time_is_required_to_match(self, factory, protected):
        process = factory.return_value = self.process(456)
        with self.assertRaises(ValueError):
            processes.control_process(self.args(yes=True, create_time=123))
        process.terminate.assert_not_called()

    @patch.object(processes, "History")
    @patch.object(processes, "protected_pids", return_value=set())
    @patch.object(processes.psutil, "Process")
    def test_unwritable_history_prevents_mutation(self, factory, protected, history):
        process = factory.return_value = self.process()
        history.return_value.prepare.side_effect = OSError("read-only database")
        with self.assertRaises(OSError):
            processes.control_process(self.args(yes=True))
        process.terminate.assert_not_called()

    @patch.object(processes, "output")
    @patch.object(processes, "History")
    @patch.object(processes, "protected_pids", return_value=set())
    @patch.object(processes.psutil, "Process")
    def test_termination_timeout_is_recorded_without_escalation(self, factory, protected, history, output):
        process = factory.return_value = self.process()
        process.wait.side_effect = psutil.TimeoutExpired(1, pid=42)
        self.assertEqual(processes.control_process(self.args(yes=True)), 1)
        process.terminate.assert_called_once_with()
        process.kill.assert_not_called()
        self.assertEqual(history.return_value.add.call_args.args[1]["status"], "timeout")

    @patch.object(processes, "output")
    @patch.object(processes, "History")
    @patch.object(processes, "protected_pids", return_value=set())
    @patch.object(processes.psutil, "Process")
    def test_confirmed_termination_records_success(self, factory, protected, history, output):
        process = factory.return_value = self.process()
        process.wait.return_value = 0
        self.assertEqual(processes.control_process(self.args(yes=True)), 0)
        process.terminate.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=1)
        record = history.return_value.add.call_args.args
        self.assertEqual(record[0], "processes")
        self.assertEqual(record[1]["status"], "exited")
        self.assertEqual(record[1]["exit_code"], 0)

    @patch.object(processes, "output")
    @patch.object(processes.time, "sleep")
    @patch.object(processes.psutil, "process_iter")
    def test_listing_search_sort_and_disappearing_processes(self, iterator, sleep, output):
        worker, helper, vanished, idle = MagicMock(pid=20), MagicMock(pid=30), MagicMock(pid=40), MagicMock(pid=0)
        worker.as_dict.return_value = dict(pid=20, name="worker", cmdline=["task"], username="me", status="running", create_time=1, memory_info=SimpleNamespace(rss=200), memory_percent=2)
        helper.as_dict.return_value = dict(pid=30, name="helper", cmdline=["task"], username="me", status="running", create_time=2, memory_info=SimpleNamespace(rss=100), memory_percent=1)
        worker.cpu_percent.side_effect = [0, 10]
        helper.cpu_percent.side_effect = [0, 20]
        worker.name.return_value = "worker"
        helper.name.return_value = "helper"
        worker.cmdline.return_value = ["task"]
        helper.cmdline.return_value = ["task"]
        vanished.as_dict.side_effect = psutil.NoSuchProcess(40)
        iterator.return_value = [idle, worker, helper, vanished]
        args = self.args(search="TASK", sort="cpu", limit=1, interval=0.1)
        self.assertEqual(processes.list_processes(args), 0)
        sleep.assert_called_once_with(0.1)
        rows = output.call_args.args[0]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["pid"], 30)
        self.assertEqual(rows[0]["cpu_percent"], 20)
        self.assertNotIn("cmdline", rows[0])
        self.assertNotIn("create_time", rows[0])
        idle.cpu_percent.assert_not_called()


if __name__ == "__main__":
    unittest.main()

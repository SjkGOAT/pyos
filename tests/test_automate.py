import json
import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from pyos import automate
from pyos.common import History
from tests.support import CliTest


def command(code, **options):
    return {"command": ["$python", "-c", code], **options}


class AutomationTests(CliTest):
    def test_dry_run_expands_variables_and_orders_shared_dependencies(self):
        self.settings(variables={"text": "default"}, log_file="pyos.log", tasks={
            "prepare": {"command": ["$python", "-c", "pass", "$text", "$$"]},
            "left": command("pass", depends_on=["prepare"]),
            "right": command("pass", depends_on=["prepare"]),
            "parent": command("pass", depends_on=["left", "right"]),
        })
        with patch.object(automate.subprocess, "run") as run:
            result = self.cli("automate", "run", "parent", "--var", "text=first second", "--dry-run")
        run.assert_not_called()
        self.assertEqual([step["task"] for step in result["steps"]], ["prepare", "left", "right", "parent"])
        self.assertEqual(result["steps"][0]["command"], [sys.executable, "-c", "pass", "first second", "$"])
        self.assertFalse(self.db.exists())
        self.assertFalse(self.log.exists())

    def test_missing_variable_fails_before_dependencies_start(self):
        self.settings(tasks={"start": command("pass"), "end": command("$missing", depends_on=["start"])})
        with patch.object(automate.subprocess, "run") as run:
            self.assertIn("missing", self.cli("automate", "run", "end", code=1)["error"])
        run.assert_not_called()
        self.assertFalse(self.db.exists())

    def test_arguments_are_passed_as_literal_strings(self):
        self.settings(tasks={"show": {"command": ["$python", "-c", "import sys;print(sys.argv[1])", "$value"],
                                     "cwd": "$config_dir", "notify": True}})
        result = self.cli("automate", "run", "show", "--var", "value=a b & c")
        self.assertEqual(result["steps"][0]["attempts"][0]["output"], "a b & c")
        self.assertIn("show completed", self.stderr)
        self.assertEqual(self.cli("automate", "logs")[0]["data"]["status"], "completed")

    def test_retry_then_success_uses_config_directory(self):
        script = ("from pathlib import Path\np = Path('marker')\nexists = p.exists()\n"
                  "p.touch()\nraise SystemExit(0 if exists else 1)")
        self.settings(tasks={"retry": command(script, retries=2, retry_delay=0)})
        result = self.cli("automate", "run", "retry")
        self.assertEqual([attempt["exit_code"] for attempt in result["steps"][0]["attempts"]], [1, 0])
        self.assertTrue((self.root / "marker").exists())

    def test_failed_dependencies_skip_dependents_and_log_each_result(self):
        self.settings(tasks={"bad": command("raise SystemExit(3)", retries=1, retry_delay=0),
                             "dependent": command("pass", depends_on=["bad"])})
        result = self.cli("automate", "run", "dependent", code=1)
        failed, skipped = result["steps"]
        self.assertEqual(len(failed["attempts"]), 2)
        self.assertEqual(skipped["status"], "skipped")
        self.assertEqual(skipped["blocked_by"], ["bad"])
        self.assertEqual([r["data"]["task"] for r in self.cli("automate", "history")], ["dependent", "bad"])

    def test_timeout_and_output_limit(self):
        self.settings(tasks={"slow": command("import time; time.sleep(5)", timeout=0.05),
                             "verbose": command("print('a' * 10000)")})
        result = self.cli("automate", "run", "slow", code=1)
        self.assertIn("Timed out", result["steps"][0]["attempts"][0]["error"])
        attempt = self.cli("automate", "run", "verbose")["steps"][0]["attempts"][0]
        self.assertTrue(attempt["truncated"])
        self.assertLessEqual(len(attempt["output"]), 8192)

    def test_scheduler_marks_daily_tasks_once_and_leaves_manual_tasks_alone(self):
        self.settings(tasks={"early": command("pass", schedule="04:00"),
                             "late": command("pass", schedule="19:00"), "manual": command("pass")})
        with patch.object(automate, "datetime") as clock:
            clock.now.return_value = datetime(2026, 3, 3, 4, 0)
            preview = self.cli("automate", "schedule", "--dry-run")
            self.assertEqual([s["task"] for s in preview["steps"]], ["early"])
            self.assertFalse(self.db.exists())
            self.assertEqual(len(self.cli("automate", "schedule")["steps"]), 1)
            self.assertEqual(self.cli("automate", "schedule")["steps"], [])
            clock.now.return_value = datetime(2026, 3, 3, 23, 59)
            self.assertEqual(self.cli("automate", "schedule")["steps"][0]["task"], "late")
            clock.now.return_value = datetime(2026, 3, 4, 19, 0)
            self.assertEqual(len(self.cli("automate", "schedule")["steps"]), 2)
        self.assertEqual(len(self.cli("automate", "logs")), 4)

    def test_failed_history_prevents_execution(self):
        self.settings(tasks={"test": command("pass")})
        self.db.write_text("invalid")
        with patch.object(automate.subprocess, "run") as run:
            self.cli("automate", "run", "test", code=1)
        run.assert_not_called()

    def test_later_schedule_reuses_today_scheduled_dependencies(self):
        self.settings(tasks={
            "setup": command("pass"),
            "first": command("pass", schedule="01:00", depends_on=["setup"]),
            "second": command("pass", schedule="02:00", depends_on=["first"]),
        })
        with patch.object(automate, "datetime") as clock:
            clock.now.return_value = datetime(2026, 3, 3, 1, 0)
            self.assertEqual(len(self.cli("automate", "schedule")["steps"]), 2)
            clock.now.return_value = datetime(2026, 3, 3, 2, 0)
            for flags in (("--dry-run",), ()):
                result = self.cli("automate", "schedule", *flags)
                self.assertEqual([step["task"] for step in result["steps"]], ["second"])
            self.assertEqual(len(self.cli("automate", "run", "second")["steps"]), 3)

    def test_failed_schedule_blocks_later_dependents(self):
        self.settings(tasks={
            "first": command("raise SystemExit(1)", schedule="01:00"),
            "second": command("pass", schedule="02:00", depends_on=["first"]),
        })
        with patch.object(automate, "datetime") as clock:
            clock.now.return_value = datetime(2026, 3, 3, 1, 0)
            self.cli("automate", "schedule", code=1)
            clock.now.return_value = datetime(2026, 3, 3, 2, 0)
            with patch.object(automate.subprocess, "run") as run:
                result = self.cli("automate", "schedule", code=1)
                run.assert_not_called()
        self.assertEqual(len(result["steps"]), 1)
        self.assertEqual(result["steps"][0]["blocked_by"], ["first"])

    def test_nightly_backup_uses_selected_profile(self):
        profile = {"source": "documents", "destination": "archive"}
        (self.root / "documents").mkdir()
        self.settings(backups={"docs": profile}, tasks={"nightly-backup": {"backup": "docs"}})
        result = self.cli("automate", "run", "nightly-backup")
        path = Path(result["steps"][0]["attempts"][0]["archive"])
        self.assertTrue(path.exists())
        self.assertEqual(self.cli("backup", "verify", path)["profile"], "docs")
        self.assertEqual([row["category"] for row in self.cli("history")], ["automate", "backup"])

    def test_claims_are_scoped_to_each_schedule(self):
        history = History(self.db)
        self.assertTrue(history.claim_schedule(self.config, "task", "2026-03-03"))
        self.assertFalse(History(self.db).claim_schedule(self.config, "task", "2026-03-03"))
        self.assertTrue(history.claim_schedule(self.root / "other", "task", "2026-03-03"))
        self.assertTrue(history.claim_schedule(self.config, "task", "2026-03-04"))

    def test_competing_schedules_do_not_partially_claim_tasks(self):
        history = History(self.db)
        day = "2026-03-03"
        self.assertTrue(history.claim_schedule(self.config, "first", day))
        self.assertFalse(history.claim_schedules(self.config, ["second", "first"], day))
        self.assertEqual(history.scheduled_today(self.config, day), {"first": "running"})
        self.settings(tasks={
            "first": command("pass", schedule="01:00"),
            "second": command("pass", schedule="02:00", depends_on=["first"]),
            "third": command("pass", schedule="02:00"),
        })
        with patch.object(automate, "datetime") as clock:
            clock.now.return_value = datetime(2026, 3, 3, 2, 0)
            self.assertEqual([s["task"] for s in self.cli("automate", "schedule")["steps"]], ["third"])
            result = {"task": "first", "status": "completed", "scheduled_for": day}
            history.add("automate", result, schedule=self.config)
            self.assertEqual([s["task"] for s in self.cli("automate", "schedule")["steps"]], ["second"])

    def test_invalid_configurations(self):
        for tasks in (
            {"a": command("pass", depends_on=["b"]), "b": command("pass", depends_on=["a"])},
            {"a": command("pass", depends_on=["missing"])},
            {"a": command("pass", schedule="24:00")},
            {"a": command("pass", timeout=-1)},
            {"a": command("pass", retries=True)},
            {"a": command("pass", unknown_option=True)},
            {"a": {"command": "pass"}},
            {"a": {"backup": "missing"}},
        ):
            with self.subTest(tasks=tasks):
                self.settings(tasks=tasks)
                self.assertIn("error", self.cli("config", "check", code=1))

    def test_config_init_is_exclusive(self):
        self.cli("config", "init")
        self.cli("config", "init", code=1)
        self.assertIn("nightly-backup", json.loads(self.config.read_text())["tasks"])
        self.assertEqual(self.cli("automate", "list")[0]["schedule"], "02:00")
        self.assertEqual(self.cli("automate", "run", "nightly-backup", "--dry-run")["status"], "preview")
        self.assertFalse(self.db.exists())

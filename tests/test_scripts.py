"""Behavior tests for the trio-workflow skill scripts.

Each test runs a script the way an agent would (a separate Python process) and
checks its exit code, its output and the files it leaves behind.
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "trio-workflow" / "scripts"
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def run(script, *args, env=None):
    merged = dict(os.environ, **(env or {}))
    merged.pop("TRIO_HEAVY_LOCK", None) if env is None else None
    if "TRIO_HEAVY_ENV" not in (env or {}):
        merged.pop("TRIO_HEAVY_ENV", None)
    return subprocess.run([sys.executable, str(SCRIPTS / script), *args], capture_output=True, text=True, encoding="utf-8", env=merged)


class CheckPlanTests(unittest.TestCase):
    def test_complete_english_plan_passes(self):
        result = run("check_plan.py", str(FIXTURES / "good_plan_en.md"))
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("CHECK_PLAN ok", result.stdout)

    def test_complete_chinese_plan_passes(self):
        result = run("check_plan.py", str(FIXTURES / "good_plan_zh.md"))
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_broken_plan_reports_each_problem(self):
        result = run("check_plan.py", str(FIXTURES / "bad_plan.md"))
        self.assertEqual(result.returncode, 1)
        out = result.stdout
        self.assertIn("lacks 'You see'", out)
        self.assertNotIn("lacks 'Invariants'", out)
        self.assertNotIn("'R1 Show the yearly total' lacks 'Verify, live'", out)
        self.assertIn("review-gated requirement 'R2 Add a stale-result banner' lacks 'Verify, live'", out)
        self.assertIn("'R1 Show the yearly total' lacks 'Impact'", out)
        self.assertNotIn("'R2 Add a stale-result banner' lacks 'Impact'", out)
        self.assertIn("decision 'D-1' has no default", out)
        self.assertIn("decision 'D-2' has no default", out)
        self.assertIn("`shared/table.js` is owned by several batches", out)
        self.assertIn("depends on unknown batch 'B7'", out)
        self.assertIn("review-gated requirement 'R2 Add a stale-result banner' lacks 'Prototype'", out)
        self.assertNotIn("'R1 Show the yearly total' lacks 'Prototype'", out)
        self.assertRegex(out, r"CHECK_PLAN \d+ problems")

    def test_missing_sections_are_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = Path(tmp) / "empty.md"
            plan.write_text("# Plan\n\nNothing here.\n", encoding="utf-8")
            result = run("check_plan.py", str(plan))
        self.assertEqual(result.returncode, 1)
        self.assertIn("no 'requirements' section found", result.stdout)
        self.assertIn("no 'batches' section found", result.stdout)



class ScreenshotSheetTests(unittest.TestCase):
    def test_sheet_marks_each_cell_and_links_images(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "main").mkdir()
            (root / "candidate").mkdir()
            (root / "main" / "results__full.png").write_bytes(b"same")
            (root / "candidate" / "results__full.png").write_bytes(b"same")
            (root / "main" / "results__empty.png").write_bytes(b"old")
            (root / "candidate" / "results__empty.png").write_bytes(b"new")
            (root / "candidate" / "decision__full.png").write_bytes(b"x")
            result = run("screenshot_sheet.py", str(root), "--states", "empty", "full", "narrow")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("pages=2 states=3", result.stdout)
            self.assertIn("missing=3 unchanged=1 changed=1 new=1 removed=0", result.stdout)
            sheet = (root / "index.html").read_text(encoding="utf-8")
        self.assertIn('src="candidate/results__empty.png"', sheet)
        self.assertIn('src="main/results__empty.png"', sheet)
        for tag in ("unchanged", "changed", "new", "missing"):
            self.assertIn(f'<span class="tag">{tag}</span>', sheet)

    def test_missing_folders_are_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = run("screenshot_sheet.py", tmp)
        self.assertEqual(result.returncode, 2)

class LogDecisionTests(unittest.TestCase):
    def test_first_row_writes_header_and_cleans_cells(self):
        with tempfile.TemporaryDirectory() as tmp:
            trail = Path(tmp) / "notes" / "PLAN9_DECISIONS.tsv"
            result = run("log_decision.py", str(trail), "decision", "kept\tthe old\nlayout", "=SUM(A1)", "commit abc123", "-1 issue")
            self.assertEqual(result.returncode, 0, result.stderr)
            rows = trail.read_text(encoding="utf-8").splitlines()
        self.assertEqual(rows[0], "ts\tphase\tdecision\twhy\tevidence\tresult")
        cells = rows[1].split("\t")
        self.assertEqual(len(cells), 6)
        self.assertEqual(cells[1:], ["decision", "kept the old layout", "'=SUM(A1)", "commit abc123", "'-1 issue"])

    def test_rows_append_without_repeating_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            trail = Path(tmp) / "T.tsv"
            run("log_decision.py", str(trail), "start", "new session", "resume", "agent x", "open")
            run("log_decision.py", str(trail), "unit", "batch S1 done", "quick check green", "sha 1", "pass")
            rows = trail.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(rows), 3)
        self.assertEqual(sum(row.startswith("ts\t") for row in rows), 1)

    def test_unknown_phase_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            trail = Path(tmp) / "T.tsv"
            result = run("log_decision.py", str(trail), "misc", "a", "b", "c", "d")
            self.assertEqual(result.returncode, 2)
            self.assertFalse(trail.exists())


class HeavyLockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.lock = str(Path(self.tmp.name) / "locks" / "heavy-check.lock")

    def tearDown(self):
        self.tmp.cleanup()

    def test_acquire_status_release_cycle(self):
        self.assertEqual(run("heavy_lock.py", "--lock", self.lock, "status").stdout.strip(), "HEAVY_LOCK free")
        taken = run("heavy_lock.py", "--lock", self.lock, "acquire", "--owner", "review-1", "--cmd", "full check")
        self.assertEqual(taken.returncode, 0, taken.stdout)
        record = json.loads(Path(self.lock).read_text(encoding="utf-8"))
        self.assertEqual((record["owner"], record["cmd"]), ("review-1", "full check"))
        self.assertIn("owner=review-1", run("heavy_lock.py", "--lock", self.lock, "status").stdout)
        released = run("heavy_lock.py", "--lock", self.lock, "release", "--owner", "review-1")
        self.assertEqual(released.returncode, 0)
        self.assertFalse(Path(self.lock).exists())

    def test_second_owner_is_refused_without_wait(self):
        run("heavy_lock.py", "--lock", self.lock, "acquire", "--owner", "builder-a", "--cmd", "solver tests")
        busy = run("heavy_lock.py", "--lock", self.lock, "acquire", "--owner", "builder-b", "--cmd", "full check")
        self.assertEqual(busy.returncode, 3)
        self.assertIn("busy owner=builder-a", busy.stdout)

    def test_only_the_holder_can_release(self):
        run("heavy_lock.py", "--lock", self.lock, "acquire", "--owner", "builder-a", "--cmd", "x")
        refused = run("heavy_lock.py", "--lock", self.lock, "release", "--owner", "builder-b")
        self.assertEqual(refused.returncode, 4)
        self.assertTrue(Path(self.lock).exists())

    def test_stale_lock_is_reported_not_removed(self):
        os.makedirs(os.path.dirname(self.lock))
        Path(self.lock).write_text(json.dumps({"owner": "old", "cmd": "x", "host": "h", "started": "2020-01-01T00:00:00+00:00"}), encoding="utf-8")
        status = run("heavy_lock.py", "--lock", self.lock, "status")
        self.assertIn("STALE", status.stdout)
        self.assertTrue(Path(self.lock).exists())

    def test_run_wraps_the_command_and_releases(self):
        result = run("heavy_lock.py", "--lock", self.lock, "run", "--owner", "builder-a", "--", sys.executable, "-c", "import sys; sys.exit(5)")
        self.assertEqual(result.returncode, 5)
        self.assertIn("HEAVY_LOCK released owner=builder-a", result.stdout)
        self.assertFalse(Path(self.lock).exists())

    def test_waiting_owner_gets_the_lock_after_release(self):
        run("heavy_lock.py", "--lock", self.lock, "acquire", "--owner", "builder-a", "--cmd", "x")
        releaser = threading.Timer(1.0, lambda: run("heavy_lock.py", "--lock", self.lock, "release", "--owner", "builder-a"))
        releaser.start()
        started = time.monotonic()
        waited = run("heavy_lock.py", "--lock", self.lock, "--poll", "0.2", "acquire", "--owner", "builder-b", "--cmd", "y", "--wait", "15")
        releaser.join()
        self.assertEqual(waited.returncode, 0, waited.stdout)
        self.assertIn("HEAVY_LOCK acquired owner=builder-b", waited.stdout)
        self.assertLess(time.monotonic() - started, 15)

    def test_lock_path_is_required(self):
        result = run("heavy_lock.py", "status", env={"TRIO_HEAVY_LOCK": ""})
        self.assertEqual(result.returncode, 2)


def _alive(pid):
    if os.name == "nt":
        listing = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True)
        return str(pid) in listing.stdout
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class HeavyLockEnvironmentTests(unittest.TestCase):
    """A wrong environment is refused before the lock, so it never costs a locked run."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.lock = str(self.dir / "heavy-check.lock")
        self.steps = self.dir / "steps.json"

    def tearDown(self):
        self.tmp.cleanup()

    def locked(self, *args, env=None):
        return run("heavy_lock.py", "--lock", self.lock, *args, env=env)

    def test_forbidden_variable_is_refused_without_taking_the_lock(self):
        result = self.locked("run", "--owner", "w1", "--forbid-env", "TRIO_TEST_UTF8", "--",
                             sys.executable, "-c", "print('ran')", env={"TRIO_TEST_UTF8": "1"})
        self.assertEqual(result.returncode, 5, result.stdout + result.stderr)
        self.assertIn("HEAVY_LOCK env: TRIO_TEST_UTF8 must not be set", result.stdout)
        self.assertNotIn("ran", result.stdout.replace("refused", ""))
        self.assertFalse(Path(self.lock).exists())
        clean = self.locked("run", "--owner", "w1", "--forbid-env", "TRIO_TEST_UTF8", "--",
                            sys.executable, "-c", "print('ran')")
        self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)

    def test_required_value_must_match(self):
        wrong = self.locked("run", "--owner", "w1", "--require-env", "TRIO_TEST_HOME=/data", "--",
                            sys.executable, "-c", "pass", env={"TRIO_TEST_HOME": "/worktree"})
        self.assertEqual(wrong.returncode, 5)
        self.assertIn("TRIO_TEST_HOME must be '/data', is '/worktree'", wrong.stdout)
        missing = self.locked("run", "--owner", "w1", "--require-env", "TRIO_TEST_HOME", "--", sys.executable, "-c", "pass")
        self.assertEqual(missing.returncode, 5)
        self.assertIn("TRIO_TEST_HOME is required but not set", missing.stdout)
        right = self.locked("run", "--owner", "w1", "--require-env", "TRIO_TEST_HOME=/data", "--",
                            sys.executable, "-c", "pass", env={"TRIO_TEST_HOME": "/data"})
        self.assertEqual(right.returncode, 0, right.stdout + right.stderr)

    def test_project_rules_file_applies_to_every_run(self):
        rules = self.dir / "heavy-env.json"
        rules.write_text(json.dumps({"forbid_env": ["TRIO_TEST_UTF8"]}), encoding="utf-8")
        result = self.locked("run", "--owner", "w1", "--", sys.executable, "-c", "pass",
                             env={"TRIO_HEAVY_ENV": str(rules), "TRIO_TEST_UTF8": "1"})
        self.assertEqual(result.returncode, 5, result.stdout + result.stderr)
        rules.write_text(json.dumps({"forbid_env": "TRIO_TEST_UTF8"}), encoding="utf-8")
        broken = self.locked("run", "--owner", "w1", "--", sys.executable, "-c", "pass", env={"TRIO_HEAVY_ENV": str(rules)})
        self.assertEqual(broken.returncode, 2)

    def test_steps_file_rules_are_checked_in_the_dry_run_and_before_the_lock(self):
        self.steps.write_text(json.dumps({"forbid_env": ["TRIO_TEST_UTF8"], "steps": [
            {"name": "full", "cmd": [sys.executable, "-c", "pass"], "log": "full.log",
             "require_env": ["TRIO_TEST_HOME=/data"], "env": {"TRIO_TEST_HOME": "/data"}},
            {"name": "browser", "cmd": [sys.executable, "-c", "pass"], "log": "browser.log",
             "require_env": ["TRIO_TEST_BROWSER"]}]}), encoding="utf-8")
        dry = self.locked("run-steps", "--owner", "lead", "--steps", str(self.steps), "--dry-run")
        self.assertEqual(dry.returncode, 5, dry.stdout + dry.stderr)
        self.assertIn("step 2/2 browser: TRIO_TEST_BROWSER is required but not set", dry.stdout)
        self.assertNotIn("step 1/2", dry.stdout)
        real = self.locked("run-steps", "--owner", "lead", "--steps", str(self.steps), env={"TRIO_TEST_UTF8": "1", "TRIO_TEST_BROWSER": "edge"})
        self.assertEqual(real.returncode, 5)
        self.assertIn("step 1/2 full: TRIO_TEST_UTF8 must not be set", real.stdout)
        self.assertFalse((self.dir / "full.log").exists())
        ok = self.locked("run-steps", "--owner", "lead", "--steps", str(self.steps), env={"TRIO_TEST_BROWSER": "edge"})
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)

    def test_malformed_rules_are_usage_errors(self):
        self.steps.write_text(json.dumps({"steps": [{"name": "x", "cmd": ["x"], "log": "x.log", "forbid_env": ["A=1"]}]}),
                              encoding="utf-8")
        result = self.locked("run-steps", "--owner", "lead", "--steps", str(self.steps), "--dry-run")
        self.assertEqual(result.returncode, 2)
        self.assertIn("forbid_env must be a list of names", result.stderr)

    def test_status_exit_code_tells_a_worker_a_heavy_run_is_on(self):
        self.assertEqual(self.locked("status", "--exit-code").returncode, 0)
        self.locked("acquire", "--owner", "lead", "--cmd", "full check")
        held = self.locked("status", "--exit-code")
        self.assertEqual(held.returncode, 3)
        self.assertIn("HEAVY_LOCK held owner=lead", held.stdout)
        self.assertEqual(self.locked("status").returncode, 0)


class HeavyLockIdleTests(unittest.TestCase):
    """A hung command must not hold the lock: `run` stops it after the idle limit."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.lock = str(self.dir / "heavy-check.lock")

    def tearDown(self):
        self.tmp.cleanup()

    def run_locked(self, *options_and_command):
        return run("heavy_lock.py", "--lock", self.lock, "run", "--owner", "builder-a", *options_and_command)

    def test_quiet_command_is_stopped_and_the_lock_released(self):
        started = time.monotonic()
        result = self.run_locked("--idle-minutes", "0.03", "--", sys.executable, "-c", "import time; time.sleep(60)")
        self.assertEqual(result.returncode, 124, result.stdout + result.stderr)
        self.assertIn("HEAVY_LOCK stopped the command after 0.03 min without output", result.stdout)
        self.assertIn("HEAVY_LOCK released owner=builder-a", result.stdout)
        self.assertFalse(Path(self.lock).exists())
        self.assertLess(time.monotonic() - started, 30)

    def test_steady_output_keeps_the_run_alive_and_is_forwarded(self):
        script = "import sys, time\nfor i in range(8):\n    print('tick', i)\n    print('note', i, file=sys.stderr)\n    time.sleep(0.5)\n"
        result = self.run_locked("--idle-minutes", "0.05", "--", sys.executable, "-c", script)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("tick 7", result.stdout)
        self.assertIn("note 7", result.stderr)
        self.assertNotIn("HEAVY_LOCK stopped", result.stdout)

    def test_a_growing_watched_log_counts_as_output(self):
        log = self.dir / "run.log"
        script = f"import time\nfor i in range(8):\n    open({str(log)!r}, 'a').write('line\\n')\n    time.sleep(0.5)\n"
        result = self.run_locked("--idle-minutes", "0.05", "--watch", str(log), "--", sys.executable, "-c", script)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("HEAVY_LOCK stopped", result.stdout)

    def test_the_whole_process_tree_is_stopped(self):
        pid_file = self.dir / "grandchild.pid"
        script = (
            "import subprocess, sys, time\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
            f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
            "time.sleep(120)\n"
        )
        result = self.run_locked("--idle-minutes", "0.05", "--", sys.executable, "-c", script)
        self.assertEqual(result.returncode, 124, result.stdout + result.stderr)
        grandchild = int(pid_file.read_text())
        deadline = time.monotonic() + 10
        while _alive(grandchild) and time.monotonic() < deadline:
            time.sleep(0.2)
        self.assertFalse(_alive(grandchild), f"grandchild {grandchild} still running")

    def test_negative_idle_limit_is_a_usage_error(self):
        result = self.run_locked("--idle-minutes", "-1", "--", sys.executable, "-c", "pass")
        self.assertEqual(result.returncode, 2)
        self.assertFalse(Path(self.lock).exists())


class HeavyLockOwnRunTests(unittest.TestCase):
    """Runs never share the lock, not even with their own owner, and release only their own acquisition."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.lock = str(Path(self.tmp.name) / "heavy-check.lock")

    def tearDown(self):
        self.tmp.cleanup()

    def test_second_run_of_the_same_owner_waits_and_the_first_keeps_the_lock(self):
        first = subprocess.Popen(
            [sys.executable, str(SCRIPTS / "heavy_lock.py"), "--lock", self.lock, "run", "--owner", "builder-a", "--",
             sys.executable, "-c", "import time; time.sleep(4)"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        try:
            deadline = time.monotonic() + 10
            while not Path(self.lock).exists() and time.monotonic() < deadline:
                time.sleep(0.1)
            second = run("heavy_lock.py", "--lock", self.lock, "run", "--owner", "builder-a", "--", sys.executable, "-c", "pass")
            self.assertEqual(second.returncode, 3, second.stdout)
            self.assertIn("same owner", second.stdout)
            self.assertIn("HEAVY_LOCK held owner=builder-a", run("heavy_lock.py", "--lock", self.lock, "status").stdout)
        finally:
            first.communicate(timeout=30)
        self.assertEqual(first.returncode, 0)
        self.assertFalse(Path(self.lock).exists())

    def test_run_leaves_a_manual_hold_of_its_owner_in_place(self):
        run("heavy_lock.py", "--lock", self.lock, "acquire", "--owner", "builder-a", "--cmd", "manual")
        result = run("heavy_lock.py", "--lock", self.lock, "run", "--owner", "builder-a", "--", sys.executable, "-c", "pass")
        self.assertEqual(result.returncode, 3, result.stdout)
        self.assertEqual(json.loads(Path(self.lock).read_text(encoding="utf-8"))["cmd"], "manual")

    def test_run_never_releases_a_later_acquisition_of_the_same_owner(self):
        script = (
            "import json, os\n"
            f"os.remove({self.lock!r})\n"
            f"open({self.lock!r}, 'w').write(json.dumps({{'owner': 'builder-a', 'cmd': 'later', 'token': 'other'}}))\n"
        )
        result = run("heavy_lock.py", "--lock", self.lock, "run", "--owner", "builder-a", "--", sys.executable, "-c", script)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("not released", result.stdout)
        self.assertEqual(json.loads(Path(self.lock).read_text(encoding="utf-8"))["cmd"], "later")


class HeavyLockStepsTests(unittest.TestCase):
    """`run-steps`: the lead runs a worker's heavy steps in order under one hold, each into its own log."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.lock = str(self.dir / "heavy-check.lock")
        self.steps = self.dir / "w07" / "heavy-steps.json"
        self.steps.parent.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def write_steps(self, steps):
        self.steps.write_text(json.dumps({"steps": steps}), encoding="utf-8")

    def run_steps(self, *options):
        return run("heavy_lock.py", "--lock", self.lock, "run-steps", "--owner", "lead", "--steps", str(self.steps), *options)

    def test_steps_run_in_order_under_one_hold_each_into_its_log(self):
        status = [sys.executable, str(SCRIPTS / "heavy_lock.py"), "--lock", self.lock, "status"]
        self.write_steps([
            {"name": "hold", "cmd": status, "log": "logs/hold.log", "expect": ["HEAVY_LOCK held owner=lead"]},
            {"name": "env", "cmd": [sys.executable, "-c", "import os; print('value', os.environ['TRIO_STEP'])"],
             "log": "logs/env.log", "env": {"TRIO_STEP": "42"}, "expect": ["value 42"]},
            {"name": "exit", "cmd": [sys.executable, "-c", "import sys; sys.exit(3)"], "log": "logs/exit.log"},
        ])
        result = self.run_steps()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("STEP 1/3 hold PASS rc=0 expect=ok", result.stdout)
        self.assertIn("STEP 2/3 env PASS", result.stdout)
        self.assertIn("STEP 3/3 exit FAIL rc=3", result.stdout)
        self.assertIn("HEAVY_LOCK steps: 2 passed, 1 failed, 0 not run", result.stdout)
        self.assertIn("value 42", (self.steps.parent / "logs" / "env.log").read_text(encoding="utf-8"))
        self.assertNotIn("value 42", result.stdout)
        self.assertFalse(Path(self.lock).exists())

    def test_missing_expected_line_fails_the_step_and_stop_on_fail_skips_the_rest(self):
        self.write_steps([
            {"name": "quiet", "cmd": [sys.executable, "-c", "print('Ran 3 tests')"], "log": "a.log", "expect": ["OK"]},
            {"name": "later", "cmd": [sys.executable, "-c", "pass"], "log": "b.log"},
        ])
        result = self.run_steps("--stop-on-fail")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("STEP 1/2 quiet FAIL rc=0 expect=missing 'OK'", result.stdout)
        self.assertIn("STEP 2/2 later NOT_RUN", result.stdout)
        self.assertFalse((self.steps.parent / "b.log").exists())

    def test_a_hung_step_is_stopped_and_the_next_step_still_runs(self):
        self.write_steps([
            {"name": "hung", "cmd": [sys.executable, "-c", "import time; time.sleep(60)"], "log": "hung.log", "idle_minutes": 0.03},
            {"name": "next", "cmd": [sys.executable, "-c", "print('done')"], "log": "next.log", "expect": ["done"]},
        ])
        started = time.monotonic()
        result = self.run_steps()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("STEP 1/2 hung FAIL rc=124 idle-stopped", result.stdout)
        self.assertIn("STEP 2/2 next PASS", result.stdout)
        self.assertIn("without output", (self.steps.parent / "hung.log").read_text(encoding="utf-8"))
        self.assertLess(time.monotonic() - started, 30)
        self.assertFalse(Path(self.lock).exists())

    def test_busy_lock_runs_no_step(self):
        run("heavy_lock.py", "--lock", self.lock, "acquire", "--owner", "review-1", "--cmd", "full check")
        self.write_steps([{"name": "one", "cmd": [sys.executable, "-c", "pass"], "log": "one.log"}])
        result = self.run_steps()
        self.assertEqual(result.returncode, 3, result.stdout)
        self.assertFalse((self.steps.parent / "one.log").exists())

    def test_dry_run_checks_the_file_without_a_lock(self):
        self.write_steps([
            {"name": "one", "cmd": [sys.executable, "-c", "pass"], "log": "one.log"},
            {"name": "two", "cmd": [sys.executable, "-c", "pass"], "log": "two.log", "cwd": "."},
        ])
        result = run("heavy_lock.py", "run-steps", "--owner", "w07", "--steps", str(self.steps), "--dry-run", env={"TRIO_HEAVY_LOCK": ""})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("HEAVY_LOCK steps file ok: 2 steps", result.stdout)
        self.assertIn(str(self.steps.parent / "one.log"), result.stdout)
        self.assertFalse((self.steps.parent / "one.log").exists())

    def test_malformed_steps_are_refused_with_each_problem(self):
        self.write_steps([{"name": "one", "command": ["x"], "log": "one.log"}, {"cmd": [], "log": ""}])
        result = self.run_steps("--dry-run")
        self.assertEqual(result.returncode, 2)
        self.assertIn("step 1: unknown keys ['command']", result.stderr)
        self.assertIn("step 1: cmd must be a non-empty list of strings", result.stderr)
        self.assertIn("step 2: needs a name", result.stderr)
        self.assertIn("step 2: needs a log path", result.stderr)


def _codex_row(stamp, used_percent, resets_at, secondary=None):
    limits = {"primary": {"used_percent": used_percent, "window_minutes": 10080, "resets_at": resets_at}, "secondary": secondary}
    return json.dumps({"timestamp": stamp, "type": "event_msg", "payload": {"type": "token_count", "rate_limits": limits}})


class UsageGuardTests(unittest.TestCase):
    """The guard reads Codex's newest rate-limit reading and turns it into FULL / ONE_WORKER / PAUSE.

    Default: full speed until 3% left; within 24 hours of a window's reset, until 0.1% left. Each window is
    judged on its own and the strictest verdict counts. ONE_WORKER only inside a reserve band a project sets,
    waived near the reset.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.day = self.home / "sessions" / "2026" / "11" / "18"
        self.day.mkdir(parents=True)
        self.future = int(time.time()) + 3 * 86400

    def tearDown(self):
        self.tmp.cleanup()

    def write_session(self, name, rows, mtime):
        path = self.day / name
        path.write_text("\n".join(rows) + "\n", encoding="utf-8")
        os.utime(path, (mtime, mtime))

    def guard(self, *args):
        return run("usage_guard.py", "--codex-home", str(self.home), *args)

    def test_newest_reading_across_sessions_decides(self):
        now = time.time()
        self.write_session("old.jsonl", [_codex_row("2026-11-18T10:00:00Z", 20.0, self.future)], now - 60)
        self.write_session("new.jsonl", [_codex_row("2026-11-18T09:00:00Z", 10.0, self.future),
                                         _codex_row("2026-11-18T11:00:00Z", 75.0, self.future),
                                         json.dumps({"timestamp": "2026-11-18T11:01:00Z", "type": "response_item"})], now)
        result = self.guard("--reduce-below", "30")
        self.assertEqual(result.returncode, 3, result.stdout)
        self.assertIn("USAGE ONE_WORKER: 25% left", result.stdout)

    def test_full_speed_down_to_the_reserve_then_pause(self):
        self.write_session("s.jsonl", [_codex_row("2026-11-18T11:00:00Z", 98.0, self.future)], time.time())
        self.assertEqual(self.guard().returncode, 4)
        self.write_session("s.jsonl", [_codex_row("2026-11-18T12:00:00Z", 90.0, self.future)], time.time())
        full = self.guard()
        self.assertEqual(full.returncode, 0, full.stdout)
        self.assertIn("USAGE FULL: 10% left", full.stdout)

    def test_reserve_band_is_waived_near_the_reset(self):
        soon = int(time.time()) + 2 * 3600
        self.write_session("s.jsonl", [_codex_row("2026-11-18T11:00:00Z", 80.0, soon)], time.time())
        result = self.guard("--reduce-below", "30")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("reserve band waived: the window resets in 2.0 h", result.stdout)

    def test_operator_numbers_with_the_reset_time(self):
        far = self.guard("--left", "20", "--reduce-below", "30", "--resets-in", "48")
        self.assertEqual(far.returncode, 3, far.stdout)
        near = self.guard("--left", "20", "--reduce-below", "30", "--resets-in", "6")
        self.assertEqual(near.returncode, 0, near.stdout)
        self.assertIn("resets in 6.0 h", near.stdout)
        self.assertIn("reserve band waived", near.stdout)
        self.assertEqual(self.guard("--left", "20").returncode, 0)
        self.assertEqual(self.guard("--left", "2", "--resets-in", "48").returncode, 4)
        last_day = self.guard("--left", "2", "--resets-in", "1")
        self.assertEqual(last_day.returncode, 0, last_day.stdout)
        self.assertIn("pause reserve waived: the window resets in 1.0 h; pausing only below 0.1%", last_day.stdout)
        self.assertEqual(self.guard("--left", "0.05", "--resets-in", "1").returncode, 4)

    def test_operator_windows_are_judged_one_by_one(self):
        # 5-hour window nearly empty but resetting in 3 h; weekly window at 2.5% with three days to go
        tight = self.guard("--left", "2", "--resets-in", "3", "--left", "2.5", "--resets-in", "72")
        self.assertEqual(tight.returncode, 4, tight.stdout)
        self.assertIn("USAGE PAUSE: 2% left (given by the operator; resets in 72.0 h; strictest of 2 windows)", tight.stdout)
        roomy = self.guard("--left", "2", "--resets-in", "3", "--left", "40", "--resets-in", "72")
        self.assertEqual(roomy.returncode, 0, roomy.stdout)
        self.assertEqual(self.guard("--left", "2", "--left", "40", "--resets-in", "3").returncode, 2)

    def test_codex_five_hour_window_runs_down_to_the_floor(self):
        soon = int(time.time()) + 2 * 3600
        five_hour = {"used_percent": 99.0, "window_minutes": 300, "resets_at": soon}
        self.write_session("s.jsonl", [_codex_row("2026-11-18T11:00:00Z", 50.0, self.future, five_hour)], time.time())
        result = self.guard()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("pause reserve waived", result.stdout)
        self.write_session("s.jsonl", [_codex_row("2026-11-18T12:00:00Z", 98.0, self.future, five_hour)], time.time())
        weekly = self.guard()
        self.assertEqual(weekly.returncode, 4, weekly.stdout)
        self.assertIn("2% left in the Codex 7-day window", weekly.stdout)

    def test_the_tighter_of_two_windows_counts(self):
        secondary = {"used_percent": 98.0, "window_minutes": 300, "resets_at": self.future}
        self.write_session("s.jsonl", [_codex_row("2026-11-18T11:00:00Z", 10.0, self.future, secondary)], time.time())
        result = self.guard()
        self.assertEqual(result.returncode, 4, result.stdout)
        self.assertIn("2% left in the Codex 300-minute window", result.stdout)

    def test_a_window_that_has_reset_counts_as_full(self):
        self.write_session("s.jsonl", [_codex_row("2026-11-18T11:00:00Z", 99.0, int(time.time()) - 60)], time.time())
        result = self.guard()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("has reset since this reading", result.stdout)

    def test_operator_number_and_missing_reading(self):
        given = self.guard("--left", "2")
        self.assertEqual(given.returncode, 4)
        self.assertIn("given by the operator", given.stdout)
        missing = run("usage_guard.py", "--codex-home", str(self.home / "nowhere"))
        self.assertEqual(missing.returncode, 5)
        self.assertIn("rerun with --left", missing.stdout)

    def test_thresholds_are_validated(self):
        self.assertEqual(self.guard("--left", "50", "--reduce-below", "10", "--pause-below", "20").returncode, 2)
        self.assertEqual(self.guard("--left", "150").returncode, 2)
        self.assertEqual(self.guard("--left", "50", "--pause-near", "5").returncode, 2)
        self.assertEqual(self.guard("--left", "50", "--resets-in", "-1").returncode, 2)


def _iso(seconds_ago):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - seconds_ago))


def _thread_rows(meta, contexts, last_seconds_ago):
    rows = [json.dumps({"timestamp": _iso(last_seconds_ago + 600), "type": "session_meta", "payload": meta})]
    for i, context in enumerate(contexts):
        ago = last_seconds_ago + 10 * (len(contexts) - 1 - i)
        rows.append(json.dumps({"timestamp": _iso(ago), "type": "token_usage_record",
                                "payload": {"response_id": f"r{i}", "usage": {"input_tokens": context}}}))
    return rows


class UsageGuardThreadTests(unittest.TestCase):
    """--threads lists live Codex threads with their current context, so the lead can retire workers."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.day = self.home / "sessions" / time.strftime("%Y/%m/%d", time.gmtime())
        self.day.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, rows, mtime=None):
        path = self.day / name
        path.write_text("\n".join(rows) + "\n", encoding="utf-8")
        if mtime is not None:
            os.utime(path, (mtime, mtime))

    def test_live_threads_show_context_calls_and_over_cap(self):
        self.write("lead.jsonl", _thread_rows({"id": "01a1eb6d-0000"}, [30_000, 90_000, 210_000], 60))
        self.write("worker.jsonl", _thread_rows({"id": "x", "agent_path": "/root/w1"}, [30_000, 60_000], 30))
        self.write("near.jsonl", _thread_rows({"id": "y", "agent_path": "/root/w2"}, [130_000], 30))
        result = run("usage_guard.py", "--codex-home", str(self.home), "--left", "80", "--threads")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("THREAD OVER lead 01a1eb6d: context 210k tokens, 3 calls", result.stdout)
        self.assertIn("THREAD NEAR /root/w2: context 130k tokens, 1 calls", result.stdout)
        self.assertIn("THREAD ok   /root/w1: context 60k tokens, 2 calls", result.stdout)
        relaxed = run("usage_guard.py", "--codex-home", str(self.home), "--left", "80", "--threads", "--soft", "0.9")
        self.assertIn("THREAD ok   /root/w2", relaxed.stdout)
        self.assertEqual(run("usage_guard.py", "--left", "80", "--soft", "0").returncode, 2)

    def test_activity_comes_from_the_log_not_the_file_time(self):
        # Windows may leave an open log's modified time at its creation; the last row decides.
        self.write("open.jsonl", _thread_rows({"agent_path": "/root/busy"}, [200_000], 30), mtime=time.time() - 3 * 86400)
        self.write("idle.jsonl", _thread_rows({"agent_path": "/root/idle"}, [40_000], 5 * 3600))
        result = run("usage_guard.py", "--codex-home", str(self.home), "--left", "80", "--threads", "--cap", "250000")
        self.assertIn("THREAD ok   /root/busy: context 200k tokens", result.stdout)
        self.assertNotIn("/root/idle", result.stdout)

    def test_no_live_threads(self):
        result = run("usage_guard.py", "--codex-home", str(self.home), "--left", "80", "--threads")
        self.assertIn("THREADS none active", result.stdout)


GIT_IDENTITY = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_CONFIG_COUNT": "0"}
REGENERATE = (f'"{sys.executable}" -c ' "\"import json,os;f=json.load(open('manifest.json'))['files'];"
              "open('generated.txt','w').write(','.join(sorted(f))+'|'+os.environ['TRIO_COMBINE_BASE'][:8])\"")


class CombineCandidatesTests(unittest.TestCase):
    """A base with a manifest and a generated file; candidates branch from it."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.commit({"a.txt": "a\n", "b.txt": "b\n", "generated.txt": "a,b\n",
                     "manifest.json": json.dumps({"version": 1, "files": {"a.txt": 1, "b.txt": 1}}, indent=2) + "\n"}, "base")
        self.base = self.git("rev-parse", "HEAD").stdout.strip()

    def tearDown(self):
        self._tmp.cleanup()

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd or self.repo, capture_output=True, text=True,
                              encoding="utf-8", env=dict(os.environ, **GIT_IDENTITY), check=True)

    def commit(self, files, message):
        for name, text in files.items():
            (self.repo / name).write_text(text, encoding="utf-8", newline="\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def candidate(self, name, files, manifest):
        self.git("checkout", "-q", "-b", name, self.base)
        current = json.loads((self.repo / "manifest.json").read_text(encoding="utf-8"))
        current["files"].update(manifest)
        files = {**files, "manifest.json": json.dumps(current, indent=2) + "\n",
                 "generated.txt": ",".join(sorted(current["files"])) + "\n"}
        self.commit(files, name)
        self.git("checkout", "-q", "main")
        return self.git("rev-parse", name).stdout.strip()

    def combine(self, *candidates, extra=()):
        out = self.root / "combined"
        result = run("combine_candidates.py", "--repo", str(self.repo), "--base", self.base, "--out", str(out),
                     "--entries", "manifest.json:files", "--generated", "generated.txt", *extra, *candidates,
                     env=GIT_IDENTITY)
        return result, out

    def merging(self, tree):
        git_dir = Path(self.git("rev-parse", "--absolute-git-dir", cwd=tree).stdout.strip())
        return (git_dir / "MERGE_HEAD").exists()

    def test_candidates_merge_with_each_side_keeping_its_manifest_entries(self):
        one = self.candidate("one", {"a.txt": "a1\n"}, {"a.txt": 2, "c.txt": 1})
        two = self.candidate("two", {"b.txt": "b2\n"}, {"b.txt": 2, "d.txt": 1})
        refs_before = self.git("for-each-ref").stdout
        result, out = self.combine("one", "two", extra=("--after", REGENERATE))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"MERGED one {one[:8]}", result.stdout)
        self.assertIn(f"MERGED two {two[:8]}", result.stdout)
        manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest, {"version": 1, "files": {"a.txt": 2, "b.txt": 2, "c.txt": 1, "d.txt": 1}})
        self.assertEqual((out / "a.txt").read_text(encoding="utf-8"), "a1\n")
        self.assertEqual((out / "b.txt").read_text(encoding="utf-8"), "b2\n")
        # The after command ran once at the end, saw the base, and its change is committed.
        self.assertEqual((out / "generated.txt").read_text(encoding="utf-8"), f"a.txt,b.txt,c.txt,d.txt|{self.base[:8]}")
        self.assertEqual(self.git("status", "--porcelain", cwd=out).stdout, "")
        # No branch or ref moved: the merges live on the detached HEAD only.
        self.assertEqual(self.git("for-each-ref").stdout, refs_before)
        self.assertEqual(self.git("rev-parse", "--abbrev-ref", "HEAD", cwd=out).stdout.strip(), "HEAD")

    def test_a_conflict_outside_the_named_files_leaves_that_candidate_alone(self):
        self.candidate("one", {"a.txt": "a1\n"}, {"a.txt": 2})
        self.candidate("clash", {"a.txt": "a3\n"}, {"e.txt": 1})
        result, out = self.combine("one", "clash")
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("ALONE clash", result.stdout)
        self.assertIn("conflicts: a.txt", result.stdout)
        self.assertEqual((out / "a.txt").read_text(encoding="utf-8"), "a1\n")
        self.assertFalse(self.merging(out))
        self.assertNotIn("e.txt", json.loads((out / "manifest.json").read_text(encoding="utf-8"))["files"])

    def test_an_entry_both_sides_changed_is_listed(self):
        self.candidate("one", {"a.txt": "a1\n"}, {"a.txt": 2})
        self.candidate("other", {"b.txt": "b2\n"}, {"a.txt": 3})
        result, out = self.combine("one", "other")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("both changed, candidate's entry kept: manifest.json:a.txt", result.stdout)
        self.assertEqual(json.loads((out / "manifest.json").read_text(encoding="utf-8"))["files"]["a.txt"], 3)

    def test_a_failing_after_command_is_reported_and_nothing_more_is_committed(self):
        self.candidate("one", {"a.txt": "a1\n"}, {"a.txt": 2})
        result, out = self.combine("one", extra=("--after", f'"{sys.executable}" -c ' "\"open('x.txt','w').write('x');raise SystemExit(4)\""))
        self.assertEqual(result.returncode, 1)
        self.assertIn("after-command failed", result.stdout)
        self.assertIn("?? x.txt", self.git("status", "--porcelain", cwd=out).stdout)

    def test_an_existing_output_directory_is_refused(self):
        (self.root / "combined").mkdir()
        result, _ = self.combine("main")
        self.assertEqual(result.returncode, 2)
        self.assertIn("exists", result.stderr)


if __name__ == "__main__":
    unittest.main()

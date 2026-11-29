"""vml_supervisor.failures: why a wanted helper is not running, kept per helper kind.

Windows VM, 2026-11-29 (n=1): under a Task Scheduler task whose job forbids breakaway, a helper
"could not put process N in its Job Object ([WinError 5] Access is denied.); it was killed before
it ran". Killing it is deliberate (no orphans). Nothing told the user, so the helper was silently
missing. start_helper now leaves a record with the code, a one-line reason, a time and the next
step; a later successful start (or a stop: the helper is off) clears it.
"""
import json
import sys
from pathlib import Path

import pytest

from vml_supervisor import failures, helpers
from vml_supervisor.result import Result
from vml_supervisor.winjob import SpawnError

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_supervisor_helpers import _helper_world  # noqa: E402

DENIED = ("could not put process 4242 in its Job Object ([WinError 5] Access is denied.); "
          "it was killed before it ran")


def test_the_module_under_test_is_this_checkouts():
    assert Path(failures.__file__).resolve().parents[1] == Path(__file__).resolve().parents[1]


def _job_refused(world, monkeypatch):
    monkeypatch.setattr(helpers, "PLATFORM", "win32")   # the listener is a Windows helper
    monkeypatch.setattr(helpers, "WINDOWS", True)
    monkeypatch.setattr(helpers, "services_job", lambda profile: object())

    def spawn(command, job, **kwargs):
        raise SpawnError(Result("job_assign_failed", DENIED))

    monkeypatch.setattr(helpers, "spawn", spawn)


def test_a_helper_killed_by_a_job_assign_failure_leaves_a_record(tmp_path, monkeypatch):
    world = _helper_world(tmp_path, monkeypatch)
    _job_refused(world, monkeypatch)
    result = helpers.start_helper(world.profile, "ptt", None)
    assert result.code == "helper_failed"
    records, problems = failures.read(world.profile.run_dir)
    assert problems == []
    record = records["ptt"]
    assert record["code"] == "job_assign_failed" and record["result"] == "helper_failed"
    assert record["reason"] == DENIED
    assert "normal desktop session" in record["next_step"] and "scheduled task" in record["next_step"]
    assert "Claude Code" in record["next_step"] and "voice host" in record["next_step"]
    assert isinstance(record["at"], (int, float)) and record["time"]
    assert record["log"].endswith("ptt-listener.log")


def test_a_later_successful_start_clears_the_record(tmp_path, monkeypatch):
    world = _helper_world(tmp_path, monkeypatch)
    _job_refused(world, monkeypatch)
    helpers.start_helper(world.profile, "ptt", None)
    assert "ptt" in failures.read(world.profile.run_dir)[0]
    monkeypatch.setattr(helpers, "WINDOWS", False)   # a plain start: the fake Popen
    assert helpers.start_helper(world.profile, "ptt", None).code == "helper_started"
    assert failures.read(world.profile.run_dir) == ({}, [])


def test_a_helper_that_exits_at_once_leaves_a_record_naming_its_log(tmp_path, monkeypatch):
    world = _helper_world(tmp_path, monkeypatch, exits=1)
    monkeypatch.setattr(helpers, "WINDOWS", False)
    assert helpers.start_helper(world.profile, "barge", "auto").code == "helper_exited"
    record = failures.read(world.profile.run_dir)[0]["barge"]
    assert record["code"] == "helper_exited" and "barge.log" in record["next_step"]


def test_a_helper_that_is_not_wanted_leaves_no_record(tmp_path, monkeypatch):
    world = _helper_world(tmp_path, monkeypatch)
    monkeypatch.setattr(helpers, "PLATFORM", "linux")
    assert helpers.start_helper(world.profile, "ptt", None).code == "helper_not_for_platform"
    assert helpers.start_helper(world.profile, "barge", "auto",
                                only_if=lambda: False).code == "helper_not_started"
    assert failures.read(world.profile.run_dir) == ({}, [])


def test_stopping_a_helper_clears_its_record(tmp_path, monkeypatch):
    """Off is not failed: a helper switched off must not be reported later."""
    world = _helper_world(tmp_path, monkeypatch)
    _job_refused(world, monkeypatch)
    helpers.start_helper(world.profile, "ptt", None)
    assert helpers.stop_helper(world.profile, "ptt").code == "helper_not_running"
    assert failures.read(world.profile.run_dir) == ({}, [])


def test_a_corrupt_record_is_a_problem_not_a_raise(tmp_path):
    run_dir = tmp_path / "run"
    folder = run_dir / failures.FAILURES_DIR
    folder.mkdir(parents=True)
    (folder / "ptt.json").write_text("{not json")
    (folder / "barge.json").write_text(json.dumps(["not", "a", "record"]))
    (folder / ".record-123").write_text("being written")
    records, problems = failures.read(run_dir)
    assert records == {}
    assert sorted(p.data["helper"] for p in problems) == ["barge", "ptt"]
    assert {p.code for p in problems} == {"state_corrupt"}


def test_a_record_that_cannot_be_written_is_said_not_raised(tmp_path, monkeypatch):
    world = _helper_world(tmp_path, monkeypatch)
    _job_refused(world, monkeypatch)

    def denied(path, value):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(failures, "atomic_json", denied)
    result = helpers.start_helper(world.profile, "ptt", None)
    assert result.code == "helper_failed"
    assert "helper_record_failed" in [r.code for r in result.data["results"]]


@pytest.mark.parametrize("kind", ["../x", "a/b", "", "a\\b"])
def test_a_kind_that_is_not_a_plain_name_is_never_a_path(tmp_path, kind):
    problem = failures.record(tmp_path / "run", kind, "helper_failed", "r", "s")
    assert problem is not None and problem.code == "helper_record_failed"
    assert not (tmp_path / "x.json").exists()

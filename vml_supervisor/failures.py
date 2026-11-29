"""Why a helper is not running: one record per helper kind, so a failure is never silent.

Windows VM, 2026-11-29 (n=1): under a Task Scheduler task whose job forbids breakaway, a helper
"could not put process N in its Job Object ([WinError 5] Access is denied.); it was killed before
it ran". Killing it is deliberate (no orphans) and stays. What was missing is the telling.

start_helper and stop_helper call note() with their Result:
- a helper left not running for a reason other than "not wanted" (helper_failed, helper_exited,
  helper_command_bad, helper_command_unowned) is recorded;
- one running (helper_started, helper_running, helper_restarted) or stopped (helper_stopped,
  helper_not_running: it is off now) has its record cleared;
- anything else (helper_not_started: no connector is left; helper_not_for_platform;
  unknown_helper) leaves the record as it is.

The record: run_dir/helper-failures/<kind>.json, written whole and atomically (state.atomic_json),
one file per kind so two kinds never race over one file:
  {"helper", "code" (the cause: job_assign_failed or resume_failed when start_helper's results
   hold one, else the Result's own code), "result" (start_helper's code), "reason" (one line),
   "time" (local, ISO), "at" (epoch seconds), "next_step", "log"}
read() never raises: a corrupt or wrong-shaped file is Result("state_corrupt") and left out,
an unreadable one Result("state_unreadable"). voice_pill_state reads the same folder (stdlib
only, it must not import this package) through VOICEMODE_HELPER_FAILURES_DIR.

Result codes: helper_record_failed (a record could not be written or removed, or the kind is not
a plain name); read(): state_corrupt, state_unreadable.
"""
from __future__ import annotations

import re
import time
from pathlib import Path

from .result import Result
from .state import atomic_json, read_json

FAILURES_DIR = "helper-failures"   # in run_dir
FAILED = ("helper_failed", "helper_exited", "helper_command_bad", "helper_command_unowned")
CLEARED = ("helper_started", "helper_running", "helper_restarted", "helper_stopped", "helper_not_running")
CAUSES = ("job_assign_failed", "resume_failed")   # in start_helper's data["results"]: the real why
JOB_STEP = ("Start Claude Code (or whichever app runs the voice connector), or the voice host, from a "
            "normal desktop session, not under a scheduled task or a service whose job forbids "
            "breakaway; then restart the voice connector.")
_KIND = re.compile(r"^[A-Za-z0-9_-]+$")


def failures_dir(run_dir) -> Path:
    return Path(run_dir) / FAILURES_DIR


def _path(run_dir, kind: str) -> Path | None:
    return failures_dir(run_dir) / f"{kind}.json" if isinstance(kind, str) and _KIND.match(kind) else None


def next_step(code: str, log: str | None) -> str:
    if code in CAUSES:
        return JOB_STEP
    where = f"See {log}" if log else "See the helper's log"
    if code == "helper_exited":
        return f"{where}: it stopped at once. Then restart the voice connector."
    return f"{where}, then restart the voice connector; if it repeats, run setup again."


def _one_line(text) -> str:
    return " ".join(str(text or "").split())


def record(run_dir, kind: str, code: str, reason: str, step: str, log: str | None = None,
           result: str | None = None, now: float | None = None) -> Result | None:
    """Write kind's record; None, or Result("helper_record_failed")."""
    path = _path(run_dir, kind)
    if path is None:
        return Result("helper_record_failed", f"{kind!r} is not a plain helper name; nothing was recorded",
                      {"helper": kind})
    at = time.time() if now is None else now
    value = {"helper": kind, "code": code, "result": result or code, "reason": _one_line(reason),
             "time": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(at)), "at": at,
             "next_step": step, "log": log}
    try:
        atomic_json(path, value)
    except OSError as error:
        return Result("helper_record_failed", f"{path}: {error}", {"helper": kind})
    return None


def clear(run_dir, kind: str) -> Result | None:
    path = _path(run_dir, kind)
    if path is None:
        return None
    try:
        path.unlink(missing_ok=True)
    except OSError as error:
        return Result("helper_record_failed", f"{path}: {error}", {"helper": kind})
    return None


def from_result(result: Result) -> tuple[str, str]:
    """(code, reason) of a failed start: the cause in data["results"] when there is one."""
    secondary = result.data.get("results") if isinstance(result.data, dict) else None
    cause = next((r for r in secondary or [] if isinstance(r, Result) and r.code in CAUSES), None)
    return (cause.code, cause.detail) if cause is not None else (result.code, result.detail)


def note(run_dir, kind: str, result: Result) -> Result | None:
    """Record or clear kind's record after start_helper or stop_helper (see the module docstring)."""
    if result.code in CLEARED:
        return clear(run_dir, kind)
    if result.code not in FAILED:
        return None
    code, reason = from_result(result)
    log = result.data.get("log") if isinstance(result.data, dict) else None
    return record(run_dir, kind, code, reason, next_step(code, log), log, result.code)


def read(run_dir) -> tuple[dict, list[Result]]:
    """({kind: record}, problems). A missing folder is ({}, [])."""
    folder = failures_dir(run_dir)
    records: dict = {}
    problems: list[Result] = []
    try:
        paths = sorted(p for p in folder.glob("*.json") if not p.name.startswith("."))
    except OSError as error:
        return {}, [Result("state_unreadable", f"{folder}: {error}")]
    for path in paths:
        kind = path.stem
        value, problem = read_json(path, None)
        if problem is not None:
            problems.append(Result(problem.code, problem.detail, {"helper": kind, "path": str(path)}))
            continue
        if not (isinstance(value, dict) and isinstance(value.get("reason"), str)
                and isinstance(value.get("next_step"), str) and isinstance(value.get("code"), str)):
            problems.append(Result("state_corrupt", f"{path}: not a helper record", {"helper": kind,
                                                                                    "path": str(path)}))
            continue
        records[kind] = value
    return records, problems

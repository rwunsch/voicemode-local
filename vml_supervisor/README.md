# vml_supervisor

The shared core lifecycle for the voice processes of any harness: the TTS and STT services, the
optional helpers (barge-in trigger, push-to-talk listener), the connector leases, the watchdog on
POSIX and the Windows host that keeps everything outside every chat. Stdlib only; `psutil` is
needed on Windows. It knows nothing about a particular harness: voicemode-local's Claude Code
profile is `vml_profiles/claude.py`, FELIX owns its own.

## Extension pattern

Three layers: the **core** (this package), a **profile** (a `HostProfile`: ports, commands,
markers, timings, plain data) and **named hooks** (`"module:function"` entry points in
`profile.hooks`, for what data cannot say: the runtime to use, the environment, a mode, a
pre-start check, a result sink). Every hook is optional and has a default; a failing hook is a
recorded `Result`, never an exception. The hooks are loaded once by the host and kept, so an
update replacing the hook folder cannot change a running host. The exact contract (arguments,
return shapes, what is loaded from `hook_paths`) is the module docstring of `hooks.py`.

## HostProfile fields

| Field | Meaning |
|---|---|
| `name` | The harness's name. |
| `root`, `run_dir`, `runtime_dir`, `working_dir` | The install, the folder for state files (leases, state, pids, logs), the runtime the processes run from, and their working folder. |
| `python` | The interpreter that runs the helpers and the host. |
| `env` | The environment services and helpers get. |
| `services` | `{"tts": ServiceSpec, "stt": ServiceSpec}`, and any further service (voicemode-local's `piper`): argv (with `{port}`), ownership marker, port range, readiness path and kind (`kokoro`, `whisper` or `piper`). |
| `helpers` | `{"barge": HelperSpec, "ptt": HelperSpec}`: argv, marker, log, platforms, whether a mode decides it, optional status command. |
| `reserved_ports` | Ports no range may contain, added to the stack's own (8880, 8881, 8882, 2022, 9000). |
| `port_override` | `PortOverride`: `file` (a JSON `{kind: port}`), `env` (variable names for tts, stt) or `none`. |
| `start_timeout`, `stop_timeout` | Seconds to wait for readiness and for a stop. |
| `watch_interval`, `restart_limit` | Seconds between looks; `(count, window seconds)` of restarts allowed. |
| `lease_markers` | Command-line markers of a connector process; a lease is live only while one matches. |
| `voice_server_marker` | Marker of the voice server process. |
| `host_command`, `host_marker` | How the Windows host is started and recognised. |
| `watch_command`, `watch_marker` | How the POSIX watchdog is started and recognised. |
| `job_name` | Windows Job Object name for the processes. |
| `host_start_grace` | Seconds a just-started host is given before it counts as missing. |
| `schema_version` | The profile file format (a newer one is refused). |
| `hooks`, `hook_paths` | Hook names to entry points, and the folders searched for them. |

## Owning a process

The core treats a recorded process as its own only while that process's command line holds the
record's marker and, for a service, the literal `--port N` (two arguments: `--port` then the
number; not `--port=N`, not `-p N`). Anything else could be another program that took the pid
or the port. So a service command (`ServiceSpec.argv`, or the `service_command` hook's return)
must hold a non-empty marker and `--port {port}`, or it is not started
(`service_command_bad`, `service_command_unowned`); a helper's or the host's command must hold
its marker (`helper_command_unowned`, `host_command_unowned`).

## Outliving the chat (POSIX)

On macOS and Linux every process meant to outlive the connector (the services, the watchdog,
the helpers, and a service the watchdog restarts) starts through `procs.detach`: a short-lived
middle process (`sys.executable -I -c DETACH`) starts it in its own session, prints its pid and
exits, so the process is reparented to launchd / init and is no descendant of the chat. Why:
the app kills a deleted chat's processes by ancestry. On a Mac (FELIX-MAC, 2026-11-13, n=1
each), children started with `start_new_session=True` still died within 1 s of the chat being
deleted, while a process started through a middle process survived with the same pid and port,
and so did its own children. Not `os.fork`: forking a threaded or asyncio process is unsafe on
macOS. A detached process is no child of ours, so it is watched from its pid (`procs.alive`)
and its exit code cannot be known (`helper_exited` then carries `exit_code` None). A failed
detach (`detach_failed`) is reported as the failure of what it was starting
(`service_start_failed`, `watchdog_start_failed`, `helper_failed`, `service_restart_failed`)
with the detach Result in `data["detach"]`. Windows is unchanged: the host, started through
Windows' process service, and the Job Object keep everything outside every chat.

## Validation

`HostProfile.validate()` runs at every start (`ensure`, `ensure_services`, `host_main`): both
`tts` and `stt` present, each range `1 <= first <= last <= 65535`, no reserved port in a range,
no two ranges overlapping, `ready_kind` one of `kokoro`, `whisper` and `piper`. Any of these refuses the
start (`profile.BLOCKING`); an unknown hook name is reported and ignored.

## Entry points

| Entry point | Module | Purpose |
|---|---|---|
| `ensure(profile, connector_pid)` | `host` | A connector's entry: `validate()`, then the `resolve_runtime`, `environment`, `prepare_home` and `pre_start` hooks before any lease; then lease, services and (off Windows) helpers. Every Result goes to `on_result` once. Returns `(ports, results)`. |
| `release(profile, connector_pid)` | `services` | Drop the connector's lease; the last one out stops the services. |
| `stop(profile)` | `services` | Stop the host, the services and the helpers, whatever leases remain. Writes `run/stopped`, so no host starts again until a connector's `ensure`. |
| `start_helper(profile, kind, mode, hooks)` | `helpers` | Start one helper in a mode; one `Result`. A helper left not running for a reason other than "not wanted" is recorded in `run/helper-failures/<kind>.json` (code, one-line reason, time, next step); a running one clears it. |
| `stop_helper(profile, kind, hooks)` | `helpers` | Stop one helper, recorded or not; one `Result`. Clears the helper's failure record: off is not failed. |
| `failures.read(run_dir)` | `failures` | The helpers' failure records, `({kind: record}, problems)`; a corrupt file is a `state_corrupt` problem, never a raise. |
| `host_main(profile_file)` | `host` | The Windows host's loop (`host <profile file>`). |
| `watch_main(profile)` | `host` | The POSIX watchdog's loop (`watch <profile file>`). |
| `load_profile(path)` | `profile` | Read a profile file without raising: `(profile, results)`. |
| `load_hooks(profile)` | `hooks` | Resolve the profile's hooks: `(Hooks, results)`. |
| `probe()`, `summary(result)` | `gpu` | Read-only NVIDIA GPU check for the CUDA speech-recognition build; `python -m vml_supervisor.gpu` prints `summary()` as one JSON line. |

## Result codes

Every operation returns `Result(code, detail, data)` objects instead of raising.

| Code | Meaning |
|---|---|
| `breakaway` | A Windows process was started outside its parent's job. |
| `breakaway_refused` | The parent's job forbids breakaway; the child also dies with the parent. |
| `cleanup_failed` | Stopping a process while an interrupt was handled failed; the interrupt still propagated, with this on its `cleanup_results`. |
| `detach_failed` | POSIX: the middle process that starts a process outside this one's ancestry failed (detail: its exit code and stderr tail, its unexpected output, a timeout, or the OSError). |
| `detach_unsupported` | `procs.detach` was called on Windows, which starts outside a chat through the host instead. |
| `detached` | POSIX: a process was started through a middle process, so it is no descendant of the caller (data: `pid`). |
| `driver_too_old` | GPU check: the NVIDIA driver is older than the minimum for the CUDA 12.4 build: 527.41 on Windows and WSL (WSL uses the Windows driver), 525.60.13 on Linux; the detail names it (data: `gpu`, `driver`). The whole version is compared; an unreadable version is `nvidia_smi_failed`, never available. |
| `helper_command_bad` | A helper's command could not be built or started. |
| `helper_not_running` | A helper was asked to stop and was not running. |
| `helper_record_failed` | A helper's failure record (`run/helper-failures/<kind>.json`) could not be written or removed, or the kind is not a plain name. |
| `helper_not_started` | The host did not start a helper: no connector lease was live under the lock. |
| `helper_status_failed` | A helper's status command failed or printed nothing. |
| `helper_stopped` | A helper was stopped. |
| `helper_unrecorded_stopped` | A helper with no record was found by its marker and stopped. |
| `helpers_write_failed` | The helper records could not be written. |
| `hook_bad_return` | A hook returned the wrong shape; the default was used. |
| `hook_failed` | A hook raised or exited; the default was used. |
| `hook_unknown` | The profile names a hook this package does not have; it is ignored and the start goes on. |
| `host_command_bad` | The profile's host command is empty or unusable. |
| `host_command_unowned` | The host command does not carry the host marker, so the host could never be found again. |
| `host_failed` | The host stopped on an error. |
| `host_kept_stopped` | `run/stopped` exists (a `stop`): no host is started until a connector's `ensure` removes it. |
| `host_marker_empty` | The host marker is empty; the host pid file is left alone. |
| `host_not_configured` | The profile has no host command. |
| `host_pid_write_failed` | The host's pid could not be recorded. |
| `host_profile_acl_failed` | Windows: the user-only ACL on `run/host-profile.json` could not be set; the host still starts. |
| `host_profile_write_failed` | The host's profile file could not be written. |
| `host_requires_psutil` | Windows without `psutil`: a running host cannot be found, so none was started. |
| `host_restart_limit` | The host was started too often in the window; not started again. |
| `host_start_refused` | The host could not be started. |
| `host_started` | The host was started. |
| `host_started_late` | The host was started but its start was not confirmed in time. |
| `host_stopped` | The host was stopped. |
| `job_assign_failed` | A process could not be put into its Job Object and was killed. |
| `job_unavailable` | The Job Object is unavailable; processes start without it. |
| `kill_incomplete` | A process was still alive after the kill. |
| `lease_remove_failed` | A connector's lease file could not be removed. |
| `lease_write_failed` | A connector's lease file could not be written. |
| `no_free_port` | No port in the service's candidates is free. |
| `no_gpu_listed` | GPU check: `nvidia-smi` ran and listed no GPU. |
| `no_job` | No Job Object was used (not Windows, or none given), or the parent is in no job so there was nothing to break away from. |
| `no_nvidia_smi` | GPU check: `nvidia-smi` is not on PATH. |
| `not_applicable` | GPU check: macOS, which has no NVIDIA CUDA; nothing was run. |
| `nvidia_smi_failed` | GPU check: `nvidia-smi` could not run, exited non-zero or answered an unreadable line. |
| `nvidia_smi_timeout` | GPU check: `nvidia-smi` did not answer in 5 s. |
| `ok` | GPU check: an NVIDIA GPU with a new enough driver is usable (data: `gpu`, `driver`); `gpu.summary()` says `available`. |
| `outside_refused` | Windows: `host.create_outside` could not start the process through Windows' process service. |
| `outside_started` | Windows: `host.create_outside` started the process outside every job (data: `pid`). |
| `outside_timed_out` | Windows: PowerShell took longer than the timeout; the process may have started anyway. |
| `override_port_taken` | The port override asked for a port that is taken; another port was used (data: `port`, `chosen`). |
| `owner_other` | Another process answers on the service's port. |
| `owner_unknown` | The port answered but no listener could be found to prove it is ours. |
| `port_override_invalid` | The port override is unreadable or not a usable port. |
| `port_range_bad` | A service's port range is backwards or outside 1-65535; the start is refused. |
| `port_range_reserved` | A service's range contains a reserved port; the start is refused. |
| `port_ranges_overlap` | Two services' ranges overlap; the start is refused. |
| `pre_start_refused` | The `pre_start` hook returned refusal text; the start was blocked. |
| `process_list_unavailable` | The process list could not be read. |
| `profile_key_unknown` | The profile file has a key this version does not know. |
| `profile_malformed` | The profile file is unreadable or not a profile. |
| `profile_schema_unsupported` | The profile file's schema is newer than this package supports. |
| `psutil_missing` | `psutil` is not installed (needed on Windows for process lookups and stops). |
| `ready_kind_unknown` | A service's `ready_kind` is not `kokoro`, `whisper` or `piper`; the start is refused. |
| `restart_limit_reached` | A service died too often in the window; not restarted. |
| `restart_port_taken` | A service died and its port is now taken; not restarted there. |
| `resume_failed` | A suspended Windows process could not be resumed and was killed. |
| `runtime_incomplete` | The runtime folder has no `.complete.json`. |
| `runtime_not_current` | The `resolve_runtime` hook says the runtime is not the current one. |
| `service_command_bad` | A service's marker is empty; not started. |
| `service_command_unowned` | The service command lacks the marker or `--port N`; not started. |
| `service_exited` | A service exited while starting. |
| `service_lock_failed` | The run folder's services lock could not be taken; nothing was done. |
| `service_missing` | The profile lacks the `tts` or `stt` service; the start is refused. |
| `service_moved` | A service now runs on another port than recorded. |
| `service_not_ready` | A service did not answer in `start_timeout`. |
| `service_restart_failed` | A dead service could not be restarted. |
| `service_restarted` | A dead service was restarted. |
| `service_start_failed` | A service could not be started. |
| `services_stopped` | `stop` finished; data says what was running. |
| `state_corrupt` | A state file is not valid JSON or not an object; read as empty. |
| `state_unreadable` | A state file could not be read (sharing violation, permission); read as empty, not corrupt. |
| `state_write_failed` | The state could not be written (a newly started service is killed). |
| `stop_marker_remove_failed` | `run/stopped` could not be removed by a new connector. |
| `stop_marker_write_failed` | `stop` could not write `run/stopped`; a running connector may start the host again. |
| `unknown_helper` | The profile has no such helper. |
| `unknown_service` | The profile has no such service. |
| `watch_failed` | The watchdog stopped on an error. |
| `watch_lock_failed` | The run folder's lock could not be taken. |
| `watch_marker_empty` | The watchdog marker is empty. |
| `watch_stopped` | The watchdog stopped. |
| `watchdog_not_configured` | The profile has no watch command. |
| `watchdog_start_failed` | The watchdog could not be started. |
| `working_dir_unavailable` | The working folder could not be created. |

`tests/test_supervisor_felix_profile.py` fails when a code in the package is missing from this
table.

## Stability

The profile schema and the hook interface are stable within a minor version. A breaking change
to either is made only in a new minor version and is listed in the release notes
(`docs/felix-integration/README.md`).

## Vendoring

A harness copies `vml_supervisor/*` byte-identical at a release tag and never patches it locally.
Differences belong in the profile and its hooks.

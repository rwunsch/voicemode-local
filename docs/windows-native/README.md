# Native Windows runtime, speech services and launcher

> **TL;DR:** `install.ps1 -Mode windows-native` sets it up and registers the MCP server.
> `scripts/windows/voicemode_native.py` installs a private runtime under
> `%LOCALAPPDATA%\voicemode-local-native`, starts loopback-only speech services on private
> ports, and is the MCP command on native Windows (no WSL, no Docker). Tested on
> Windows from install to stop, with no audio. A real spoken conversation is
> still unproven.

> **Update (v1.2.0, not tagged yet):** the native launcher now runs on the shared `vml_supervisor`
> package (`vml_profiles/claude.py` is its profile). Same behaviour, with the host outside every
> chat, plus `host-profile.json`, `run/ports.json` and `run/modes.json`. See
> `docs/felix-integration/README.md` and `vml_supervisor/README.md`.

| Field        | Value |
|--------------|-------|
| Status       | In progress (tasks 4, 6, 7 and 8 of the native Windows plan done) |
| Created      | 2026-11-05 |
| Last Updated | 2026-11-07 |
| Project      | voicemode-local, branch feature/windows-native |

## Why

Spec `docs/superpowers/specs/2026-11-05-windows-native-design.md`, sections 3 and 5.
A `.cmd` cannot be an MCP command (`docs/windows-issues.md`, issue 4), the old
`windows-native` install mode needed Docker, and both speech servers bound 0.0.0.0.

## What was done

Adapted from FELIX's `plugins/voicemode/scripts/voice.py` and `launch.js` at
felix-framework commit aea841ffd. The code was copied, not imported, and the header comment records
where it came from.

- **Install** (`setup`). Into `<root>\runtime\<digest12>-<random>`: `uv venv --managed-python`
  for Python 3.12, then `uv pip sync --require-hashes --only-binary :all: --link-mode copy
  --compile-bytecode` from `scripts/windows/requirements.lock` (FELIX's lock, unchanged).
  `patches/apply.py --native-windows` patches it. whisper-server comes from the pinned zip, and the models are
  hard links to `<root>\downloads\<sha256>\`. `active.json` is written last, atomically, so a
  half-built runtime is never selected. The folder name has a random suffix, as in FELIX, so a
  rebuild never touches a runtime that is still in use. Setup refuses a root inside FELIX's
  folders, and outside the profile and `%LOCALAPPDATA%` unless `--allow-root-outside-profile`
  is given, because the runtime runs code from that folder. The default root is not the
  WSL pill's `%LOCALAPPDATA%\voicemode-local`. uv's Python (`UV_PYTHON_INSTALL_DIR`) and its
  cache live under the root, and the cache is removed after setup, whether it succeeded or
  failed. Before selecting a runtime, setup has Kokoro synthesise one short text into memory;
  no sound is output. After selecting it, setup removes every runtime that is neither active
  nor named by a live lease or a running service. Every download is checked against the URL, size and SHA-256 pinned in
  `scripts/windows/dependencies.json`.
- **Services.** Kokoro (`kokoro-onnx-server.py --host 127.0.0.1`) and whisper-server
  (`--host 127.0.0.1`, no `--convert`, so no ffmpeg), each on the first free port of
  28880-28899 and 22022-22041. Free means nothing answers and loopback binds. These
  ports are never used: 8880-8882, 2022, 9000, and FELIX's 18880-18899 and 12022-12041.
  `VOICEMODE_NATIVE_TTS_PORT` and `_STT_PORT` set a port to try first.
- **`--host`.** `kokoro-onnx-server.py` gained `--host`, default `0.0.0.0` as before.
  `whisper-proxy.py` already had one (commit 951d46e), and a test now pins its default.
  Natively, STT is whisper-server itself, so the proxy is not used.
- **Launcher** (`launch`, the MCP command). It writes the lease, starts the watchdog, then the
  TTS and STT services, then the voice barge-in trigger
  (`VOICEMODE_VOICE_BARGE=true` or `auto`; `python -m voice_mode.voice_barge <silero>`, hearing the mic through
  sounddevice), and the push-to-talk listener (`VOICEMODE_PTT_ENABLED=true`; native mode, see
  below). Each is one per install, under the same lease and watchdog. It waits until TTS and STT answer and checks that the process
  answering is the one it started. Then it runs voice-mode with stdin, stdout and stderr passed
  by name (FELIX's `connector_options`). Settings come from the environment first, then
  `voicemode.env`, through `patches/voice_pill_state.setting`.
- **Lifetime.** Each connector holds a lease. The services, pill and listener sit in one named
  Job Object per install (`Local\voicemode-local-services-<hash of root>`), with
  kill-on-close. Every connector and the watchdog hold a handle to it. voice-mode sits in its
  connector's own Job Object. When `main()` restarts itself under the runtime's Python (the
  starting Python lacks psutil), the outer job admits only the inner launcher (silent
  breakaway), because a process already in a job can join only a job nested inside it. A
  process is created suspended, put in its job, then resumed, so it cannot start a child
  outside the job first. Process trees are stopped with `kill_tree` (psutil). Nothing calls
  `os.kill(pid, 0)`; a test checks the source for it.
- **A crashed service.** The watchdog checks every 3 s. If the TTS or STT service has died, it
  starts it again with the recorded command on the recorded port, but only while that port is
  free, and at most 3 times in 5 minutes. Each restart is written to `run\watch.log`. Past that limit, or when another program has
  taken the port, nothing restarts the service until the next connector starts. A connector
  that is already running keeps the URL it was given. The pill and the listener are never
  restarted.
- **The pill window, native (task 6).** `optional_command("pill")` starts `pill-windows.ps1`
  with `-BackendExe <runtime python> -BackendArgs "-m voice_mode.voice_pill --stdio"
  -DataDir <root>\pill`. The window runs the backend directly, without WSL, keeps its files
  in `<root>\pill`, and uses a mutex and stop event named after a hash of that folder: one
  pill per install. `pill_stop_event(root)` returns the stop event's name, for the native
  switch (task 8) to set. `-BackendArgs` is one Windows command line (`subprocess.list2cmdline`):
  PowerShell's `-File` binds a value that starts with `-` correctly (checked 2026-11-06,
  n=3 strings, one with quotes and a non-ASCII letter). Details in `docs/voice-pill/README.md`,
  section "Windows native".
- **Tests.** `tests/test_voicemode_native.py` has the launcher's and the switch's Linux tests (push-to-talk included), `tests/test_install_ps1.py` install.ps1's, and `tests/test_conftest_release_check.py` 3 more. `tests/test_voicemode_native_windows.py`
  has 8 Windows tests (4 added for the switch and install.ps1), run by `tests/run_windows_transport_tests.sh`. `tests/conftest.py`
  turns a skip caused by a missing `VM_SRC` into a failure under `VOICEMODE_RELEASE_CHECK=1`,
  and prints a loud warning otherwise.

The launcher starts push-to-talk only when enabled. Since v1.1.1 it no longer starts the pill:
the voice server opens it on the first voice turn and it closes after the last session
(`docs/voice-pill/README.md`, "Who starts and stops the window"). `pill on` still opens it at once.
The pill's native tests are `tests/test_pill_windows_native.py` (Linux: static checks, and
the name derivation compared with PowerShell's through `powershell.exe`) and
`tests/test_pill_windows_native_windows.py` (Windows, 9 tests). MCP registration and `install.ps1` belong to
task 8.

## Install, switch, uninstall (task 8)

**Install.** From a Windows folder, not a `\\wsl` path:

```powershell
powershell -ExecutionPolicy Bypass -File C:\git\voicemode-local-native\install.ps1 -Mode windows-native
```

It runs in Windows PowerShell 5.1 and in PowerShell 7, needs no admin rights and no Docker,
and never touches WSL. It finds a Python 3.10 or newer (`py -3`, then `python`) and uv
(`VOICEMODE_UV`, then PATH, then `%USERPROFILE%\.local\bin`). If uv is missing it prints
the command that installs it for your user and stops; `-InstallUv` runs that command. Then it
runs `voicemode_native.py setup` and registers the MCP server:
`claude mcp add --scope user voicemode -- <python> <script> launch` when the claude CLI is
found, else it writes `mcpServers.voicemode` into `~\.claude.json`, keeping everything else
in the file and leaving a backup beside it. With `-Root`, the entry also carries
`VOICEMODE_NATIVE_ROOT`. An existing `voicemode` entry that differs is printed and left
alone; `-Force` replaces it. `-Pill` and `-Barge` switch those on after setup; both are off
by default. The summary prints the root, the runtime, the disk use from `status`, the MCP
entry, and the switch and uninstall commands.

`<python>` in the MCP entry is uv's minor-version link to its own Python under the root,
`<root>\python\cpython-3.12-windows-x86_64-none\python.exe`. uv moves that link to each new
patch release, so the path outlives runtime rebuilds. A runtime's own venv Python does not:
each rebuild gets a new folder. That Python has no psutil, so `main()` restarts itself under
the runtime's Python, the path the tests have always taken. If the link is missing, the
Python install.ps1 found is used, and the summary says so.

A `\\wsl` checkout is refused unless `-AllowWslCheckout` is given: the MCP command would run
the launcher from there, so voice would work only while WSL runs.

install.ps1 now starts with a UTF-8 BOM. Without one, Windows PowerShell 5.1 reads the file
in the machine's ANSI code page; the file read as cp1252 fails to parse with 7 errors,
because the bytes of an em dash include a curly quote that ends a string (measured
2026-11-06 by decoding it as cp1252 and parsing it; this machine's ANSI code page is 65001,
so it cannot show the failure directly). The two WSL modes still need PowerShell 7 and now
say so themselves, instead of `#requires`. Their code is byte for byte what it was, and a
test checks that.

**Switch.** No restart:

```powershell
& <python> <repo>\scripts\windows\voicemode_native.py barge on|off|status
& <python> <repo>\scripts\windows\voicemode_native.py pill on|off|status
& <python> <repo>\scripts\windows\voicemode_native.py ptt on|off|status
```

`on` and `off` write `VOICEMODE_VOICE_BARGE`, `VOICEMODE_PILL` or `VOICEMODE_PTT_ENABLED` to
`%USERPROFILE%\.voicemode\voicemode.env`. Other lines, comments, a BOM and the line endings
stay; the file is replaced atomically and created if missing. While a voice connector runs,
`on` starts the trigger, the pill window or the push-to-talk listener into the install's services Job Object, one per
install, recorded in `run\state.json` under the service lock, as `ensure_services` does.
`off` closes the pill through its stop event, then kills what is left after 5 s; the trigger
and the listener (with its sender) are killed. Without a running connector, the setting takes effect with the next one.
`barge on` refuses, and exits 1, when the Silero model is missing from the runtime. Like
`voicemode-switch barge on`, it adds `voice_barge_tool` to a `VOICEMODE_TOOLS_ENABLED` list
that already exists, and never creates one.

`status` prints one line, then whether the process runs. For barge the first line is exactly
what `python -m voice_mode.voice_barge status` prints: `on`, `off` or `cannot run: <reason>`.
For the pill and push-to-talk it is `on` or `off`. The second line is `trigger: running (process N)`,
`window: not running`, `listener: running (process N)` and so on. Both read voicemode.env first, as the switch writes it.

The environment wins over voicemode.env when the launcher decides what to start. If the
environment holds a different value, the switch says so. Under a connector only what the
launcher's own environment held counts (`VOICEMODE_NATIVE_ENV_SETTINGS`): voice-mode copies
voicemode.env's old values into its environment when it starts, and those are no override.

The launcher passes `VOICEMODE_BARGE_CONTROL_COMMAND=["<runtime python>", "<script>", "barge"]`
to voice-mode and to the pill backend, so the `voice_barge` tool and the pill's toggle run
the native switch. It also passes `VOICEMODE_BARGE_PYTHON` (the runtime's Python) and
`VOICEMODE_NATIVE_ROOT`. A process voice-mode starts sits in the connector's Job Object; the
connector's job now allows breakaway on request, and `spawn` asks for it, so what the switch
starts lands in the services' job and outlives that connector.

voice-mode 8.12 loads only `converse` and `service` unless a tool setting says otherwise, so
the `voice_barge` tool did not exist natively. The launcher now passes
`VOICEMODE_TOOLS_ENABLED=converse,service,voice_barge_tool` when no tool setting is in the
environment or voicemode.env. A list you set yourself is left alone.

**Control channel and streaming.** When the pill, barge or push-to-talk is on (environment
first, then voicemode.env), the launcher passes `VOICEMODE_CONTROL_CHANNEL_ENABLED=true` to
voice-mode. Without it the trigger never sees that the assistant is speaking and never fires:
the controller's spoken test on 2026-11-06 got 0 cuts without it and 2 of 2 with it set by
hand. Natively the channel is the named pipe from `patch_control_transport.py`; a test fails
if the native manifest loses that patch. With barge on, the launcher also passes
`VOICEMODE_STREAMING_ENABLED=false`, because the trigger is inert while playback streams
(`docs/voice-barge-in/README.md`). Either value you set yourself, in the environment or in
voicemode.env, is kept. The switch writes voicemode.env, so the next connector picks these up.
A connector that was already running without the channel cannot be interrupted until it is
reconnected (`/mcp`); `barge on` and `pill on` say so.

**Measured on Windows, 2026-11-06** (`tests/test_voicemode_native_windows.py`, one run, temp
root and profile): `barge on` then `off` with a `serve` running, 2 cycles: the trigger started,
was in the services Job Object (`IsProcessInJob`), was alive 4 s later, and was gone after
`off`; `status` matched `python -m voice_mode.voice_barge status`. `pill on` then `off`, 2
cycles: the window and its backend started, the window stayed hidden (no voice session, as
designed), and `off` closed it through the stop event (`stop requested` in its log), with
nothing left. The barge command read from the pill backend's own environment ran and answered
(n=2). The `voice_barge` tool, called over MCP stdio from a `launch`, started the trigger into
the services' job and stopped it (n=1). install.ps1 under Windows PowerShell 5.1.26100 with a
fake claude CLI and a temp profile: install with `-Pill -Barge`, the registered command
answered `initialize` and started tts, stt, barge and pill; a second run kept the entry; a
different entry was kept without `-Force` and replaced with it; `-Uninstall`, then
`-Uninstall -RemoveData` (n=1 each). `status` reported 1,078,627,505 bytes for the root, with
uv's Python at 62,939,825 bytes counted once. The 125,879,649 in the table below was summed
with `rglob`, which also walks uv's `cpython-3.12-windows-x86_64-none` link to the same
folder, so it likely counts that Python twice (not re-measured otherwise).

Not tested here: a clean machine. With no Python, install.ps1 stops and names python.org;
with no uv, it prints the installer command (`-InstallUv` runs it, which was not run here);
with no WebView2 runtime, the pill window cannot show. Each of these, and a machine whose
ANSI code page is not UTF-8, still needs a real run.

**Uninstall.** `install.ps1 -Mode windows-native -Uninstall` switches dictation off (its helper and
sign-in entry), stops the services and removes the MCP entry only if it is this install's: this checkout's script and this root (an entry without
`VOICEMODE_NATIVE_ROOT` belongs to the default root). Another install's entry, even one from the
same checkout, is printed and kept. If `claude mcp remove` fails, the uninstall says so and stops.
`-RemoveData` then runs `voicemode_native.py remove-data`, which deletes the root. It refuses the
WSL pill's `%LOCALAPPDATA%\voicemode-local` and FELIX's folders, anything inside them, the
profile and `%LOCALAPPDATA%` themselves, any folder that holds one of these, and a folder
without `active.json` or `runtime`, and it deletes nothing while a dictation helper is recorded.
voicemode.env keeps its lines, with `VOICEMODE_DICTATE=off`. `native_root()` also refuses a
root that is the profile, `%LOCALAPPDATA%`, or a folder holding either.

**Two smaller guarantees.** The switch changes voicemode.env under a lock file beside it
(`voicemode.env.lock`, msvcrt or fcntl), so two switches never lose each other's change; other
writers of that file (voicemode-switch, upstream's `update_config`) do not take it. And a
process that cannot be put in its Job Object is killed before its first instruction and the
start fails with a next step, instead of running unsupervised. A setting counts as on when it
says `true` in any case, with or without quotes, as `barge_state` reads it.

## Push-to-talk, native (task 7)

`optional_command("ptt")` starts `ptt-listener-windows.ps1 -SenderExe <runtime python>
-SenderArgs "-m voice_mode.ptt_control_client --stdin" -LogPath <root>\run\ptt-listener.log`.
The script reads Ctrl+Space exactly as in WSL relay mode (hold_start on key-down, then a
release within 800 ms is a tap, later a hold; only while a terminal process has focus) and hands each action word to the sender, a child
process: one line in, one outcome line back (`sent`, `none`, `no-channel`, `busy`,
`refused: ...`, `failed: ...`). The sender maps the action with `ptt_control_client`'s own
table (`short_press` to `stop` with hint `switch-to-text`, `hold_start`, `hold_release` to
`hold_end`, `press` to nothing), names the pipe with `control_transport.pipe_name()` of the path the resolver gives
(`VOICEMODE_CONTROL_SOCKET`, else the base dir's `control.sock`) on every send, never
cached, checks the pipe's owner and the serving process (`_verify_server`), and writes the
JSON line. It gets the launcher's environment, the one voice-mode also gets, so both name
the same pipe. The press probe is dropped natively: the pipe exists only during a voice
turn. No pipe is logged once (`no control pipe: no voice turn is running ...`), then only
when the outcome changes; nothing pops up. Relay mode (no `-SenderExe`) is unchanged;
`-SenderExe` with `-Port` or `-RelayHost` exits 2. Details and the morning check:
`docs/windows-push-to-talk/README.md`.

**Why a sender, and not `NamedPipeClientStream` in the script (spec section 4).** The first
version did that: a C# pipe client inside the script, with `OpenProcessToken`,
`GetTokenInformation`, `GetSecurityInfo` and `GetNamedPipeServerProcessId` for the owner and
server checks, next to the `GetAsyncKeyState` polling. On 2026-11-07 Windows Defender
blocked it as "malicious content" when run from the WSL checkout, and deleted a copy in
`%TEMP%` (n=1 quarantine; the block was seen on every run, n=5). The original script and
the C# part alone were not flagged (one scan each, by running them with an unknown parameter,
which parses but runs nothing). On a native checkout, Defender would remove the listener
itself. The sender keeps one implementation of the mapping and the trust check, already
tested against real pipes; the script with the sender has run under powershell.exe with no
block since (counts in `docs/windows-push-to-talk/README.md`).

## What is installed, measured

Measured 2026-11-05 on this machine (Windows 11, x64), n=4 installs; sizes from the last, by
`tests/test_voicemode_native_windows.py` and a separate `pip download`.

| Item | Download (bytes) | On disk (bytes) | How measured |
|---|---|---|---|
| Python packages: 115 wheels, cp312 win_amd64 | 131,574,458 | `.venv` 472,963,284 (20,558 files) | `pip download --require-hashes --only-binary :all: --platform win_amd64 --python-version 3.12` of the lock, filtered by its markers for that target, into a temp folder (deleted); `.venv` summed after setup |
| `kokoro-v1.0.onnx` | 325,532,387 | same, in `downloads\` | size and SHA-256 checked by setup |
| `voices-v1.0.bin` | 28,214,398 | same | as above |
| `ggml-base.bin` (Whisper base) | 147,951,465 | same | as above |
| `silero_vad.onnx` (barge-in, added 2026-11-06) | 2,327,524 | same | as above; size and SHA-256 also checked against the WSL copy. Not in the totals below, which predate it |
| `whisper-bin-x64.zip` (whisper.cpp b5454) | 8,928,640 | zip kept in `downloads\`; unpacked `services\whisper` 17,687,552 | as above; folder summed |
| Model links in the runtime | 0 | 0 extra | hard links, `st_nlink >= 2` asserted |
| Python 3.12, uv-managed, in `<root>\python` | not measured | 125,879,649 | folder summed |
| uv cache | | 0 after setup | removed; asserted absent |
| **Total** | **642,201,348** plus Python | **1,064,229,839** in 23,919 files | the whole root after one setup, each hard-linked file counted once |

The `downloads\` folder summed to 510,626,890 bytes, exactly the four pinned sizes. Not
measured: the size of Python 3.12's download. uv fetches it into the root at setup. In the test the four pinned files were copied, read-only, from FELIX's models
folder (`VML_MODEL_SOURCE`) instead of being downloaded, and setup verified every one.
Setup took 111 s, 92 s, 99 s and 105 s with the models seeded. voice-mode answered `initialize`
in 10.7-13.0 s (n=4), and 14.0-15.0 s with ffmpeg off PATH (n=2).

## Speech recognition on an NVIDIA GPU (added 2026-11-17)

**Why.** On this laptop (RTX 4080 Laptop GPU, driver 596.58), measured on 2026-11-17 with the
pinned `ggml-base.bin`, a 7.58 s spoken English clip (resampled to 16 kHz mono) and 5 POSTs to
`/inference` per build (n=5 each, one machine, other sessions running): the CPU zip took a median of
**6.94 s** (4.02-10.01 s), and the CUDA zip took **0.21 s** (0.13-0.42 s). Both returned the same text.
The CUDA server answered `/health` 1.6 s after it started (n=1).

**What setup does.** `VOICEMODE_WHISPER_GPU` is read like the other settings (the environment,
then `voicemode.env`):

| Value | Build installed |
|---|---|
| `auto` (default) | CUDA when `vml_supervisor.gpu` says available: `nvidia-smi.exe` on PATH, `nvidia-smi --query-gpu=name,driver_version --format=csv,noheader` lists a GPU, driver >= 527.41 on Windows and WSL, >= 525.60.13 on Linux (5 s timeout, no window); otherwise CPU, with the reason code (`no_nvidia_smi`, `no_gpu_listed`, `driver_too_old`, `nvidia_smi_failed`, `nvidia_smi_timeout`) |
| `on` | CUDA, without asking nvidia-smi |
| `off` | CPU, today's zip, unchanged |

**Setup asks.** Run interactively (a console on stdin) with the setting unset or `auto` in
`voicemode.env` and a usable GPU, setup asks `Use the NVIDIA GPU for speech recognition? (about
2 GB more) [Y/n]` (on stderr, default yes) and writes `VOICEMODE_WHISPER_GPU=on` or `off` to
`voicemode.env`, so the launch computes the same runtime. `install.ps1` passes `--no-questions`
when its PowerShell is not interactive (`-NonInteractive`, or no user session), and then nothing
is asked and `auto` stays. A value in the environment is a decision and is never asked about.
`python -m vml_supervisor.gpu` prints the check as one JSON line (read-only; FELIX vendors it).

Any other value is an error that names the setting. Setup installs **one** build. The CUDA build
is `whisper_cuda` in `scripts/windows/dependencies.json`: `whisper-bin-win-cuda-12.4.0-x64.zip`
from the same release b5454 as the CPU zip, 684,913,404 bytes, SHA-256
`afef0b88...a957a`. The pin is GitHub's asset digest, and on 2026-11-17 the file was downloaded
and hashed to the same value. The chosen build is part of the runtime digest, so changing the
setting makes the next setup build a new runtime, and the old one is pruned. `auto` with a GPU and
`on` give the same runtime. `.complete.json` records `{"build", "setting", "reason"}`. Setup,
`setup` run again, and `status` print it as one line: `Speech recognition: whisper.cpp CUDA build
(...)`.

**Checked on the GPU, never a silent CPU fallback.** The zip loads its backends as DLLs
(`ggml-cuda.dll`, `ggml-cpu-*.dll`). When the CUDA one cannot load, whisper.cpp runs on the
CPU and says only `whisper_backend_init_gpu: no GPU found`. So before selecting a CUDA runtime,
setup starts its whisper-server once on a free loopback port. When `/health` answers (the model is
loaded by then), setup stops the server and requires the line `whisper_backend_init_gpu: using CUDA0 backend`. That line is
recorded as `gpu_check`. Without it, or if the server exits or does not answer within 60 s, setup fails with
`whisper_gpu_failed: <reason>`, the new runtime is removed, and the previous one stays selected.
The next step it prints is: set `VOICEMODE_WHISPER_GPU=off` and run setup again. At start, an STT
service on a CUDA runtime that exits or never answers is reported the same way. GPU use is on by
default in whisper.cpp (only `-ng/--no-gpu` turns it off), so the service command is the same
for both builds.

**Why not a CPU fallback at start.** That would need both zips in every runtime, plus a second
start path in `vml_supervisor`, which is shared with FELIX. A fallback inside it would also be a
quiet one, the thing this change is meant to avoid. A GPU that fails is a fault the user should
see, and it has a one-line fix. Measured on the real binaries (Windows, n=1 each): the CUDA build
passes the check; the CPU build, and the CUDA build run with `--no-gpu`, fail it with
`whisper_gpu_failed: whisper-server loaded the model on the CPU, not the GPU (... no GPU found)`.

**Size.** The zip is 684,913,404 bytes (685 MB), kept in `downloads\`. Unpacked into each
runtime's `services\whisper` are 23 files, 1,212,038,656 bytes (the CPU build: 16 files,
17,687,552). The largest are `ggml-cuda.dll` (570 MB) and `cublasLt64_12.dll` (474 MB). The DLLs
are copies, as the CPU build's are, so while a rebuild runs two runtimes hold them. A whole
CUDA install measured 2,946,118,594 bytes in 23,940 files after one setup (hard links counted
once; `tests/test_voicemode_native_windows.py`, 2026-11-17, n=1), against 1,064,229,839 for the CPU
install above. That setup took 282 s with the downloads seeded, while other sessions' test suites
were loading the machine.

**Driver.** NVIDIA's documented requirement, not measured here: the CUDA compatibility table in the
CUDA Toolkit release notes (read 2026-11-17) lists driver **>= 527.41 on Windows and >= 525.60.13 on Linux** for CUDA 12.x minor-version
compatibility (WSL uses the Windows driver, so the Windows minimum; the check compares the whole
version, not the major number, since 2026-11-17), and >= 551.61 on Windows as the driver shipped with the 12.4 GA toolkit. The same
table gives `< 580` as the top of the 12.x minor-version range. The CUDA 12.4 build nevertheless ran on
this laptop's 596.58 (n=1 machine). An older driver should fail the setup check, not run on the CPU
without saying so; that path was not tested on a real old driver.

**Not covered.** Only setup checks the GPU. A driver that changes after setup is caught only
when the service then fails to start; if it starts and runs on the CPU instead, nothing reports it
until setup runs again. FELIX copies this design (`dependencies.windows.json`), so the setting has
a general name.

## Piper TTS, the German voices (added 2026-11-29)

**Why.** Kokoro and Piper are wanted on every platform. WSL/Linux and native Mac had Piper;
native Windows did not: `install.ps1` hands windows-native to `voicemode_native.py` and exits, so
its `piper-tts` line never ran for that mode (it is gone now), and the launcher had no Piper.

**What runs.** `piper-proxy.py`, the same OpenAI-compatible server as on Linux, copied into
`runtime\services` with `services\piper-voices.json`, which lists only the installed voices
(`p_de_thorsten`, de_DE-thorsten-high, and `p_de_eva`, de_DE-eva_k-x_low), so it never offers or
downloads another. If one of their files disappears while it runs, it is downloaded again only
through a SHA-256 check (the voices carry the same `sha256` as `dependencies.json`, 2026-12-15);
`--no-download` / `VOICEMODE_PIPER_NO_DOWNLOAD=1` forbids even that (not passed by this profile). It is a third service of the profile (`piper`, readiness `/health` answering
`{"status": "ok"}`), started, watched, restarted and stopped by the voice host like TTS and STT,
on `127.0.0.1` only, on the first free port of **28900-28919**, or `VOICEMODE_NATIVE_PIPER_PORT`
first. That range avoids 8880-8882, 2022, 9000, FELIX's 18880-18899 and 12022-12041, and our TTS
and STT ranges. voice-mode gets `VOICEMODE_TTS_BASE_URLS` with Kokoro first, then Piper: each voice
goes to the first server that has it. A Piper that does not start is said once
(`Piper TTS did not start (see run\output\piper-<time>.log); speech uses Kokoro only.`) and the launch goes on with
Kokoro alone.

**Setup.** Setup downloads the four Piper files (pinned in `dependencies.json` with size and
SHA-256, `"feature": "piper"`), links them into `runtime\models\piper`, imports `piper`, and
synthesises "Kurzer Test." with each voice into a WAV in memory (nothing is played). A failure is
`piper_check_failed: Piper voice <id> (<model>): <error>` with the way out (set up without Piper).
`.complete.json` records `"piper": true|false`; only a runtime set up with Piper, with the setting
on, starts it, so an older runtime still starts without it. `status` prints a `Piper TTS:` line.

| Item | Bytes | How measured |
|---|---|---|
| `de_DE-thorsten-high.onnx` | 113,895,201 | downloaded and hashed 2026-11-29; SHA-256 equal to Hugging Face's `X-Linked-ETag` |
| `de_DE-thorsten-high.onnx.json` | 4,875 | downloaded and hashed |
| `de_DE-eva_k-x_low.onnx` | 20,628,813 | as thorsten-high |
| `de_DE-eva_k-x_low.onnx.json` | 4,158 | downloaded and hashed |
| **Models total** | **134,533,047** | sum of the four |
| `piper_tts-1.8.0-cp39-abi3-win_amd64.whl` | 34,119,688 | PyPI's listed size; installed size on Windows not measured |
| `pathvalidate-3.3.1-py3-none-any.whl` | 24,305 | PyPI's listed size |

The models come from `huggingface.co/rhasspy/piper-voices/resolve/v1.0.0`, the files
`piper-proxy.py` downloads on Linux. `piper-tts==1.8.0` and its one new dependency `pathvalidate`
are a voicemode-local addition to the lock, not in FELIX's; regenerating it added only those two
pins and changed no other.

**Turning it off.** `VOICEMODE_NATIVE_PIPER=false (or 0, no, off)` (the environment or `~/.voicemode/voicemode.env`;
any other value, or none, is on), then run setup again: no Piper model is downloaded, no Piper
service starts, and `VOICEMODE_TTS_BASE_URLS` is Kokoro's alone, as before. `install.ps1 -NoPiper`
in windows-native runs `setup --no-piper`, which writes that line to `voicemode.env` first (written,
not only passed, because every launch reads it too). The setting is part of the runtime digest, so
changing it makes the runtime out of date until setup runs. There is one lock for both: with Piper
off the piper-tts wheel is still installed (about 34 MB download), unused.

**Run on Windows** (2026-11-29, Hyper-V VM, Windows 10.0.26200, Python 3.12.10, no GPU, n=1 each,
by FELIX-voice, at 8b19c9f; 853303b differs only in a WSL-mode install.ps1 line and a Linux test):
`setup --no-questions` exit 0 in 209 s, with Kokoro and both Piper voices synthesised in memory
(thorsten 22,050 Hz, eva 16,000 Hz); `serve` started Piper on 127.0.0.1:28900 and `/health` answered
after 14 s, listing p_de_thorsten and p_de_eva; `VOICEMODE_TTS_BASE_URLS` was Kokoro's 28880, then
28900; a p_de_thorsten request returned a 88,652-byte WAV in 1.04 s; `status` printed
`Piper TTS: on (p_de_thorsten, p_de_eva)`. With `VOICEMODE_NATIVE_PIPER=false` setup (119 s) left only
28880 and 22022 and a Kokoro-only TTS list. `tests/test_voicemode_native_windows.py`: 11 passed,
4 skipped (no nvidia-smi; no whisper files in `VML_MODEL_SOURCE`). The install used 1.25 GB. Not yet:
heard by a person, or run through a real MCP client.

## Helpers that cannot start (added 2026-11-29)

**Cause.** When the voice host runs under a parent Windows job that forbids breakaway (seen on a
Windows VM under a Task Scheduler task, 2026-11-29, n=1), a helper (the push-to-talk listener, the
interrupt-by-voice trigger, or the pill window started by `pill on`) cannot be put in the
services' Job Object: `could not put process N in its Job Object ([WinError 5] Access is denied.);
it was killed before it ran` (`job_assign_failed`). It is killed on purpose, before its first
instruction, so it can never be left running as an orphan outside the job. That stays.

**What records it.** `start_helper` (and the native switch's pill start) writes
`<root>\run\helper-failures\<kind>.json` when a helper is left not running for a reason other
than "not wanted": code, a one-line reason, the time, the next step, the log. A later successful
start clears it, and so does stopping the helper (off is not failed). See
`vml_supervisor/failures.py`.

**What `status` shows.** One line per optional helper, always all three, in this order: `Pill:`,
`Push-to-talk:`, `Interrupt by voice:`. A helper whose setting is off is printed as `off.`, never as
failed, even if an old record exists. A wanted one is `running (process N).`, or
`not running: <reason>. Next step: <step>`, or, with no record, `not running; it starts with the
voice connector.` (no services running) or `not running; no reason was recorded (see
<root>\run\watch.log).` A corrupt record prints `not running; its failure record could not be
read (...)` and never stops `status`.

**What the chat hears.** The first turn of a voice session at which a wanted helper has a record
carries one line naming each such helper and its reason (`patches/voice_pill_state.py`,
`_helpers_note_once`, kept once per session like the barge notice). `runtime_environment` passes
the folder in `VOICEMODE_HELPER_FAILURES_DIR`, read from the real environment only.

**Next step for the job refusal.** Start Claude Code (or whichever app runs the voice connector),
or the voice host, from a normal desktop session, not under a scheduled task or a service whose
job forbids breakaway; then restart the voice connector.

Tested on Linux with a faked `spawn` only. Not yet run on Windows.

## How to recreate

```powershell
# any Python 3.10+ and uv on PATH; no admin rights
py -3.14 <repo>\scripts\windows\voicemode_native.py setup
py -3.14 <repo>\scripts\windows\voicemode_native.py status
# MCP command: <python> <repo>\scripts\windows\voicemode_native.py launch
```

Tests, from WSL. `tests/test_voicemode_native_windows.py` needs about 2.2 GB free in `%TEMP%`
(the 2026-11-29 VM run):

```bash
VML_MODEL_SOURCE='C:\path\to\<sha256>\<file> folder' VM_SRC=<pristine 9.2.0> \
  VOICEMODE_RELEASE_CHECK=1 tests/run_windows_transport_tests.sh -s
```

## Gotchas

- **WSL and native Windows keep separate voice queues, by design.** The conch is a file
  lock under each install's voice-mode home: `~/.voicemode` in WSL, the runtime's or the
  user's home on Windows. A WSL session and a native or FELIX chat cannot see each other,
  so they can speak at the same time, and each install shows its own pill. Seen on Robert's
  laptop on 2026-11-11 (n=1, reported by FELIX-voice): a WSL pill next to FELIX's pill.
  To avoid it, run voice from one side at a time. A shared queue across the WSL boundary
  is not built.

- **voice-mode runs in the runtime folder, not the client's.** Upstream loads every
  `.voicemode/voicemode.env` it finds walking up from its working folder. Started from a WSL
  checkout (`\\wsl.localhost\Ubuntu\home\...`), native voice-mode read the WSL setup's file on
  2026-11-06: streaming off and debug on, so TTS took the buffered path and audio was saved to
  `C:\Users\<you>\.voicemode\audio`. The launcher now passes `cwd=<runtime>` and hands the
  client's folder to the session label as `VOICEMODE_CLIENT_FOLDER`
  (`patch_native_client_folder.py`). Cost: per-project `voicemode.env` files are not read
  natively; `~\.voicemode\voicemode.env` and the environment still are.
- **Windows cannot delete an open file.** voice-mode deleted each TTS temp file inside the
  `with` that held it open: WinError 32 after playback, so every buffered turn failed and
  never listened. `patch_windows_tempfile.py` closed first until upstream did (#587, in 9.1.0);
  it was retired for 9.2.0.
- **A `voicemode.env` written outside UTF-8 mode crashed the voice server at import.**
  Upstream writes its default template and reads every config file in the locale encoding.
  The template has a multiplication sign ("~2× realtime"), which a process without UTF-8 mode
  writes as cp1252 byte 0xD7; our voice server runs with `PYTHONUTF8=1` and then died with
  UnicodeDecodeError before initialize (Windows VM, 2026-11-30, FELIX-voice, 3/3 runs with two
  sessions). The same code is in 8.12.0. `patch_env_file_encoding.py` writes the template as
  UTF-8 and reads a file that is not UTF-8 in the ANSI code page (else cp1252), naming it on
  stderr; the file itself is left as it is. Which process wrote the cp1252 copy, and where it
  lives, was not found on that run.
- **Check the default input before a spoken test.** On Robert's laptop the default input
  (Jabra Engage 75) recorded digital silence (rms 0.5 over 120 s, n=2) while other mics had
  signal; voice-mode then reports "No speech detected" after the full listen.

- **No ffmpeg natively.** voice-mode 8.12 refuses `converse` without ffmpeg. Native setup
  therefore applies `patches/manifest.windows.json` (`apply.py --native-windows`): our list
  plus FELIX's `patch_no_ffmpeg_gate.py` and `patch_no_ffmpeg_warning.py`, in FELIX's place right
  after `patch_simple_failover.py` (FELIX's `patch_load_scipy_early.py` was retired for 9.2.0:
  upstream VM-2254 imports scipy early itself). They are copied from
  aea841ffd and changed only to keep CRLF. WSL and Mac keep ffmpeg and `manifest.json`;
  `tests/test_native_manifest.py` checks that their output is byte-identical to d30ec68.
  The Windows test strips every ffmpeg/ffprobe folder from PATH.
- **The pill reads `voicemode.env` from the home folder, not the base dir.** The task brief
  said `VOICEMODE_BASE_DIR`; `voice_pill_state.setting`, which the launcher uses to decide
  whether to start the pill, reads `~\.voicemode\voicemode.env` whatever the base dir. The
  window follows the resolver, so the two cannot disagree.
- **Any spelling of one folder gives one pill name.** Both sides hash the full long path:
  `GetFullPath` (absolute, `/` as `\`, `.` and `..` resolved, trailing dots and spaces of the
  last part dropped), then 8.3 short names expanded through `GetLongPathNameW` for the longest
  prefix that exists. `GetFullPath` in PowerShell 5.1 expands only some short names, depending
  on what exists (measured 2026-11-06, 5 paths), so the script expands them itself, as
  `windows_full_path` does in Python. Then trailing slashes are dropped and the result is
  lowercased. Python's `str.lower()` and .NET's `ToLowerInvariant()` agree for the paths tested
  (ASCII, spaces, `ü`); they may differ for rare letters such as Turkish `İ`.
- **Each install downloads its own WebView2 DLLs** into `<root>\pill\webview2`, once: two
  files, 898,240 bytes (measured 2026-11-06 in the WSL pill's copy of version 1.0.4314.35). The
  spec gives 906,432 kept and 9,818,548 downloaded; not re-measured here.
- The root path must stay short: the espeak data path has a 160-byte limit, and Windows a
  260-character one. Setup checks both.
- The settings resolver reads `~/.voicemode/voicemode.env`, the user's own. The tests point
  HOME and USERPROFILE at a temp folder.

## Service output files and "runs on"

Each start of a speech program (TTS, STT, Piper) writes to its own new file,
`<root>\run\output\<kind>-<time>.log` (`vml_supervisor/output.py`). Only that program writes there.
The last 3 files per kind are kept. `state.json`'s `log` names the running program's file. Old
`run\stt.log`, `tts.log` and `piper.log` are no longer written; they are left in place and can be deleted.

`status` says where speech recognition and speech run: the graphics card, the processor, or unknown
(`vml_supervisor/devices.py`). Whisper: its own backend line in this start's file. Kokoro: the
provider in `/health`, which is set from the first answer, because the model loads before the server
listens. Anything else is unknown, never a guess. The setup GPU check uses the same reader.

When a whisper pin in `dependencies.json` changes, `tests/test_supervisor_devices.py` fails until the
real check is run again: on Windows with an NVIDIA card,
`pytest tests/test_voicemode_native_windows.py -k gpu_check` (it runs both builds, and the CUDA build
with `--no-gpu`). Then record the new hashes in `devices.WHISPER_LINES_CHECKED`.

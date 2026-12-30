#!/usr/bin/env python3
"""voicemode-local on native Windows: the MCP command, its speech services, and their runtime.

Provenance: the runtime, service and lease logic is copied from FELIX,
felix-framework plugins/voicemode/scripts/voice.py (and the active.json lookup of
scripts/launch.js) at commit aea841ffd, branch feat/voice-opt-in: setup with a
hash-locked uv sync, atomic runtime selection, the pinned whisper.cpp zip, model hard
links, connector_options, process_tree and kill_tree, leases and the watchdog,
port_free. Copied rather than imported, and changed for a personal install: its own
folder and ports, the user's home and settings, voicemode-local's patches/apply.py,
optional pill and push-to-talk services, and Job Objects (new here). Since Task 8 of the
shared-supervisor plan the lifecycle (leases, ports, starting, watching, stopping, Job
Objects, the Windows voice host) is vml_supervisor's, beside scripts/ in this checkout, and
the values are this install's profile, vml_profiles/claude.py. This file builds the profile,
decides the settings, words the package's Results, and keeps setup, the switches and the pill.

Commands
  setup   install a runtime into <root>\\runtime\\<digest>-<random>, select it in active.json
  launch  the MCP command: leased speech services, the pill and push-to-talk listener when
          enabled, then voice-mode on this process's stdin and stdout
  serve   the leased speech services only, until stdin closes (diagnosis and tests); with
          --stt-only the lease asks for STT alone: the dictation helper's own speech
          recognition, VOICEMODE_DICTATE_STT_COMMAND in its environment
  status  what is installed and running; starts nothing
  stop    stop this install's voice host, services and helpers
  watch   internal (POSIX): stops the services once no connector is left, then exits
  host    internal (Windows): `host <profile file>`, the voice host vml_supervisor starts
          outside every chat; it owns the services and helpers until no connector is left
  barge on|off|status, pill on|off|status, ptt on|off|status
          the native switch: writes VOICEMODE_VOICE_BARGE / VOICEMODE_PILL /
          VOICEMODE_PTT_ENABLED to voicemode.env and, while a connector runs, starts or stops
          the trigger, the pill window or the push-to-talk listener at once
  dictate on|off|status
          dictation on its own, whether or not voice runs. on: VOICEMODE_DICTATE=on, the sign-in
          entry voicemode-dictation.cmd in the Startup folder (VOICEMODE_STARTUP_DIR replaces it),
          VOICEMODE_DICTATE_VOICE_HOME once when WSL holds a ~/.voicemode, and the helper started
          now (dictate run, outside every job) unless one answers already. off: VOICEMODE_DICTATE=off,
          the entry removed (unless it names another root), the running helper stopped (only a
          process whose command line holds voice_mode.dictation; asked first, killed when it
          does not end). status: on/off, entry, helper, speech server, voice home
  dictate run [--root <root>]
          the dictation helper on its own (dictation standalone): the active runtime's
          pythonw.exe -m voice_mode.dictation --log <root>\\run\\dictation.log, until it ends; exits
          with its code. One that ends with another code than 0 is started again, at most 3 times
          in 10 minutes, each after a short pause, and not after dictate off. No voice host, no lease (its native speech server, `serve --stt-only`,
          leases for itself), no pill; settings only through the environment. Its helper's pid
          and runtime are in <root>\\run\\dictation-helpers\\<pid>.json while it runs
  info    internal: one JSON line for install.ps1 (root, runtime, a stable Python for the
          MCP entry); starts nothing

<root> is VOICEMODE_NATIVE_ROOT, else %LOCALAPPDATA%\\voicemode-local-native (not the
WSL pill's %LOCALAPPDATA%\\voicemode-local), never inside FELIX's folders, and inside the
user's profile or %LOCALAPPDATA% unless --allow-root-outside-profile is given: the
runtime runs code from it, and a folder elsewhere may be writable by other accounts.
uv's Python and cache live under it too. Settings come from the process environment first, then voicemode.env,
through patches/voice_pill_state.setting (the shared resolver).

Speech recognition is whisper.cpp from a pinned zip: the CUDA build when VOICEMODE_WHISPER_GPU
is on, or auto (the default) and vml_supervisor.gpu finds a usable GPU; else the CPU build. Setup checks
that the CUDA build really runs on the GPU and fails with whisper_gpu_failed otherwise: nothing
falls back to the CPU without saying so (docs/windows-native/README.md).

Speech services listen on 127.0.0.1 only, on the first free port of 28880-28899 (TTS),
22022-22041 (STT) and 28900-28919 (Piper), or a port set in VOICEMODE_NATIVE_TTS_PORT /
_STT_PORT / _PIPER_PORT. Never 8880, 8881, 8882, 2022 or 9000 (the WSL and Docker setup),
nor FELIX's 18880-18899 and 12022-12041.

Piper TTS (the German voices p_de_thorsten and p_de_eva, piper-proxy.py) is on unless
VOICEMODE_NATIVE_PIPER=false (setup --no-piper writes that to voicemode.env): then setup
downloads no Piper model, starts no Piper service and voice-mode gets Kokoro alone. The
piper-tts wheel is in the one lock either way. A runtime records whether it was set up with
Piper; only such a runtime, with the setting on, starts it. Kokoro is listed first in
VOICEMODE_TTS_BASE_URLS, Piper second; a Piper that does not start leaves Kokoro speaking.

Lifetime: a connector holds a lease while it runs. On Windows the services, the trigger and
the listener are children of one voice host per install, started through Windows' process
service so that it belongs to no chat's job; they live in one named Job Object the host holds,
and the host ends them all once no lease is left. It restarts a crashed TTS or STT service on
its own port, at most 3 times in 300 seconds, and every connector starts the host again when it
ended anyway. The trigger and the listener follow their modes: launch writes to run/modes.json
the ones its settings turn on (never off: connectors are a union), a switch writes its own, and the host's next look applies
them. Elsewhere (the tests) the connector starts them, with a watchdog. voice-mode lives in its
connector's own Job Object, so it dies with the connector; the pill window too is started by
voice-mode (or a switch), never by launch. Never os.kill(pid, 0): on Windows that ends the
process instead of checking it.

Reading other processes needs psutil, which only the runtime has: main() runs itself
again with the runtime's Python when the Python it started under lacks it.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import json
import ntpath
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import zipfile
from urllib.error import URLError
from urllib.request import urlopen

WINDOWS = sys.platform == "win32"
SCRIPT = Path(__file__).resolve()
HERE = SCRIPT.parent
REPO = HERE.parents[1]
DEPENDENCIES = HERE / "dependencies.json"
PATCHES = REPO / "patches"
TTS_SERVER = REPO / "kokoro-onnx-server.py"
PIPER_SERVER = REPO / "piper-proxy.py"
PIPER_VOICES = REPO / "voices" / "piper-voices.json"

# The lifecycle lives in vml_supervisor and the values in vml_profiles/claude.py, both in this
# checkout beside scripts/: the checkout's root goes on the import path (Task 8 ruling).
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from vml_profiles import claude as profile_values  # noqa: E402
from vml_supervisor import devices as sv_devices  # noqa: E402
from vml_supervisor import failures as sv_failures  # noqa: E402
from vml_supervisor import gpu as sv_gpu  # noqa: E402
from vml_supervisor import helpers as sv_helpers  # noqa: E402
from vml_supervisor import host as sv_host  # noqa: E402
from vml_supervisor import procs, winjob  # noqa: E402
from vml_supervisor import services as sv_services  # noqa: E402
from vml_supervisor import state as sv_state  # noqa: E402
from vml_supervisor.profile import BASE_RESERVED_PORTS  # noqa: E402
from vml_supervisor.state import atomic_json, exclusive  # noqa: E402,F401  (setup's lock and records)

LOOPBACK = "127.0.0.1"
LOCAL_HOSTS = "127.0.0.1,localhost,::1"
PROXY_VARIABLES = ("http_proxy", "https_proxy", "all_proxy", "ftp_proxy")
PORT_SETTINGS = {"tts": "VOICEMODE_NATIVE_TTS_PORT", "stt": "VOICEMODE_NATIVE_STT_PORT",
                 "piper": "VOICEMODE_NATIVE_PIPER_PORT"}
SPEECH = ("tts", "stt")
OPTIONAL = ("pill", "ptt", "barge", "dictation")
OPTIONAL_SETTINGS = {"pill": "VOICEMODE_PILL", "ptt": "VOICEMODE_PTT_ENABLED",
                     "barge": "VOICEMODE_VOICE_BARGE", "dictation": "VOICEMODE_DICTATE"}
SILERO = "models/silero/silero_vad.onnx"
# The native switch: the setting each command writes, and the word for its process.
SWITCHES = {"barge": "VOICEMODE_VOICE_BARGE", "pill": "VOICEMODE_PILL", "ptt": "VOICEMODE_PTT_ENABLED",
            "dictation": "VOICEMODE_DICTATE"}
SWITCH_NOUNS = {"barge": "trigger", "pill": "window", "ptt": "listener", "dictation": "helper"}
SWITCH_TITLES = {"barge": "Interrupt by voice", "pill": "The voice pill", "ptt": "Push-to-talk",
                 "dictation": "Dictation"}
# The command a switch is typed as, where it is not the kind: `dictate on` switches dictation.
SWITCH_COMMANDS = {"barge": "barge", "pill": "pill", "ptt": "ptt", "dictate": "dictation"}
# Which switch settings the launcher's own environment held: voice-mode copies voicemode.env
# into its environment at start, so under a connector only these are real overrides.
ENV_SETTINGS = "VOICEMODE_NATIVE_ENV_SETTINGS"
BARGE_COMMAND_SETTING = "VOICEMODE_BARGE_CONTROL_COMMAND"
# The dictation helper's native speech recognition (patches/dictation.py NativeSpeech): `serve
# --stt-only`, a lease holder for STT alone. `serve` right after the script, so the lease marker
# `voicemode_native.py serve` matches in every host.
DICTATE_STT_COMMAND_SETTING = "VOICEMODE_DICTATE_STT_COMMAND"
HELPER_FAILURES_SETTING = "VOICEMODE_HELPER_FAILURES_DIR"
DICTATION_LOG = "dictation.log"   # in <root>\run: the standalone helper's own log (dictate run)
DICTATION_RECORDS = "dictation-helpers"   # in <root>\run: <pid>.json per helper dictate run started
DICTATION_MARKER = "voice_mode.dictation"  # a helper's command line holds this (procs.owned)
DICTATION_RESTARTS = 3            # dictate run starts a helper that died again this often ...
DICTATION_RESTART_WINDOW = 600    # ... in this many seconds
DICTATION_RESTART_PAUSE = 3       # seconds before each such start; dictate off ends the pause
DICTATION_STOP_WAIT = 5           # seconds a helper that said it stops gets, before it is killed
DICTATION_ENTRY = "voicemode-dictation.cmd"   # the sign-in entry, in the Startup folder
STARTUP_DIR_SETTING = "VOICEMODE_STARTUP_DIR"  # environment only: another Startup folder (tests)
VOICE_HOME_SETTING = "VOICEMODE_DICTATE_VOICE_HOME"
WSL_TIMEOUT = 10   # seconds `wsl.exe ... wslpath` may take at dictate on (never at a press)
# status: one line per optional helper, in this order, each running, off, or not running and why.
STATUS_TITLES = {"pill": "Pill", "ptt": "Push-to-talk", "barge": "Interrupt by voice",
                 "dictation": "Dictation"}
STOP_WAIT = 5  # seconds a pill window gets to close on its stop event

LAYOUT = 1
RUNTIMES = "runtime"
REQUIRED_FILES = (
    ".venv/Scripts/python.exe" if WINDOWS else ".venv/bin/python",
    ".venv/Scripts/voice-mode.exe" if WINDOWS else ".venv/bin/voice-mode",
    "services/kokoro-onnx-server.py",
    "dependencies.json",
    *(("services/whisper/whisper-server.exe",) if WINDOWS else ()),
)
ALLOW_OUTSIDE = False  # --allow-root-outside-profile
# Kokoro synthesises one short text into a buffer; nothing is played (FELIX's setup check).
SYNTH_CHECK = (
    "import sys\n"
    "from kokoro_onnx import Kokoro\n"
    "samples, rate = Kokoro(sys.argv[1], sys.argv[2]).create('Voice setup check.', voice=sys.argv[3], "
    "lang='en-us')\n"
    "if len(samples) == 0 or rate <= 0:\n"
    "    sys.exit('Kokoro produced no audio')\n"
    "print(f'Kokoro synthesised {len(samples)} samples at {rate} Hz into memory; no sound was output')\n"
)
# Piper synthesises one short German text per installed voice into a WAV in memory; nothing is
# played. A failing voice is named with its error (closing a WAV whose header was never set
# raises its own error, which must not hide the synthesis error: piper-proxy.py does the same).
PIPER_SYNTH_CHECK = (
    "import io, sys, wave\n"
    "from piper import PiperVoice\n"
    "failed = []\n"
    "for voice, model in zip(sys.argv[1::2], sys.argv[2::2]):\n"
    "    try:\n"
    "        buffer = io.BytesIO()\n"
    "        output = wave.open(buffer, 'wb')\n"
    "        try:\n"
    "            PiperVoice.load(model).synthesize_wav('Kurzer Test.', output)\n"
    "        finally:\n"
    "            try:\n"
    "                output.close()\n"
    "            except Exception:\n"
    "                pass\n"
    "        with wave.open(io.BytesIO(buffer.getvalue()), 'rb') as audio:\n"
    "            frames, rate = audio.getnframes(), audio.getframerate()\n"
    "        if frames == 0 or rate <= 0:\n"
    "            raise RuntimeError('Piper produced no audio')\n"
    "        print(f'Piper {voice} synthesised {frames} samples at {rate} Hz into memory; no sound was output')\n"
    "    except Exception as error:\n"
    "        failed.append(f'Piper voice {voice} ({model}): {type(error).__name__}: {error}')\n"
    "if failed:\n"
    "    sys.exit('; '.join(failed))\n"
)
PIPER_SETTING = "VOICEMODE_NATIVE_PIPER"
OFF_WORDS = ("false", "0", "no", "off")   # Piper is on by default; any of these turns it off
PIPER_FEATURE = "piper"   # a model's "feature" in dependencies.json: downloaded only with Piper on
PIPER_OFF_STEP = (f"Set {PIPER_SETTING}=false (in the environment or ~/.voicemode/voicemode.env) and run "
                  "setup again to install without Piper, then restart the voice connector.")
STOP_TIMEOUT = 5
MAX_ESPEAK_PATH = 160
# Windows' 260-character path limit; FELIX measured its longest runtime file at 125
# characters below the runtime folder (same lock, 2026-11-04).
MAX_WINDOWS_PATH = 259
LONGEST_RUNTIME_FILE = 125
DEFAULT_VOICE = "af_sky"
PACKAGE_INDEX = "https://pypi.org/simple/"
EXIT_OFF_NETWORK = 69
STOP_SIGNALS = {getattr(signal, name) for name in ("SIGTERM", "SIGINT", "SIGHUP") if hasattr(signal, name)}


class OffNetwork(RuntimeError):
    """A server that setup downloads from could not be reached."""


class VoiceError(RuntimeError):
    """A failure with the plain next step to take."""

    def __init__(self, message, next_step=None):
        super().__init__(message)
        self.next_step = next_step


def setup_step():
    return f'Run: "{sys.executable}" "{SCRIPT}" setup -- then restart the voice connector.'


# -- settings ----------------------------------------------------------------

_resolver = None


def resolver():
    """patches/voice_pill_state.py, the shared resolver (environment, then voicemode.env)."""
    global _resolver
    if _resolver is None:
        spec = importlib.util.spec_from_file_location("vml_voice_pill_state", PATCHES / "voice_pill_state.py")
        _resolver = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_resolver)
    return _resolver


def setting(name, default=None):
    value = resolver().setting(name, default)
    return default if value in (None, "") else value


def truthy(value):
    """A setting is on when it says true, as voice_pill_state.barge_state reads it: spaces and
    quotes around it dropped, any case."""
    return (value or "").strip().strip("\"'").strip().lower() == "true"


def is_auto(value):
    """VOICEMODE_VOICE_BARGE=auto: the trigger runs and listens only on headphones."""
    return (value or "").strip().strip("\"'").strip().lower() == "auto"


def is_on(kind, value):
    """The kind's setting turns it on: true (barge also auto); dictation's VOICEMODE_DICTATE
    says on (spec: on|off), true taken as on too."""
    if kind == "dictation":
        return profile_values.mode_of(kind, value) == "on"
    return truthy(value) or (kind == "barge" and is_auto(value))


def dictation_on():
    """VOICEMODE_DICTATE from voicemode.env only (voice_pill_state.dictation_switched_on, the one
    reader; ruling of the Task 8 review): the environment is ignored for dictation."""
    return resolver().dictation_switched_on()


def kind_on(kind):
    """The kind's setting is on: dictation by voicemode.env only, the others as is_on reads them."""
    return dictation_on() if kind == "dictation" else is_on(kind, setting(OPTIONAL_SETTINGS[kind], ""))


def optional_services():
    """The pill, the push-to-talk listener, the voice barge-in trigger and the dictation helper,
    each only when its setting is on (kind_on). The listener runs in native mode
    (optional_command): its sender writes to this install's control pipe, never to the WSL relay."""
    return [kind for kind in OPTIONAL if kind_on(kind)]


def piper_enabled():
    """VOICEMODE_NATIVE_PIPER: on unless it says false, 0, no or off (spaces and
    quotes dropped, any case), like the Mac's PIPER_ENABLED=true default."""
    return (setting(PIPER_SETTING, "") or "").strip().strip("\"'").strip().lower() not in OFF_WORDS


def piper_installed(runtime):
    """Whether the runtime was set up with Piper (.complete.json); False for one set up before."""
    complete = read_json(Path(runtime) / ".complete.json")
    return isinstance(complete, dict) and complete.get("piper") is True


def piper_active(runtime):
    """Piper runs for this runtime: the setting is on and the runtime has it."""
    return piper_enabled() and piper_installed(runtime)


def models_for(data, piper):
    """dependencies.json's models this install needs: Piper's only with piper."""
    return [item for item in data["models"] if piper or item.get("feature") != PIPER_FEATURE]


def piper_voices(data):
    """voices/piper-voices.json reduced to the voices whose model dependencies.json pins: the
    runtime's voices file, so piper-proxy.py never offers (or downloads unchecked) another."""
    config = json.loads(PIPER_VOICES.read_text(encoding="utf-8"))
    pinned = {Path(item["path"]).name for item in data["models"] if item.get("feature") == PIPER_FEATURE}
    voices = [voice for voice in config["voices"] if f"{voice['piper_model']}.onnx" in pinned]
    ids = [voice["id"] for voice in voices]
    default = config.get("default_voice") if config.get("default_voice") in ids else (ids[0] if ids else "")
    return {"voices": voices, "default_voice": default, "models_dir": "models/piper"}


def felix_roots():
    felix = Path(os.environ.get("FELIX_HOME") or Path.home() / ".felix")
    roots = {felix, Path.home() / ".felix"}
    if os.environ.get("FELIX_VOICE_ROOT"):
        roots.add(Path(os.environ["FELIX_VOICE_ROOT"]))
    return {Path(os.path.expanduser(str(r))).resolve() for r in roots}


def profile_folders():
    """The folders only this user should be able to write: the profile, and LOCALAPPDATA."""
    folders = [Path.home()]
    for name in ("USERPROFILE", "LOCALAPPDATA"):
        if os.environ.get(name):
            folders.append(Path(os.environ[name]))
    return [f.resolve() for f in folders]


def _inside(path, folder):
    child, parent = os.path.normcase(str(path)), os.path.normcase(str(folder)).rstrip("\\/")
    return child == parent or child.startswith(parent + os.sep)


def native_root(allow_outside=None):
    allow_outside = ALLOW_OUTSIDE if allow_outside is None else allow_outside
    raw = setting("VOICEMODE_NATIVE_ROOT")
    if raw:
        root = Path(os.path.expanduser(os.path.expandvars(raw)))
    else:
        root = default_root()
    root = root.resolve()
    for felix in felix_roots():
        if root == felix or felix in root.parents:
            raise VoiceError(f"{root} is inside FELIX's folder {felix}; voicemode-local never writes there.",
                             "Set VOICEMODE_NATIVE_ROOT to a folder of its own.")
    for folder in profile_folders():
        if _inside(folder, root):
            raise VoiceError(f"VOICEMODE_NATIVE_ROOT={root} is your profile or LOCALAPPDATA, or holds "
                             f"your {folder}; the install folder must be a folder of its own.",
                             "Choose a folder inside your profile, such as the default.")
    if not allow_outside and not any(_inside(root, folder) for folder in profile_folders()):
        raise VoiceError(f"VOICEMODE_NATIVE_ROOT={root} is outside your profile and LOCALAPPDATA "
                         f"({', '.join(map(str, profile_folders()))}). The runtime runs code from that "
                         "folder, and other accounts may be able to write there.",
                         "Choose a folder inside your profile, or pass --allow-root-outside-profile.")
    return root


# -- small helpers (FELIX's) ---------------------------------------------------

def venv_program(runtime, name):
    return runtime / (f".venv/Scripts/{name}.exe" if WINDOWS else f".venv/bin/{name}")


def site_packages(venv, data):
    return venv / ("Lib/site-packages" if WINDOWS else f"lib/python{data['python']}/site-packages")


def whisper_program(runtime):
    return runtime / "services/whisper/whisper-server.exe"


def on_path(name):
    """A program's full path from PATH's own folders. On Windows, shutil.which and CreateProcess
    also look in the current folder, which may hold anything."""
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        for candidate in ((f"{name}.exe",) if WINDOWS else (name,)):
            full = Path(folder.strip('"')) / candidate
            if folder and full.is_file() and os.access(full, os.X_OK):
                return str(full)
    return None


def url(port):
    return f"http://{LOOPBACK}:{port}/v1"


# -- speech recognition on an NVIDIA GPU (the pinned whisper.cpp CUDA build) -----------------
# VOICEMODE_WHISPER_GPU = auto (the default: CUDA when vml_supervisor.gpu says a GPU is usable) | on | off.
# Setup installs one build, the CUDA zip or the CPU zip, never both, and records which and why.
# The build is part of the runtime digest, so changing the choice makes setup build a new runtime.

WHISPER_GPU_SETTING = "VOICEMODE_WHISPER_GPU"
WHISPER_SPECS = {"cpu": "whisper", "cuda": "whisper_cuda"}   # the build's entry in dependencies.json
WHISPER_BUILD_NAMES = {"cpu": "CPU", "cuda": "CUDA"}
WHISPER_CHECK_TIMEOUT = 60     # the CUDA server answered /health 1.6 s after its start (n=1)
WHISPER_GPU_OFF_STEP = ("Set VOICEMODE_WHISPER_GPU=off (in the environment or ~/.voicemode/voicemode.env) "
                        "and run setup again, then restart the voice connector.")


def gpu_status():
    """vml_supervisor.gpu's one JSON shape: {available, reason (its code), detail, gpu, driver}.
    The one GPU check, shared with FELIX: nvidia-smi on PATH, a GPU listed, driver >= 527.41 (Windows)
    for the CUDA 12.4 build; read-only, 5 s at most, no window."""
    return sv_gpu.summary(sv_gpu.probe())


GPU_QUESTION = "Use the NVIDIA GPU for speech recognition? (about 2 GB more) [Y/n] "


def _ask_on_console(prompt):
    """The question on stderr and the answer from stdin: install.ps1 pipes setup's stdout
    through Out-Host, where a prompt without a line end would not show."""
    sys.stderr.write(prompt)
    sys.stderr.flush()
    line = sys.stdin.readline()
    if not line:
        raise EOFError
    return line


def offer_gpu(ask=None, interactive=None):
    """Setup asks whether to use a usable NVIDIA GPU (Robert 2026-11-17: "offer GPU if NVIDIA
    is available - the user can decide"), default yes, and writes the answer as
    VOICEMODE_WHISPER_GPU=on|off to voicemode.env, where the launch reads it too. Asked only
    when interactive (default: a console on stdin), the GPU check says available, and the
    setting is unset or auto in voicemode.env. A value in the environment is a decision (it
    wins over the file); no answer keeps auto."""
    if interactive is None:
        interactive = bool(getattr(sys.stdin, "isatty", lambda: False)())
    if not interactive or os.environ.get(WHISPER_GPU_SETTING) not in (None, ""):
        return
    current = str(setting(WHISPER_GPU_SETTING, "auto")).strip().strip("\"'").strip().lower()
    if current != "auto":
        return
    found = gpu_status()
    if not found["available"]:
        return
    ask = ask or _ask_on_console
    print(f"NVIDIA GPU found: {found['gpu']} (driver {found['driver']}).", file=sys.stderr, flush=True)
    while True:
        try:
            answer = ask(GPU_QUESTION).strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("", file=sys.stderr)
            return
        if answer in ("", "y", "yes", "n", "no"):
            break
    value = "off" if answer.startswith("n") else "on"
    path = resolver().env_file()
    write_setting(path, WHISPER_GPU_SETTING, value)
    print(f"{WHISPER_GPU_SETTING}={value} in {path}.", file=sys.stderr, flush=True)


def whisper_choice():
    """{"build": "cuda" | "cpu", "setting": auto | on | off, "reason": why}: which whisper.cpp
    build setup installs. on and off decide without asking nvidia-smi; any other value is an
    error, never a guess."""
    raw = setting(WHISPER_GPU_SETTING, "auto")
    value = str(raw).strip().strip("\"'").strip().lower()
    if value not in ("auto", "on", "off"):
        raise VoiceError(f"{WHISPER_GPU_SETTING}={raw!r} is not a choice.",
                         f"Set {WHISPER_GPU_SETTING} to auto, on or off, then run setup again.")
    if value in ("on", "off"):
        return {"build": "cuda" if value == "on" else "cpu", "setting": value,
                "reason": f"{WHISPER_GPU_SETTING}={value}"}
    found = gpu_status()
    if found["available"]:
        return {"build": "cuda", "setting": value,
                "reason": f"NVIDIA GPU found: {found['gpu']}, driver {found['driver']}; {WHISPER_GPU_SETTING}=auto"}
    return {"build": "cpu", "setting": value,
            "reason": f"no usable NVIDIA GPU ({found['reason']}: {found['detail']}); {WHISPER_GPU_SETTING}=auto"}


def whisper_record(runtime):
    """The build a runtime was set up with (.complete.json), or None for one set up before it was recorded."""
    complete = read_json(Path(runtime) / ".complete.json")
    record = complete.get("whisper") if isinstance(complete, dict) else None
    return record if isinstance(record, dict) and record.get("build") in WHISPER_SPECS else None


def whisper_summary(record):
    """One line for people: which build, and why."""
    if record is None:
        return "Speech recognition: whisper.cpp CPU build (set up before the GPU choice was recorded)."
    line = f"Speech recognition: whisper.cpp {WHISPER_BUILD_NAMES[record['build']]} build ({record.get('reason')})."
    if record.get("gpu_check"):
        line += f" Setup checked it on the GPU: {record['gpu_check']}"
    return line


def whisper_check_command(runtime, port):
    """The installed whisper-server with the runtime's model on loopback, as the service runs it,
    GPU on (whisper.cpp's default; only -ng/--no-gpu turns it off)."""
    return [str(whisper_program(runtime)), "--host", LOOPBACK, "--port", str(port),
            "-m", str(Path(runtime) / "models/whisper/ggml-base.bin"), "-l", "auto"]


def _free_loopback_port():
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind((LOOPBACK, 0))
        return probe.getsockname()[1]


def _tail(text, lines=3):
    found = [line.strip() for line in text.splitlines() if line.strip()]
    return "; ".join(found[-lines:]) or "it wrote nothing"


def check_whisper_gpu(runtime):
    """Setup's check of the CUDA build: start whisper-server once on a free loopback port until
    /health answers (it loads the model first), then stop it. whisper.cpp loads its CUDA backend
    from a DLL and quietly runs on the CPU when that fails, so the check reads the server's own
    line. Returns that line; anything else raises whisper_gpu_failed with the next step. Nothing is
    transcribed, played or recorded."""
    fd, name = tempfile.mkstemp(prefix="vml-whisper-gpu-check-", suffix=".log")
    log = Path(name)
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if WINDOWS else {}
    try:
        port = _free_loopback_port()
        with os.fdopen(fd, "wb") as output:
            process = subprocess.Popen(whisper_check_command(runtime, port), stdin=subprocess.DEVNULL,
                                       stdout=output, stderr=subprocess.STDOUT, cwd=str(runtime), **options)
        try:
            deadline = time.monotonic() + WHISPER_CHECK_TIMEOUT
            while not sv_services.check_service("whisper", port, "/health"):
                if process.poll() is not None:
                    raise VoiceError(f"whisper_gpu_failed: whisper-server exited with {process.returncode} "
                                     f"while loading its model ({_tail(log.read_text(errors='replace'))})",
                                     WHISPER_GPU_OFF_STEP)
                if time.monotonic() >= deadline:
                    raise VoiceError(f"whisper_gpu_failed: whisper-server did not answer /health in "
                                     f"{WHISPER_CHECK_TIMEOUT} s ({_tail(log.read_text(errors='replace'))})",
                                     WHISPER_GPU_OFF_STEP)
                time.sleep(0.1)
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
        text = log.read_text(errors="replace")
        found = sv_devices.whisper_device(log)
    finally:
        log.unlink(missing_ok=True)
    if found.device == "unknown":
        raise VoiceError(f"whisper_gpu_failed: whisper-server did not say what it runs on ({found.detail}; "
                         f"{_tail(text)})", WHISPER_GPU_OFF_STEP)
    if found.device != "card" or not found.name.startswith("CUDA"):
        said = [line.strip() for line in text.splitlines()
                if "whisper_backend_init_gpu" in line or "ggml_cuda_init" in line]
        raise VoiceError("whisper_gpu_failed: whisper-server loaded the model on the CPU, not the GPU ("
                         + ("; ".join(said[-2:]) or _tail(text)) + ")", WHISPER_GPU_OFF_STEP)
    return found.detail


def runtime_inputs(piper=None):
    """Every file whose bytes go into a runtime; a change to any of them means a new runtime.
    Piper's server and voices only with Piper (piper, else piper_enabled())."""
    piper = piper_enabled() if piper is None else piper
    patches = json.loads((PATCHES / "manifest.windows.json").read_text(encoding="utf-8"))
    steps = [PATCHES / (step.get("patch") or step.get("copy")) for step in patches["steps"]]
    return [DEPENDENCIES, HERE / "requirements.lock", TTS_SERVER,
            *((PIPER_SERVER, PIPER_VOICES) if piper else ()),
            PATCHES / "apply.py", PATCHES / "manifest.windows.json", *steps]


def manifest(choice=None, piper=None):
    """The dependencies and a digest of every runtime input, of the whisper build (the choice,
    else whisper_choice()) and of whether Piper is in it (piper, else piper_enabled()): a
    runtime with the other build, or the other Piper choice, is not current."""
    data = json.loads(DEPENDENCIES.read_text(encoding="utf-8"))
    choice = whisper_choice() if choice is None else choice
    piper = piper_enabled() if piper is None else piper
    value = hashlib.sha256()
    for path in runtime_inputs(piper):
        value.update(path.relative_to(REPO).as_posix().encode() + b"\0" + path.read_bytes() + b"\0")
    value.update(b"whisper-build\0" + choice["build"].encode() + b"\0")
    if piper:   # absent when off; with it on every runtime digest changes (a new lock did anyway)
        value.update(b"piper\0on\0")
    return data, value.hexdigest()


def run(args, **kwargs):
    print("+ " + " ".join(map(str, args)), file=sys.stderr, flush=True)
    if WINDOWS:
        kwargs.setdefault("creationflags", subprocess.CREATE_NO_WINDOW)
    return subprocess.run(list(map(str, args)), check=True, stdout=sys.stderr, **kwargs)


def digest(path):
    value = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def download(item, target):
    """Fetch a pinned file, checking size and SHA-256; a file already there that matches is kept."""
    if target.is_file() and target.stat().st_size == item["size"] and digest(target) == item["sha256"]:
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".download-", dir=target.parent)
    temporary = Path(name)
    try:
        print(f"Downloading {item['path']} ({item['size']:,} bytes)", file=sys.stderr, flush=True)
        try:
            with os.fdopen(fd, "wb") as output, urlopen(item["url"], timeout=60) as source:
                size = 0
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    size += len(chunk)
                    if size > item["size"]:
                        raise RuntimeError(f"Download exceeds its expected size: {item['path']}")
                    output.write(chunk)
        except (URLError, TimeoutError, ConnectionError) as error:
            raise OffNetwork(f"Could not download {item['url']}: {error}") from error
        if temporary.stat().st_size != item["size"] or digest(temporary) != item["sha256"]:
            raise RuntimeError(f"Download failed verification: {item['path']}; previous file kept")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def package_index_reachable():
    try:
        with urlopen(PACKAGE_INDEX, timeout=15):
            return True
    except (URLError, TimeoutError, ConnectionError):
        return False


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".record-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(data)
        for attempt in range(20):  # a reader's open handle blocks a replace on Windows
            try:
                temporary.replace(path)
                break
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(0.05)
    finally:
        temporary.unlink(missing_ok=True)


def settings_lock(path):
    """voicemode.env.lock beside the file: two switches never lose each other's change."""
    path = Path(path)
    return exclusive(path.with_name(path.name + ".lock"))


def write_setting(path, name, value):
    """Set name=value in a voicemode.env: every assignment of name is rewritten in place
    (``export`` and indentation kept), else one line is appended. Other lines, comments, a
    BOM and the file's line endings stay; a new file gets CRLF on Windows. Atomic replace,
    under settings_lock."""
    with settings_lock(path):
        _write_setting(Path(path), name, value)


def _write_setting(path, name, value):
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raw = b""
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw[3 if bom else 0:].decode("utf-8", errors="surrogateescape")
    newline = "\r\n" if "\r\n" in text else "\n" if "\n" in text else "\r\n" if WINDOWS else "\n"
    out, found = [], False
    for line in re.findall(r"[^\r\n]*(?:\r\n|\n|\r)|[^\r\n]+$", text):
        body = line.rstrip("\r\n")
        stripped = body.strip()
        key = stripped.split("=", 1)[0].strip() if "=" in stripped and not stripped.startswith("#") else ""
        export = key.startswith("export ")
        if export:
            key = key[len("export "):].strip()
        if key == name:
            indent = body[:len(body) - len(body.lstrip())]
            out.append(f"{indent}{'export ' if export else ''}{name}={value}{line[len(body):]}")
            found = True
        else:
            out.append(line)
    if not found:
        if out and not out[-1].endswith(("\n", "\r")):
            out[-1] += newline
        out.append(f"{name}={value}{newline}")
    atomic_write(path, (b"\xef\xbb\xbf" if bom else b"") + "".join(out).encode("utf-8", errors="surrogateescape"))


def read_json(path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return default


def runtime_environment(runtime, ports=None):
    """The user's environment, minus proxies, pointed at this install's own services, with
    the native switch as the barge control command (the voice_barge tool and the pill's
    toggle run it). Kokoro's URL first, then Piper's when ports has one."""
    ports = ports or {"tts": profile_values.TTS_PORTS[0], "stt": profile_values.STT_PORTS[0]}
    env = _clean_environment()
    env.update(
        VOICEMODE_TTS_BASE_URLS=",".join([url(ports["tts"]), *([url(ports["piper"])] if ports.get("piper") else [])]),
        VOICEMODE_STT_BASE_URLS=url(ports["stt"]),
        # whisper-server runs without --convert, which needs ffmpeg: it takes WAV.
        VOICEMODE_STT_AUDIO_FORMAT="wav",
        VOICEMODE_VOICES=setting("VOICEMODE_VOICES", DEFAULT_VOICE),
        # Set and empty, so no voicemode.env can forward the connector to a remote server.
        VOICEMODE_MCP_URL="",
        FASTMCP_CHECK_FOR_UPDATES="off",
    )
    _runtime_python_first(env, runtime)
    python = str(venv_program(runtime, "python"))  # has psutil: no restart needed
    flag = ["--allow-root-outside-profile"] if ALLOW_OUTSIDE else []
    env[BARGE_COMMAND_SETTING] = json.dumps([python, str(SCRIPT), *flag, "barge"])
    env["VOICEMODE_BARGE_PYTHON"] = python
    env[DICTATE_STT_COMMAND_SETTING] = dictate_stt_command(runtime)
    env["VOICEMODE_NATIVE_ROOT"] = str(Path(runtime).parent.parent)
    # Where vml_supervisor.failures keeps why a helper is not running: voice-mode's first turn
    # of a session names them (patches/voice_pill_state.py, _helpers_note_once).
    env[HELPER_FAILURES_SETTING] = str(sv_failures.failures_dir(Path(runtime).parent.parent / "run"))
    if ENV_SETTINGS not in env:
        env[ENV_SETTINGS] = ",".join(name for name in SWITCHES.values() if name in os.environ)
    return env


def _clean_environment():
    """The user's environment without proxies and without the Python variables that would load
    other code, loopback never proxied, UTF-8 and no user site."""
    env = {key: value for key, value in os.environ.items()
           if key.lower() not in PROXY_VARIABLES and key.lower() != "no_proxy"
           and key not in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PYTHONUSERBASE")}
    env.update(PYTHONUTF8="1", PYTHONNOUSERSITE="1", NO_PROXY=LOCAL_HOSTS, no_proxy=LOCAL_HOSTS)
    return env


def _runtime_python_first(env, runtime):
    env["PATH"] = os.pathsep.join([str(venv_program(runtime, "python").parent), env.get("PATH", "")])


def dictate_stt_command(runtime):
    """VOICEMODE_DICTATE_STT_COMMAND: `serve --stt-only` under the runtime's Python (psutil), as
    one JSON list; `serve` right after the script, so the lease marker matches."""
    flag = ["--allow-root-outside-profile"] if ALLOW_OUTSIDE else []
    return json.dumps([str(venv_program(runtime, "python")), str(SCRIPT), "serve", "--stt-only", *flag])


def helper_python(runtime):
    """The dictation helper's Python: the runtime's pythonw.exe on Windows (no console window),
    its python elsewhere."""
    return venv_program(runtime, "pythonw" if WINDOWS else "python")


def dictation_command(root, runtime):
    """The standalone dictation helper's command line: no setting values and no words, only its
    log file (<root>\\run\\dictation.log). Settings reach it through dictation_environment."""
    return [str(helper_python(runtime)), "-m", "voice_mode.dictation",
            "--log", str(Path(root) / "run" / DICTATION_LOG)]


def dictation_environment(runtime):
    """What the standalone helper gets: the user's environment, cleaned (_clean_environment), with
    the runtime's Python first on PATH, its native speech server's command and the install root.
    Its speech-server order is its own (VOICEMODE_DICTATE_STT_URLS, then VOICEMODE_STT_BASE_URLS
    from the settings): no speech URL is set here."""
    env = _clean_environment()
    _runtime_python_first(env, runtime)
    env[DICTATE_STT_COMMAND_SETTING] = dictate_stt_command(runtime)
    env["VOICEMODE_NATIVE_ROOT"] = str(Path(runtime).parent.parent)
    return env


def _dictate_say(root, line):
    """A line of dictate run: on stderr and in <root>\\run\\dictation.log (pythonw has no
    stderr). The run folder is made if the root exists; a log that cannot be written is skipped."""
    print(line, file=sys.stderr, flush=True)
    if not Path(root).is_dir():
        return
    with contextlib.suppress(OSError):
        (Path(root) / "run").mkdir(exist_ok=True)
        with (Path(root) / "run" / DICTATION_LOG).open("a", encoding="utf-8") as log:
            log.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}\n")


def _restart_pause(sleep):
    """DICTATION_RESTART_PAUSE before a helper that died is started again. False as soon as
    voicemode.env says dictation is off (looked at every 0.25 s)."""
    left = DICTATION_RESTART_PAUSE
    while left > 0:
        if not dictation_on():
            return False
        sleep(min(0.25, left))
        left -= 0.25
    return dictation_on()


def dictate_run(root, clock=time.monotonic, sleep=time.sleep):
    """`dictate run`: the active runtime's dictation helper (_dictate_once) until it ends for good;
    its exit code. A helper that died (any exit code but 0) is started again, at most
    DICTATION_RESTARTS times in DICTATION_RESTART_WINDOW seconds, each time after a pause
    (_restart_pause), and never while VOICEMODE_DICTATE is off: `dictate off` writes that before it
    stops the helper, and a helper that stops when asked exits 0. Each end and restart is a line in
    the log (final review A-I4: helpers ended with no trace; the cause is open)."""
    restarts = []
    while True:
        code, died = _dictate_once(root)
        if not died or not dictation_on():
            return code
        now = clock()
        restarts = [at for at in restarts if now - at < DICTATION_RESTART_WINDOW]
        if len(restarts) >= DICTATION_RESTARTS:
            _dictate_say(root, f"voicemode-local: the dictation helper was not started again: {len(restarts)} "
                               f"restarts in {DICTATION_RESTART_WINDOW // 60} minutes. Start it with: dictate on")
            return code
        restarts.append(now)
        _dictate_say(root, f"voicemode-local: starting it again in {DICTATION_RESTART_PAUSE} s "
                           f"({len(restarts)} of {DICTATION_RESTARTS} in {DICTATION_RESTART_WINDOW // 60} minutes).")
        try:
            if not _restart_pause(sleep):
                _dictate_say(root, "voicemode-local: dictation was switched off meanwhile; not started again.")
                return code
        except KeyboardInterrupt:
            return 130


def _dictate_once(root):
    """(exit code, whether a helper ran and died) of one run of the active runtime's dictation
    helper. No voice host, no lease, no pill: the helper takes no lease itself, and its native
    speech server (`serve --stt-only`) leases for itself. The runtime is the one active.json
    names, found without the manifest digest (no whisper choice, no nvidia-smi at sign-in).
    No runtime, or no helper Python in it: one line naming setup, 1; a helper that cannot be
    started: one line with the error's type, 1; each line also in the log, and so is one line with
    the helper's exit code when it ends (no words). A second helper finds
    the first one's endpoint and exits 0 at once (patches/dictation.py). VOICEMODE_DICTATE off
    (dictation_on: voicemode.env only, the environment is ignored): one line,
    exit 0, nothing looked up or started, since the sign-in entry runs whatever the setting says."""
    root = Path(root)
    if not dictation_on():
        _dictate_say(root, f"voicemode-local: dictation is off ({SWITCHES['dictation']}); nothing started. "
                           "Switch it on with: dictate on")
        return 0, False
    setup_line = f'Set it up first: "{sys.executable}" "{SCRIPT}" setup'
    try:
        runtime, _ = configured_runtime(root, None)
    except (VoiceError, OSError, ValueError) as error:
        _dictate_say(root, f"voicemode-local: dictation cannot start: {error} {setup_line}")
        return 1, False
    command = dictation_command(root, runtime)
    if not Path(command[0]).is_file():
        _dictate_say(root, f"voicemode-local: dictation cannot start: the runtime has no {command[0]}. "
                           f"{setup_line}")
        return 1, False
    (root / "run").mkdir(parents=True, exist_ok=True)
    try:
        child = subprocess.Popen(command, env=dictation_environment(runtime), cwd=str(runtime),
                                 stdin=subprocess.DEVNULL)
    except (OSError, ValueError) as error:
        _dictate_say(root, f"voicemode-local: dictation did not start: {type(error).__name__}.")
        return 1, False
    record = root / "run" / DICTATION_RECORDS / f"{child.pid}.json"
    try:
        # dictate off and dictate status find the helper by this record, checked with procs.owned;
        # setup keeps its runtime (prune_runtimes).
        with contextlib.suppress(OSError):
            atomic_write(record, json.dumps({"pid": child.pid, "marker": DICTATION_MARKER,
                                             "runtime": str(runtime)}).encode("utf-8"))
        if not dictation_on():   # a dictate off that looked before the record was there
            child.terminate()
        code = child.wait()
        # pythonw has no stderr: this line is the one trace of how the helper ended (Task 8b).
        _dictate_say(root, f"voicemode-local: the dictation helper ended (exit code {code}).")
        return code, code != 0
    except KeyboardInterrupt:
        asked = WINDOWS and request_dictation_stop(child.pid)   # terminate() is a hard end there
        try:
            if asked:
                child.wait(DICTATION_STOP_WAIT)
        except subprocess.TimeoutExpired:
            asked = False
        if not asked:
            child.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                child.wait(STOP_TIMEOUT)
        _dictate_say(root, "voicemode-local: the dictation helper was stopped (exit code 130).")
        return 130, False
    finally:
        with contextlib.suppress(OSError):
            record.unlink(missing_ok=True)


def configured_runtime(root, expected):
    """(runtime, current) from active.json. An older complete runtime still starts, but is not current."""
    record = read_json(root / "active.json")
    if not isinstance(record, dict):
        raise VoiceError("voicemode-local is not set up natively on this machine yet.", setup_step())
    holders = (root / RUNTIMES).resolve()
    runtime = (holders / str(record.get("runtime", ""))).resolve()
    if runtime.parent != holders:
        raise VoiceError("Invalid runtime record in active.json; nothing was started.", setup_step())
    complete = read_json(runtime / ".complete.json")
    if not isinstance(complete, dict) or complete.get("manifest") != record.get("manifest"):
        raise VoiceError("The native runtime is incomplete.", setup_step())
    if complete.get("layout") != LAYOUT:
        raise VoiceError("The native runtime is from a layout this launcher cannot start.", setup_step())
    for name in REQUIRED_FILES + (PIPER_FILES if complete.get("piper") is True else ()):
        if not (runtime / name).is_file():
            raise VoiceError(f"The native runtime is missing {name}.", setup_step())
    return runtime, record.get("manifest") == expected


PIPER_FILES = ("services/piper-proxy.py", "services/piper-voices.json")


def check_models(runtime):
    """Every model the runtime needs is there at its size; Piper's only while Piper runs for it."""
    data = json.loads((runtime / "dependencies.json").read_text(encoding="utf-8"))
    for item in models_for(data, piper_active(runtime)):
        path = runtime / item["path"]
        if not path.is_file() or path.stat().st_size != item["size"]:
            raise VoiceError(f"Voice model missing or truncated: {path}.", setup_step())


# -- setup -------------------------------------------------------------------

def check_machine():
    if not WINDOWS:
        raise VoiceError("voicemode_native.py sets up native Windows only; elsewhere use install.sh.")
    if platform.machine() != "AMD64":
        raise VoiceError("Native setup needs 64-bit Windows on an Intel or AMD processor.")


def install_whisper(data, root, runtime, build="cpu"):
    """whisper-server and the DLLs beside it, from the pinned, hash-checked zip of the build
    (cpu: whisper, cuda: whisper_cuda in dependencies.json)."""
    spec = data[WHISPER_SPECS[build]]
    archive = root / "downloads" / spec["sha256"] / spec["path"]
    download(spec, archive)
    target = whisper_program(runtime).parent
    target.mkdir(parents=True)
    with zipfile.ZipFile(archive) as bundle:
        for member in bundle.namelist():
            name = Path(member.replace("\\", "/")).name  # a bare file name, so nothing lands outside
            if name == "whisper-server.exe" or name.lower().endswith(".dll"):
                (target / name).write_bytes(bundle.read(member))
    if not whisper_program(runtime).is_file():
        raise RuntimeError(f"{spec['path']} has no whisper-server.exe")


def link_model(destination, source):
    """A hard link: no special right needed on Windows (a symbolic link needs one), no extra disk."""
    if WINDOWS:
        os.link(source, destination)
    else:
        destination.symlink_to(source)


def model_source(root, item):
    return root / "downloads" / item["sha256"] / Path(item["path"]).name


def relink_models(runtime, data, root):
    """A model downloaded again is a new file; a hard link would still reach the old one."""
    for item in models_for(data, piper_installed(runtime)):
        destination = runtime / item["path"]
        source = model_source(root, item)
        if not (destination.is_file() and os.path.samefile(destination, source)):
            destination.unlink(missing_ok=True)
            link_model(destination, source)


def check_piper(runtime, voices):
    """Setup's Piper check: PIPER_SYNTH_CHECK for each (voice id, model path) of voices, nothing
    played. A failure is piper_check_failed naming the voice and its error, with the way back
    (setup without Piper)."""
    args = [str(part) for voice, model in voices for part in (voice, model)]
    try:
        run([venv_program(runtime, "python"), "-c", PIPER_SYNTH_CHECK, *args],
            env=runtime_environment(runtime), stderr=subprocess.PIPE, text=True)
    except subprocess.CalledProcessError as error:
        said = (error.stderr or "").strip().splitlines()
        raise VoiceError(f"piper_check_failed: {said[-1] if said else f'exit {error.returncode}'}",
                         PIPER_OFF_STEP) from error


def setup(root):
    check_machine()
    choice = whisper_choice()
    piper = piper_enabled()
    data, expected = manifest(choice, piper)
    probe = root / RUNTIMES / (expected[:12] + "-xxxxxxxx")
    phonemes = site_packages(probe / ".venv", data) / "espeakng_loader/espeak-ng-data"
    if len(os.fsencode(phonemes)) >= MAX_ESPEAK_PATH:
        raise VoiceError("The install folder's path is too long for the phoneme library (160-byte limit).",
                         "Set VOICEMODE_NATIVE_ROOT to a shorter folder.")
    if len(str(probe)) + LONGEST_RUNTIME_FILE >= MAX_WINDOWS_PATH:
        raise VoiceError("The install folder's path is too long for Windows' 260-character limit.",
                         "Set VOICEMODE_NATIVE_ROOT to a shorter folder.")
    uv = setting("VOICEMODE_UV") or on_path("uv")
    if not uv:
        raise VoiceError("Missing command: uv.", "Install uv (https://docs.astral.sh/uv/), then retry setup.")
    root.mkdir(parents=True, exist_ok=True)
    uv_cache = root / ".uv-cache"  # private, removed afterwards, also after a failure
    # uv's Python lives under the root too, so the runtime depends on nothing outside it.
    uv_env = {**os.environ, "UV_CACHE_DIR": str(uv_cache), "UV_PYTHON_INSTALL_DIR": str(root / "python")}
    try:
        return _setup_locked(root, data, expected, uv, uv_env, choice, piper)
    finally:
        shutil.rmtree(uv_cache, ignore_errors=True)


def _setup_locked(root, data, expected, uv, uv_env, choice, piper=False):
    models = models_for(data, piper)
    with exclusive(root / ".setup.lock"):
        for item in models:
            download(item, model_source(root, item))
        if (root / "active.json").exists():
            try:
                runtime, current = configured_runtime(root, expected)
            except (OSError, ValueError, KeyError, RuntimeError) as error:
                print(f"Existing runtime needs repair: {error}", file=sys.stderr)
            else:
                if current:
                    relink_models(runtime, data, root)
                    prune_runtimes(root, runtime.name)
                    print(f"Already installed at {runtime}. Nothing was started.")
                    say_dictation_restart(root, runtime)
                    print(whisper_summary(whisper_record(runtime)))
                    print(piper_summary(runtime))
                    return runtime
        holders = root / RUNTIMES
        holders.mkdir(exist_ok=True)
        runtime = Path(tempfile.mkdtemp(prefix=expected[:12] + "-", dir=holders))
        try:
            venv = runtime / ".venv"
            run([uv, "venv", "--managed-python", "--python", data["python"], venv], env=uv_env)
            # Every package and hash from the lock, wheels only. Copies, not uv-cache hard links,
            # so patching below changes this runtime only. Compiled now: FELIX measured a 19.8 s
            # first start without it on Windows (2026-11-04).
            try:
                # --reinstall-package voice-mode: sync keeps an unchanged version as it is, and
                # patches are never re-applied over an older patch set (apply.py refuses).
                run([uv, "pip", "sync", "--python", venv_program(runtime, "python"), "--require-hashes",
                     "--link-mode", "copy", "--only-binary", ":all:", "--compile-bytecode",
                     "--reinstall-package", "voice-mode", HERE / data["lock"]], env=uv_env)
            except subprocess.CalledProcessError as error:
                if not package_index_reachable():
                    raise OffNetwork(f"Could not reach {PACKAGE_INDEX}") from error
                raise
            # The native list: ours plus FELIX's no-ffmpeg and early-scipy patches, as Windows has
            # no ffmpeg (patches/manifest.windows.json).
            run([venv_program(runtime, "python"), PATCHES / "apply.py", "--native-windows",
                 "--package-dir", site_packages(venv, data) / "voice_mode"],
                env={**os.environ, "PYTHONUTF8": "1"})
            install_whisper(data, root, runtime, choice["build"])
            (runtime / "services").mkdir(exist_ok=True)
            shutil.copy2(TTS_SERVER, runtime / "services/kokoro-onnx-server.py")
            shutil.copy2(DEPENDENCIES, runtime / "dependencies.json")
            voices = piper_voices(data) if piper else None
            if piper:
                shutil.copy2(PIPER_SERVER, runtime / "services/piper-proxy.py")
                atomic_json(runtime / "services/piper-voices.json", voices)
            for item in models:
                destination = runtime / item["path"]
                destination.parent.mkdir(parents=True, exist_ok=True)
                link_model(destination, model_source(root, item))
            # An import check only: it loads the packages and plays nothing.
            run([venv_program(runtime, "python"), "-c",
                 "import voice_mode, kokoro_onnx, soundfile, sounddevice, psutil, "
                 "voice_mode.voice_pill_state, voice_mode.control_transport" + (", piper" if piper else "")],
                env=runtime_environment(runtime))
            run([venv_program(runtime, "python"), "-c", SYNTH_CHECK, runtime / "models/kokoro/kokoro-v1.0.onnx",
                 runtime / "models/kokoro/voices-v1.0.bin", DEFAULT_VOICE], env=runtime_environment(runtime))
            if piper:
                check_piper(runtime, [(voice["id"], runtime / "models/piper" / f"{voice['piper_model']}.onnx")
                                      for voice in voices["voices"]])
            # The CUDA build must really load on the GPU: a failure fails setup with the next step
            # (VOICEMODE_WHISPER_GPU=off), and the previous runtime stays selected.
            whisper = dict(choice)
            if choice["build"] == "cuda":
                whisper["gpu_check"] = check_whisper_gpu(runtime)
            atomic_json(runtime / ".complete.json", {"manifest": expected, "layout": LAYOUT, "whisper": whisper,
                                                     "piper": piper})
            atomic_json(root / "active.json", {"manifest": expected, "runtime": runtime.name})
        except BaseException:
            shutil.rmtree(runtime, ignore_errors=True)
            raise
    removed = prune_runtimes(root, runtime.name)
    if removed:
        print(f"Removed runtimes no longer in use: {', '.join(removed)}.")
    print(f"Installed at {runtime}. Nothing was started and no audio was played or recorded.")
    say_dictation_restart(root, runtime)
    print(whisper_summary(whisper_record(runtime)))
    print(piper_summary(runtime))
    return runtime


def piper_summary(runtime):
    """One line for people: whether Piper is in the runtime and runs."""
    if not piper_installed(runtime):
        return f"Piper TTS: not installed ({PIPER_SETTING}=false, or set up before Piper)."
    voices = read_json(Path(runtime) / "services/piper-voices.json", {}) or {}
    names = ", ".join(v.get("id", "?") for v in voices.get("voices", [])) or "no voices"
    if not piper_enabled():
        return f"Piper TTS: installed ({names}) but off ({PIPER_SETTING}=false): run setup to remove it."
    return f"Piper TTS: on ({names})."


def dictation_runtimes(root):
    """[(record file, runtime folder name or None)] of the dictation helpers `dictate run` recorded
    that run. Without psutil (setup and remove-data under the user's Python) nobody can tell, so
    every record counts. None: a record written before it named the runtime."""
    checked = procs.require_psutil() is None
    found = []
    with contextlib.suppress(OSError):
        for record in sorted((Path(root) / "run" / DICTATION_RECORDS).glob("*.json")):
            entry = read_json(record)
            if not isinstance(entry, dict) or entry.get("marker") != DICTATION_MARKER:
                continue
            if checked and not procs.owned(entry):
                continue
            name = entry.get("runtime")
            found.append((record, Path(name).name if isinstance(name, str) and name else None))
    return found


def say_dictation_restart(root, runtime):
    """After setup: a dictation helper that still runs another runtime needs a restart."""
    if any(name != Path(runtime).name for _, name in dictation_runtimes(root)):
        sure = procs.require_psutil() is None
        print(("The dictation helper still runs the previous version." if sure else
               "If the dictation helper is running, it still runs the previous version.")
              + f' Restart it: "{sys.executable}" "{SCRIPT}" dictate off, then the same with dictate on.')


def prune_runtimes(root, active):
    """Remove every runtime that is neither active, nor named by a live lease, nor serving, nor
    used by a running dictation helper."""
    holders = root / RUNTIMES
    if not holders.is_dir():
        return []
    profile = profile_of(root, holders / active)
    run_dir = Path(profile.run_dir)
    with sv_state.service_lock(run_dir):
        state = read_json(run_dir / "state.json", {}) or {}
        clients = run_dir / "clients"
        if procs.require_psutil() is not None and (state or (clients.is_dir() and any(clients.iterdir()))):
            # Setup runs under the user's Python: without psutil every lease would look dead and be
            # deleted, and a runtime in use could go. Nothing is pruned; the next setup tries again.
            print("voicemode-local: could not check which runtimes are in use (no psutil here); "
                  "older runtimes were kept.", file=sys.stderr)
            return []
        keep = {active}
        for pid in sv_state.live_leases(profile):
            record = read_json(clients / str(pid), {})
            if isinstance(record, dict) and record.get("runtime"):
                keep.add(Path(record["runtime"]).name)
        for entry in state.values():
            if procs.owned(entry) and entry.get("runtime"):
                keep.add(Path(entry["runtime"]).name)
        for record, name in dictation_runtimes(root):
            if name is None:
                print(f"voicemode-local: {record} does not say which runtime the dictation helper uses; "
                      "older runtimes were kept.", file=sys.stderr)
                return []
            keep.add(name)
        removed = []
        for folder in sorted(holders.iterdir()):
            if folder.is_dir() and folder.name not in keep:
                try:
                    shutil.rmtree(folder)
                    removed.append(folder.name)
                except OSError as error:  # a file in use: it is not selected, so the next setup retries
                    print(f"voicemode-local: could not remove {folder} yet: {error}", file=sys.stderr)
        return removed


# -- the optional processes' commands (vml_profiles/claude.py holds them) ---------------

def optional_command(kind, runtime, root=None):
    """(command, marker) of the pill window, the push-to-talk listener or the barge trigger;
    see vml_profiles.claude.optional_command. root is the install; by default the runtime's."""
    return profile_values.optional_command(kind, runtime, root, windows=WINDOWS)


powershell = profile_values.powershell
pill_data_dir = profile_values.pill_data_dir
ptt_log = profile_values.ptt_log


def _long_path(full):
    """full with its 8.3 short names expanded: the longest prefix that exists goes through
    GetLongPathNameW, the rest is kept as written. pill-windows.ps1's Get-LongPath does the same
    after GetFullPath, which on its own expands only some short names (measured 2026-11-06)."""
    import ctypes
    from ctypes import wintypes

    get = ctypes.windll.kernel32.GetLongPathNameW
    get.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    get.restype = wintypes.DWORD
    head, rest = full, []
    while True:
        buf = ctypes.create_unicode_buffer(32768)
        if get(head, buf, len(buf)):
            return ntpath.join(buf.value, *reversed(rest)) if rest else buf.value
        parent, name = ntpath.split(head)
        if not name or parent == head:
            return full
        rest.append(name)
        head = parent


def windows_full_path(path):
    """The full path pill-windows.ps1 names its pill after: absolute against the current
    folder, / as \\, . and .. resolved, trailing dots and spaces of the last part dropped (as
    GetFullPath), and on Windows 8.3 short names expanded (_long_path). Off Windows (the
    Linux tests) a relative path cannot be resolved the same way and is only normalised."""
    text = str(path)
    if os.name == "nt":
        full = ntpath.abspath(text)
        return _long_path(full) if "~" in full else full
    full = ntpath.normpath(text)
    head, name = ntpath.split(full)
    if name and name not in (".", ".."):
        stripped = name.rstrip(". ")
        if stripped:
            full = ntpath.join(head, stripped)
    return full


def pill_names(data_dir):
    """(mutex, stop event) of the native pill window that uses data_dir: one pill per install.
    pill-windows.ps1 derives the same names (tests compare the two): SHA-256 of the full path
    (windows_full_path, i.e. GetFullPath), trailing slashes dropped, lowercased, as UTF-8; the
    first 12 hex digits. So any spelling of one folder gives one name. The WSL pill keeps the
    fixed names without a suffix."""
    key = windows_full_path(data_dir).rstrip("\\/").lower()
    tag = hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]
    return f"Local\\VoiceModePillWindow-{tag}", f"Local\\VoiceModePillStop-{tag}"


def pill_stop_event(root):
    """The event that closes this install's pill window: set it, and the window exits."""
    return pill_names(pill_data_dir(root))[1]


# -- watch and stop --------------------------------------------------------------

def watch(root):
    """POSIX: vml_supervisor's watchdog for this install (Windows has the voice host instead)."""
    return sv_host.watch_main(profile_of(root))


def stop(root):
    """Stop this install's voice host, services and helpers (vml_supervisor's stop), whatever leases remain."""
    results = sv_services.stop(profile_of(root))
    done = next((r for r in results if r.code == "services_stopped"), None)
    say([r for r in results if r is not done])
    data = done.data if done is not None else {}
    print(f"Stopped voicemode-local's native services: {', '.join(data.get('services', [])) or 'none were running'}.")
    if data.get("connectors"):
        print(f"{data['connectors']} voice connector(s) still running will have no speech until they restart.")


# -- the profile over vml_supervisor (Task 8) ---------------------------------------
# The package starts, leases, watches and stops; this launcher builds the profile, decides the
# settings it reads, and words the Results it returns (the package writes no text for people).

# Results that are the expected outcome, not news.
QUIET = frozenset({"no_job", "breakaway", "host_started", "host_started_late", "helper_started",
                   "helper_running", "helper_restarted", "helper_stopped", "helper_not_running",
                   "services_stopped"})


def active_runtime(root):
    """The runtime folder active.json names, else the runtime holder (a profile needs one)."""
    record = read_json(root / "active.json")
    name = Path(str(record.get("runtime", ""))).name if isinstance(record, dict) else ""
    return root / RUNTIMES / name if name else root / RUNTIMES


def connector_environment(runtime):
    """What the services and helpers get: the launcher's own environment for voice-mode."""
    env = runtime_environment(runtime)
    env.update(tool_selection())
    env.update(voice_mode_settings())
    return env


def profile_of(root, runtime=None):
    """This install's HostProfile (vml_profiles/claude.py), for the runtime given or the active one."""
    runtime = Path(runtime) if runtime is not None else active_runtime(root)
    return profile_values.personal_profile(root, runtime, env=connector_environment(runtime),
                                           allow_outside=ALLOW_OUTSIDE, windows=WINDOWS,
                                           piper=piper_active(runtime))


def say(results, quiet=QUIET):
    """Every Result that is news, one line each on stderr: nothing the package met goes unsaid. A
    helper problem is said once per process (the on_result hook may have said it already)."""
    for result in results:
        if result.code in quiet:
            continue
        if result.code in profile_values.HELPER_PROBLEMS:
            profile_values.tell(result.code, result.detail)
        else:
            print(f"voicemode-local: {result.code}: {result.detail}", file=sys.stderr, flush=True)


def host_backstop(profile, said):
    """The connector's look every HOST_CHECK seconds on Windows: check_host (a host that ended
    anyway is started again, unless a stop is kept), then the new helper problems in
    run/helpers.json. Each (code, detail) is said once per launch (`said`), so a
    host_restart_limit is not repeated every 10 s for ever."""
    for result in sv_host.check_host(profile):
        key = (result.code, result.detail)
        if key not in said:
            said.add(key)
            say([result], quiet=())
    profile_values.helper_problems(profile.run_dir)


def port_setting(kind):
    """The port VOICEMODE_NATIVE_TTS_PORT / _STT_PORT / _PIPER_PORT sets (environment, then
    voicemode.env), or None."""
    raw = setting(PORT_SETTINGS[kind])
    if raw is None:
        return None
    try:
        port = int(str(raw).strip())
    except ValueError:
        port = None
    reserved = set(BASE_RESERVED_PORTS) | set(profile_values.FELIX_PORTS)
    if port is None or not 1024 <= port <= 65535 or port in reserved:
        raise VoiceError(f"{PORT_SETTINGS[kind]}={raw!r} is not usable: give a port from 1024 to 65535 "
                         "outside 8880-8882, 2022, 9000 and FELIX's 18880-18899 and 12022-12041.",
                         f"Fix or remove {PORT_SETTINGS[kind]}, then restart the voice connector.")
    return port


def write_port_settings(root):
    """run/ports.json from the port settings, for whoever chooses the ports: on Windows the host,
    which inherits no environment and must not miss a port set in it."""
    kinds = (*SPEECH, "piper") if piper_enabled() else SPEECH
    ports = {kind: port for kind in kinds if (port := port_setting(kind)) is not None}
    sv_state.atomic_json(Path(root) / "run" / profile_values.PORTS_FILE, ports)


def launch_modes():
    """The trigger's and the listener's modes this launch's settings turn ON (the environment
    first, as optional_services reads them). Never "off": connectors are a union, so one whose
    settings do not want a helper must not stop another's. Only a switch writes off."""
    modes = {kind: profile_values.mode_of(kind, setting(name, ""))
             for kind, name in profile_values.MODE_SETTINGS.items()}
    return {kind: mode for kind, mode in modes.items() if mode != "off"}


def failure(results, runtime):
    """The VoiceError for speech services that did not start, from the first Result that says why.
    STT that exited or never answered on a runtime with the CUDA build is whisper_gpu_failed, with
    the step back to the CPU build: nothing falls back to the CPU on its own."""
    windows_step = "Start Claude Code from a normal desktop session, then restart the voice connector."
    for result in results:
        data = result.data if isinstance(result.data, dict) else {}
        kind = str(data.get("service", "")).lower()
        noun = kind.upper()
        if (kind == "stt" and result.code in ("service_exited", "service_not_ready")
                and (whisper_record(runtime) or {}).get("build") == "cuda"):
            return VoiceError(f"whisper_gpu_failed: the CUDA speech recognition service did not start "
                              f"({result.detail}). See {data.get('log')}.", WHISPER_GPU_OFF_STEP)
        if result.code == "runtime_incomplete":
            return VoiceError(f"The runtime {Path(runtime).name} was replaced while starting.",
                              "Restart the voice connector.")
        if result.code == "no_free_port":
            return VoiceError(f"No free local port for the {noun} service (tried {data.get('first')} to "
                              f"{data.get('last')}).",
                              f"Close what uses them, or set {PORT_SETTINGS.get(kind, 'its port setting')}, "
                              "then restart.")
        if result.code in ("owner_other", "owner_unknown"):
            return VoiceError(f"Something other than our {noun} service answered on {LOOPBACK}:{data.get('port')} "
                              f"(ours is process {data.get('pid')}; listening: "
                              f"{data.get('listeners') or 'none found'}); voice was not connected to it.",
                              f"Restart the voice connector, or set {PORT_SETTINGS.get(kind, 'its port setting')}.")
        if result.code == "service_exited":
            return VoiceError(f"The local {noun} service stopped while starting.", f"See {data.get('log')}.")
        if result.code == "service_not_ready":
            return VoiceError(f"Local speech services did not become ready: {result.detail}",
                              f"See {data.get('log')}.")
        if result.code in ("job_assign_failed", "resume_failed"):
            return VoiceError(f"Could not put a speech service in its Job Object ({result.detail}); it was not "
                              "started.", windows_step)
        if result.code.startswith("host_") and result.code not in ("host_started", "host_started_late"):
            return VoiceError(f"The voice host could not be started ({result.code}: {result.detail}).", windows_step)
    told = "; ".join(f"{r.code}: {r.detail}" for r in results if r.code not in QUIET) or "no reason was given"
    return VoiceError(f"Local speech services did not start: {told}.",
                      "If this repeats, run setup again, then restart the voice connector.")


def recorded_log(entry):
    """The output file state.json names for a service, also one that could not be started."""
    entry = entry if isinstance(entry, dict) else {}
    data = entry.get("data") if isinstance(entry.get("data"), dict) else {}
    return entry.get("log") or data.get("log")


def ensure_speech(profile, helpers=True, only=None):
    """Lease this connector and make sure the speech services answer (vml_supervisor); with
    helpers, the trigger and the listener follow their modes too. Returns the services' ports.
    only: the services this lease asks for (serve --stt-only: ("stt",)), with no helpers; the
    profile stays whole, so a host started here can serve a voice connector later."""
    write_port_settings(profile.root)
    if only is not None:
        ports, results = sv_services.ensure_services(profile, os.getpid(), kinds=tuple(only))
        say(results)
        if any(kind not in ports for kind in only):
            raise failure(results, profile.runtime_dir)
        return {kind: ports[kind] for kind in only}
    if helpers:
        profile_values.write_modes(profile.run_dir, launch_modes())
        ports, results = sv_host.ensure(profile, os.getpid())
    else:
        ports, results = sv_services.ensure_services(profile, os.getpid())
    say(results)   # all of them, also when one below becomes the error: none goes unsaid
    if any(kind not in ports for kind in SPEECH):
        raise failure(results, profile.runtime_dir)
    if "piper" in profile.services and "piper" not in ports:
        # Piper is the second TTS server: without it Kokoro still speaks (a Piper voice too, with
        # an installed Kokoro voice of its language, patches/voice_fallback.py).
        recorded = (read_json(Path(profile.run_dir) / "state.json", {}) or {}).get("piper")
        log = recorded_log(recorded) or Path(profile.run_dir) / "output"
        print(f"voicemode-local: Piper TTS did not start (see {log}); speech uses Kokoro only.",
              file=sys.stderr, flush=True)
    return {kind: ports[kind] for kind in (*SPEECH, "piper") if kind in ports}


def leave(profile):
    """Drop this connector's lease; the services stop when no connector is left."""
    say(sv_services.release(profile, os.getpid()))


def start_in_job(command, job, **kwargs):
    """winjob.spawn, said: a child that could not be put in its job is not started (VoiceError),
    and one whose parent's job forbids breakaway (it also ends with that job) is said on stderr."""
    try:
        process, spawned = winjob.spawn(command, job, **kwargs)
    except winjob.SpawnError as error:
        raise VoiceError(f"Could not put {Path(command[0]).name} in its Job Object ({error.result.detail}); "
                         "it was not started.",
                         "Start Claude Code from a normal desktop session, then restart the voice "
                         "connector.") from error
    if spawned.code not in ("no_job", "breakaway"):
        print(f"voicemode-local: {Path(command[0]).name}: {spawned.code}: {spawned.detail}",
              file=sys.stderr, flush=True)
    return process


_connector_jobs = []


def connector_job():
    """A private Job Object for this connector's own voice-mode: it dies when this process does.
    With breakaway: what voice-mode starts through the native switch belongs in the services' job."""
    if not WINDOWS:
        return None
    if not _connector_jobs:
        _connector_jobs.append(winjob.Job(breakaway=True))
    return _connector_jobs[0]


def start_pill(profile, runtime, env, state):
    """Start the pill window into the services' job and record it in run\\state.json. The caller
    holds the service lock and has checked that none is running. The pill is not a vml_supervisor
    helper: launch never starts it (voice-mode does, pill_autostart) and it stops through its event."""
    run_dir = Path(profile.run_dir)
    command, marker = optional_command("pill", runtime, profile.root)
    job = None
    try:
        job = winjob.services_job(profile)
    except OSError as error:
        print(f"voicemode-local: job_unavailable: {profile.job_name}: {error}; the window starts without it",
              file=sys.stderr, flush=True)
    Path(profile.working_dir).mkdir(parents=True, exist_ok=True)
    log = run_dir / "pill.log"
    try:
        with log.open("a") as output:
            process = start_in_job(command, job, env=env, cwd=str(profile.working_dir), stdin=subprocess.DEVNULL,
                                   stdout=output, stderr=output, **procs.background_options())
    except (VoiceError, OSError) as error:
        # Recorded like a vml_supervisor helper, so status says why the window is missing.
        cause = getattr(error.__cause__, "result", None)
        code, reason = (cause.code, cause.detail) if cause is not None else ("helper_failed", str(error))
        problem = sv_failures.record(run_dir, "pill", code, reason, sv_failures.next_step(code, str(log)),
                                     str(log), "helper_failed")
        if problem is not None:
            say([problem])
        raise
    problem = sv_failures.clear(run_dir, "pill")
    if problem is not None:
        say([problem])
    state["pill"] = {"pid": process.pid, "port": None, "marker": marker, "log": str(log),
                     "command": [str(c) for c in command], "runtime": str(runtime)}
    try:
        sv_state.atomic_json(run_dir / "state.json", state)
    except BaseException:
        procs.kill_tree(process.pid, STOP_TIMEOUT)
        raise
    return process


# -- the native switch ---------------------------------------------------------

def silero_present(runtime):
    """The barge trigger's model, at its pinned size, in the runtime (setup links it)."""
    path = runtime / SILERO
    try:
        data = json.loads((runtime / "dependencies.json").read_text(encoding="utf-8"))
        size = next((m["size"] for m in data["models"] if m["path"] == SILERO), None)
    except (OSError, ValueError, KeyError):
        size = None
    return path.is_file() and (size is None or path.stat().st_size == size)


def set_pill_stop_event(root):
    """Set the install's pill stop event; False when no window has it open."""
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenEventW.restype = wintypes.HANDLE
    k.OpenEventW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    k.SetEvent.argtypes = (wintypes.HANDLE,)
    k.CloseHandle.argtypes = (wintypes.HANDLE,)
    event = k.OpenEventW(0x2, False, pill_stop_event(root))  # EVENT_MODIFY_STATE
    if not event:
        return False
    try:
        return bool(k.SetEvent(event))
    finally:
        k.CloseHandle(event)


def can_inspect():
    """Whether this Python can read other processes (on Windows that needs psutil, which only
    the runtime has; main() has already restarted under it when there is one)."""
    return not WINDOWS or importlib.util.find_spec("psutil") is not None


def expose_barge_tool(path):
    """As voicemode-switch barge on: a VOICEMODE_TOOLS_ENABLED whitelist would hide the
    voice_barge tool, so add it to one that exists. Never create a whitelist: without one,
    every tool loads."""
    with settings_lock(path):
        try:
            text = Path(path).read_bytes().decode("utf-8-sig", errors="replace")
        except FileNotFoundError:
            return
        tools = resolver()._parse_env(text).get("VOICEMODE_TOOLS_ENABLED")
        if tools is not None and "voice_barge_tool" not in [t.strip() for t in tools.split(",")]:
            _write_setting(Path(path), "VOICEMODE_TOOLS_ENABLED",
                           ",".join([t for t in tools.split(",") if t.strip()] + ["voice_barge_tool"]))


def env_override(name, value):
    """The environment's value of name when it differs from value and the environment wins.
    Under a connector, only settings the launcher's own environment held count."""
    listed = os.environ.get(ENV_SETTINGS)
    if listed is not None and name not in listed.split(","):
        return None
    current = os.environ.get(name)
    if current is None or current.strip() == value:
        return None
    return current


def stop_optional(root, kind, entry):
    """The pill through its stop event first (the window closes and ends its backend), then
    kill_tree of what is still there."""
    if kind == "pill" and WINDOWS and set_pill_stop_event(root):
        deadline = time.monotonic() + STOP_WAIT
        while procs.owned(entry) and time.monotonic() < deadline:
            time.sleep(0.1)
    if procs.owned(entry):
        failed = procs.kill_tree(entry["pid"], STOP_TIMEOUT)
        if failed is not None:
            raise VoiceError(f"The {SWITCH_NOUNS[kind]} would not stop ({failed.detail}).")


def _serving_runtime(root, state, run_dir, leases):
    """The runtime the running connectors use: the speech services', else a lease's."""
    for kind in SPEECH:
        entry = state.get(kind)
        if procs.owned(entry) and entry.get("runtime"):
            return Path(entry["runtime"])
    for pid in leases:
        record = read_json(run_dir / "clients" / str(pid), {})
        if isinstance(record, dict) and record.get("runtime"):
            return Path(record["runtime"])
    return None


def _say_no_channel(run_dir, leases):
    records = [read_json(run_dir / "clients" / str(pid), {}) for pid in leases]
    if any(isinstance(r, dict) and r.get("control_channel") is False for r in records):
        print("A voice connector started before this has no control channel, so it cannot show who "
              "is speaking or be interrupted by voice: reconnect it (/mcp in Claude Code). New "
              "connectors get the channel.")


def switch(root, kind, action):
    """barge|pill|ptt|dictation on|off|status. See the module docstring."""
    if action == "status":
        return switch_status(root, kind)
    # auto (barge only): the trigger runs and listens only while the route is headphones.
    name, on = SWITCHES[kind], action in ("on", "auto")
    value = "auto" if action == "auto" else ("true" if on else "false")
    if kind == "dictation":
        # The helper runs on its own (dictation standalone Tasks 6, 7), never under the voice host.
        return dictate_on(root) if on else dictate_off(root)
    if on and kind == "barge":
        runtime, _ = configured_runtime(root, manifest()[1])
        if not silero_present(runtime):
            raise VoiceError(f"The Silero model that interrupt by voice needs is missing from {runtime}.",
                             setup_step())
    path = _write_switch(kind, action, name, value)
    if on and kind == "barge":
        expose_barge_tool(path)
    if not can_inspect():
        print("Nothing is running here to change: voicemode-local is not set up natively.")
        return 0
    if kind in profile_values.MODE_SETTINGS:
        return _switch_helper(root, kind, profile_values.mode_of(kind, value))
    return _switch_pill(root, kind, on, name, value)


def _write_switch(kind, action, name, value):
    """name=value in voicemode.env, said, with a note when the environment holds another value."""
    path = resolver().env_file()
    write_setting(path, name, value)
    print(f"{SWITCH_TITLES[kind]} is {action}: {name}={value} in {path}.")
    if kind == "dictation":
        # Ruling (Task 8 review): VOICEMODE_DICTATE counts only in voicemode.env.
        if name in os.environ:
            print(f"Note: {name} is set in the environment; dictation ignores it: only voicemode.env "
                  "(dictate on/off) counts.")
        return path
    current = env_override(name, value)
    if current is not None:
        print(f"Note: {name}={current} is set in the environment, which wins over voicemode.env: "
              f"a voice connector started with it still treats this as {current}. Remove it there "
              "to make this stick.")
    return path


# -- dictation on its own: the sign-in entry and the switch (dictation standalone Task 7) ----------

def startup_dir(folder=None):
    """The folder the sign-in entry goes in: `folder`, else VOICEMODE_STARTUP_DIR (environment
    only), else Windows' Startup folder (CSIDL_STARTUP, as pill-windows.ps1's
    [Environment]::GetFolderPath("Startup")). Elsewhere there is none: VoiceError."""
    if folder is not None:
        return Path(folder)
    override = os.environ.get(STARTUP_DIR_SETTING, "").strip()
    if override:
        return Path(override)
    if WINDOWS:
        import ctypes

        buffer = ctypes.create_unicode_buffer(32768)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 7, None, 0, buffer) == 0 and buffer.value:  # CSIDL_STARTUP
            return Path(buffer.value)
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    raise VoiceError("There is no Startup folder here: the dictation sign-in entry is for Windows.")


def protect_cmd_line(line):
    """A line for a .cmd file, as pill-windows.ps1's Protect-CmdLine: every % doubled (cmd reads %%
    in a batch file as %), and & | < > ^ escaped with ^ outside quotes."""
    out, quoted = [], False
    for ch in line:
        if ch == '"':
            quoted = not quoted
        elif ch == "%":
            out.append("%")
        elif not quoted and ch in "&|<>^":
            out.append("^")
        out.append(ch)
    return "".join(out)


def dictation_python(root):
    """The Python the sign-in entry and dictate on start `dictate run` with: the install's stable
    Python (stable_python, which outlives runtime rebuilds), its pythonw.exe on Windows (no
    console window). VoiceError naming setup when it is not there."""
    stable = stable_python(Path(root))
    python = None if stable is None else stable.with_name("pythonw.exe") if WINDOWS else stable
    if python is None or not python.is_file():
        raise VoiceError(f"Dictation needs the native setup: no stable Python in {Path(root) / 'python'}.",
                         setup_step())
    return python


def dictation_run_words(root):
    """`dictate run` for this install: the stable pythonw.exe, this script, and the root (the sign-in
    entry and Windows' process service pass no environment of ours)."""
    flag = ["--allow-root-outside-profile"] if ALLOW_OUTSIDE else []
    return [str(dictation_python(root)), str(SCRIPT), "dictate", "run", "--root", str(root), *flag]


def format_argument(value):
    """One quoted argument, as pill-windows.ps1's Format-Argument: backslashes before a quote
    doubled and the quote escaped, a trailing run of backslashes doubled so it does not escape
    the closing quote."""
    value = re.sub(r'(\\*)"', lambda m: m.group(1) * 2 + '\\"', value)
    value = re.sub(r'(\\+)$', lambda m: m.group(1) * 2, value)
    return f'"{value}"'


def dictation_entry_text(root):
    """The sign-in entry, in the pill's format (pill-windows.ps1 -InstallAutostart): chcp 65001 first,
    so every later line is read as UTF-8 and any path survives, then `start "" /min` of dictate run."""
    words = " ".join(format_argument(w) if not w.startswith("-") and w not in ("dictate", "run") else w
                     for w in dictation_run_words(root))
    return "@chcp 65001>nul\r\n" + protect_cmd_line(f'@start "" /min {words}') + "\r\n"


def write_dictation_entry(root, folder=None):
    """voicemode-dictation.cmd in the Startup folder: UTF-8 without a BOM (a BOM would make cmd run
    it as part of the first command). Its path."""
    entry = startup_dir(folder) / DICTATION_ENTRY
    atomic_write(entry, dictation_entry_text(root).encode("utf-8"))
    return entry


def wsl_windows_home(run=None, exe=None):
    """The WSL user's home as Windows sees it (\\\\wsl.localhost\\<distro>\\home\\<user>), the way the
    push-to-talk listener finds it (Get-WslHome): `wsl.exe -e sh -c 'wslpath -w "$HOME"'`, bounded
    by WSL_TIMEOUT. None without WSL, off Windows, on any failure or an answer that is no UNC path.
    Asked at dictate on only, never at a press."""
    if exe is None:
        if not WINDOWS:
            return None
        system_root = os.environ.get("SystemRoot") or os.environ.get("SYSTEMROOT") or r"C:\Windows"
        exe = Path(system_root) / "System32" / "wsl.exe"
    if not Path(exe).is_file():
        return None
    try:
        done = (run or subprocess.run)([str(exe), "-e", "sh", "-c", 'wslpath -w "$HOME"'],
                                       stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                       encoding="utf-8", errors="replace", check=False,
                                       timeout=WSL_TIMEOUT, **procs.background_options())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    found = (done.stdout or "").strip()
    return found if done.returncode == 0 and found.startswith("\\\\") else None


def _voice_home_value():
    raw = (setting(VOICE_HOME_SETTING, "") or "").strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        raw = raw[1:-1].strip()
    return raw


def fill_voice_home():
    """VOICEMODE_DICTATE_VOICE_HOME, once: when unset (environment and voicemode.env) and WSL's home
    holds a .voicemode folder, that folder is written to voicemode.env. Never overwritten. Said."""
    current = _voice_home_value()
    if current:
        print(f"Voice home: {current} (already set).")
        return
    found = wsl_windows_home()
    home = Path(found) / ".voicemode" if found else None
    try:
        usable = home is not None and home.is_dir()
    except OSError:
        usable = False
    if not usable:
        print("Voice home: none (no WSL voice found): dictation reads the voice state here only.")
        return
    path = resolver().env_file()
    write_setting(path, VOICE_HOME_SETTING, str(home))
    print(f"Voice home: {home} ({VOICE_HOME_SETTING} in {path}).")


def _dictation_client():
    spec = importlib.util.spec_from_file_location("vml_dictation_client", PATCHES / "dictation_client.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def dictation_status():
    """The running helper's status endpoint answer (dictation_client.status), {} when none answers."""
    try:
        return _dictation_client().status() or {}
    except Exception:  # noqa: BLE001 - no answer is no helper
        return {}


_DICTATION_PACKAGE = "vml_dictation_patches"


def _dictation_module():
    """patches/dictation.py (numpy: only for dictate status), loaded with spec_from_file_location
    as a module of a package whose path is patches/, so its relative imports (dictation_core,
    dictation_client, dictation_voice_home, hotkeys, voice_pill_state) come from the checkout.
    sys.path is not changed."""
    name = f"{_DICTATION_PACKAGE}.dictation"
    if name in sys.modules:
        return sys.modules[name]
    if _DICTATION_PACKAGE not in sys.modules:
        package = importlib.util.module_from_spec(importlib.util.spec_from_loader(_DICTATION_PACKAGE, None,
                                                                                is_package=True))
        package.__path__ = [str(PATCHES)]
        sys.modules[_DICTATION_PACKAGE] = package
    spec = importlib.util.spec_from_file_location(name, PATCHES / "dictation.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def dictation_speech():
    """The speech server the helper would use now: its own choice (patches/dictation.py candidates
    and pick, loopback only, at most about 0.5 s), else None; "unknown (<error type>)" when that
    cannot be worked out here."""
    try:
        helper = _dictation_module()

        def read(name, default=None):
            return resolver().setting(name, default)
        home = helper.dictation_voice_home.voice_home(read)
        return helper.pick(helper.candidates(read, home), helper.http_probe, cache={})
    except Exception as error:  # noqa: BLE001 - status never fails over this
        return f"unknown ({type(error).__name__})"


def start_dictation_helper(root):
    """`dictate run` now, detached and outside every job: on Windows through Windows' process
    service (vml_supervisor.host.create_outside), as the voice host; elsewhere procs.detach. Its pid;
    VoiceError when it was not started."""
    words = dictation_run_words(root)
    if any(c in word for word in words for c in '"\r\n'):
        raise VoiceError(f"A path holds a quotation mark or a line break: {words}; dictation was not started.")
    if WINDOWS:
        result = sv_host.create_outside(words, str(root), "the dictation helper")
        if result.code == "outside_timed_out":
            raise VoiceError("Windows took too long to start the dictation helper; it may run anyway.",
                             f'See: "{sys.executable}" "{SCRIPT}" dictate status')
    else:
        (Path(root) / "run").mkdir(parents=True, exist_ok=True)
        result = procs.detach(words, root, Path(root) / "run" / DICTATION_LOG)
    pid = result.data.get("pid")
    if not isinstance(pid, int):
        raise VoiceError(f"The dictation helper did not start ({result.code}: {result.detail}).",
                         f"See {Path(root) / 'run' / DICTATION_LOG}.")
    return pid


def dictation_helpers(root, stale=None):
    """[(pid, record file or None)] of the dictation helpers this install started that still run,
    checked with procs.owned (a pid now used by another program is not one): those `dictate run`
    recorded, and one an older voice host recorded in state.json (before dictation standalone).
    Records looked at that name no running helper are appended to `stale` (a list) when given."""
    found = []
    folder = Path(root) / "run" / DICTATION_RECORDS
    with contextlib.suppress(OSError):
        for record in sorted(folder.glob("*.json")):
            entry = read_json(record)
            if isinstance(entry, dict) and entry.get("marker") == DICTATION_MARKER and procs.owned(entry):
                found.append((entry["pid"], record))
            elif stale is not None:
                stale.append(record)
    entry = (read_json(Path(root) / "run" / "state.json", {}) or {}).get("dictation")
    if isinstance(entry, dict) and DICTATION_MARKER in str(entry.get("marker", "")) and procs.owned(entry):
        found.append((entry["pid"], None))
    return found


def request_dictation_stop(pid):
    """Ask the dictation helper with this recorded pid to stop, over its status endpoint (the pipe
    only this user can open). True when it said it will; False from one that does not know the
    request, and when none answers."""
    try:
        return _dictation_client().request_stop(pid)
    except Exception:  # noqa: BLE001 - not asked: it is killed
        return False


def stop_dictation_helper(pid):
    """Stop a running helper: None, or kill_tree's Result when it would not stop. On Windows it is
    asked first and gets DICTATION_STOP_WAIT to end by its normal stop, which puts the clipboard
    back after a paste; kill_tree is for one that does not answer or does not end. Elsewhere
    kill_tree starts with SIGTERM, which is that normal stop."""
    if WINDOWS and request_dictation_stop(pid):
        entry = {"pid": pid, "marker": DICTATION_MARKER}
        deadline = time.monotonic() + DICTATION_STOP_WAIT
        while procs.owned(entry):
            if time.monotonic() >= deadline:
                break
            time.sleep(0.1)
        else:
            return None
    return procs.kill_tree(pid, STOP_TIMEOUT)


def dictate_on(root):
    """dictate on: VOICEMODE_DICTATE=on, the sign-in entry, the voice home once, and the helper now
    unless one answers already (the endpoint keeps a second one out anyway)."""
    root = Path(root)
    dictation_python(root)          # nothing is written without the setup
    folder = startup_dir()
    _write_switch("dictation", "on", SWITCHES["dictation"], "on")
    entry = write_dictation_entry(root, folder)
    print(f"Sign-in entry: {entry}.")
    fill_voice_home()
    if dictation_status():
        print("The dictation helper is already running.")
        return 0
    print(f"The dictation helper started (process {start_dictation_helper(root)}).")
    return 0


def entry_names_root(entry, root):
    """The sign-in entry was written for this install: its --root is this root, as
    dictation_entry_text writes it. False when it cannot be read."""
    try:
        text = Path(entry).read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return False
    return protect_cmd_line(f"--root {format_argument(str(root))}").casefold() in text.casefold()


def dictate_off(root):
    """dictate off: VOICEMODE_DICTATE=off, the sign-in entry removed (one that names another root
    stays), the running helper stopped: only a process whose command line still holds voice_mode.dictation (procs.owned)."""
    root = Path(root)
    _write_switch("dictation", "off", SWITCHES["dictation"], "off")
    try:
        entry = startup_dir() / DICTATION_ENTRY
    except VoiceError:
        entry = None
    if entry is not None and entry.exists():
        if entry_names_root(entry, root):
            entry.unlink()
            print(f"Removed the sign-in entry {entry}.")
        else:
            print(f"The sign-in entry {entry} is another install's; left alone. While dictation is off "
                  "it starts nothing.")
    else:
        print("No sign-in entry to remove.")
    if not can_inspect():
        print("A running dictation helper cannot be looked for from this Python: it ends at sign-out.")
        return 0
    stopped, failed, done = 0, {}, []
    for pid, record in dictation_helpers(root, stale=done):
        problem = stop_dictation_helper(pid)
        if problem is not None:
            failed[str(pid)] = f"process {pid}: {problem.detail}"
            continue
        stopped += 1
        print(f"Stopped the dictation helper (process {pid}).")
        if record is not None:
            done.append(record)
        else:
            run_dir = root / "run"
            with sv_state.service_lock(run_dir):
                state = read_json(run_dir / "state.json", {}) or {}
                if state.pop("dictation", None) is not None:
                    sv_state.atomic_json(run_dir / "state.json", state)
    # Only the records looked at above: stopped, gone, or a pid another program has now. One a
    # `dictate run` wrote meanwhile stays.
    for record in done:
        with contextlib.suppress(OSError):
            record.unlink(missing_ok=True)
    if failed:
        raise VoiceError(f"The dictation helper would not stop ({'; '.join(failed.values())}).")
    if not stopped:
        print("A dictation helper still answers that this install did not start: it ends at sign-out."
              if dictation_status() else "No dictation helper was running.")
    return 0


def dictate_status(root):
    """dictate status, after the on/off line: the sign-in entry, the helper (running with its pid,
    and its problem or note from the status endpoint), the speech server it would use, the voice home."""
    try:
        entry = startup_dir() / DICTATION_ENTRY
        print(f"sign-in entry: yes ({entry})" if entry.exists() else "sign-in entry: no")
    except VoiceError:
        print("sign-in entry: no (no Startup folder here)")
    helpers = dictation_helpers(root) if can_inspect() else []
    answer = dictation_status()
    if helpers:
        print(f"helper: running (process {', '.join(str(pid) for pid, _ in helpers)})")
    else:
        print("helper: running" if answer else "helper: not running")
    message = str(answer.get("message") or "").strip()
    if message:
        print(f"helper problem: {message}" if answer.get("lasting") else f"helper note: {message}")
    speech = dictation_speech()
    print(f"speech server: {speech}" if speech else
          "speech server: none answers (the native one starts at the first press)")
    print(f"voice home: {_voice_home_value() or 'none'}")
    return 0


def _switch_helper(root, kind, mode):
    """The trigger or the listener: a vml_supervisor helper. The decision goes to run/modes.json
    first, so the host's next look keeps it (read_mode in vml_profiles/claude.py)."""
    run_dir = root / "run"
    noun = SWITCH_NOUNS[kind]
    profile_values.write_modes(run_dir, {kind: mode})
    profile = profile_of(root)
    if mode == "off":
        result = sv_helpers.stop_helper(profile, kind)
        say(result.data.get("results", []))
        if result.code == "helper_stopped":
            print(f"Stopped the {noun} (process {result.data.get('pid')}).")
        elif result.code != "helper_not_running":
            raise VoiceError(f"The {noun} could not be stopped ({result.code}: {result.detail}).")
        return 0
    state = read_json(run_dir / "state.json", {}) or {}
    entry = state.get(kind)
    if procs.owned(entry) and entry.get("mode") == mode:
        print(f"The {noun} is already running (process {entry['pid']}).")
        return 0
    leases = sv_state.live_leases(profile)
    runtime = _serving_runtime(root, state, run_dir, leases) if leases else None
    if runtime is None:
        print(f"No voice connector is running: the {noun} starts with the next voice connector.")
        return 0
    if kind == "barge" and not silero_present(runtime):
        raise VoiceError(f"The Silero model that interrupt by voice needs is missing from {runtime}.",
                         setup_step())
    result = sv_helpers.start_helper(profile_of(root, runtime), kind, mode)
    say(result.data.get("results", []))
    pid = result.data.get("pid")
    if result.code == "helper_running":
        print(f"The {noun} is already running (process {pid}).")
    elif result.code in ("helper_started", "helper_restarted"):
        print(f"The {noun} {result.code.split('_')[1]} (process {pid}).")
    else:
        raise VoiceError(f"The {noun} did not start ({result.code}: {result.detail}).",
                         f"See {result.data.get('log')}." if result.data.get("log") else None)
    _say_no_channel(run_dir, leases)
    return 0


def _switch_pill(root, kind, on, name, value):
    """The pill window: its own path, not a vml_supervisor helper (launch never starts it, and it
    closes through its stop event)."""
    run_dir = root / "run"
    noun = SWITCH_NOUNS[kind]
    with sv_state.service_lock(run_dir):
        state = read_json(run_dir / "state.json", {}) or {}
        entry = state.get(kind)
        if not on:
            if procs.owned(entry):
                stop_optional(root, kind, entry)
                print(f"Stopped the {noun} (process {entry['pid']}).")
            if kind in state:
                state.pop(kind)
                sv_state.atomic_json(run_dir / "state.json", state)
            return 0
        if procs.owned(entry):
            print(f"The {noun} is already running (process {entry['pid']}).")
            return 0
        leases = sv_state.live_leases(profile_of(root))
        runtime = _serving_runtime(root, state, run_dir, leases) if leases else None
        if runtime is None:
            print(f"No voice connector is running: the {noun} starts with the next voice connector.")
            return 0
        state.pop(kind, None)
        ports = {k: state[k]["port"] for k in (*SPEECH, "piper") if procs.owned(state.get(k))}
        env = runtime_environment(runtime, ports if all(k in ports for k in SPEECH) else None)
        env[name] = value  # the window checks it, and a stale false from voice-mode must not stop it
        process = start_pill(profile_of(root, runtime), runtime, env, state)
        print(f"The {noun} started (process {process.pid}).")
        _say_no_channel(run_dir, leases)
    return 0


def switch_status(root, kind):
    """Line 1: the same contract as `python -m voice_mode.voice_barge status` (on, off,
    cannot run: <reason>) for barge, on or off for the pill; voicemode.env first, as the
    switch writes it; on or off for push-to-talk too. Line 2: whether the trigger, window or
    listener is running."""
    if kind == "barge":
        mode = resolver().barge_mode()
        line = barge_cannot_run() if mode is None else mode
    else:
        on = dictation_on() if kind == "dictation" else is_on(kind, resolver().file_first_setting(SWITCHES[kind], ""))
        line = "on" if on else "off"
    print(line)
    noun = SWITCH_NOUNS[kind]
    if kind == "dictation":
        return dictate_status(root)
    entry = (read_json(root / "run" / "state.json", {}) or {}).get(kind)
    running = can_inspect() and procs.owned(entry)
    print(f"{noun}: running (process {entry['pid']})" if running else f"{noun}: not running")
    return 0


def barge_cannot_run():
    """voice_barge.CANNOT_RUN, read from its source: importing it would load numpy."""
    import ast

    tree = ast.parse((PATCHES / "voice_barge.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "CANNOT_RUN":
            return ast.literal_eval(node.value)
    raise RuntimeError("patches/voice_barge.py has no CANNOT_RUN")


class Stopped(Exception):
    pass


@contextlib.contextmanager
def forwarded_signals(get_child, stopping):
    def forward(signum, frame):
        child = get_child()
        if child is None:
            raise Stopped(signum)
        child.send_signal(signum)
        stopping.append(time.monotonic())

    previous = {}
    for signum in STOP_SIGNALS:
        with contextlib.suppress(ValueError, OSError):  # not the main thread
            previous[signum] = signal.signal(signum, forward)
    try:
        yield
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


TOOL_SETTINGS = ("VOICEMODE_TOOLS_ENABLED", "VOICEMODE_TOOLS_DISABLED", "VOICEMODE_TOOLS")
# Upstream's default (8.12 and 9.2) when none of TOOL_SETTINGS is set (tools/__init__.py), plus ours.
DEFAULT_TOOLS = "converse,service,voice_barge_tool"


def tool_selection():
    """Upstream loads only converse and service unless a tool setting says otherwise, which
    would hide the voice_barge tool (and voice_stop). With no setting in the environment or
    voicemode.env, voice-mode gets that default plus voice_barge_tool; any setting the user
    made is left alone."""
    if any(setting(name) is not None for name in TOOL_SETTINGS):
        return {}
    return {"VOICEMODE_TOOLS_ENABLED": DEFAULT_TOOLS}


CONTROL_CHANNEL = "VOICEMODE_CONTROL_CHANNEL_ENABLED"
STREAMING = "VOICEMODE_STREAMING_ENABLED"


def _on(name):
    return truthy(setting(name, ""))


def voice_mode_settings():
    """What voice-mode needs for the optional services, unless the user set it (environment
    or voicemode.env): the control channel whenever the pill, barge (true), push-to-talk or
    dictation (which reads whether the voice server is listening) is on
    (without it the trigger never sees `speaking`: 0 cuts, then 2 of 2 with it, controller's
    spoken test 2026-11-06), and buffered playback with barge (the trigger is inert while
    playback streams, docs/voice-barge-in/README.md). Natively the channel is the named pipe
    of patch_control_transport.py, which manifest.windows.json applies."""
    extra = {}
    wanted = [kind for kind in OPTIONAL if (dictation_on() if kind == "dictation"
                                            else _on(OPTIONAL_SETTINGS[kind]))]
    if wanted and setting(CONTROL_CHANNEL) is None:
        extra[CONTROL_CHANNEL] = "true"
    if _on(OPTIONAL_SETTINGS["barge"]) and setting(STREAMING) is None:
        extra[STREAMING] = "false"
    return extra


def launch(root):
    """The MCP command: the leased speech services (and the trigger and the listener when they are
    on), then voice-mode on stdio. On Windows the services belong to the voice host outside every
    chat; every HOST_CHECK seconds this connector starts it again if it ended anyway."""
    data, expected = manifest()
    runtime, current = configured_runtime(root, expected)
    if not current:
        print("voicemode-local: the native runtime is out of date; the previous one is used. "
              f'To update, run: "{sys.executable}" "{SCRIPT}" setup', file=sys.stderr, flush=True)
    check_models(runtime)
    profile = profile_of(root, runtime)
    child = None
    stopping = []
    try:
        with forwarded_signals(lambda: child, stopping):
            ports = ensure_speech(profile)
            env = runtime_environment(runtime, ports)
            # Upstream loads every .voicemode/voicemode.env walking up from its working folder;
            # from a WSL checkout that was the WSL setup's file. The label still gets the folder.
            # A relaunch under the runtime's Python runs in the install folder and passes the
            # client's folder on in VOICEMODE_CLIENT_FOLDER.
            env["VOICEMODE_CLIENT_FOLDER"] = client_folder(root)
            env.update(tool_selection())
            env.update(voice_mode_settings())
            child = start_in_job([str(venv_program(runtime, "voice-mode"))], connector_job(), env=env,
                                 cwd=str(runtime), **procs.connector_options())
            # If this launcher dies, its voice-mode keeps the lease alive until it ends too.
            sv_state.atomic_json(root / "run" / "clients" / str(os.getpid()),
                                 {"child": child.pid, "runtime": str(runtime),
                                  "control_channel": (env.get(CONTROL_CHANNEL) or "").strip().lower() == "true"})
            checked = time.monotonic()
            said = set()
            while True:
                try:
                    return child.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    if stopping and time.monotonic() - stopping[0] > STOP_TIMEOUT:
                        child.kill()
                    if procs.WINDOWS and time.monotonic() - checked >= sv_host.HOST_CHECK:
                        checked = time.monotonic()
                        host_backstop(profile, said)
    except Stopped as stopped:
        return 128 + stopped.args[0]
    finally:
        if child is not None and child.poll() is None:
            if WINDOWS:
                say([r for r in [procs.kill_tree(child.pid, STOP_TIMEOUT)] if r is not None])
            else:
                child.terminate()
                try:
                    child.wait(STOP_TIMEOUT)
                except subprocess.TimeoutExpired:  # it ignored the stop request: never left running
                    child.kill()
                    child.wait()
        leave(profile)


def serve(root, only=None):
    """The leased speech services alone, until stdin closes. Prints their ports as one JSON line.
    only=("stt",) (--stt-only): the lease asks for STT alone (the dictation helper)."""
    data, expected = manifest()
    runtime, _ = configured_runtime(root, expected)
    check_models(runtime)
    profile = profile_of(root, runtime)
    try:
        ports = ensure_speech(profile, helpers=False, only=only)
        print(json.dumps(ports), flush=True)
        sys.stdin.read()
        return 0
    finally:
        leave(profile)


def status(root):
    data, expected = manifest()
    runtime, current = configured_runtime(root, expected)
    check_models(runtime)
    state = read_json(root / "run/state.json", {}) or {}
    running = {kind: entry for kind, entry in state.items() if procs.owned(entry)}
    profile = profile_of(root, runtime)
    for kind in profile.services:
        if kind in running:
            spec = profile.services[kind]
            if not sv_services.check_service(spec.ready_kind, running[kind]["port"], spec.ready_path):
                raise RuntimeError(f"Local {kind.upper()} service unavailable at "
                                   f"http://{LOOPBACK}:{running[kind]['port']}{spec.ready_path}.")
    if running:
        print("Running: " + ", ".join(
            f"{kind} {LOOPBACK}:{e['port']}" if e.get("port") else kind for kind, e in running.items()) + ".")
    else:
        print("Not running; the services start with the voice connector.")
    for line in device_lines(running):
        print(line)
    print(f"Installed at {runtime}.")
    print(whisper_summary(whisper_record(runtime)))
    print(piper_summary(runtime))
    for line in helper_status_lines(root, state, running):
        print(line)
    use = disk_use(root)
    print(f"Disk: {use['root']:,} bytes in {root} (runtime {use['runtime']:,}, downloads "
          f"{use['downloads']:,}, Python {use['python']:,}; a hard-linked file counted once).")
    if not current:
        print("The runtime is out of date: run setup.")
        return 1
    return 0


def device_lines(running):
    """Where the running speech programs say they run; each in its own words, unknown said as such."""
    lines = []
    for kind, title in (("stt", "Speech recognition"), ("tts", "Speech")):
        if kind in running:
            entry = running[kind]
            found = (sv_devices.whisper_service_device(entry) if kind == "stt"
                     else sv_devices.speech_device(entry["port"]))
            where = {"card": "the graphics card", "processor": "the processor"}.get(found.device, "unknown")
            lines.append(f"{title} runs on: {where} ({found.detail}).")
    return lines


def pill_backend_alive():
    """A pill backend started by voice-mode (pill_autostart) has written its pid and still runs:
    the same check as pill_autostart.backend_alive, on the shared state folder. A check that
    fails is False: it must never stop status."""
    try:
        st = resolver()
        info = st._read_json(st._base(None) / "backend.json")
        pid = info.get("pid")
        return isinstance(pid, int) and bool(st._alive_same(pid, info.get("start"),
                                                            info.get("start_unknown") is True))
    except (OSError, ValueError, AttributeError):
        return False


def helper_status_lines(root, state, running):
    """One line per optional helper (pill, push-to-talk, interrupt by voice): "off" when its
    setting is off (a failure record of a helper that is off is not news), else running, or not
    running with the reason and next step vml_supervisor.failures recorded. A record that cannot
    be read is said as such; it never stops status."""
    records, problems = sv_failures.read(Path(root) / "run")
    unreadable = {p.data.get("helper"): p for p in problems}
    wanted = optional_services()
    lines = []
    for kind, title in STATUS_TITLES.items():
        if kind not in wanted:
            lines.append(f"{title}: off.")
            continue
        if kind == "dictation":
            lines.append(f"{title}: on; it runs on its own, not with the voice connector (see dictate status).")
            continue
        entry = running.get(kind)
        if entry is not None:
            lines.append(f"{title}: running (process {entry['pid']}).")
        elif kind == "pill" and pill_backend_alive():
            lines.append(f"{title}: running.")
        elif kind in records:
            record = records[kind]
            lines.append(f"{title}: not running: {record['reason'].rstrip('.')}. Next step: {record['next_step']}")
        elif kind in unreadable:
            lines.append(f"{title}: not running; its failure record could not be read "
                         f"({unreadable[kind].detail}).")
        elif any(kind in running for kind in SPEECH):
            lines.append(f"{title}: not running; no reason was recorded (see {Path(root) / 'run' / 'watch.log'}).")
        else:
            lines.append(f"{title}: not running; it starts with the voice connector.")
    return lines


def protected_folders():
    """(folder, also_inside): never deleted, nor any folder that holds one; with also_inside,
    nothing inside it either. The WSL pill's folder and FELIX's are never ours; the profile and
    LOCALAPPDATA hold everything else."""
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    found = [(local / "voicemode-local", True), *((f, True) for f in felix_roots())]
    found += [(f, False) for f in profile_folders()]
    return [(Path(os.path.abspath(f)), inside) for f, inside in found]


def remove_data(root):
    """Delete the install folder (install.ps1 -Uninstall -RemoveData), after stop. Refuses a
    protected folder, one inside a never-ours folder, one that holds a protected folder, and
    one that does not look like an install (no active.json or runtime folder)."""
    target = Path(os.path.abspath(root))
    for folder, also_inside in protected_folders():
        if _inside(folder, target) or (also_inside and _inside(target, folder)):
            raise VoiceError(f"Refusing to delete {target}: it is, holds or is inside {folder}.")
    if not target.exists():
        print(f"Nothing to delete at {target}.")
        return 0
    if not ((target / "active.json").is_file() or (target / RUNTIMES).is_dir()):
        raise VoiceError(f"Refusing to delete {target}: it is not an install folder "
                         "(no active.json or runtime folder).")
    helpers = dictation_runtimes(target)
    if helpers:
        records = ", ".join(str(record) for record, _ in helpers)
        raise VoiceError(f"Refusing to delete {target}: a dictation helper may still run from it.",
                         f'Run: "{sys.executable}" "{SCRIPT}" dictate off, then the uninstall again. '
                         f"If no helper runs, delete {records} first.")
    shutil.rmtree(target, ignore_errors=True)
    if target.exists():
        raise VoiceError(f"Could not delete all of {target}; a voice connector may still be using it.",
                         "Close Claude Code, then run the uninstall again.")
    print(f"Deleted {target}.")
    return 0


def default_root():
    if WINDOWS:
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "voicemode-local-native"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "voicemode-local-native"


def disk_use(root):
    """Bytes under the root and its runtime, downloads and python folders, each hard-linked
    file counted once per total."""
    totals = {}
    for key, folder in (("root", root), ("runtime", root / RUNTIMES), ("downloads", root / "downloads"),
                        ("python", root / "python")):
        seen, total = set(), 0
        for base, _, files in os.walk(folder):
            for name in files:
                try:
                    info = os.stat(os.path.join(base, name))
                except OSError:
                    continue
                if (info.st_dev, info.st_ino) not in seen:
                    seen.add((info.st_dev, info.st_ino))
                    total += info.st_size
        totals[key] = total
    return totals


def stable_python(root):
    """uv's minor-version link to its managed Python under the root
    (python\\cpython-3.12-windows-x86_64-none): uv moves it to each new patch release, so its
    path outlives runtime rebuilds, which a runtime's venv Python does not. None if absent."""
    data = json.loads(DEPENDENCIES.read_text(encoding="utf-8"))
    name = f"cpython-{data['python']}-windows-x86_64-none" if WINDOWS else f"cpython-{data['python']}"
    path = root / "python" / name / ("python.exe" if WINDOWS else "bin/python3")
    return path if path.is_file() else None


def info(root):
    """One JSON line for install.ps1."""
    record = read_json(root / "active.json")
    name = Path(str(record.get("runtime", ""))).name if isinstance(record, dict) else ""
    python = stable_python(root)
    print(json.dumps({"root": str(root), "runtime": str(root / RUNTIMES / name) if name else None,
                      "python": str(python) if python else None, "script": str(SCRIPT),
                      "default_root": str(default_root())}))
    return 0


def client_folder(root) -> str:
    """The folder the session label names. The real cwd of this launch wins; VOICEMODE_CLIENT_FOLDER
    counts only in a relaunch, which runs in the install folder and had the variable set by the
    relauncher of this same launch. Anywhere else the variable is inherited, possibly stale."""
    cwd = os.getcwd()
    inherited = os.environ.get("VOICEMODE_CLIENT_FOLDER")
    try:
        relaunched = Path(cwd).resolve() == Path(root).resolve()
    except OSError:
        relaunched = False
    return inherited if inherited and relaunched else cwd


def restart_with_runtime_python(root, args):
    """Reading other processes needs psutil, which the runtime has. None means carry on here.
    args: the command and its action, as given."""
    command = args[0]
    try:
        import psutil  # noqa: F401
        return None
    except ImportError:
        pass
    record = read_json(root / "active.json")
    name = Path(str(record.get("runtime", ""))).name if isinstance(record, dict) else ""
    python = venv_program(root / RUNTIMES / name, "python") if name else None
    if python is None or not python.is_file():
        if command == "stop":
            print("voicemode-local's native services are not running: nothing is set up here.")
            return 0
        return None  # the command itself reports what is missing
    # Only the inner launcher is in this job: its services and voice-mode go in jobs of their own.
    job = winjob.Job(silent_breakaway=True)
    # The flag after the command: a lease is alive while its launcher's command line holds
    # `voicemode_native.py launch`, so nothing may come between the two.
    flag = ["--allow-root-outside-profile"] if ALLOW_OUTSIDE else []
    # The install folder as its working folder, never the client's: Windows searches the
    # current folder first, and every child of the launcher would inherit it.
    env = dict(os.environ, VOICEMODE_NATIVE_ROOT=str(root))
    # The session label: launch reads it. This launch's own cwd, never one inherited from an older session.
    env["VOICEMODE_CLIENT_FOLDER"] = os.getcwd()
    child = start_in_job([str(python), str(SCRIPT), *args, *flag], job, cwd=str(root), env=env,
                         **procs.connector_options())
    return child.wait()


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["host"]:
        # The Windows voice host, started by vml_supervisor outside every chat with the profile
        # file as its one argument: it inherits nothing, so it resolves no root or settings here.
        if len(argv) != 2:
            print("usage: voicemode_native.py host <profile file>", file=sys.stderr)
            return 2
        return sv_host.host_main(Path(argv[1]))
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["setup", "launch", "serve", "status", "stop", "watch",
                                            "barge", "pill", "ptt", "dictate", "info", "remove-data"])
    parser.add_argument("action", nargs="?", choices=["on", "off", "auto", "status", "run"],
                        help="for barge, pill, ptt and dictate: on, off or status; barge also auto; "
                             "dictate also run (the helper on its own)")
    parser.add_argument("--allow-root-outside-profile", action="store_true",
                        help="accept a VOICEMODE_NATIVE_ROOT outside the profile and LOCALAPPDATA")
    parser.add_argument("--no-questions", action="store_true",
                        help="setup: ask nothing (VOICEMODE_WHISPER_GPU stays as it is, auto if unset)")
    parser.add_argument("--no-piper", action="store_true",
                        help="setup: write VOICEMODE_NATIVE_PIPER=false to voicemode.env and set up without Piper")
    parser.add_argument("--stt-only", action="store_true",
                        help="serve: lease speech recognition alone (the dictation helper)")
    parser.add_argument("--root", help="dictate run: the install folder (the sign-in entry passes it; "
                                       "else VOICEMODE_NATIVE_ROOT or the default)")
    args = parser.parse_args(argv)
    if (args.command in SWITCH_COMMANDS) != (args.action is not None):
        parser.error("on, off or status goes with barge, pill, ptt and dictate only, and they need one")
    if args.action == "auto" and args.command != "barge":
        parser.error("auto is for barge only")
    if args.action == "run" and args.command != "dictate":
        parser.error("run is for dictate only")
    if args.no_piper and args.command != "setup":
        parser.error("--no-piper goes with setup only")
    if args.stt_only and args.command != "serve":
        parser.error("--stt-only goes with serve only")
    if args.root is not None and (args.command, args.action) != ("dictate", "run"):
        parser.error("--root goes with dictate run only")
    if args.root is not None:
        # Checked like any root (native_root): Windows' process service and the sign-in entry
        # start dictate run with none of our environment.
        os.environ["VOICEMODE_NATIVE_ROOT"] = args.root
    global ALLOW_OUTSIDE
    ALLOW_OUTSIDE = args.allow_root_outside_profile
    try:
        root = native_root()
        if args.command == "info":
            return info(root)
        if args.command == "remove-data":  # never under the runtime it deletes
            return remove_data(root)
        if args.command == "dictate" and args.action == "run":
            # Needs no psutil: never restarted under the runtime's Python, never in a job.
            return dictate_run(root)
        if WINDOWS and args.command != "setup":
            restarted = restart_with_runtime_python(root, [args.command, *([args.action] if args.action else []),
                                                           *(["--stt-only"] if args.stt_only else [])])
            if restarted is not None:
                return restarted
        if args.command == "setup":
            if args.no_piper:
                # Written, not only passed: every launch reads it too, and a launch with Piper on
                # would find this runtime out of date.
                path = resolver().env_file()
                write_setting(path, PIPER_SETTING, "false")
                print(f"{PIPER_SETTING}=false in {path}.", file=sys.stderr, flush=True)
            if args.no_questions:
                offer_gpu(interactive=False)
            else:
                offer_gpu()
            setup(root)
            return 0
        if args.command == "stop":
            stop(root)
            return 0
        if args.command == "watch":
            return watch(root)
        if args.command in SWITCH_COMMANDS:
            return switch(root, SWITCH_COMMANDS[args.command], args.action)
        if args.command == "serve" and args.stt_only:
            return serve(root, only=("stt",))
        return {"launch": launch, "serve": serve, "status": status}[args.command](root)
    except OffNetwork as error:
        print(f"voicemode-local: {error}", file=sys.stderr)
        print("Next step: check the network or VPN and run setup again. Finished downloads are kept.",
              file=sys.stderr)
        return EXIT_OFF_NETWORK
    except VoiceError as error:
        print(f"voicemode-local: {error}", file=sys.stderr)
        if error.next_step:
            print(f"Next step: {error.next_step}", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"voicemode-local: {error}", file=sys.stderr)
        print(f"Next step: if this repeats, run setup again. {setup_step()}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

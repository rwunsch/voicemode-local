#!/bin/bash
# Run the Windows-only tests on real Windows, from WSL:
#   tests/test_control_transport_windows.py  the named-pipe transport
#   tests/test_voice_pill_windows.py         pill backend: liveness, lock, stdin, files
#   tests/test_apply_windows.py              patches/apply.py on pristine copies, compared
#                                            byte-for-byte with what Linux's apply.py made
#   tests/test_voicemode_native_windows.py   the native launcher: installs a runtime from
#                                            the lock into %TEMP%\vmn-*, serves on loopback,
#                                            launches voice-mode on stdio, stops; slow
#                                            (minutes), downloads unless VML_MODEL_SOURCE
#   tests/test_pill_windows_native_windows.py the pill window's native mode, started
#                                            hidden; shows a window for a few seconds
#   tests/test_ptt_listener_windows_native_windows.py  the push-to-talk listener's native
#                                            mode against a fake control server on a real
#                                            pipe; no keys are pressed or synthesised
#   tests/test_supervisor_winjob_windows.py  vml_supervisor.winjob: a child spawned with
#                                            breakaway leaves its parent's Job Object
#   tests/test_supervisor_host_windows.py    vml_supervisor.host: a host started through
#                                            Win32_Process.Create outlives the caller's job
#                                            (the full host test needs psutil, else it skips)
#   tests/test_heard_text_switch_patch.py    heard.py patched for 9.x: without fcntl it locks
#                                            with the real msvcrt (needs VM_SRC, else skips)
#   tests/test_dictation_windows.py          dictation's shortcut: RegisterHotKey of
#                                            ctrl+alt+shift+f19, a second process refused,
#                                            stop() ends the loop; no keys pressed or typed
#   tests/test_dictation_endpoint_windows.py dictation's status endpoint on a real pipe
#                                            (another user's refused), its real shortcut
#                                            ctrl+alt+shift+f19, one helper per install;
#                                            no microphone, nothing typed
#   tests/test_dictation_box_windows.py      the dictation helper's own word box: a real
#                                            click-through window shows for a moment at the
#                                            bottom of the screen, never takes the focus (a
#                                            test window holds it); nothing typed
#   tests/test_dictation_clipboard_windows.py the paste's own steps on the real clipboard:
#                                            sentinel text and the three markers set, the
#                                            previous clipboard put back; no Ctrl+V, no key
#                                            sent; the machine's clipboard restored after
#   tests/test_pill_takeover.py              the pill takeover's judging on Windows: the control
#                                            channel is a named pipe there (its WSL-driven
#                                            window tests skip: no wslpath)
#   tests/test_powershell_env.py             no PowerShell 7 PSModulePath reaches a 5.1 we start:
#                                            the Windows form of each check (the key dropped)
#
# Copies the modules they load and the test files into a fresh folder under the
# Windows temp dir (same patches/ + tests/ layout as the repo), runs pytest there
# with Windows Python, and deletes the folder on exit. No audio. The pill tests
# keep all state in pytest's tmp_path (VOICEMODE_BASE_DIR), never ~/.voicemode.
#
# Usage: tests/run_windows_transport_tests.sh [extra pytest args]
#   VML_WIN_PY overrides the interpreter (default: "py -3.14"); it needs pytest.
#   VM_SRC (old name VM812_SRC, still accepted), the pristine voice-mode sources (9.2.0 on
#   this branch), enables the apply.py
#   check and the heard tests; without it they skip (and fail when VOICEMODE_RELEASE_CHECK=1,
#   see tests/conftest.py). The files staged are test_apply_windows.py's SOURCES, read from
#   that file, so the two lists cannot drift apart again (B2 added three to one of them only).
#   VML_MODEL_SOURCE, a Windows folder of <sha256>\<file> (read only), seeds the
#   native test's pinned model downloads.
set -euo pipefail

REPO="$(dirname "$(dirname "$(readlink -f "$0")")")"
WIN_PY="${VML_WIN_PY:-py -3.14}"
VM_SRC="${VM_SRC:-${VM812_SRC:-}}"

WIN_TEMP="$(powershell.exe -NoProfile -Command '[IO.Path]::GetTempPath()' | tr -d '\r')"
DIR="$(wslpath -u "$WIN_TEMP")vml-transport-tests-$$-$(date +%s)"
mkdir -p "$DIR/patches" "$DIR/tests" "$DIR/scripts/windows"
cleanup() { rm -rf "$DIR"; }
trap cleanup EXIT

# The whole patch set: apply.py needs every script and module the manifest lists.
cp "$REPO/patches/"*.py "$REPO/patches/manifest.json" "$REPO/patches/manifest.windows.json" "$DIR/patches/"
# The native launcher and what it installs.
cp "$REPO/scripts/windows/voicemode_native.py" "$REPO/scripts/windows/dependencies.json" \
   "$REPO/scripts/windows/requirements.lock" "$DIR/scripts/windows/"
cp "$REPO/kokoro-onnx-server.py" "$REPO/piper-proxy.py" "$DIR/"
mkdir -p "$DIR/voices"
cp "$REPO/voices/piper-voices.json" "$DIR/voices/"
# The shared supervisor package, and the profile the native launcher builds over it.
mkdir -p "$DIR/vml_supervisor" "$DIR/vml_profiles"
cp "$REPO/vml_supervisor/"*.py "$DIR/vml_supervisor/"
cp "$REPO/vml_profiles/"*.py "$DIR/vml_profiles/"
# The pill window and its page, for its native mode; install.ps1 for its native mode.
cp "$REPO/pill-windows.ps1" "$REPO/install.ps1" "$REPO/ptt-listener-windows.ps1" "$DIR/"
# Read (not run) by test_pill_takeover.py: nothing but the voice server asks for a takeover.
cp "$REPO/voicemode-switch" "$DIR/"
mkdir -p "$DIR/ui"
cp -r "$REPO/ui/pill" "$DIR/ui/"
cp "$REPO/tests/pill_fake_backend.py" "$DIR/tests/"
cp "$REPO/tests/conftest.py" "$DIR/tests/"
PASS_ENV=""
for v in VML_MODEL_SOURCE VOICEMODE_RELEASE_CHECK; do
    if [ -n "${!v:-}" ]; then PASS_ENV="$PASS_ENV\$env:$v='${!v}'; "; fi
done
APPLY_ENV=""
if [ -n "$VM_SRC" ]; then
    mkdir -p "$DIR/vm812" "$DIR/expected/voice_mode"
    # tests/test_apply_windows.py SOURCES, as "<path in voice_mode> <flat name>" lines.
    SOURCES="$(python3 -c 'import ast, sys
for n in ast.parse(open(sys.argv[1], encoding="utf-8").read()).body:
    if isinstance(n, ast.Assign) and any(getattr(t, "id", None) == "SOURCES" for t in n.targets):
        for rel, name in ast.literal_eval(n.value).items(): print(rel, name)' "$REPO/tests/test_apply_windows.py")"
    [ -n "$SOURCES" ] || { echo "[windows-transport] no SOURCES in tests/test_apply_windows.py" >&2; exit 1; }
    while read -r rel name; do
        cp "$VM_SRC/$name" "$DIR/vm812/$name"
        mkdir -p "$(dirname "$DIR/expected/voice_mode/$rel")"
        cp "$DIR/vm812/$name" "$DIR/expected/voice_mode/$rel"
    done <<< "$SOURCES"
    python3 "$REPO/patches/apply.py" --package-dir "$DIR/expected/voice_mode" >/dev/null
    APPLY_ENV="\$env:VML_APPLY_SRC='$(wslpath -w "$DIR/vm812")'; \$env:VML_APPLY_EXPECTED='$(wslpath -w "$DIR/expected/voice_mode")'; \$env:VM_SRC='$(wslpath -w "$DIR/vm812")'; "
fi
TESTS_WIN=""
for t in test_control_transport_windows.py test_voice_pill_windows.py test_apply_windows.py \
         test_voicemode_native_windows.py test_pill_windows_native_windows.py \
         test_ptt_listener_windows_native_windows.py test_supervisor_winjob_windows.py \
         test_supervisor_host_windows.py test_heard_text_switch_patch.py test_pill_takeover.py \
         test_powershell_env.py test_dictation_windows.py test_dictation_endpoint_windows.py \
         test_dictation_box_windows.py test_dictation_clipboard_windows.py; do
    cp "$REPO/tests/$t" "$DIR/tests/"
    TESTS_WIN="$TESTS_WIN '$(wslpath -w "$DIR/tests/$t")'"
done
BASETEMP_WIN="$(wslpath -w "$DIR")\\tmp"   # pytest's tmp_path stays inside DIR

echo "[windows-transport] running in $(wslpath -w "$DIR")"
set +e
powershell.exe -NoProfile -Command \
    "\$env:PYTHONDONTWRITEBYTECODE='1'; $PASS_ENV$APPLY_ENV$WIN_PY -m pytest -q -p no:cacheprovider -rs --rootdir='$(wslpath -w "$DIR")' --basetemp='$BASETEMP_WIN' $TESTS_WIN $*; exit \$LASTEXITCODE"
rc=$?
set -e
echo "[windows-transport] exit $rc; removing $(wslpath -w "$DIR")"
exit $rc

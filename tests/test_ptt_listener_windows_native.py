"""ptt-listener-windows.ps1's native mode (no WSL relay), checked from Linux.

Static checks of the script, and checks that run it where powershell.exe is reachable
(WSL): the native and relay parameters cannot be mixed, and a sender that cannot start
fails plainly. Nothing here presses a key: -SendAction calls the listener's send
function directly. The sender (patches/ptt_control_client.py --stdin) is tested in
tests/test_ptt_control_client.py; the real named pipe in
tests/test_ptt_listener_windows_native_windows.py, on Windows.
"""
import re
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PS1 = REPO / "ptt-listener-windows.ps1"
TEXT = PS1.read_text(encoding="utf-8")

needs_powershell = pytest.mark.skipif(shutil.which("powershell.exe") is None or shutil.which("wslpath") is None,
                                      reason="needs powershell.exe (WSL)")


def test_script_is_ascii():
    # Windows PowerShell 5.1 reads a file without a BOM as the ANSI code page.
    TEXT.encode("ascii")


def test_relay_mode_keeps_its_defaults_and_wire_format():
    assert re.search(r"\[int\]\$Port = 8765\b", TEXT)
    assert re.search(r'\[string\]\$RelayHost = "127\.0\.0\.1"', TEXT)
    # -HoldThresholdMs is still accepted (an old shortcut may pass it) but no longer used.
    assert re.search(r"\[int\]\$HoldThresholdMs = 0\b", TEXT)
    # Relay mode logs into the WSL home when no -LogPath is given (found with wslpath).
    assert 'Join-Path $WslHome ".voicemode\\logs\\ptt-listener.log"' in TEXT
    # The relay speaks {"action": ...} lines over TCP, as patches/ptt_relay.py reads them.
    assert "('{\"action\": \"' + $Action + '\"}' + \"`n\")" in TEXT
    assert "New-Object System.Net.Sockets.TcpClient" in TEXT


def test_native_mode_has_its_own_parameters():
    for name in ("SenderExe", "SenderArgs", "LogPath"):
        assert re.search(r"\[string\]\$" + name + r"\b", TEXT), name
    assert re.search(r"\[string\[\]\]\$SendAction\b", TEXT)
    assert '[string]$SenderArgs = "-m voice_mode.ptt_control_client --stdin"' in TEXT


def test_native_mode_is_chosen_by_the_sender():
    assert re.search(r"\$Native\s*=\s*\[bool\]\$SenderExe\b", TEXT)


def test_the_mapping_and_the_pipe_stay_in_python():
    # One mapping (ptt_control_client.COMMANDS) and one pipe client with the owner check
    # (control_transport). Pipe and token code next to the key polling was quarantined by
    # Windows Defender as malicious on 2026-11-07: it must not come back into this script.
    code = re.sub(r"<#.*?#>", "", TEXT, flags=re.S)
    code = "\n".join(line for line in code.splitlines() if not line.lstrip().startswith("#"))
    for needle in ('"skip_forward"', '"hold_end"', "NamedPipeClientStream", "CreateFileW", "OpenProcessToken",
                   "GetTokenInformation", "advapi32", "\\\\.\\pipe"):
        assert needle not in code, needle


def test_native_mode_drops_the_press_probe():
    probe = TEXT.index('Send-Action "press"')
    guard = TEXT.rindex("if (-not $Native)", 0, probe)
    assert TEXT.count("{", guard, probe) - TEXT.count("}", guard, probe) == 1, "the probe is not inside the guard"


def test_the_sender_is_told_the_outcome_words_the_client_answers():
    client = (REPO / "patches" / "ptt_control_client.py").read_text(encoding="utf-8")
    for word in ("sent", "none", "no-channel", "busy"):
        assert f'"{word}"' in TEXT and f'"{word}"' in client, word


# A settings file that never exists, so no run reads the real WSL ~/.voicemode/voicemode.env.
NO_SETTINGS = Path(tempfile.gettempdir()) / f"vml-test-no-such-{uuid.uuid4().hex}" / "voicemode.env"


def _ps(*args, timeout=60):
    if "-SettingsPath" not in args:
        args = (*args, "-SettingsPath", _win(NO_SETTINGS))
    script = subprocess.run(["wslpath", "-w", str(PS1)], capture_output=True, text=True).stdout.strip()
    return subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script, *args],
                          capture_output=True, text=True, timeout=timeout)


def _win(path):
    return subprocess.run(["wslpath", "-w", str(path)], capture_output=True, text=True).stdout.strip()


def test_every_run_passes_a_settings_file_that_is_not_the_real_one(monkeypatch):
    """Without -SettingsPath a relay-mode run reads the real WSL ~/.voicemode/voicemode.env."""
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: calls.append(argv) or
                        subprocess.CompletedProcess(argv, 0, "C:\\x", ""))
    _ps("-Port", "9", "-SendAction", "short_press")
    argv = calls[-1]
    assert "-SettingsPath" in argv and argv[argv.index("-SettingsPath") + 1], argv   # "" would read the real one
    _ps("-SettingsPath", "C:\\given.env")
    assert calls[-1].count("-SettingsPath") == 1 and "C:\\given.env" in calls[-1], calls[-1]


@needs_powershell
@pytest.mark.parametrize("extra", [["-SenderExe", "python.exe", "-RelayHost", "127.0.0.1"],
                                   ["-SenderExe", "python.exe", "-Port", "8765"],
                                   ["-SenderExe", "python.exe", "-TokenPath", r"C:\x.token"],
                                   ["-SenderArgs", "-m x"]])
def test_native_and_relay_parameters_do_not_mix(extra):
    done = _ps(*extra, "-SendAction", "short_press")
    assert done.returncode == 2, done.stdout + done.stderr
    assert "-SenderExe" in done.stdout


@needs_powershell
def test_a_sender_that_cannot_start_is_reported_not_thrown(tmp_path):
    log = tmp_path / "ptt.log"
    done = _ps("-SenderExe", r"C:\no\such\python.exe", "-LogPath", _win(log),
               "-SendAction", "short_press,hold_start")
    assert done.returncode == 0 and done.stderr == "", done.stdout + done.stderr
    text = log.read_text(encoding="utf-8-sig")
    assert text.count("control pipe failed:") == 1, text  # logged once, not per key
    assert "short_press sent=False" in text and "hold_start sent=False" in text


# --- the key rule (Robert, 2026-11-07): down opens the mic, a release within 0.8 s stops ---

def _code():
    code = re.sub(r"<#.*?#>", "", TEXT, flags=re.S)
    return "\n".join(line for line in code.splitlines() if not line.lstrip().startswith("#"))


def test_tap_max_is_one_named_constant_of_800_ms():
    assert re.search(r"\[int\]\$TapMaxMs = 800\b", TEXT)
    assert "-ge $TapMaxMs" in _code()


def test_key_down_sends_hold_start_without_waiting():
    code = _code()
    down = code.index("if ($isDown -and -not $down)")
    up = code.index("elseif (-not $isDown -and $down)")
    assert 'Send-Action "hold_start"' in code[down:up]
    assert "$HoldThresholdMs" not in code[down:]  # no threshold in the key loop


def test_release_maps_through_one_function():
    code = _code()
    fn = code[code.index("function Get-ReleaseAction"):]
    fn = fn[:fn.index("\n}") + 2]
    assert '"hold_release"' in fn and '"short_press"' in fn and "-ge $TapMaxMs" in fn
    up = code[code.index("elseif (-not $isDown -and $down)"):]
    assert "Get-ReleaseAction" in up[:up.index("\n        }")]


def test_native_mode_warms_the_sender_before_the_first_key():
    code = _code()
    loop = code.index("while ($true)")
    warm = code.index('Invoke-Sender "warm"')
    assert code.index("Start-Sender", code.index("if ($Native) {\n    try {")) < warm < loop
    client = (REPO / "patches" / "ptt_control_client.py").read_text(encoding="utf-8")
    assert '"warm"' in client and '"ready"' in client


@needs_powershell
@pytest.mark.parametrize("keys,expected", [("0:down,500:up", ["hold_start", "short_press"]),
                                           ("0:down,1200:up", ["hold_start", "hold_release"]),
                                           ("0:down,800:up", ["hold_start", "hold_release"])])
def test_replayed_keys_map_like_every_other_listener(tmp_path, keys, expected):
    log = tmp_path / "ptt.log"
    done = _ps("-Port", "9", "-LogPath", _win(log), "-ReplayKeys", keys)
    assert done.returncode == 0, done.stdout + done.stderr
    sent = re.findall(r"replay (\w+) sent=", log.read_text(encoding="utf-8-sig"))
    assert sent == expected


def test_the_focus_pattern_is_a_parameter_with_todays_default():
    # FELIX 2026-11-11: the Copilot app is github.exe, so push-to-talk never fired there.
    text = TEXT
    assert "[string]$FocusPattern = 'WindowsTerminal|powershell|pwsh|wsl|conhost|cmd|alacritty|wezterm|Code'" in text
    assert "$p.ProcessName -match $FocusPattern" in text
    assert "$TerminalProcessPattern" not in text


# --- Talos review 2026-11-12: the relay token, and a tap behind a slow send ---

def test_relay_mode_reads_the_token_from_the_wsl_home_by_default():
    assert re.search(r"\[string\]\$TokenPath = \"\"", TEXT)
    assert 'Join-Path $WslHome ".voicemode\\ptt-relay.token"' in TEXT


def test_relay_mode_sends_the_token_line_first():
    code = _code()
    fn = code[code.index("function Send-RelayAction"):]
    fn = fn[:fn.index("\n}") + 2]
    assert '("token " + $token + "`n")' in fn
    assert fn.index("Get-RelayToken") < fn.index("TcpClient")  # no token, no connection


def test_key_down_does_not_wait_for_the_hold_start_reply():
    """A cold native sender took 0.97 s to answer hold_start. The key loop used to
    wait for it, so a tap released meanwhile was measured after the send and
    counted as a hold. hold_start's reply is now collected at the next send."""
    code = _code()
    down = code.index("if ($isDown -and -not $down)")
    up = code.index("elseif (-not $isDown -and $down)")
    assert 'Send-Action "hold_start" -NoWait' in code[down:up]
    release = code[up:]
    assert release.index("$heldMs =") < release.index("Send-Action")


def test_a_reply_left_pending_is_collected_before_the_next_write():
    code = _code()
    fn = code[code.index("function Invoke-Sender"):]
    fn = fn[:fn.index("\n}") + 2]
    assert fn.index("$script:Pending") < fn.index("StandardInput.WriteLine")
    assert "$NoWait" in fn


@needs_powershell
def test_an_unreadable_token_is_logged_once_and_nothing_is_sent(tmp_path):
    log = tmp_path / "ptt.log"
    done = _ps("-Port", "9", "-LogPath", _win(log), "-TokenPath", _win(tmp_path / "missing.token"),
               "-SendAction", "short_press,hold_start")
    assert done.returncode == 0, done.stdout + done.stderr
    text = log.read_text(encoding="utf-8-sig")
    assert text.count("relay token not readable") == 1, text
    assert "short_press sent=False" in text and "hold_start sent=False" in text


def _load_relay():
    import importlib.util
    spec = importlib.util.spec_from_file_location("vml_ptt_relay_ps", REPO / "patches" / "ptt_relay.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@needs_powershell
def test_relay_mode_reaches_a_real_relay_with_the_token(tmp_path):
    """End to end from Windows: the script reads the token file and the relay in WSL
    (bound to 0.0.0.0, as the docs say) accepts and forwards its actions."""
    import threading
    import time
    relay = _load_relay()
    token_file = tmp_path / "ptt-relay.token"
    token = relay.load_or_create_token(token_file)

    class Client:
        sent = []

        def action_outcome(self, action):
            self.sent.append(action)
            return "sent"

    client = Client()
    srv = relay.make_server("0.0.0.0", 0, token=token, client=client)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        log = tmp_path / "ptt.log"
        done = _ps("-Port", str(srv.server_address[1]), "-LogPath", _win(log),
                   "-TokenPath", _win(token_file), "-SendAction", "short_press,hold_start")
        assert done.returncode == 0, done.stdout + done.stderr
        end = time.monotonic() + 5
        while len(client.sent) < 2 and time.monotonic() < end:
            time.sleep(0.05)
    finally:
        srv.shutdown()
        srv.server_close()
    assert client.sent == ["short_press", "hold_start"], log.read_text(encoding="utf-8-sig")


def test_relay_mode_finds_the_wsl_home_instead_of_one_machines_path():
    # The token (and the log) defaulted to \\wsl.localhost\Ubuntu\home\wunsch: relay mode
    # needs the token now, so any other user or distro was broken by default.
    assert "home\\wunsch" not in TEXT
    assert "function Get-WslHome" in TEXT
    assert "wslpath -w" in TEXT
    body = TEXT.split("function Get-WslHome", 1)[1].split("\nfunction ", 1)[0]
    assert "WaitForExit(" in body and "ReadToEnd()" not in body   # a stalled WSL cannot hang it


def test_a_wsl_home_not_found_at_start_is_looked_up_again():
    # Final review I1: on a cold WSL boot the 10 s lookup can fail once, and the token path
    # stayed empty until the listener restarted: push-to-talk dead after login.
    body = TEXT.split("function Get-RelayToken", 1)[1].split("\nfunction ", 1)[0]
    assert "Get-WslHome" in body and "WslHomeTried" in body and "-ge 30" in body
    assert "$script:TokenPath = Join-Path" in body


# --- Task 7: the talk key is a setting (VOICEMODE_PTT_KEY), matched exactly --------------------
# Replay "<ms>:held:<keys>" says which keys are down from then on ("" = none); it goes through
# the same test the key loop uses, so these runs check the real matching, not a copy of it.

def _replayed(tmp_path, keys, *extra, env=None):
    import os
    import uuid
    log = tmp_path / f"ptt-{uuid.uuid4().hex}.log"   # one log per run: Log appends
    run_env = None
    if env is not None:
        run_env = {**os.environ, **env, "WSLENV": ":".join(env)}
    if "-SettingsPath" not in extra:   # never the real WSL ~/.voicemode/voicemode.env
        extra = (*extra, "-SettingsPath", _win(tmp_path / "no-such-voicemode.env"))
    script = subprocess.run(["wslpath", "-w", str(PS1)], capture_output=True, text=True).stdout.strip()
    done = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script,
                           "-Port", "9", "-LogPath", _win(log), *extra, "-ReplayKeys", keys],
                          capture_output=True, text=True, timeout=60, env=run_env)
    assert done.returncode == 0, done.stdout + done.stderr
    text = log.read_text(encoding="utf-8-sig")
    return re.findall(r"replay (\w+) sent=", text), text


@needs_powershell
@pytest.mark.parametrize("keys,expected", [
    ("0:held:ctrl+space,1200:held:", ["hold_start", "hold_release"]),
    ("0:held:ctrl+shift+space,1200:held:", []),      # the bug: this talked
    ("0:held:ctrl+alt+space,1200:held:", []),        # dictation's default: this talked
    ("0:held:ctrl+win+space,1200:held:", []),
    ("0:held:space,1200:held:", []),
    ("0:held:ctrl+space,500:held:ctrl,900:held:", ["hold_start", "short_press"]),   # Space up ends it
    ("0:held:ctrl+space,500:held:ctrl+shift+space,1200:held:", ["hold_start", "hold_release"]),
    # Fix round 1: letting go of the extra modifier first is not a fresh press of Ctrl+Space
    ("0:held:ctrl+alt+space,300:held:ctrl+space,1500:held:", []),
    ("0:held:ctrl+shift+space,300:held:ctrl+space,1500:held:", []),
    # ... also when a required modifier was missing too: Alt+Space, press Ctrl, let go of Alt
    ("0:held:alt+space,300:held:ctrl+alt+space,500:held:ctrl+space,1700:held:", []),
    ("0:held:alt+space,300:held:ctrl+space,1500:held:", []),   # both changed between two polls
    # ... and Space down before Ctrl (Ctrl missing) is not a press of Ctrl+Space either
    ("0:held:space,300:held:ctrl+space,1500:held:", []),
    # ... but Space let go and pressed again is one
    ("0:held:ctrl+alt+space,300:held:ctrl+space,400:held:ctrl,500:held:ctrl+space,1700:held:",
     ["hold_start", "hold_release"]),
    ("0:held:ctrl+alt+space,300:held:,400:held:ctrl+space,1600:held:", ["hold_start", "hold_release"]),
    # a required modifier let go ends a hold (as before)
    ("0:held:ctrl+space,1000:held:space,1100:held:", ["hold_start", "hold_release"]),
])
def test_ctrl_space_is_matched_exactly(tmp_path, keys, expected):
    sent, text = _replayed(tmp_path, keys)
    assert sent == expected
    assert "talk key Ctrl+Space" in text


@needs_powershell
def test_the_talk_key_parameter_and_setting_f9(tmp_path):
    sent, text = _replayed(tmp_path, "0:held:f9,1200:held:", "-TalkKey", "f9")
    assert sent == ["hold_start", "hold_release"] and "talk key F9" in text
    sent, _ = _replayed(tmp_path, "0:held:ctrl+space,1200:held:", "-TalkKey", "f9")
    assert sent == []
    sent, text = _replayed(tmp_path, "0:held:f9,1200:held:", env={"VOICEMODE_PTT_KEY": "f9"})
    assert sent == ["hold_start", "hold_release"] and "talk key F9" in text


@needs_powershell
def test_an_invalid_talk_key_is_ctrl_space_and_the_log_says_why(tmp_path):
    sent, text = _replayed(tmp_path, "0:held:ctrl+space,1200:held:", env={"VOICEMODE_PTT_KEY": "ctrl+bogus"})
    assert sent == ["hold_start", "hold_release"]
    assert "VOICEMODE_PTT_KEY" in text and "'bogus' is not a key name" in text
    assert "using Ctrl+Space" in text and "talk key Ctrl+Space" in text


# Fix round 1, point 4: in WSL relay mode the listener is started from the Windows Startup
# folder (voicemode-ptt.cmd, no -TalkKey) with only the Windows environment, so it reads
# VOICEMODE_PTT_KEY from the WSL ~/.voicemode/voicemode.env, as the Pill does.
@needs_powershell
def test_relay_mode_reads_the_talk_key_from_voicemode_env(tmp_path):
    env_file = tmp_path / "voicemode.env"
    env_file.write_text('\ufeff# push-to-talk\nVOICEMODE_PTT_KEY=ctrl+space\n'
                        'export VOICEMODE_PTT_KEY="f9"\r\n', encoding="utf-8")
    sent, text = _replayed(tmp_path, "0:held:f9,1200:held:", "-SettingsPath", _win(env_file))
    assert sent == ["hold_start", "hold_release"] and "talk key F9" in text
    # the environment wins over the file, and -TalkKey over both (as patches/hotkeys reads it)
    sent, text = _replayed(tmp_path, "0:held:f9,1200:held:", "-SettingsPath", _win(env_file),
                           env={"VOICEMODE_PTT_KEY": "ctrl+space"})
    assert sent == [] and "talk key Ctrl+Space" in text
    sent, text = _replayed(tmp_path, "0:held:f10,1200:held:", "-SettingsPath", _win(env_file),
                           "-TalkKey", "f10")
    assert sent == ["hold_start", "hold_release"] and "talk key F10" in text


@needs_powershell
def test_an_invalid_talk_key_in_voicemode_env_is_ctrl_space_and_said(tmp_path):
    env_file = tmp_path / "voicemode.env"
    env_file.write_text("VOICEMODE_PTT_KEY=ctrl+bogus\n", encoding="utf-8")
    sent, text = _replayed(tmp_path, "0:held:ctrl+space,1200:held:", "-SettingsPath", _win(env_file))
    assert sent == ["hold_start", "hold_release"]
    assert "'bogus' is not a key name" in text and "talk key Ctrl+Space" in text


def test_relay_mode_finds_voicemode_env_in_the_wsl_home():
    code = _code()
    assert 'Join-Path $WslHome ".voicemode\\voicemode.env"' in code
    assert "-not $Native" in code[code.index("function Resolve-SettingsPath"):][:800]


@needs_powershell
def test_the_raw_talk_key_in_the_log_is_capped_at_40_characters(tmp_path):
    _, log = _replayed(tmp_path, "0:up", "-TalkKey", "ctrl+" + "x" * 200)
    assert "VOICEMODE_PTT_KEY:" in log and "using Ctrl+Space" in log
    assert "x" * 41 not in log
    _, log = _replayed(tmp_path, "0:up", "-TalkKey", "ctrl+alt+" + "z" * 200 + "+space")
    assert "z" * 41 not in log and "VOICEMODE_PTT_KEY:" in log


@needs_powershell
@pytest.mark.parametrize("text", ["Ctrl + Alt+SPACE", "control+option+space", "win+k", "f24", "shift+f1",
                                  "ctrl+shift+7", '"f9"', "space", "a", "ctrl", "ctrl+ctrl+space",
                                  "ctrl+a+b", "f25", "ctrl++space", "banana"])
def test_the_script_reads_a_key_as_hotkeys_py_does(tmp_path, text):
    import sys
    sys.path.insert(0, str(REPO / "patches"))
    try:
        import hotkeys
    finally:
        sys.path.pop(0)
    hk, problem = hotkeys.talk_key(text)
    _, log = _replayed(tmp_path, "0:up", "-TalkKey", text)
    assert ("talk key " + "+".join(hotkeys.shown(hk))) in log
    assert (" is not a key name" in log or "VOICEMODE_PTT_KEY:" in log) == bool(problem), log


def test_the_key_loop_and_the_replay_share_one_test():
    code = _code()
    loop = code[code.index("while ($true)"):]
    assert "Test-TalkKeyDown" in loop[:loop.index("if ($isDown -and -not $down)")]
    replay = code[code.index("if ($ReplayKeys)"):code.index("if ($SendAction.Count -gt 0)")]
    assert "Test-TalkKeyDown" in replay

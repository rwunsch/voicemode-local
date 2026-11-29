#!/usr/bin/env python3
"""Give each voice session a distinguishable name in the conch.

The gap
=======
voice-mode 9.2.0 names each session in the conch by ``_conch_agent_name`` (#556, our
PR): ``VOICEMODE_SESSION_NAME``, else the project folder's basename, else ``"converse"``.
Both the holder (``Conch(agent_name=resolved_agent_name)``) and the queued waiter
(``agent=resolved_agent_name``) take that name. It does not know the names a session is
given elsewhere, so two sessions in one repo look alike in ``voicemode conch status``.

The fix
=======
Fold our name sources into ``_conch_agent_name``, in priority order:

  1. ``VOICEMODE_SESSION_NAME`` -- explicit launch-time override, always wins.
  2. The name the user gave the Claude session, from Claude Code's
     ``~/.claude/sessions/<pid>.json`` (``nameSource`` "user"), matched by session id.
  3. ``~/.voicemode/session_names/<CLAUDE_CODE_SESSION_ID>.txt`` -- the label the
     agent writes at voice-mode start. The MCP server inherits the same session
     id at spawn, so it keys on its own environment with no plumbing.
  4. A GitHub Copilot app chat's title (``workspace.yaml`` ``name:``), else its chat folder.
  5. The current directory's basename -- a decent default (the repo name).
  6. ``"converse"`` -- upstream's value, if even the cwd is unavailable.

The resolver is our module-level ``_vml_session_name()`` (the voice pill's label uses it
too, so the pill and the conch say the same name), inserted just above
``_conch_agent_name``, whose body becomes ``return _vml_session_name()``. Its one caller
passes ``os.getcwd()`` (or None) as ``project_path``; step 5 reads the cwd itself, so
nothing is lost. Every step is best-effort and can never raise into the voice path: a bad
label must not cost you a turn. On native Windows, patch_native_client_folder.py then
changes step 5's line to prefer VOICEMODE_CLIENT_FOLDER.

Anchors verified against voice-mode 9.2.0 (2026-11-29). On 8.12.0 (hardcoded
``agent_name="converse"``, no ``_conch_agent_name``) it reports drift: this branch is for
9.2.0. Idempotent; fails loudly on drift.

Usage: patch_session_name.py [<path-to-converse.py>]
"""
import sys
from pathlib import Path

MARKER = "voicemode-local session name"

# Third step: the name the user gave the Claude session (/rename or a launch name), read
# from Claude Code's own ~/.claude/sessions/<pid>.json, matched by session id. Its own
# marker, so venvs patched earlier pick it up. Internal Claude Code file: any surprise falls
# through to the next step. Robert, 2026-11-05: the session's name when set, else the folder.
CLAUDE_NAME_MARKER = "voicemode-local claude session name"
A_CLAUDE_NAME = (
    "        sid = _os.getenv(\"CLAUDE_CODE_SESSION_ID\")\n"
    "        if sid:\n"
)
R_CLAUDE_NAME = (
    "        sid = _os.getenv(\"CLAUDE_CODE_SESSION_ID\")\n"
    "        try:  # voicemode-local claude session name\n"
    "            import json as _json\n"
    "            _cfg = _os.getenv(\"CLAUDE_CONFIG_DIR\") or _os.path.expanduser(\"~/.claude\")\n"
    "            _dir = _Path(_cfg) / \"sessions\"\n"
    "            _parent = _dir / f\"{_os.getppid()}.json\"\n"
    "            for _f in [_parent] + (sorted(_dir.glob(\"*.json\")) if sid else []):\n"
    "                try:\n"
    "                    _rec = _json.loads(_f.read_text())\n"
    "                except (OSError, ValueError):\n"
    "                    continue\n"
    "                if not isinstance(_rec, dict) or (sid and _rec.get(\"sessionId\") != sid):\n"
    "                    continue\n"
    "                _name = _rec.get(\"name\")\n"
    "                if _rec.get(\"nameSource\") == \"user\" and isinstance(_name, str) and _name.strip():\n"
    "                    return _name.strip()[:64]\n"
    "                break\n"
    "        except Exception:  # noqa: BLE001\n"
    "            pass\n"
    "        if sid:\n"
)
# Fourth step: a GitHub Copilot app chat's title (2026-11-11, Robert: yes). Copilot gives each
# MCP connector COPILOT_AGENT_SESSION_ID (its session-state/<id> folder) and
# COPILOT_SESSION_CWD (<COPILOT_HOME>/chats/<date>/<slug>); the title is `name:` in
# session-state/<id>/workspace.yaml, re-read on every call because Copilot renames chats.
# Else the chat folder's slug. Reported by FELIX-voice from Robert's laptop (n=2 chats).
COPILOT_NAME_MARKER = "voicemode-local copilot chat name"
A_COPILOT_NAME = (
    "        cwd = _Path(_os.getcwd()).name\n"
)
R_COPILOT_NAME = (
    "        try:  # voicemode-local copilot chat name\n"
    "            _chat = _os.getenv(\"COPILOT_SESSION_CWD\")\n"
    "            _csid = _os.getenv(\"COPILOT_AGENT_SESSION_ID\") or \"\"\n"
    "            _home = _os.getenv(\"COPILOT_HOME\") or (str(_Path(_chat).parents[2]) if _chat else \"\")\n"
    "            if _home and _csid and _Path(_csid).name == _csid and _csid not in (\".\", \"..\"):\n"
    "                _ws = _Path(_home) / \"session-state\" / _csid / \"workspace.yaml\"\n"
    "                try:\n"
    "                    _text = _ws.read_text(encoding=\"utf-8\")\n"
    "                except (OSError, ValueError):\n"
    "                    _text = \"\"\n"
    "                _title = None\n"
    "                try:  # real YAML: block scalars, escaped quotes (pyyaml is a voice-mode dependency)\n"
    "                    import yaml as _yaml\n"
    "                    _doc = _yaml.safe_load(_text) if _text else None\n"
    "                    _n = _doc.get(\"name\") if isinstance(_doc, dict) else None\n"
    "                    if _n is not None and not isinstance(_n, (dict, list)):\n"
    "                        _title = \" \".join(str(_n).split())\n"
    "                except Exception:  # noqa: BLE001 - unparsable: the plain line, as before\n"
    "                    for _line in _text.splitlines():\n"
    "                        if _line.startswith(\"name:\"):\n"
    "                            _title = _line[5:].strip().strip(\"\\\"'\").strip()\n"
    "                            break\n"
    "                if _title:\n"
    "                    return _title[:64]\n"
    "            if _chat and _Path(_chat).name:\n"
    "                return _Path(_chat).name[:64]\n"
    "        except Exception:  # noqa: BLE001\n"
    "            pass\n"
    "        cwd = _Path(_os.getcwd()).name\n"
)
# _conch_agent_name as 9.2.0 ships it (tools/converse.py:3120-3136): its body is replaced.
A_AGENT_DEF = "\ndef _conch_agent_name(project_path: Optional[str]) -> str:\n"
A_AGENT_BODY = (
    "    name = os.environ.get(\"VOICEMODE_SESSION_NAME\", \"\").strip()\n"
    "    if name:\n"
    "        return name\n"
    "    if project_path:\n"
    "        base = os.path.basename(os.path.normpath(project_path))\n"
    "        if base:  # empty for a filesystem root\n"
    "            return base\n"
    "    return \"converse\"\n"
)
R_AGENT_BODY = (
    "    # VOICEMODE_SESSION_NAME, the Claude session's user-set name, the session-label\n"
    "    # file, the Copilot chat title, then the folder: project_path is os.getcwd() at\n"
    "    # the one caller, which _vml_session_name reads itself.\n"
    "    return _vml_session_name()  # voicemode-local session name\n"
)

HELPER_SRC = '''

def _vml_session_name() -> str:
    """Resolve a human-meaningful name for this session's conch entry.

    voicemode-local session name. Upstream's _conch_agent_name knows only the env
    override and the folder, so sessions in one repo look alike in `voicemode conch status`.

    Order: VOICEMODE_SESSION_NAME env > the Claude session's user-set name >
    ~/.voicemode/session_names/<session id>.txt > the Copilot chat title > cwd basename >
    "converse". Never raises -- a label is a convenience and must not cost the caller a turn.
    """
    import os as _os
    from pathlib import Path as _Path
    try:
        name = _os.getenv("VOICEMODE_SESSION_NAME")
        if name and name.strip():
            return name.strip()[:64]
        sid = _os.getenv("CLAUDE_CODE_SESSION_ID")
        if sid:
            base = _Path(_os.path.expanduser("~/.voicemode")) / "session_names"
            try:
                label = (base / f"{sid}.txt").read_text().strip()
                if label:
                    return label[:64]
            except OSError:
                pass
        cwd = _Path(_os.getcwd()).name
        if cwd:
            return cwd[:64]
    except Exception:  # noqa: BLE001 - a label must never break the voice path
        pass
    return "converse"

'''


def _read(target: Path):
    """The file as LF text, and whether it used CRLF. UTF-8 whatever the locale."""
    text = target.read_bytes().decode("utf-8")
    return text.replace("\r\n", "\n"), "\r\n" in text


def _write(target: Path, text: str, crlf: bool) -> None:
    """Write UTF-8 in the file's own line endings."""
    target.write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))


def apply(target: Path) -> int:
    src, crlf = _read(target)
    if MARKER in src and CLAUDE_NAME_MARKER in src and COPILOT_NAME_MARKER in src:
        print(f"  already patched: {target}")
        return 0

    out = src
    if MARKER not in out:
        for name, anchor in (("_conch_agent_name definition", A_AGENT_DEF),
                             ("_conch_agent_name body", A_AGENT_BODY)):
            count = out.count(anchor)
            if count != 1:
                print(
                    f"ANCHOR DRIFT: '{name}' matched {count} times (expected 1) in "
                    f"{target}. Upstream converse.py changed — update "
                    f"patches/patch_session_name.py.",
                    file=sys.stderr,
                )
                return 1
        start = out.index(A_AGENT_DEF)
        body = out.index(A_AGENT_BODY)
        if out.find("\ndef ", start + 1, body) != -1 or out.find("\nasync def ", start + 1, body) != -1:
            print(
                f"ANCHOR DRIFT: '_conch_agent_name body' is not inside _conch_agent_name in "
                f"{target}. Update patches/patch_session_name.py.",
                file=sys.stderr,
            )
            return 1
        out = out[:body] + R_AGENT_BODY + out[body + len(A_AGENT_BODY):]
        # The helper at module level, immediately before _conch_agent_name.
        out = out[:start] + "\n" + HELPER_SRC.rstrip("\n") + "\n" + out[start:]

    if CLAUDE_NAME_MARKER not in out and "\ndef _vml_session_name() -> str:" in out:
        count = out.count(A_CLAUDE_NAME)
        if count != 1:
            print(
                f"ANCHOR DRIFT: 'claude session name' matched {count} times (expected 1) in "
                f"{target}. Update patches/patch_session_name.py.",
                file=sys.stderr,
            )
            return 1
        out = out.replace(A_CLAUDE_NAME, R_CLAUDE_NAME, 1)

    if COPILOT_NAME_MARKER not in out and "\ndef _vml_session_name() -> str:" in out:
        count = out.count(A_COPILOT_NAME)
        if count != 1:
            print(
                f"ANCHOR DRIFT: 'copilot chat name' matched {count} times (expected 1) in "
                f"{target}. Update patches/patch_session_name.py.",
                file=sys.stderr,
            )
            return 1
        out = out.replace(A_COPILOT_NAME, R_COPILOT_NAME, 1)

    compile(out, str(target), "exec")  # syntax safety net before writing
    _write(target, out, crlf)
    print(f"  patched (session name): {target}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1:
        target = Path(sys.argv[1])
    else:
        import voice_mode
        target = Path(voice_mode.__file__).parent / "tools" / "converse.py"
    sys.exit(apply(target))

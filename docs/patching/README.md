# Patching voice-mode

How voicemode-local changes the installed `voice_mode` package, in which order, and what
each patch script promises. Written 2026-11-05 with the move from `apply.sh` to `apply.py`.

## How it runs

`patches/manifest.json` is the list. `patches/apply.py` carries it out; `patches/apply.sh`
only picks the venv's Python and calls it, so `install.sh` and other callers are unchanged.

```bash
./patches/apply.sh [venv]                                   # as before
python patches/apply.py [venv]                              # the same, any OS
python patches/apply.py --package-dir <path>/voice_mode     # a package dir directly
```

In order, `apply.py`:

1. checks that every script and module the manifest names exists. A missing one is an
   error. The old shell loop skipped it silently, which is how `install.ps1` came to run
   no patch at all.
2. breaks hard links on the `unshare` files. `uv pip install` hard-links site-packages
   from `~/.cache/uv`, so patching in place would write through to the cache and to every
   venv built from it. Same copy-then-rename as before. A test checks that every patch
   target is on the list.
3. runs the steps in order: `python <script> <voice_mode>/<target>` for each target, or
   copies a module in. It stops at the first failure and passes on that exit code, so a
   copied module never lands without the patch that expects it, and the other way round.

Checked byte-identical: on a scratch copy of pristine 8.12.0 (193 files), the new
`apply.sh` and `apply.py` produced the same content, file modes and log as `apply.sh` at
8055781, and the hard-linked file stayed pristine. `tests/test_baseline_812_history.py`
redoes this, frozen as of v1.2.28 (8359c41), with everything taken from git.

Since the 9.2.0 port the live baseline is the finished port, f8da2cc, on pristine 9.2.0:
`tests/test_apply_py.py` (output, modes and log of the WSL/Mac list) and
`tests/test_native_manifest.py` (both manifest files, and both lists' output) compare
today's `apply.py` against `apply.py` at f8da2cc from git. A step added since is listed in the tests'
`INTENDED` lists (empty at the baseline) and applied to the baseline's output; a changed
output of an existing patch step fails. Copied modules are exempt, as before: today's are
laid over the baseline.

## Order

| # | Step | Targets | Depends on |
|---|---|---|---|
| 1 | patch_listen_overrun | converse | none |
| 2 | ~~patch_turns_playback_stop~~ retired 2026-11-29: upstream 9.1.0 has #555 | | |
| 3 | patch_simple_failover | simple_failover | none |
| 4 | patch_session_name | converse | none |
| 5 | patch_control_hold | control_channel | none |
| 6 | patch_converse_hold | converse | none |
| 7 | patch_hold_barges_in | core, converse, streaming | 5, 6 |
| 8 | patch_voice_language | converse | none |
| 9 | patch_voice_barge | control_channel, control_socket, core, converse | 5 if present |
| 10 | copy control_transport, ptt_*, voice_barge, voice_pill_state, session_wake, voice_pill | package | none |
| 11 | patch_voice_pill | control_channel, control_socket, converse, streaming | 9; 4 if present; 10 |
| 12 | patch_ptt_instant | control_channel, control_socket, converse | 5, 9, 11 |
| 13 | patch_control_transport | control_socket | 10 |
| 14 | copy voice_barge_tool | tools/ | none |
| 15 | copy tts_chunks; patch_tts_chunks | simple_failover | 3 (patched file); tts_chunks first |
| 16 | patch_tts_no_double_synthesis | core, streaming | none |
| 17 | copy voice_languages, voice_fallback; patch_voice_fallback | simple_failover, converse | 15 if present; the copies first |
| 18 | ~~patch_echo_labels~~ deleted 2026-11-29: a no-op on 9.2.0, which has no echo lines (VM-2442) | | |
| 19 | patch_stt_language | simple_failover | 10 (voice_pill_state), 17 (voice_languages) |

Steps 15 and 16 (2026-11-14) run after the conch, allowlist and git-timeout steps, in both lists; on
Windows before the two Windows-only steps, which stay last. Step 15 speaks a long reply in parts when
a reply is longer than `VOICEMODE_TTS_CHUNK_CHARS` (default 300, 0 = off). Step 16 stops a timed-out streaming request to a
local server from being sent again buffered.

Steps 17-19 (2026-11-17) follow 16 in both lists, Windows-only steps still last. Step 17 wraps
`simple_tts_failover` / `simple_tts_synthesize` (whatever they are by then, tts_chunks' wrapper
included) and `_converse_core` at the end of their files: when every local TTS server rejected the
voice as unknown, the turn is spoken once more with an installed local voice of the same language,
and converse's result says "Voice X is not installed here; spoke with Y." Since 2026-12-15 a local
server that failed (connection refused, 5xx, timeout) falls back only to a voice of the same
language, noted "Voice X failed; spoke with Y." (none: "no other <language> voice is available
here."); a server that timed out is not given the stand-in (no second synthesis
on it). Step 19 passes the pill's language for the session as
the STT request's `language`.

The table covers the steps up to 2026-11-17; `patches/manifest.json` is the full list.

**On voice-mode 9.2.0 (2026-11-29).** Retired, because upstream now does it:
turns_playback_stop (#555), load_scipy_early (VM-2254), conch_wakers and its copy
(VM-2078, callback mode removed), simple_failover edits 1-2 (#538, #552), windows_tempfile
(#587), echo_labels (VM-2442: no echo lines left). Ported onto 9.2.0's code: session_name,
voice_language, audio_deadline (converse), control_transport, voice_fallback (also at
resolution time), conch_fairness (on `release(spoke=)`, VM-2045). New: heard_text_switch
and local_voice_discovery. Step by step, with the upstream evidence:
`docs/upstream/9.2.0-batches.md`.

**Echo in chat (patch_echo_in_chat, 2026-12-07, owner's decision).** Both lists, right after
patch_spoken_name. 9.2.0 dropped 8.12.0's request to echo each voice turn in the chat
(VM-2442), so a client that collapses tool calls shows nothing of the conversation. A
decorator applied before `@mcp.tool()` adds one paragraph to converse's description, before
its `Resources:` line (8.12.0 had it in the description only, never in the result, and so do
we):

> Echo each turn in the chat, verbatim: `` `> **Claude (voicemode):** <message>` `` before
> calling, and `` `> **User (voicemode):** <reply>` `` after a reply.

| setting | default | effect |
|---|---|---|
| `VOICEMODE_ECHO_IN_CHAT` | on | `false`, `0`, `no`, `off` (any case, quotes ignored): no paragraph, the description is upstream's to the byte |
| `VOICEMODE_ECHO_ASSISTANT_LABEL` | `Claude` | the agent's name in the line; a plain default, the client is not detected |
| `VOICEMODE_ECHO_USER_LABEL` | `User` | the user's name in the line |

A label has `*` and backticks removed, whitespace collapsed to single spaces, matching surrounding quotes stripped (also from the environment), is cut at 40 characters; empty after that, it is the default.

Each is read from the environment, else `~/.voicemode/voicemode.env`
(`voice_pill_state.setting`), **once, when voice-mode starts**: the description is built when
the tool is registered, so a change needs a reconnect (`/mcp` in Claude Code). Line breaks,
`*` and `` ` `` are removed from a label; blank is the default. It is independent of
`VOICEMODE_SAVE_CONVERSATION_TEXT`, which decides what text is stored on disk
(`docs/conversation-text/README.md`); the echo puts text into the chat, which that setting
does not cover. It replaces the deleted patch_echo_labels (row 18), which only relabelled
8.12.0's lines.

**Playback wait (patch_playback_wait, 2026-12-30).** Both lists, right after patch_echo_in_chat;
needs patch_audio_deadline. The wait for buffered TTS playback ends once the device has taken no
audio for `VOICEMODE_AUDIO_DEADLINE_S`. See `docs/audio-deadline/README.md`.

Optional dependencies, so FELIX's tree (no hold or session-name patches) works:

- **barge without the hold patches.** If `control_channel.py` has the hold marker, barge
  anchors on the hold patches' text, exactly as before. Without the marker it uses
  pristine 8.12 anchors. The marker decides, so drifted hold text fails instead of
  quietly taking the other path.
- **pill without patch_session_name.** If `_vml_session_name` is defined, the pill uses
  it, as before. If not, the pill adds `_voice_pill_session_name`:
  `VOICEMODE_SESSION_NAME`, else the folder name, else `converse`. It reads no file
  under a fixed home path.

Tested trees (`tests/test_patch_trees.py`), each applied twice:

- pristine plus barge, pill and transport;
- pristine plus FELIX's patches in FELIX's `dependencies.json` order;
- FELIX's patches, then barge, pill and transport;
- the full manifest.

Each must compile, carry its markers, and use no global that the pristine file leaves
undefined. That last check is what caught the pill calling `_vml_session_name` with
patch_session_name absent. FELIX's scripts are copied verbatim into
`tests/fixtures/felix_patches/` from felix-framework aea841ffd.

## What every patch script promises

- It runs as `python <script> <target file>` and needs only the standard library.
- It is idempotent. A marker in the target means "already patched", so it exits 0 and
  writes nothing.
- It reads and writes UTF-8 whatever the locale, so `PYTHONUTF8=1` or not makes no
  difference. `apply.py` sets it for the scripts anyway.
- It accepts CRLF and writes the file back with the line endings it had. Before this,
  `write_text` would have written CRLF on Windows. That is inferred from Python's
  documented behaviour; I did not run the old scripts on Windows.
- On drift (an anchor not found exactly as often as expected) it prints `ANCHOR DRIFT`
  to stderr, exits non-zero and leaves the file untouched.

FELIX's three scripts read CRLF but always write LF. That is a strict xfail in the tests:
it starts failing as soon as FELIX keeps line endings.

## A venv patched earlier keeps the old patch text

The marker makes a patch idempotent, but it also means a patch whose text changed is
**not** re-applied to a file that already carries its marker. Changing a patch therefore
needs pristine files again:

```bash
uv pip install --python .venv/bin/python3 --reinstall-package voice-mode "voice-mode==9.2.0"
./patches/apply.sh
```

Since v1.1.2, `patch_conch_fairness.py` says so on stderr when
a file carries its marker but not its current text ("carries an older version of
this patch; it is kept"). It still exits 0 and changes nothing.

Since 2026-11-29 this can no longer happen silently. `apply.py` writes the patch set it
applied (a sha256 over the manifest and every file it lists) to
`site-packages/voicemode_local_patches.json`, beside the package and outside `voice_mode/`.
A `voice_mode` that carries voicemode-local patches from a different or unknown patch set is
refused (exit 3) with the reinstall command above; a pristine one, or one patched by the same
set, applies as before. A venv patched before the stamp existed is refused once, until it is
reinstalled.

`install.sh`, `install-mac.sh` and the native Windows setup (`uv pip sync
--reinstall-package voice-mode`) reinstall voice-mode pristine before applying, even when the
version is unchanged, so a re-run after an update brings in the new patch text. Found when the
Mac was updated to v1.2.28: a re-run of `install-mac.sh` would have kept v1.2.27's text for
`patch_turn_stats.py` and `patch_audio_recover.py`. FELIX rebuilds its runtime whenever a
listed input changes, so it picks up new text by itself.

## Tests

- `tests/test_patch_trees.py`: the four trees, CRLF, and a drift case per patch.
- `tests/test_apply_py.py`: the byte-identical check against the 9.2.0 baseline, the
  hard-link break, and how the manifest is handled.
- `tests/test_native_manifest.py`: both manifest files and both lists' output against the
  9.2.0 baseline; the native list's FELIX steps.
- `tests/test_baseline_812_history.py`: the frozen 8.12.0 baselines (needs
  `VM_HISTORY_SRC`, pristine 8.12.0 flat sources).
- `tests/test_apply_windows.py`, through `VM_SRC=... tests/run_windows_transport_tests.sh`:
  `apply.py` under `py -3.14` on pristine copies in a temp folder (deleted afterwards).
  The output must match what Linux produced, byte for byte. LF and CRLF input are both
  tested, with and without `PYTHONUTF8`.

`VM_SRC` must also hold `server.py`, which FELIX's patches modify.

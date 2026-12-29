#!/usr/bin/env bash
#
# install-mac.sh — Set up VoiceMode local voice services natively on macOS
#
# This is the README's "macOS (native, no Docker)" section as a script:
# whisper.cpp (Metal) for speech to text, Kokoro ONNX and Piper for text to
# speech, the pinned voice-mode in a local venv with this repo's patches, and
# the MCP server registered in Claude Code. No Docker, no sudo.
#
# Needs: Apple silicon, Homebrew (never installed for you), macOS /bin/bash 3.2.
# Safe to re-run: whatever is already present is skipped. If a step fails, fix
# the cause and run it again; it continues where it stopped.
#
# Usage: ./install-mac.sh [--yes] [--pill] [--barge] [--german] [--separate] [--help]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BOLD='\033[1m'
NC='\033[0m'

ok()     { echo -e "  ${GREEN}✓${NC} $1"; }
fail()   { echo -e "  ${RED}✗${NC} $1" >&2; }
warn()   { echo -e "  ${YELLOW}!${NC} $1"; }
header() { echo -e "\n${BOLD}=== $1 ===${NC}"; }

# Pinned: our patch anchors (patches/*.py, see patches/apply.sh) target this exact
# upstream version. Same pin as install.sh. Bump deliberately and re-verify the anchors.
VOICE_MODE_VERSION="9.2.0"

# --barge only: macOS echo cancellation for interrupt by voice on the built-in speakers
# (AVAudioEngine voice processing, patches/voice_barge.py). Pinned; when the venv already
# has pyobjc-core (pynput brings it), that release is used instead, so every pyobjc piece
# comes from one release. This script pins by version, not by hash.
PYOBJC_AVFOUNDATION_VERSION="12.2.2"

HOMEBREW_INSTALL_CMD='/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"'

# Sources: whisper URL from README.md (macOS section); Kokoro URLs are the
# constants in kokoro-onnx-server.py (which loads exactly these file names).
WHISPER_FILE="ggml-large-v3-turbo-q5_0.bin"
WHISPER_URL="https://huggingface.co/ggerganov/whisper.cpp/resolve/main/$WHISPER_FILE"
KOKORO_MODEL_URL="https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx"
KOKORO_VOICES_URL="https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin"

usage() {
    cat <<'EOF'
Usage: ./install-mac.sh [--yes] [--pill] [--barge] [--german] [--mode MODE] [--help]
       ./install-mac.sh --separate [--yes]

Native macOS setup for voicemode-local (Apple silicon, Homebrew, no Docker).

  --yes      Unattended: ask nothing, take every default.
             (Defaults: no voice pill, no German voice.)
  --pill     Install the voice pill (off by default; a failure only warns).
  --barge    Turn on interrupt by voice (voicemode-switch barge on). On the
             built-in speakers it uses macOS echo cancellation (installs
             pyobjc-framework-AVFoundation into the venv); headphones need none.
  --german   Also download the German voice dm_martin (about 325 MB).
  --mode M   Set the voice mode (local, localonly, piper, hybrid, openai). Without it a
             first install uses localonly and a re-run keeps the mode you have.
  --separate Prepare only this folder, for a check beside an installation in use:
             Homebrew packages that are missing, the venv with a Python of its own,
             the patches. Nothing in your home folder's settings changes: not Claude
             Code, not Copilot, not ~/.voicemode, not ~/.voicemode-local/config, not
             ~/.local/bin. No service is started. Asks nothing.
  --help     Show this text.

Safe to re-run: what is already installed or downloaded is skipped.
EOF
}

ASSUME_YES=0
WANT_PILL=0
WANT_GERMAN=0
WANT_BARGE=0
SEPARATE=0
MODE=""
while [ "$#" -gt 0 ]; do
    case "$1" in
        --yes|-y)  ASSUME_YES=1 ;;
        --pill)    WANT_PILL=1 ;;
        --barge)   WANT_BARGE=1 ;;
        --german)  WANT_GERMAN=1 ;;
        --separate) SEPARATE=1 ;;
        --mode)    [ "$#" -ge 2 ] || { echo "--mode needs a value" >&2; usage >&2; exit 2; }
                   MODE="$2"; shift ;;
        --mode=*)  MODE="${1#--mode=}" ;;
        --help|-h) usage; exit 0 ;;
        *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
    esac
    shift
done

case "$MODE" in
    ""|local|localonly|piper|hybrid|openai) ;;
    *) echo "Unknown mode: $MODE (local, localonly, piper, hybrid, openai)" >&2; usage >&2; exit 2 ;;
esac

# A folder --separate has prepared stays a copy for checks: a plain run here would take over the
# Mac's live setup (MCP server, settings, services).
SEPARATE_MARK="$SCRIPT_DIR/.separate-copy"
if [ "$SEPARATE" = "0" ] && [ -e "$SEPARATE_MARK" ]; then
    fail "This folder is a separate copy for a check. Run it with: $SCRIPT_DIR/install-mac.sh --separate"
    echo "  For an installation to use, clone the project into another folder. Nothing has been changed." >&2
    exit 1
fi

RERUN="./install-mac.sh"
if [ "$SEPARATE" = "1" ]; then
    # Each of these changes the settings or the services every copy on this Mac shares.
    if [ "$WANT_PILL$WANT_BARGE$WANT_GERMAN$MODE" != "000" ]; then
        echo "--separate cannot be combined with --pill, --barge, --german or --mode" >&2
        exit 2
    fi
    RERUN="./install-mac.sh --separate"
fi

CURRENT_PART=""
cleanup_partial() {
    [ -n "$CURRENT_PART" ] && rm -f "$CURRENT_PART"
    return 0
}
trap cleanup_partial EXIT
trap 'cleanup_partial; exit 130' INT TERM

die() {
    fail "$1"
    echo "  Fix the cause above and run $RERUN again; finished steps are skipped." >&2
    exit 1
}

# ask_yes "prompt including [y/N]" -> 0 only for an explicit yes. Empty answer or EOF = no.
ask_yes() {
    local ans=""
    printf '  %s ' "$1"
    read -r ans || ans=""
    case "$ans" in
        y|Y|yes|Yes|YES) return 0 ;;
        *) return 1 ;;
    esac
}

# download URL DEST — to DEST.part first, moved into place only when curl succeeded,
# so a killed or failed download never leaves a truncated file under the real name.
download() {
    local url="$1" dest="$2" part="$2.part"
    mkdir -p "$(dirname "$dest")"
    rm -f "$part"
    CURRENT_PART="$part"
    if curl -fL --retry 2 --progress-bar -o "$part" "$url" && [ -s "$part" ]; then
        mv -f "$part" "$dest"
        CURRENT_PART=""
        return 0
    fi
    rm -f "$part"
    CURRENT_PART=""
    return 1
}

# ─── Preflight: nothing is changed until all of this passes ─────────────────
header "Preflight"

if [ "$(uname -s)" != "Darwin" ]; then
    fail "This installer is for macOS. On Linux/WSL use ./install.sh."
    exit 1
fi
ARCH="$(uname -m)"
if [ "$ARCH" != "arm64" ]; then
    fail "Unsupported: this Mac reports $ARCH. Only Apple silicon (arm64) is supported."
    echo "  Homebrew would live in /usr/local on Intel, which voicemode-mcp does not put on PATH," >&2
    echo "  and nothing here has been tried there." >&2
    exit 1
fi
ok "Apple silicon ($ARCH)"

# GUI-launched shells may not have Homebrew on PATH (voicemode-mcp does the same).
if ! command -v brew >/dev/null 2>&1 && [ -x /opt/homebrew/bin/brew ]; then
    PATH="/opt/homebrew/bin:$PATH"
    export PATH
fi
if ! command -v brew >/dev/null 2>&1; then
    fail "Homebrew is not installed, and this script never installs it for you."
    echo "  Install it with:" >&2
    echo "    $HOMEBREW_INSTALL_CMD" >&2
    echo "  then open a new terminal and run ./install-mac.sh again. Nothing has been changed." >&2
    exit 1
fi
ok "Homebrew found"

if [ "$SEPARATE" = "1" ]; then
    # Read only. In the folder in use this would replace the live venv.
    if [ "$(readlink "$HOME/.local/bin/voicemode-switch" 2>/dev/null || true)" = "$SCRIPT_DIR/voicemode-switch" ] \
        || grep -qF "\"$SCRIPT_DIR/voicemode-mcp\"" "$HOME/.claude.json" 2>/dev/null; then
        fail "This folder is the installation in use: $SCRIPT_DIR"
        echo "  --separate is for a second copy. Clone the project into another folder and run it there." >&2
        echo "  Nothing has been changed." >&2
        exit 1
    fi
    echo "Made by install-mac.sh --separate: install-mac.sh runs here only with --separate." > "$SEPARATE_MARK" \
        || die "Could not write $SEPARATE_MARK"
    ok "Separate copy: only this folder and missing Homebrew packages ($SCRIPT_DIR)"
    export HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_INSTALL_CLEANUP=1
    # A Python of its own: macOS permissions go by the program's path, and the installation in
    # use may run on uv's shared one.
    export UV_PYTHON_INSTALL_DIR="$SCRIPT_DIR/.python" UV_PYTHON_INSTALL_BIN=0
fi

# ─── Questions (asked once, up front) ───────────────────────────────────────
if [ "$ASSUME_YES" = "0" ] && [ "$SEPARATE" = "0" ]; then
    if [ "$WANT_PILL" = "0" ]; then
        echo ""
        echo "  The voice pill is a small always-on-top window showing who is talking (off by default)."
        if ask_yes "Install the voice pill? [y/N]"; then WANT_PILL=1; fi
    fi
    if [ "$WANT_GERMAN" = "0" ]; then
        echo ""
        if ask_yes "Download the German voice dm_martin (about 325 MB)? [y/N]"; then WANT_GERMAN=1; fi
    fi
fi
if [ "$SEPARATE" = "0" ]; then
    [ "$WANT_PILL" = "1" ] && ok "Voice pill: will install" || ok "Voice pill: not requested this run (turn it on with: voicemode-switch pill on)"
    [ "$WANT_GERMAN" = "1" ] && ok "German voice: will download" || ok "German voice: not downloaded"
fi

# ─── Step 1: Homebrew packages ──────────────────────────────────────────────
header "Step 1: Homebrew packages (whisper-cpp ffmpeg portaudio)"

MISSING=""
for pkg in whisper-cpp ffmpeg portaudio; do
    if ! brew list --versions "$pkg" >/dev/null 2>&1; then
        MISSING="$MISSING $pkg"
    fi
done
if [ -n "$MISSING" ]; then
    echo "  Installing:$MISSING"
    # shellcheck disable=SC2086
    brew install $MISSING || die "brew install failed for:$MISSING"
    ok "Installed:$MISSING"
else
    ok "All already installed"
fi

# ─── Step 2: uv and the Python 3.12 venv ────────────────────────────────────
header "Step 2: uv and the Python 3.12 venv"

if ! command -v uv >/dev/null 2>&1; then
    echo "  uv not found; installing it with Homebrew..."
    brew install uv || die "brew install uv failed"
fi
ok "uv found"

VENV_DIR="$SCRIPT_DIR/.venv"
if [ -x "$VENV_DIR/bin/python" ]; then
    ok "venv already present ($VENV_DIR)"
else
    PYTHON_FROM=""
    [ "$SEPARATE" = "0" ] || PYTHON_FROM="--python-preference only-managed"
    # shellcheck disable=SC2086
    uv venv --python 3.12 $PYTHON_FROM "$VENV_DIR" || die "Creating the venv with Python 3.12 failed"
    ok "venv created ($VENV_DIR)"
fi

# ─── Step 3: Python packages ────────────────────────────────────────────────
header "Step 3: Python packages (voice-mode==$VOICE_MODE_VERSION and friends)"

HAVE_VM="$("$VENV_DIR/bin/python" -c "import importlib.metadata as m; print(m.version('voice-mode'))" 2>/dev/null || true)"
if [ "$HAVE_VM" = "$VOICE_MODE_VERSION" ] && "$VENV_DIR/bin/python" -c "import importlib.util as u, sys; sys.exit(any(u.find_spec(m) is None for m in ('kokoro_onnx', 'soundfile', 'numpy', 'piper', 'pynput')))" 2>/dev/null; then
    # Pristine again even at the same version: patches are never re-applied over an older patch
    # set (apply.py refuses), so a re-run after an update must start from upstream's files.
    uv pip install --python "$VENV_DIR/bin/python" --reinstall-package voice-mode "voice-mode==$VOICE_MODE_VERSION" \
        || die "Reinstalling pristine voice-mode failed"
    ok "voice-mode $VOICE_MODE_VERSION (reinstalled pristine) and the other packages already installed"
else
    uv pip install --python "$VENV_DIR/bin/python" "voice-mode==$VOICE_MODE_VERSION" \
        kokoro-onnx soundfile numpy piper-tts pynput \
        || die "pip install into the venv failed"
    ok "Packages installed"
fi

# Cocoa and Quartz (the dictation helper's box and paste) normally come with pynput. Only when one is
# missing: both from the installed pyobjc-core's release, so uv cannot move it.
if ! "$VENV_DIR/bin/python" -c "import importlib.util as u, sys; sys.exit(any(u.find_spec(m) is None for m in ('AppKit', 'Quartz')))" 2>/dev/null; then
    objc_version="$("$VENV_DIR/bin/python" -c "import importlib.metadata as m; print(m.version('pyobjc-core'))" 2>/dev/null || true)"
    [ -n "$objc_version" ] || objc_version="$PYOBJC_AVFOUNDATION_VERSION"
    if uv pip install --python "$VENV_DIR/bin/python" "pyobjc-core==$objc_version" \
        "pyobjc-framework-Cocoa==$objc_version" "pyobjc-framework-Quartz==$objc_version"; then
        ok "pyobjc Cocoa and Quartz $objc_version installed (for dictation)"
    else
        warn "pyobjc Cocoa and Quartz $objc_version did not install: dictation has no window and cannot paste (the voice itself is unaffected)."
    fi
fi

# ─── Step 4: Patches ────────────────────────────────────────────────────────
header "Step 4: voicemode-local patches"

"$SCRIPT_DIR/patches/apply.sh" || die "Applying the patches failed (patches/apply.sh)"
ok "Patches applied"

# ─── --separate ends here ───────────────────────────────────────────────────
# Dictation needs a speech model and nothing else of the steps below. The shared config is read,
# never written: what it lacks is printed.
if [ "$SEPARATE" = "1" ]; then
    header "Speech recognition"
    if speech="$("$VENV_DIR/bin/python" "$SCRIPT_DIR/scripts/dictate_stt.py" --check)"; then
        ok "Dictation can start $speech"
    else
        WHISPER_MODEL="$HOME/.voicemode/models/whisper/$WHISPER_FILE"
        if [ ! -s "$WHISPER_MODEL" ]; then
            WHISPER_MODEL="$SCRIPT_DIR/models/whisper/$WHISPER_FILE"
            if [ ! -s "$WHISPER_MODEL" ]; then
                echo "  Downloading the Whisper model $WHISPER_FILE (about 560 MB)..."
                download "$WHISPER_URL" "$WHISPER_MODEL" || die "Downloading the Whisper model failed (no partial file kept)"
            fi
        fi
        warn "Dictation cannot start a speech server yet: ${speech:-the check failed}"
        echo "  It needs these two lines at the end of ~/.voicemode-local/config (not written, other copies read it too):"
        echo "    STT_ENGINE=whisper-cpp"
        echo "    WHISPER_CPP_MODEL=$WHISPER_MODEL"
    fi
    header "Separate copy ready"
    echo ""
    echo "  Folder: $SCRIPT_DIR"
    echo "  No settings were changed and no service was started."
    echo "  Use this copy's own command: $SCRIPT_DIR/voicemode-switch"
    echo ""
    exit 0
fi

# ─── Step 5: Models ─────────────────────────────────────────────────────────
header "Step 5: Models"

WHISPER_DIR="$HOME/.voicemode/models/whisper"
WHISPER_MODEL="$WHISPER_DIR/$WHISPER_FILE"
if [ -s "$WHISPER_MODEL" ]; then
    ok "Whisper model present ($WHISPER_FILE)"
else
    echo "  Downloading the Whisper model $WHISPER_FILE (about 560 MB)..."
    download "$WHISPER_URL" "$WHISPER_MODEL" || die "Downloading the Whisper model failed (no partial file kept)"
    ok "Whisper model downloaded"
fi

KOKORO_DIR="$SCRIPT_DIR/models/kokoro"
mkdir -p "$KOKORO_DIR" "$SCRIPT_DIR/models/piper"
if [ -s "$KOKORO_DIR/kokoro-v1.0.onnx" ] && [ -s "$KOKORO_DIR/voices-v1.0.bin" ]; then
    ok "Kokoro model and voices present"
else
    echo "  Downloading the Kokoro model and voices (about 350 MB together)..."
    [ -s "$KOKORO_DIR/kokoro-v1.0.onnx" ] || download "$KOKORO_MODEL_URL" "$KOKORO_DIR/kokoro-v1.0.onnx" \
        || die "Downloading the Kokoro model failed (no partial file kept)"
    [ -s "$KOKORO_DIR/voices-v1.0.bin" ] || download "$KOKORO_VOICES_URL" "$KOKORO_DIR/voices-v1.0.bin" \
        || die "Downloading the Kokoro voices failed (no partial file kept)"
    ok "Kokoro model and voices downloaded"
fi

GERMAN_FAILED=0
if [ "$WANT_GERMAN" = "1" ]; then
    DE_DIR="$SCRIPT_DIR/models/kokoro-de-martin"
    if [ -s "$DE_DIR/kokoro-martin.onnx" ] && [ -s "$DE_DIR/voices-martin.npz" ]; then
        ok "German model present (voice dm_martin)"
    else
        echo "  Downloading the German Kokoro model (about 325 MB)..."
        # kokoro-onnx-server.py writes straight to the final name, so a failure can leave a
        # truncated file; remove anything this attempt created.
        de_had_model=0; de_had_voices=0
        [ -e "$DE_DIR/kokoro-martin.onnx" ] && de_had_model=1
        [ -e "$DE_DIR/voices-martin.npz" ] && de_had_voices=1
        if "$VENV_DIR/bin/python" "$SCRIPT_DIR/kokoro-onnx-server.py" --model-dir "$KOKORO_DIR" --download-german \
            && [ -s "$DE_DIR/kokoro-martin.onnx" ] && [ -s "$DE_DIR/voices-martin.npz" ]; then
            ok "German model ready (voice dm_martin)"
        else
            [ "$de_had_model" = "0" ] && rm -f "$DE_DIR/kokoro-martin.onnx"
            [ "$de_had_voices" = "0" ] && rm -f "$DE_DIR/voices-martin.npz"
            rmdir "$DE_DIR" 2>/dev/null || true
            GERMAN_FAILED=1
            warn "German model download failed (no partial file kept). English voices are unaffected."
        fi
    fi
fi

# ─── Step 6: Config ─────────────────────────────────────────────────────────
header "Step 6: ~/.voicemode-local/config"

CONFIG_DIR="$HOME/.voicemode-local"
CONFIG_FILE="$CONFIG_DIR/config"
mkdir -p "$CONFIG_DIR"
touch "$CONFIG_FILE"
# Add a key only when absent, so a re-run keeps what the user changed.
config_default() {
    if ! grep -q "^$1=" "$CONFIG_FILE" 2>/dev/null; then
        printf '%s=%s\n' "$1" "$2" >> "$CONFIG_FILE"
    fi
}
config_default INSTALL_MODE native
config_default PIPER_ENABLED true
config_default KOKORO_ONNX true
config_default KOKORO_ONNX_PORT 8880
config_default COMPUTE_MODE cpu
config_default WHISPER_CPP_MODEL "$WHISPER_MODEL"
ok "Config in place ($CONFIG_FILE)"

# ─── Step 7: voicemode-switch CLI and services ──────────────────────────────
header "Step 7: voicemode-switch and local services"

mkdir -p "$HOME/.local/bin"
ln -sf "$SCRIPT_DIR/voicemode-switch" "$HOME/.local/bin/voicemode-switch"
ok "Linked ~/.local/bin/voicemode-switch"
NEED_PATH=0
case ":$PATH:" in
    *":$HOME/.local/bin:"*) ;;
    *) NEED_PATH=1; warn "~/.local/bin is not on your PATH (see the list at the end)" ;;
esac

# The mode is the user's after the first install: a re-run neither rewrites voicemode.env nor
# resets the voice. First install = no routing keys yet; --mode MODE always applies MODE.
ENV_FILE="$HOME/.voicemode/voicemode.env"
if [ -z "$MODE" ] && grep -Eq '^VOICEMODE_(STT|TTS)_BASE_URLS=' "$ENV_FILE" 2>/dev/null; then
    ok "Already set up, kept your voice mode ($(sed -n 's/^# mode: //p' "$ENV_FILE" | tail -1 | grep . || echo custom)); change it with ./install-mac.sh --mode M"
else
    "$SCRIPT_DIR/voicemode-switch" "${MODE:-localonly}" || die "voicemode-switch ${MODE:-localonly} failed"
fi
if ! "$SCRIPT_DIR/voicemode-switch" ensure; then
    warn "voicemode-switch ensure reported a problem; the MCP launcher retries it on every session start."
fi
if "$SCRIPT_DIR/voicemode-switch" health; then
    ok "Services healthy"
else
    warn "Not every service is up yet (models can take a while to load). Check later with: voicemode-switch health"
fi

# ─── Step 8: Register the MCP server ────────────────────────────────────────
header "Step 8: VoiceMode MCP server"

# Registers the voicemode-mcp wrapper (as README.md and install.ps1 do), not the raw
# voice-mode binary (as install.sh does): the wrapper starts the services and the
# push-to-talk listener on every session.
MCP_BIN="$SCRIPT_DIR/voicemode-mcp"
MCP_ADD_CMD="claude mcp add --scope user voicemode -- \"$MCP_BIN\""
CLAUDE_REGISTERED=0
if command -v claude >/dev/null 2>&1; then
    if "$VENV_DIR/bin/python" -c "
import json, sys
try:
    d = json.load(open(sys.argv[1]))
except Exception:
    sys.exit(1)
sys.exit(0 if d.get('mcpServers', {}).get('voicemode', {}).get('command') == sys.argv[2] else 1)
" "$HOME/.claude.json" "$MCP_BIN" 2>/dev/null; then
        ok "VoiceMode MCP already registered"
    else
        claude mcp remove voicemode >/dev/null 2>&1 || true
        claude mcp add --scope user voicemode -- "$MCP_BIN" || die "claude mcp add failed"
        ok "VoiceMode MCP registered in Claude Code"
    fi
    CLAUDE_REGISTERED=1

    # Same permissions install.sh adds.
    if "$VENV_DIR/bin/python" -c "
import json, os, sys
path = sys.argv[1]
os.makedirs(os.path.dirname(path), exist_ok=True)
settings = json.load(open(path)) if os.path.exists(path) else {}
allow = settings.setdefault('permissions', {}).setdefault('allow', [])
for p in ('mcp__voicemode__converse', 'mcp__voicemode__service', 'mcp__voicemode__switch_mode'):
    if p not in allow:
        allow.append(p)
json.dump(settings, open(path, 'w'), indent=2)
" "$HOME/.claude/settings.json" 2>/dev/null; then
        ok "Claude permissions set"
    else
        warn "Could not update ~/.claude/settings.json; approve the voicemode tools when Claude asks"
    fi
else
    warn "claude CLI not found. Install Claude Code, then run: $MCP_ADD_CMD"
fi

COPILOT_NOTE=""
if command -v copilot >/dev/null 2>&1; then
    if copilot mcp list 2>/dev/null | grep -q "$MCP_BIN"; then
        ok "GitHub Copilot CLI already has voicemode"
    elif copilot_out="$(copilot mcp add voicemode -- "$MCP_BIN" 2>&1)"; then
        ok "Registered voicemode in GitHub Copilot CLI"
    elif printf '%s' "$copilot_out" | grep -qi "already exists"; then
        # copilot's list output does not always show the command path (seen on a real Mac).
        ok "GitHub Copilot CLI already has voicemode"
    else
        warn "Could not register voicemode in GitHub Copilot CLI: copilot mcp add voicemode -- \"$MCP_BIN\""
    fi
fi

# ─── Step 9: Voice pill (only on request) ───────────────────────────────────
PILL_FAILED=0
if [ "$WANT_PILL" = "1" ]; then
    header "Step 9: Voice pill"
    # A pill problem must never fail voice: warn and carry on.
    if "$SCRIPT_DIR/voicemode-switch" pill on; then
        ok "Voice pill on"
    else
        PILL_FAILED=1
        warn "The voice pill did not start (the voice itself is unaffected). Try again later with: voicemode-switch pill on"
    fi
fi

# ─── Step 10: Interrupt by voice (only on request) ──────────────────────────
if [ "$WANT_BARGE" = "1" ]; then
    header "Step 10: Interrupt by voice"
    # A barge problem must never fail voice: warn and carry on.
    AVF_OK=0
    if "$VENV_DIR/bin/python" -c "import importlib.util as u, sys; sys.exit(u.find_spec('AVFoundation') is None)" 2>/dev/null; then
        ok "pyobjc-framework-AVFoundation already installed (echo cancellation on the speakers)"
        AVF_OK=1
    else
        avf_version="$("$VENV_DIR/bin/python" -c "import importlib.metadata as m; print(m.version('pyobjc-core'))" 2>/dev/null || true)"
        [ -n "$avf_version" ] || avf_version="$PYOBJC_AVFOUNDATION_VERSION"
        size_before="$(du -sk "$VENV_DIR" | awk '{print $1}')"
        # Every pyobjc piece AVFoundation pulls in, pinned to the one release, so uv cannot
        # move pyobjc-core (or Cocoa, Quartz) away from what pynput is running on.
        if uv pip install --python "$VENV_DIR/bin/python" \
            "pyobjc-core==$avf_version" "pyobjc-framework-AVFoundation==$avf_version" \
            "pyobjc-framework-CoreAudio==$avf_version" "pyobjc-framework-CoreMedia==$avf_version" \
            "pyobjc-framework-Cocoa==$avf_version" "pyobjc-framework-Quartz==$avf_version"; then
            size_after="$(du -sk "$VENV_DIR" | awk '{print $1}')"
            added_mb="$(awk -v k="$((size_after - size_before))" 'BEGIN { printf "%.1f", k / 1024 }')"
            ok "pyobjc-framework-AVFoundation $avf_version added $added_mb MB to the venv (measured)"
            AVF_OK=1
        else
            warn "pyobjc-framework-AVFoundation $avf_version did not install: on the built-in speakers interrupt by voice stays off; use headphones."
        fi
    fi
    if "$SCRIPT_DIR/voicemode-switch" barge on; then
        ok "Interrupt by voice on"
        if [ "$AVF_OK" = "1" ]; then
            echo "  Interrupt by voice: on the built-in speakers it listens through macOS echo cancellation; with headphones it listens to the mic as it is."
        else
            echo "  Interrupt by voice works with headphones only until pyobjc-framework-AVFoundation installs (run ./install-mac.sh --barge again); use headphones."
        fi
    else
        warn "Interrupt by voice did not start (the voice itself is unaffected). Try again later with: voicemode-switch barge on"
    fi
fi

# ─── Done ───────────────────────────────────────────────────────────────────
header "Installation finished"
echo ""
echo "  Still manual:"
echo "    1. Restart Claude Code (or /mcp reconnect), then use /voicemode:converse."
echo "    2. System Settings > Privacy & Security, for your terminal app:"
echo "         Microphone         macOS asks on first use; allow it"
echo "         Accessibility      needed for push-to-talk"
echo "         Input Monitoring   needed for push-to-talk; quit and reopen the terminal afterwards"
echo "       Without the last two the push-to-talk keys are silently inert."
echo "       Details: docs/macos-push-to-talk/README.md"
if [ "$WANT_PILL" = "0" ] || [ "$PILL_FAILED" = "1" ]; then
    echo "    3. Push-to-talk needs the control channel on (the voice pill sets it for you):"
    echo "         echo 'VOICEMODE_CONTROL_CHANNEL_ENABLED=true' >> ~/.voicemode/voicemode.env"
fi
if [ "$NEED_PATH" = "1" ]; then
    echo "    4. Put the CLI on your PATH (zsh):"
    echo "         echo 'export PATH=\"\$HOME/.local/bin:\$PATH\"' >> ~/.zshrc"
fi
if [ "$CLAUDE_REGISTERED" = "0" ]; then
    echo "    5. Register the MCP server once Claude Code is installed:"
    echo "         $MCP_ADD_CMD"
fi
echo "    -  VS Code Copilot Chat: add voicemode-mcp to ~/Library/Application Support/Code/User/mcp.json (README, macOS section)."
if [ "$WANT_GERMAN" = "0" ]; then
    echo "    -  German voice (about 325 MB), whenever you want it: ./install-mac.sh --german"
fi
if [ "$GERMAN_FAILED" = "1" ]; then
    echo "    -  German voice download failed: run ./install-mac.sh --german again."
fi
if [ "$WANT_PILL" = "0" ]; then
    echo "    -  Voice pill, whenever you want it: voicemode-switch pill on"
fi
if launchctl print "gui/$(id -u)/com.voicemode-local.dictation" >/dev/null 2>&1; then
    echo "    -  Dictation is loaded and runs the old version until you restart it:"
    echo "         voicemode-switch dictate off"
    echo "         voicemode-switch dictate on"
fi
echo ""
echo "  Check services any time:  voicemode-switch health"
echo ""

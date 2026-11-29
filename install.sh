#!/usr/bin/env bash
#
# install.sh — Set up VoiceMode local voice services for Claude Code on WSL2
#
# What this does:
#   1. Installs required apt packages (needs sudo)
#   2. Creates ~/.asoundrc for ALSA→PulseAudio routing
#   3. Registers VoiceMode MCP server in Claude Code
#   4. Adds VoiceMode permissions to Claude settings
#   5. Symlinks voicemode-switch to ~/.local/bin
#   6. Starts Docker services + proxy
#
# Prerequisites:
#   - WSL2 on Windows 11 with WSLg
#   - Docker installed and running
#   - Claude Code installed (claude CLI)
#   - uv/uvx installed (curl -LsSf https://astral.sh/uv/install.sh | sh)
#
# Usage:
#   cd ~/git/voicemode-local
#   ./install.sh [--openai-key sk-proj-...] [--stt=docker|native-gpu] [--tts=docker|native-gpu]
#                [--cpu-fallback]
#
#   --stt=docker      keep speech recognition on the Docker whisper even with a GPU
#                     (same as VOICEMODE_STT=docker)
#   --stt=native-gpu  faster-whisper in its own venv (recommended with an NVIDIA GPU)
#   --tts=docker      keep speech output on the Docker Kokoro even with a GPU
#                     (same as VOICEMODE_TTS=docker)
#   --tts=native-gpu  kokoro-onnx on CUDA in its own venv, on 8880 (recommended with an NVIDIA GPU)
#   --cpu-fallback    with a native GPU engine, also run its CPU fallback (a CPU Kokoro on
#                     8882, a CPU faster-whisper on 2023) without asking (same as
#                     VOICEMODE_CPU_FALLBACK=true). Off by default; asked interactively,
#                     default No. --no-cpu-fallback (or VOICEMODE_CPU_FALLBACK=false) keeps
#                     them off without asking.
#   --kokoro-provider <auto|cpu|cuda|directml|coreml>  (or --kokoro-provider=<name>, or
#                     VOICEMODE_KOKORO_PROVIDER): where Kokoro runs, without asking. With
#                     the GPU engine it is asked otherwise (auto, cpu, cuda; default auto).
#                     Written as KOKORO_PROVIDER to ~/.voicemode-local/config.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# macOS is a native, Docker-free setup with its own installer.
if [ "$(uname -s)" = "Darwin" ]; then
    exec "$SCRIPT_DIR/install-mac.sh" "$@"
fi

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BOLD='\033[1m'
NC='\033[0m'

ok()   { echo -e "  ${GREEN}✓${NC} $1"; }
fail() { echo -e "  ${RED}✗${NC} $1"; }
warn() { echo -e "  ${YELLOW}!${NC} $1"; }
header() { echo -e "\n${BOLD}=== $1 ===${NC}"; }

OPENAI_KEY=""
STT_CHOICE=""
TTS_CHOICE=""
CPU_FALLBACK=""
KOKORO_PROVIDER_FORCED=""
expect_provider=false
for arg in "$@"; do
    if $expect_provider; then KOKORO_PROVIDER_FORCED="$arg"; expect_provider=false; continue; fi
    case $arg in
        --kokoro-provider=*) KOKORO_PROVIDER_FORCED="${arg#*=}" ;;
        --kokoro-provider)   expect_provider=true ;;
        --stt=*)        STT_CHOICE="${arg#*=}" ;;
        --tts=*)        TTS_CHOICE="${arg#*=}" ;;
        --cpu-fallback)    CPU_FALLBACK="true" ;;
        --no-cpu-fallback) CPU_FALLBACK="false" ;;
        --openai-key=*) OPENAI_KEY="${arg#*=}" ;;
        --openai-key)   shift; OPENAI_KEY="${2:-}" ;;
    esac
done

# ─── Install mode selection ─────────────────────────────────────────────────
header "Install mode"

CONFIG_DIR="$HOME/.voicemode-local"
CONFIG_FILE="$CONFIG_DIR/config"
mkdir -p "$CONFIG_DIR"

# Shared compute-mode helpers (GPU detection, config read/write).
VM_CONFIG_FILE="$CONFIG_FILE"
# shellcheck source=lib/compute.sh
[ -f "$SCRIPT_DIR/lib/compute.sh" ] && . "$SCRIPT_DIR/lib/compute.sh"
# Freeing 8880 / 2022 without killing what is not ours (vm_free_port).
# shellcheck source=lib/ports.sh
. "$SCRIPT_DIR/lib/ports.sh"

INSTALL_MODE=""
if command -v docker >/dev/null 2>&1; then
    echo "  Docker detected. How would you like to install voice services?"
    echo ""
    echo "    1) Docker (recommended) — uses Docker containers"
    echo "    2) Native — installs directly on your system"
    echo ""
    read -r -p "  Choice [1]: " install_choice
    install_choice="${install_choice:-1}"
else
    warn "Docker not found. Using native install mode."
    install_choice="2"
fi

if [ "$install_choice" = "2" ]; then
    INSTALL_MODE="native"
    ok "Install mode: native"
else
    INSTALL_MODE="docker"
    ok "Install mode: docker"
fi

# Ask about TTS engine for native mode
KOKORO_ONNX="false"
if [ "$INSTALL_MODE" = "native" ]; then
    echo ""
    echo "  TTS engine for native mode:"
    echo ""
    echo "    1) Kokoro ONNX (lightweight, ~92MB model, CPU-only)"
    echo "    2) None (use Docker for TTS, or OpenAI cloud)"
    echo ""
    read -r -p "  Choice [1]: " tts_choice
    tts_choice="${tts_choice:-1}"
    if [ "$tts_choice" = "1" ]; then
        KOKORO_ONNX="true"
        ok "TTS engine: Kokoro ONNX (native)"
    else
        ok "TTS engine: none (use Docker or cloud)"
    fi
fi

# Ask about Piper
echo ""
read -r -p "  Install Piper TTS for multilingual voices (German, Dutch, etc)? [Y/n]: " piper_choice
piper_choice="${piper_choice:-y}"
if [[ "$piper_choice" =~ ^[Yy] ]]; then
    PIPER_ENABLED="true"
    ok "Piper TTS: enabled"
else
    PIPER_ENABLED="false"
    ok "Piper TTS: disabled"
fi

# ─── Compute mode: GPU vs CPU (docker mode only) ───────────────────────────
# GPU runs Whisper + Kokoro on CUDA, which is far faster AND frees the CPU cores
# that CPU-only TTS otherwise saturates (the classic "audio stalls mid-sentence"
# failure under concurrent sessions). We auto-detect and recommend the best option.
COMPUTE_MODE="cpu"
if [ "$INSTALL_MODE" = "docker" ]; then
    header "Compute mode (GPU / hybrid / CPU)"
    if vm_detect_gpu; then
        ok "$VM_GPU_REASON"
        echo ""
        echo "    1) Hybrid (recommended) — Kokoro on GPU, Whisper on CPU."
        echo "         Moves the actual CPU bottleneck (TTS) to the GPU; keeps Whisper"
        echo "         on the lean CPU image (it was never the bottleneck). Least disk."
        echo "    2) Full GPU — Whisper + Kokoro both on GPU."
        echo "         Best STT accuracy/speed, but the Whisper CUDA image is ~25GB."
        echo "    3) CPU — no GPU; Kokoro is core-capped so it can't starve playback."
        echo ""
        read -r -p "  Choice [1]: " compute_choice
        compute_choice="${compute_choice:-1}"
        case "$compute_choice" in
            2) COMPUTE_MODE="gpu" ;;
            3) COMPUTE_MODE="cpu" ;;
            *) COMPUTE_MODE="hybrid" ;;
        esac
    else
        warn "No usable GPU detected ($VM_GPU_REASON)"
        echo "    Falling back to CPU mode. You can switch later with:"
        echo "      voicemode-switch compute hybrid   # Kokoro GPU + Whisper CPU"
        COMPUTE_MODE="cpu"
    fi
fi
WHISPER_MODEL="$(vm_recommended_whisper_model "$COMPUTE_MODE")"
ok "Compute mode: $COMPUTE_MODE (Whisper model: $WHISPER_MODEL)"

# ─── Speech recognition: native GPU (faster-whisper) or Docker whisper ─────
# With an NVIDIA GPU, faster-whisper in its own venv is far faster than the
# Docker whisper on the CPU and needs neither Docker nor sudo (the CUDA
# libraries come from pip). See docs/native-gpu-stt/README.md.
header "Speech recognition (STT)"
# shellcheck source=lib/stt.sh
. "$SCRIPT_DIR/lib/stt.sh"
STT_ENGINE="docker"
vm_choose_stt_engine || exit 1
ok "Speech recognition: $STT_ENGINE"
if [ "$STT_ENGINE" = "faster-whisper" ]; then
    vm_choose_stt_cpu_fallback
    ok "Speech recognition CPU fallback: $([ "$STT_CPU_FALLBACK_CHOICE" = true ] && echo on || echo off)"
fi

# ─── Speech output: native GPU Kokoro (kokoro-onnx on CUDA) or Docker Kokoro ─
# With an NVIDIA GPU, kokoro-onnx in its own venv on CUDA replaces the Docker Kokoro
# on 8880, without Docker or sudo. See docs/native-gpu-tts/README.md.
header "Speech output (TTS)"
# shellcheck source=lib/tts.sh
. "$SCRIPT_DIR/lib/tts.sh"
TTS_ENGINE="docker"
vm_choose_tts_engine || exit 1
if [ "$TTS_ENGINE" = "native-gpu" ]; then
    KOKORO_ONNX="true"
fi
ok "Speech output: $TTS_ENGINE"
if [ "$TTS_ENGINE" = "native-gpu" ]; then
    vm_choose_tts_cpu_fallback
    ok "Speech output CPU fallback: $([ "$KOKORO_CPU_FALLBACK_CHOICE" = true ] && echo on || echo off)"
fi
vm_choose_kokoro_provider || exit 1
[ -z "$KOKORO_PROVIDER_CHOICE" ] || ok "Speech output provider: $KOKORO_PROVIDER_CHOICE (KOKORO_PROVIDER)"

# Save config
cat > "$CONFIG_FILE" << EOF
INSTALL_MODE=$INSTALL_MODE
PIPER_ENABLED=$PIPER_ENABLED
KOKORO_ONNX=$KOKORO_ONNX
COMPUTE_MODE=$COMPUTE_MODE
WHISPER_MODEL=$WHISPER_MODEL
EOF
vm_write_stt_config "$STT_ENGINE"
vm_write_tts_config "$TTS_ENGINE"
ok "Config saved to $CONFIG_FILE"

# ─── Step 1: System packages ─────────────────────────────────────────────────
header "Step 1: System packages"

PACKAGES="libasound2-plugins libasound2-dev libportaudio2 portaudio19-dev alsa-utils sox python3-dev"
MISSING=""
for pkg in $PACKAGES; do
    if ! dpkg -s "$pkg" >/dev/null 2>&1; then
        MISSING="$MISSING $pkg"
    fi
done

if [ -n "$MISSING" ]; then
    echo "  Installing:$MISSING"
    sudo apt update -qq && sudo apt install -y $MISSING
    ok "Packages installed"
else
    ok "All packages already installed"
fi

# ─── Step 2: ALSA config ─────────────────────────────────────────────────────
header "Step 2: ALSA config (~/.asoundrc)"

if [ -f ~/.asoundrc ]; then
    ok "~/.asoundrc already exists"
else
    cat > ~/.asoundrc << 'EOF'
pcm.!default {
    type pulse
}
ctl.!default {
    type pulse
}
EOF
    ok "Created ~/.asoundrc"
fi

# ─── Step 3: Register VoiceMode MCP server ────────────────────────────────────
header "Step 3: VoiceMode MCP server"

# Create local venv with voice-mode (patches are applied to this venv)
VENV_DIR="$SCRIPT_DIR/.venv"
if [ ! -d "$VENV_DIR" ]; then
    echo "  Creating local venv..."
    uv venv "$VENV_DIR" 2>&1 | sed 's/^/  /'
fi
# Pinned: our patch anchors (patches/*.py, see patches/apply.sh)
# target this exact upstream version. Bump deliberately and re-verify the anchors.
VOICE_MODE_VERSION="8.12.0"
echo "  Installing voice-mode==$VOICE_MODE_VERSION into local venv..."
# --reinstall-package: patches are never re-applied over an older patch set (apply.py refuses),
# so an update must start from pristine voice-mode even when the version is unchanged.
uv pip install --python "$VENV_DIR/bin/python3" --reinstall-package voice-mode "voice-mode==$VOICE_MODE_VERSION" 2>&1 | tail -1 | sed 's/^/  /'
ok "voice-mode $VOICE_MODE_VERSION installed in $VENV_DIR"

if command -v claude >/dev/null 2>&1; then
    # Register using local venv binary (not uvx) so patches persist
    VOICE_MODE_BIN="$VENV_DIR/bin/voice-mode"
    if python3 -c "
import json, os
with open(os.path.expanduser('~/.claude.json')) as f:
    d = json.load(f)
vm = d.get('mcpServers', {}).get('voicemode', {})
# Check if already registered with the correct command
if vm.get('command') == '$VOICE_MODE_BIN':
    exit(0)
exit(1)
" 2>/dev/null; then
        ok "VoiceMode MCP already registered (local venv)"
    else
        # Remove old registration if it exists (might be uvx-based)
        claude mcp remove voicemode 2>/dev/null
        claude mcp add --scope user voicemode -- "$VOICE_MODE_BIN"
        ok "VoiceMode MCP registered (local venv)"
    fi

    # Set env vars
    python3 << PYEOF
import json, os

claude_json = os.path.expanduser("~/.claude.json")
with open(claude_json) as f:
    data = json.load(f)

env = data.get("mcpServers", {}).get("voicemode", {}).get("env", {})

# Set OpenAI key if provided
openai_key = "${OPENAI_KEY}" or env.get("OPENAI_API_KEY", "")
if openai_key:
    env["OPENAI_API_KEY"] = openai_key

data["mcpServers"]["voicemode"]["env"] = env

with open(claude_json, "w") as f:
    json.dump(data, f, indent=2)
PYEOF
    ok "MCP env configured"
else
    fail "claude CLI not found — install Claude Code first"
fi

# ─── Step 4: Claude permissions ───────────────────────────────────────────────
header "Step 4: Claude permissions"

python3 << 'PYEOF'
import json, os

settings_path = os.path.expanduser("~/.claude/settings.json")
os.makedirs(os.path.dirname(settings_path), exist_ok=True)

if os.path.exists(settings_path):
    with open(settings_path) as f:
        settings = json.load(f)
else:
    settings = {}

perms = settings.setdefault("permissions", {})
allow = perms.setdefault("allow", [])

needed = ["mcp__voicemode__converse", "mcp__voicemode__service", "mcp__voicemode__switch_mode"]
for p in needed:
    if p not in allow:
        allow.append(p)

with open(settings_path, "w") as f:
    json.dump(settings, f, indent=2)

print("  Permissions set")
PYEOF

# ─── Step 5: Symlink voicemode-switch ─────────────────────────────────────────
header "Step 5: voicemode-switch CLI"

mkdir -p ~/.local/bin
ln -sf "$SCRIPT_DIR/voicemode-switch" ~/.local/bin/voicemode-switch
ok "Symlinked to ~/.local/bin/voicemode-switch"

if ! echo "$PATH" | grep -q "$HOME/.local/bin"; then
    warn "~/.local/bin is not in PATH — add to ~/.bashrc:"
    echo '    export PATH="$HOME/.local/bin:$PATH"'
fi

# ─── Step 6: OpenAI key in bashrc ────────────────────────────────────────────
header "Step 6: Shell environment"

if [ -n "$OPENAI_KEY" ]; then
    if grep -q "OPENAI_API_KEY" ~/.bashrc 2>/dev/null; then
        # Update existing
        sed -i "s|^export OPENAI_API_KEY=.*|export OPENAI_API_KEY=\"$OPENAI_KEY\"|" ~/.bashrc
        ok "Updated OPENAI_API_KEY in ~/.bashrc"
    else
        echo "export OPENAI_API_KEY=\"$OPENAI_KEY\"" >> ~/.bashrc
        ok "Added OPENAI_API_KEY to ~/.bashrc"
    fi
else
    if grep -q "OPENAI_API_KEY" ~/.bashrc 2>/dev/null; then
        ok "OPENAI_API_KEY already in ~/.bashrc"
    else
        warn "No OpenAI key set. For openai/hybrid modes, run:"
        echo '    echo '\''export OPENAI_API_KEY="sk-..."'\'' >> ~/.bashrc'
    fi
fi

# ─── Step 7: Start services ──────────────────────────────────────────────────
header "Step 7: Start local services"

cd "$SCRIPT_DIR"

if [ "$INSTALL_MODE" = "docker" ]; then
    echo "  Starting Docker containers (compute mode: $COMPUTE_MODE)..."
    # Stack the GPU override when requested; export the model for ${WHISPER_MODEL}.
    export WHISPER_MODEL
    COMPOSE_FILES=(-f "$SCRIPT_DIR/docker-compose.yml")
    case "$COMPUTE_MODE" in
        gpu)
            [ -f "$SCRIPT_DIR/docker-compose.gpu.yml" ] && COMPOSE_FILES+=(-f "$SCRIPT_DIR/docker-compose.gpu.yml")
            echo "  (GPU CUDA images will download on first start — this can take several minutes)" ;;
        hybrid)
            [ -f "$SCRIPT_DIR/docker-compose.hybrid.yml" ] && COMPOSE_FILES+=(-f "$SCRIPT_DIR/docker-compose.hybrid.yml")
            echo "  (Kokoro GPU image will download on first start — this can take a few minutes)" ;;
    esac
    # Native GPU Kokoro takes 8880 (Step 7a), so the Docker kokoro is not started.
    DOCKER_SERVICES=()
    if [ "$TTS_ENGINE" = "native-gpu" ]; then
        DOCKER_SERVICES=(whisper)
        [ "$PIPER_ENABLED" = "true" ] && DOCKER_SERVICES+=(piper)
        echo "  Speech output is native GPU Kokoro: not starting the Docker kokoro"
    fi
    if [ "$PIPER_ENABLED" = "true" ]; then
        docker compose "${COMPOSE_FILES[@]}" --profile piper up -d ${DOCKER_SERVICES[@]+"${DOCKER_SERVICES[@]}"} 2>&1 | sed 's/^/  /'
    else
        docker compose "${COMPOSE_FILES[@]}" up -d ${DOCKER_SERVICES[@]+"${DOCKER_SERVICES[@]}"} 2>&1 | sed 's/^/  /'
    fi

    echo "  Waiting for Whisper to be ready..."
    for i in $(seq 1 60); do
        if curl -sf --max-time 2 "http://127.0.0.1:9000/docs" > /dev/null 2>&1; then
            break
        fi
        sleep 1
    done
else
    warn "Native mode: Docker containers skipped. Start STT/TTS services manually."
fi

# ─── Step 7a-gpu: native GPU Kokoro venv ───────────────────────────────────
# A failed install falls back to the Docker Kokoro (docker install mode) or to
# Kokoro ONNX on the CPU (native install mode, which has no Docker).
if [ "$TTS_ENGINE" = "native-gpu" ]; then
    header "Step 7a-gpu: Native GPU Kokoro (kokoro-onnx on CUDA)"
    KG_VENV="$(vm_read_config KOKORO_ONNX_VENV "$KOKORO_GPU_DEFAULT_VENV")"
    echo "  Creating $KG_VENV (kokoro-onnx + onnxruntime-gpu 1.23.2 + CUDA libraries, about 3.3 GB)..."
    if vm_setup_kokoro_gpu "$KG_VENV" > /tmp/kokoro-gpu-install.log 2>&1; then
        ok "Native GPU Kokoro installed in $KG_VENV"
    else
        tail -3 /tmp/kokoro-gpu-install.log | sed 's/^/  /'
        TTS_ENGINE="docker"
        vm_write_tts_config docker
        if [ "$INSTALL_MODE" = "docker" ]; then
            fail "Native GPU Kokoro install failed (log: /tmp/kokoro-gpu-install.log) — falling back to the Docker Kokoro"
            KOKORO_ONNX="false"
            vm_write_config KOKORO_ONNX false
            docker compose "${COMPOSE_FILES[@]}" up -d kokoro 2>&1 | sed 's/^/  /'
        else
            fail "Native GPU Kokoro install failed (log: /tmp/kokoro-gpu-install.log) — falling back to Kokoro ONNX on the CPU"
        fi
    fi
fi

# ─── Step 7a: Kokoro ONNX (native TTS) ─────────────────────────────────────
if [ "$KOKORO_ONNX" = "true" ]; then
    header "Step 7a: Kokoro ONNX (native TTS)"

    if [ "$TTS_ENGINE" != "native-gpu" ]; then
        echo "  Installing kokoro-onnx..."
        pip3 install --user kokoro-onnx soundfile numpy 2>&1 | tail -1 | sed 's/^/  /'
        ok "kokoro-onnx installed"
    fi

    mkdir -p "$SCRIPT_DIR/models/kokoro"

    # German voice dm_martin: separate fine-tuned model (~325 MB), see docs/german-kokoro/
    echo "  Downloading German Kokoro model (dm_martin)..."
    if python3 "$SCRIPT_DIR/kokoro-onnx-server.py" --model-dir "$SCRIPT_DIR/models/kokoro" \
        --download-german; then
        ok "German Kokoro model ready (voice dm_martin)"
    else
        warn "German Kokoro model download failed - dm_martin unavailable, English voices unaffected"
    fi

    echo "  Starting Kokoro ONNX server..."
    KOKORO_ONNX_PID_FILE="/tmp/kokoro-onnx-server.pid"
    if [ -f "$KOKORO_ONNX_PID_FILE" ] && kill -0 "$(cat "$KOKORO_ONNX_PID_FILE")" 2>/dev/null; then
        warn "Kokoro ONNX server already running"
    else
        # Our own earlier server by exact pid, a Docker kokoro by name; anything else stops here.
        vm_free_port 8880 "$(vm_kokoro_own_re 8880)" kokoro || exit 1
        # KOKORO_PROVIDER as chosen above (voicemode-switch passes the same from the config).
        kokoro_args=()
        [ -z "$KOKORO_PROVIDER_CHOICE" ] || kokoro_args=(--provider "$KOKORO_PROVIDER_CHOICE")
        if [ "$TTS_ENGINE" = "native-gpu" ]; then
            # The wrapper puts the venv's CUDA libraries on LD_LIBRARY_PATH. Without a
            # provider, --require-gpu exits rather than run on the CPU (check the log if it
            # is gone); with auto it falls back to the CPU and says why.
            [ ${#kokoro_args[@]} -gt 0 ] || kokoro_args=(--require-gpu)
            nohup "$SCRIPT_DIR/scripts/kokoro-gpu-start.sh" "$KG_VENV" --port 8880 \
                --model-dir "$SCRIPT_DIR/models/kokoro" "${kokoro_args[@]}" \
                > /tmp/kokoro-onnx-server.log 2>&1 &
        else
            nohup python3 "$SCRIPT_DIR/kokoro-onnx-server.py" --port 8880 \
                --model-dir "$SCRIPT_DIR/models/kokoro" ${kokoro_args[@]+"${kokoro_args[@]}"} \
                > /tmp/kokoro-onnx-server.log 2>&1 &
        fi
        echo $! > "$KOKORO_ONNX_PID_FILE"
        echo "  Model will download on first request (~326 MB)..."
        sleep 2
        if kill -0 "$(cat "$KOKORO_ONNX_PID_FILE")" 2>/dev/null; then
            ok "Kokoro ONNX server started on port 8880"
        else
            fail "Kokoro ONNX server failed - check /tmp/kokoro-onnx-server.log"
        fi
    fi
fi

# ─── Step 7c: native GPU speech recognition (faster-whisper) ──────────────
if [ "$STT_ENGINE" = "faster-whisper" ]; then
    header "Step 7c: Native GPU speech recognition (faster-whisper)"
    FW_VENV="$(vm_read_config FASTER_WHISPER_VENV "$FASTER_WHISPER_DEFAULT_VENV")"
    FW_MODEL="$(vm_read_config FASTER_WHISPER_MODEL "$FASTER_WHISPER_DEFAULT_MODEL")"
    # Same bind as whisper-proxy.py (0.0.0.0), so Windows still reaches WSL's 2022.
    FW_HOST="$(vm_read_config FASTER_WHISPER_HOST 0.0.0.0)"
    echo "  Creating $FW_VENV (faster-whisper + CUDA libraries, about 2.6 GB)..."
    if vm_setup_faster_whisper "$FW_VENV" > /tmp/faster-whisper-install.log 2>&1; then
        ok "faster-whisper installed in $FW_VENV"
    else
        tail -3 /tmp/faster-whisper-install.log | sed 's/^/  /'
        fail "faster-whisper install failed (log: /tmp/faster-whisper-install.log) — falling back to the Docker whisper"
        STT_ENGINE="docker"
        vm_write_stt_config docker
    fi
fi

if [ "$STT_ENGINE" = "faster-whisper" ]; then
    echo "  Starting faster-whisper server..."
    # Our own earlier server or proxy by exact pid, a Docker whisper by name; anything else stops here.
    vm_free_port 2022 "$(vm_stt_own_re 2022)" whisper || exit 1
    nohup "$SCRIPT_DIR/scripts/faster-whisper-start.sh" "$FW_VENV" --host "$FW_HOST" --port 2022 --model "$FW_MODEL" \
        > /tmp/faster-whisper-server.log 2>&1 &
    echo $! > /tmp/faster-whisper-server.pid
    sleep 1
    if kill -0 "$(cat /tmp/faster-whisper-server.pid)" 2>/dev/null; then
        ok "faster-whisper server started; it answers once the model ($FW_MODEL) is loaded"
        echo "  (the first start downloads the model; check: curl http://127.0.0.1:2022/health)"
    else
        fail "faster-whisper server failed — check /tmp/faster-whisper-server.log"
    fi
else
    echo "  Starting Whisper proxy..."
    # Our own earlier server or proxy by exact pid, a Docker whisper by name; anything else stops here.
    vm_free_port 2022 "$(vm_stt_own_re 2022)" whisper || exit 1
    nohup python3 "$SCRIPT_DIR/whisper-proxy.py" --port 2022 --whisper-url http://127.0.0.1:9000 \
        > /tmp/whisper-proxy.log 2>&1 &
    echo $! > /tmp/whisper-proxy.pid
    sleep 1

    if kill -0 "$(cat /tmp/whisper-proxy.pid)" 2>/dev/null; then
        ok "All services running"
    else
        fail "Proxy failed — check /tmp/whisper-proxy.log"
    fi
fi

# ─── Step 7b: Install Piper TTS ────────────────────────────────────────────
if [ "$PIPER_ENABLED" = "true" ]; then
    header "Step 7b: Piper TTS"

    if [ "$INSTALL_MODE" = "native" ]; then
        if command -v pip3 >/dev/null 2>&1; then
            pip3 install --user piper-tts 2>&1 | tail -1
            ok "piper-tts installed"
        else
            fail "pip3 not found — install Python packages first"
        fi
    fi

    # Create models directory
    mkdir -p "$SCRIPT_DIR/models/piper"
    ok "Piper models directory created"

    # Start piper proxy
    echo "  Starting Piper proxy..."
    PIPER_PID_FILE="/tmp/piper-proxy.pid"
    if [ -f "$PIPER_PID_FILE" ] && kill -0 "$(cat "$PIPER_PID_FILE")" 2>/dev/null; then
        warn "Piper proxy already running"
    else
        nohup python3 "$SCRIPT_DIR/piper-proxy.py" --port 8881 \
            --voices-file "$SCRIPT_DIR/voices/piper-voices.json" \
            --models-dir "$SCRIPT_DIR/models/piper" \
            > /tmp/piper-proxy.log 2>&1 &
        echo $! > "$PIPER_PID_FILE"
        sleep 1
        if kill -0 "$(cat "$PIPER_PID_FILE")" 2>/dev/null; then
            ok "Piper proxy started"
        else
            fail "Piper proxy failed — check /tmp/piper-proxy.log"
        fi
    fi
fi

# ─── Step 8: Apply patches ──────────────────────────────────────────────────
header "Step 8: Apply voicemode-local patches"

if [ -x "$SCRIPT_DIR/patches/apply.sh" ]; then
    "$SCRIPT_DIR/patches/apply.sh" 2>&1 | sed 's/^/  /'
    ok "Patches applied"
else
    warn "No patches found (patches/apply.sh not found)"
fi

# ─── Done ─────────────────────────────────────────────────────────────────────
header "Installation complete!"
echo ""
echo "  Next steps:"
echo "    1. Switch mode:    voicemode-switch local|piper|hybrid|openai"
echo "    2. Restart Claude Code"
echo "    3. Use:            /voicemode:converse"
echo ""
echo "  Service management:"
echo "    voicemode-switch start    # Start Docker + proxy"
echo "    voicemode-switch stop     # Stop everything"
echo "    voicemode-switch status   # Health check"
echo ""

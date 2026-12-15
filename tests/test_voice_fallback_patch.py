"""patches/patch_voice_fallback.py: the wrappers it appends to simple_failover.py and
tools/converse.py, run in a small stand-in package (any package name: the wrappers import
relatively), and its application to pristine voice-mode sources (VM_SRC)."""
import asyncio
import importlib
import json
import os
import shutil
import subprocess
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PATCHES = REPO / "patches"
PATCHER = PATCHES / "patch_voice_fallback.py"
ROUTE_PATCHER = PATCHES / "patch_voice_fallback_route.py"  # the next manifest step

FAILOVER = '''\
from typing import Optional, Tuple, Dict, Any
from .config import TTS_BASE_URLS

CALLS = []
ROUTES = []   # (voice, the endpoints the failover would try)
INSTALLED = {"af_sky", "bm_george"}


def _resolve_tts_endpoints(voice, ref_text_override):
    return TTS_BASE_URLS, None


def is_local_provider(url):
    return "127.0.0.1" in url


def _failure(voice):
    return {"error_type": "all_providers_failed", "attempted_endpoints": [
        {"endpoint": TTS_BASE_URLS[0] + "/audio/speech", "voice": voice,
         "error": "Error code: 404 - {'error': \\"Voice '%s' not found\\"}" % voice}]}


async def simple_tts_failover(
    text: str,
    voice: str,
    model: Optional[str] = None,
    **kwargs
):
    CALLS.append(("play", voice, kwargs))
    ROUTES.append((voice, list(_resolve_tts_endpoints(voice, None)[0])))
    if voice in INSTALLED:
        return True, {}, {"voice": voice}
    return False, None, _failure(voice)


async def simple_tts_synthesize(
    text: str,
    voice: str,
    model: Optional[str] = None,
    **kwargs
):
    CALLS.append(("synth", voice, kwargs))
    if voice in INSTALLED:
        return True, [0.0], 24000, {}, {"voice": voice}
    return False, None, None, None, _failure(voice)
'''

CONVERSE = '''\
async def _converse_core(
    message=None,
    voice=None,
):
    from ..simple_failover import simple_tts_failover
    ok, _, config = await simple_tts_failover(message, voice)
    return "spoken" if ok else "failed"


async def converse(message=None, voice=None):
    result = await _converse_core(message=message, voice=voice)
    return result + " | widgets"
'''


class _Voices(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        data = json.dumps({"voices": ["af_sky", "bm_george", "ef_dora"]}).encode()
        self.send_response(200 if self.path == "/v1/audio/voices" else 404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def voices_server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Voices)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/v1"
    httpd.shutdown()
    httpd.server_close()


def _run(target):
    return subprocess.run([sys.executable, str(PATCHER), str(target)], capture_output=True, text=True)


def _run_route(target):
    return subprocess.run([sys.executable, str(ROUTE_PATCHER), str(target)], capture_output=True, text=True)


@pytest.fixture
def package(tmp_path, voices_server, monkeypatch):
    name = "vmfb_" + uuid.uuid4().hex[:8]
    pkg = tmp_path / name
    (pkg / "tools").mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "tools" / "__init__.py").write_text("")
    (pkg / "config.py").write_text(f"TTS_BASE_URLS = [{voices_server!r}, 'https://api.openai.com/v1']\n"
                                   "TTS_VOICES = ['bm_george', 'af_sky']\n")
    (pkg / "simple_failover.py").write_text(FAILOVER)
    (pkg / "tools" / "converse.py").write_text(CONVERSE)
    for module in ("voice_languages.py", "voice_fallback.py"):
        shutil.copy(PATCHES / module, pkg / module)
    for rel in ("simple_failover.py", "tools/converse.py"):
        r = _run(pkg / rel)
        assert r.returncode == 0, r.stdout + r.stderr
    r = _run_route(pkg / "simple_failover.py")
    assert r.returncode == 0, r.stdout + r.stderr
    monkeypatch.syspath_prepend(str(tmp_path))
    yield name, pkg
    for key in [k for k in sys.modules if k == name or k.startswith(name + ".")]:
        del sys.modules[key]


def test_an_unknown_voice_is_spoken_with_an_installed_one_and_converse_says_so(package):
    name, _ = package
    converse = importlib.import_module(f"{name}.tools.converse")
    failover = importlib.import_module(f"{name}.simple_failover")
    result = asyncio.run(converse.converse(message="Hello", voice="bf_nobody"))
    assert result == "spoken | Voice bf_nobody is not installed here; spoke with bm_george. | widgets"
    assert [c[1] for c in failover.CALLS] == ["bf_nobody", "bm_george"]


def test_an_installed_voice_has_no_note(package):
    name, _ = package
    converse = importlib.import_module(f"{name}.tools.converse")
    assert asyncio.run(converse.converse(message="Hello", voice="af_sky")) == "spoken | widgets"


def test_the_synthesis_path_falls_back_too(package):
    name, _ = package
    failover = importlib.import_module(f"{name}.simple_failover")
    ok, samples, rate, _, config = asyncio.run(failover.simple_tts_synthesize("Hi", "af_nobody", None, speed=1.2))
    assert ok and config["voice"] == "bm_george" and config["requested_voice"] == "af_nobody"
    assert failover.CALLS == [("synth", "af_nobody", {"speed": 1.2}), ("synth", "bm_george", {"speed": 1.2})]


def test_patching_is_idempotent(package):
    _, pkg = package
    for rel in ("simple_failover.py", "tools/converse.py"):
        once = (pkg / rel).read_bytes()
        r = _run(pkg / rel)
        assert r.returncode == 0 and "already patched (voice fallback)" in r.stdout
        assert (pkg / rel).read_bytes() == once


def test_drift_fails_loudly_and_leaves_the_file(tmp_path):
    target = tmp_path / "simple_failover.py"
    target.write_text(FAILOVER.replace("async def simple_tts_synthesize(\n", "async def synthesize(\n"))
    before = target.read_bytes()
    r = _run(target)
    assert r.returncode == 1 and "ANCHOR DRIFT" in r.stderr
    assert target.read_bytes() == before


def test_crlf_is_kept(tmp_path):
    target = tmp_path / "converse.py"
    target.write_bytes(CONVERSE.replace("\n", "\r\n").encode())
    assert _run(target).returncode == 0
    data = target.read_bytes()
    assert b"\n" not in data.replace(b"\r\n", b"")


@pytest.mark.skipif(not os.environ.get("VM_SRC"), reason="VM_SRC is not set")
def test_applies_to_pristine_8_12_0_through_apply_py(tmp_path):
    src = Path(os.environ["VM_SRC"])
    pkg = tmp_path / "voice_mode"
    (pkg / "tools").mkdir(parents=True)
    for name in ("control_channel.py", "control_socket.py", "core.py", "simple_failover.py", "streaming.py", "audio_player.py",
                 "conch_notify.py", "conch_queue.py", "conch.py", "config.py", "conversation_logger.py",
                 "provider_discovery.py", "voice_profiles.py", "heard.py"):
        shutil.copy(src / name, pkg / name)
    shutil.copy(src / "converse.py", pkg / "tools" / "converse.py")
    shutil.copy(src / "configuration_management.py", pkg / "tools" / "configuration_management.py")
    r = subprocess.run([sys.executable, str(PATCHES / "apply.py"), "--package-dir", str(pkg)],
                       capture_output=True, text=True, env=dict(os.environ, PYTHONUTF8="1"))
    assert r.returncode == 0, r.stdout + r.stderr
    failover = (pkg / "simple_failover.py").read_text(encoding="utf-8")
    converse = (pkg / "tools" / "converse.py").read_text(encoding="utf-8")
    assert "VOICE FALLBACK (voicemode-local)" in failover and "VOICE FALLBACK (voicemode-local)" in converse
    assert failover.count("VOICE FALLBACK ROUTE (voicemode-local)") == 1   # the next manifest step
    # The fallback wraps whatever simple_tts_failover is at the end: tts_chunks' wrapper.
    assert failover.index("from .tts_chunks import speak_in_chunks") < failover.index(
        "_vml_simple_tts_failover_one_voice = simple_tts_failover")
    assert (pkg / "voice_fallback.py").is_file() and (pkg / "voice_languages.py").is_file()
    if (src / "voice_profiles.py").is_file():   # 9.x: also at resolution time
        assert "VOICE FALLBACK (voicemode-local)" in (pkg / "voice_profiles.py").read_text(encoding="utf-8")


# -- voice-mode 9.x: at resolution time (voice_profiles.py) ------------------------------------
# 9.2.0 resolves the voice before any endpoint is tried (converse returns "Error: Unresolvable
# voice" before the conch), so the wrappers above never see a voice no endpoint has.

PROFILE_STUBS = {
    "url_match.py": "def is_openai_url(url):\n    return 'api.openai.com' in (url or '')\n",
}


def _src920():
    raw = os.environ.get("VM_SRC")
    if not raw:
        pytest.skip("VM_SRC not set (dir holding pristine 9.2.0 sources)")
    src = Path(raw)
    if not (src / "voice_profiles.py").is_file():
        pytest.skip(f"{src} has no voice_profiles.py: not voice-mode 9.x")
    return src


@pytest.fixture
def resolver(tmp_path, voices_server, monkeypatch):
    """resolver(urls=None, patched=True, discovery=True) -> (voice_profiles, voice_fallback)."""
    made = []
    monkeypatch.setenv("VOICEMODE_VOICES_DIR", str(tmp_path / "no-voices"))
    monkeypatch.syspath_prepend(str(tmp_path))

    def make(urls=None, patched=True, discovery=True):
        name = "vmfr_" + uuid.uuid4().hex[:8]
        pkg = tmp_path / name
        pkg.mkdir()
        (pkg / "__init__.py").write_text("")
        urls = [voices_server] if urls is None else urls
        (pkg / "config.py").write_text(
            f"TTS_BASE_URLS = {urls!r}\nSTT_BASE_URLS = []\nOPENAI_API_KEY = None\n"
            "TTS_VOICES = ['bm_george', 'af_sky']\nTTS_MODEL_PROVIDER_DEFAULTS = {}\nTTS_MODEL_DEFAULT = 'tts-1'\n"
            "CARTESIA_MODEL = CARTESIA_FALLBACK_MODEL = CARTESIA_VOICE_ID = CARTESIA_API_KEY = None\n")
        for rel, text in PROFILE_STUBS.items():
            (pkg / rel).write_text(text)
        for rel in ("voice_profiles.py", "provider_discovery.py"):
            shutil.copy(_src920() / rel, pkg / rel)
        for module in ("voice_languages.py", "voice_fallback.py"):
            shutil.copy(PATCHES / module, pkg / module)
        if discovery:
            for rel in ("provider_discovery.py", "voice_profiles.py"):
                r = subprocess.run([sys.executable, str(PATCHES / "patch_local_voice_discovery.py"), str(pkg / rel)],
                                   capture_output=True, text=True)
                assert r.returncode == 0, r.stdout + r.stderr
        if patched:
            r = _run(pkg / "voice_profiles.py")
            assert r.returncode == 0, r.stdout + r.stderr
        made.append(name)
        return (importlib.import_module(f"{name}.voice_profiles"),
                importlib.import_module(f"{name}.voice_fallback"))

    yield make
    for name in made:
        for key in [k for k in sys.modules if k == name or k.startswith(name + ".")]:
            del sys.modules[key]


def test_pristine_9_2_0_refuses_an_uninstalled_voice(resolver):
    vp, _ = resolver(patched=False)
    with pytest.raises(vp.Unresolvable):
        vp.resolve_voice("bf_nobody")


@pytest.mark.parametrize("discovery", [True, False], ids=["with-discovery", "without-discovery"])
def test_an_uninstalled_voice_resolves_to_an_installed_one_and_says_so(resolver, discovery):
    vp, vf = resolver(discovery=discovery)
    with vf.notes_scope() as notes:
        r = vp.resolve_voice("bf_nobody")
        again = vp.resolve_voice("bf_nobody")   # converse, then each TTS request
        assert notes == []                       # said only once the stand-in has spoken
        vf._confirm_spoken("bm_george")
    assert (r.requested, r.resolved, r.kind, r.via) == ("bf_nobody", "bm_george", "provider", "voice-fallback")
    assert again.resolved == "bm_george"
    assert notes == ["Voice bf_nobody is not installed here; spoke with bm_george."]


def test_the_voice_of_the_same_language_is_preferred(resolver):
    vp, vf = resolver()
    with vf.notes_scope():
        assert vp.resolve_voice("ef_nobody").resolved == "ef_dora"


def test_a_name_without_a_language_is_still_refused(resolver):
    vp, vf = resolver()
    with vf.notes_scope() as notes:
        with pytest.raises(vp.Unresolvable):
            vp.resolve_voice("xx_nonexistent")
    assert notes == []


def test_an_installed_or_seeded_voice_is_unchanged(resolver):
    vp, vf = resolver()
    with vf.notes_scope() as notes:
        r = vp.resolve_voice("af_sky")
    assert (r.resolved, r.via) == ("af_sky", "provider-native") and notes == []


def test_never_an_openai_voice(resolver):
    vp, vf = resolver(urls=["https://api.openai.com/v1"])
    with pytest.raises(vp.Unresolvable):
        vp.resolve_voice("bf_nobody")


def test_a_local_server_that_is_down_keeps_the_refusal(resolver):
    vp, _ = resolver(urls=["http://127.0.0.1:1/v1"])
    with pytest.raises(vp.Unresolvable):
        vp.resolve_voice("bf_nobody")


def test_the_other_resolver_errors_are_untouched(resolver):
    vp, _ = resolver()
    with pytest.raises(vp.VoiceResolutionError):
        vp.resolve_voice("")
    with pytest.raises(vp.Unresolvable):
        vp.resolve_voice("bf_nobody/x")


def test_voice_profiles_patch_is_idempotent_and_keeps_crlf(tmp_path):
    target = tmp_path / "voice_profiles.py"
    target.write_bytes((_src920() / "voice_profiles.py").read_bytes().replace(b"\n", b"\r\n"))
    assert _run(target).returncode == 0
    once = target.read_bytes()
    r = _run(target)
    assert r.returncode == 0 and "already patched (voice fallback)" in r.stdout
    assert target.read_bytes() == once and b"\n" not in once.replace(b"\r\n", b"")


def test_a_stand_in_that_fails_to_synthesize_is_named_in_the_note(package):
    """Talos #2219 r2: with_fallback chose the stand-in, it failed too: the result says so."""
    name, _ = package
    failover = importlib.import_module(f"{name}.simple_failover")
    vf = importlib.import_module(f"{name}.voice_fallback")
    failover.INSTALLED.clear()          # TTS is down: even the stand-in fails
    with vf.notes_scope() as notes:
        ok, _, _ = asyncio.run(failover.simple_tts_failover("Hi", "bf_nobody"))
    assert not ok
    assert notes == ["Voice bf_nobody is not installed here; tried bm_george, which failed."]


def test_converse_passes_the_raw_requested_voice_and_the_note_is_confirmed(package):
    """Real upstream converse calls TTS with voice=voice (the requested id, not the resolved
    one), so _confirm_spoken must match the pending stand-in on the requested id. Driven
    through the wrapped simple_tts_failover, as converse does."""
    name, _ = package
    failover = importlib.import_module(f"{name}.simple_failover")
    vf = importlib.import_module(f"{name}.voice_fallback")
    failover.INSTALLED.add("bf_nobody")  # upstream's own resolver speaks the request with bm_george
    with vf.notes_scope() as notes:
        used = vf.resolution_fallback("bf_nobody", base_urls=[], configured=["bm_george"],
                                      is_local=lambda u: True, installed=lambda: [("bm_george", "English")])
        assert used == "bm_george" and notes == []
        ok, _, _ = asyncio.run(failover.simple_tts_failover("Hi", "bf_nobody"))   # RAW requested id
    assert ok and notes == ["Voice bf_nobody is not installed here; spoke with bm_george."]


def test_the_stand_in_request_goes_to_local_servers_only(package):
    """Review 2026-12-15: the stand-in must never reach a cloud endpoint (with
    VOICEMODE_TTS_VOICE_SUBSTITUTION=true OpenAI would speak it). The wrapped
    _resolve_tts_endpoints drops every non-local endpoint for the stand-in request only."""
    name, _ = package
    failover = importlib.import_module(f"{name}.simple_failover")
    config = importlib.import_module(f"{name}.config")
    ok, _, _ = asyncio.run(failover.simple_tts_failover("Hello", "bf_nobody"))
    assert ok
    assert failover.ROUTES == [("bf_nobody", list(config.TTS_BASE_URLS)),      # unchanged
                               ("bm_george", [config.TTS_BASE_URLS[0]])]        # local only
    asyncio.run(failover.simple_tts_failover("Hello", "af_sky"))
    assert failover.ROUTES[-1] == ("af_sky", list(config.TTS_BASE_URLS))     # outside: unchanged


# -- patch_voice_fallback_route.py: its own step since 2026-12-15 (change control) ------------

def test_route_patch_applies_once_after_the_fallback_patch(tmp_path):
    target = tmp_path / "simple_failover.py"
    target.write_text(FAILOVER)
    assert _run(target).returncode == 0
    r = _run_route(target)
    assert r.returncode == 0 and "patched (voice fallback route)" in r.stdout
    once = target.read_text()
    assert once.count("VOICE FALLBACK ROUTE (voicemode-local)") == 1
    assert once.count("_vml_resolve_tts_endpoints_unrestricted = _resolve_tts_endpoints") == 1
    # Before the fallback wrapper rebinds simple_tts_failover, after upstream's resolver.
    assert once.index("def _resolve_tts_endpoints(voice") < once.index(
        "_vml_resolve_tts_endpoints_unrestricted") < once.index(
        "_vml_simple_tts_failover_one_voice = simple_tts_failover")
    r = _run_route(target)
    assert r.returncode == 0 and "already patched (voice fallback route)" in r.stdout
    assert target.read_text() == once


def test_route_patch_refuses_without_the_fallback_wrapper(tmp_path):
    target = tmp_path / "simple_failover.py"
    target.write_text(FAILOVER)                       # patch_voice_fallback.py not applied
    before = target.read_bytes()
    r = _run_route(target)
    assert r.returncode == 1 and "ANCHOR DRIFT" in r.stderr
    assert "_vml_simple_tts_failover_one_voice" in r.stderr and "patch_voice_fallback.py must run first" in r.stderr
    assert target.read_bytes() == before


def test_route_patch_refuses_when_upstreams_resolver_is_gone(tmp_path):
    target = tmp_path / "simple_failover.py"
    target.write_text(FAILOVER)
    assert _run(target).returncode == 0
    target.write_text(target.read_text().replace("def _resolve_tts_endpoints(", "def _endpoints("))
    before = target.read_bytes()
    r = _run_route(target)
    assert r.returncode == 1 and "ANCHOR DRIFT" in r.stderr and "_resolve_tts_endpoints" in r.stderr
    assert target.read_bytes() == before


def test_route_patch_keeps_crlf_and_names_its_target(tmp_path):
    target = tmp_path / "simple_failover.py"
    target.write_text(FAILOVER)
    assert _run(target).returncode == 0
    target.write_bytes(target.read_bytes().replace(b"\n", b"\r\n"))
    assert _run_route(target).returncode == 0
    assert b"\n" not in target.read_bytes().replace(b"\r\n", b"")
    other = tmp_path / "converse.py"
    other.write_text(CONVERSE)
    r = _run_route(other)
    assert r.returncode == 2 and "simple_failover.py" in r.stderr

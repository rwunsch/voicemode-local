"""patches/patch_local_voice_discovery.py on pristine voice-mode 9.2.0 (VM812_SRC).

9.2.0's resolver accepts a bare provider voice only when known_provider_voices() names it,
and every non-OpenAI endpoint there is seeded with the Kokoro set (provider_discovery.py
KNOWN_KOKORO_VOICES). So Piper's p_de_thorsten, or dm_martin on a Kokoro with German, raised
Unresolvable although a configured endpoint serves them. The patch asks the configured
non-OpenAI endpoints for their voices (GET {base_url}/audio/voices) when, and only when, a
name is not in the seed.

The pristine provider_discovery.py and voice_profiles.py run in a small stand-in package (a
stub config and url_match), against a local HTTP server standing in for the endpoints.
"""
import importlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

PATCHES = Path(__file__).resolve().parent.parent / "patches"
SCRIPT = PATCHES / "patch_local_voice_discovery.py"
MARKER = "LOCAL VOICE DISCOVERY (voicemode-local)"
TARGETS = ("provider_discovery.py", "voice_profiles.py")

PIPER = {"object": "list",
         "data": [{"id": "p_de_thorsten", "language_name": "German"}, {"id": "p_de_eva"}],
         "voices": [{"id": "p_de_thorsten", "language_name": "German"}, {"id": "p_de_eva"}]}
KOKORO_DE = {"voices": ["af_sky", "dm_martin"]}


def _src() -> Path:
    raw = os.environ.get("VM812_SRC")
    if not raw:
        pytest.skip("VM812_SRC not set (dir holding pristine 9.2.0 sources)")
    src = Path(raw)
    if "def known_provider_voices" not in (src / "provider_discovery.py").read_text(encoding="utf-8"):
        pytest.skip(f"{src} is not voice-mode 9.x (no known_provider_voices)")
    return src


def _run(target):
    return subprocess.run([sys.executable, str(SCRIPT), str(target)], capture_output=True, text=True)


class Endpoints:
    """One HTTP server; each path prefix /<name>/v1 is one endpoint with its own answer."""

    def __init__(self):
        self.answers = {}   # name -> (status, body, delay)
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                outer.requests.append(self.path)
                name = self.path.strip("/").split("/")[0]
                status, body, delay = outer.answers.get(name, (404, {"error": "no"}, 0))
                if delay:
                    time.sleep(delay)
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def url(self, name, status=200, body=None, delay=0):
        self.answers[name] = (status, body, delay)
        return f"http://127.0.0.1:{self.httpd.server_address[1]}/{name}/v1"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def endpoints():
    e = Endpoints()
    yield e
    e.close()


def _closed_port_url():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return f"http://127.0.0.1:{port}/v1"


CONFIG = """\
TTS_BASE_URLS = []
STT_BASE_URLS = []
OPENAI_API_KEY = None
TTS_VOICES = ["af_sky"]
TTS_MODEL_PROVIDER_DEFAULTS = {}
TTS_MODEL_DEFAULT = "tts-1"
CARTESIA_MODEL = CARTESIA_FALLBACK_MODEL = CARTESIA_VOICE_ID = CARTESIA_API_KEY = None
"""
URL_MATCH = "def is_openai_url(url):\n    return 'api.openai.com' in (url or '')\n"


@pytest.fixture
def make_package(tmp_path, monkeypatch):
    """make_package(urls, patched=True) -> (voice_profiles, provider_discovery)."""
    made = []
    monkeypatch.setenv("VOICEMODE_VOICES_DIR", str(tmp_path / "no-voices"))
    monkeypatch.syspath_prepend(str(tmp_path))

    def make(urls, patched=True):
        name = "vmlvd_" + uuid.uuid4().hex[:8]
        pkg = tmp_path / name
        pkg.mkdir()
        (pkg / "__init__.py").write_text("")
        (pkg / "config.py").write_text(CONFIG + f"TTS_BASE_URLS = {list(urls)!r}\n")
        (pkg / "url_match.py").write_text(URL_MATCH)
        for target in TARGETS:
            shutil.copy(_src() / target, pkg / target)
            if patched:
                r = _run(pkg / target)
                assert r.returncode == 0, r.stdout + r.stderr
        made.append(name)
        return (importlib.import_module(f"{name}.voice_profiles"),
                importlib.import_module(f"{name}.provider_discovery"))

    yield make
    for name in made:
        for key in [k for k in sys.modules if k == name or k.startswith(name + ".")]:
            del sys.modules[key]


def _resolves(vp, voice):
    try:
        r = vp.resolve_voice(voice)
        return (r.kind, r.resolved, r.via)
    except vp.Unresolvable:
        return "Unresolvable"


# --- the bug, on pristine 9.2.0 ----------------------------------------------------

def test_pristine_refuses_a_voice_an_endpoint_serves(make_package, endpoints):
    vp, _ = make_package([endpoints.url("kokoro", body=KOKORO_DE), endpoints.url("piper", body=PIPER)],
                         patched=False)
    assert _resolves(vp, "p_de_thorsten") == "Unresolvable"
    assert _resolves(vp, "dm_martin") == "Unresolvable"
    assert _resolves(vp, "am_puck") == ("provider", "am_puck", "provider-native")
    assert endpoints.requests == []


# --- the fix --------------------------------------------------------------------------

def test_a_voice_an_endpoint_lists_resolves(make_package, endpoints):
    vp, _ = make_package([endpoints.url("kokoro", body=KOKORO_DE), endpoints.url("piper", body=PIPER)])
    assert _resolves(vp, "p_de_thorsten") == ("provider", "p_de_thorsten", "provider-native")
    assert _resolves(vp, "p_de_eva") == ("provider", "p_de_eva", "provider-native")
    assert _resolves(vp, "dm_martin") == ("provider", "dm_martin", "provider-native")


def test_no_request_for_a_seeded_voice(make_package, endpoints):
    vp, _ = make_package([endpoints.url("kokoro", body=KOKORO_DE), endpoints.url("piper", body=PIPER)])
    for voice in ("af_sky", "am_puck", "bm_daniel", "jf_alpha"):
        assert _resolves(vp, voice)[0] == "provider"
    assert endpoints.requests == []


def test_each_endpoint_is_asked_once(make_package, endpoints):
    vp, _ = make_package([endpoints.url("kokoro", body=KOKORO_DE), endpoints.url("piper", body=PIPER)])
    for _ in range(3):
        for voice in ("p_de_thorsten", "p_de_eva", "dm_martin", "xx_nonexistent"):
            _resolves(vp, voice)
    assert sorted(endpoints.requests) == ["/kokoro/v1/audio/voices", "/piper/v1/audio/voices"]


def test_a_truly_unknown_voice_still_raises(make_package, endpoints):
    vp, _ = make_package([endpoints.url("kokoro", body=KOKORO_DE), endpoints.url("piper", body=PIPER)])
    with pytest.raises(vp.Unresolvable):
        vp.resolve_voice("xx_nonexistent")


@pytest.mark.parametrize("body", [{"voices": ["p_de_thorsten"]}, ["p_de_thorsten"],
                                  [{"id": "p_de_thorsten"}], PIPER, {"data": [{"id": "p_de_thorsten"}]}],
                         ids=["voices", "list", "list-of-ids", "ours", "data-only"])
def test_every_listing_shape(make_package, endpoints, body):
    vp, _ = make_package([endpoints.url("piper", body=body)])
    assert _resolves(vp, "p_de_thorsten")[0] == "provider"


# Our Kokoro servers started before 79fa5ef answer {"object": "list", "data": [...]} only, as
# OpenAI-style servers do (the two running here on 2026-11-29 did). Their voices resolve too.
KOKORO_DATA_ONLY = {"object": "list", "data": [{"id": "af_sky", "language": "en"},
                                               {"id": "dm_martin", "language": "de", "language_name": "German"}]}


def test_a_server_answering_with_data_only_resolves_its_voices(make_package, endpoints):
    vp, _ = make_package([endpoints.url("kokoro", body=KOKORO_DATA_ONLY)])
    assert _resolves(vp, "dm_martin")[0] == "provider"
    with pytest.raises(vp.Unresolvable):
        vp.resolve_voice("xx_nonexistent")


def test_voices_wins_over_data_when_both_are_lists(make_package, endpoints):
    vp, _ = make_package([endpoints.url("piper", body={"voices": ["p_de_eva"], "data": [{"id": "p_de_thorsten"}]})])
    assert _resolves(vp, "p_de_eva")[0] == "provider"
    assert _resolves(vp, "p_de_thorsten") == "Unresolvable"


@pytest.mark.parametrize("body", [{"data": "p_de_thorsten"}, {"voices": "p_de_thorsten"}, "nonsense",
                                  {"voices": [{"name": "p_de_thorsten"}, 7, None]}],
                         ids=["data-string", "voices-string", "string", "no-ids"])
def test_an_odd_answer_changes_nothing(make_package, endpoints, body):
    vp, _ = make_package([endpoints.url("piper", body=body)])
    assert _resolves(vp, "p_de_thorsten") == "Unresolvable"
    assert _resolves(vp, "af_sky")[0] == "provider"


# --- an endpoint that does not answer keeps today's behaviour --------------------------------

def test_an_endpoint_that_is_down(make_package, endpoints):
    vp, _ = make_package([_closed_port_url(), endpoints.url("piper", body=PIPER)])
    assert _resolves(vp, "af_sky")[0] == "provider"         # the seed, as before
    assert _resolves(vp, "p_de_thorsten")[0] == "provider"  # the other endpoint still counts
    vp2, _ = make_package([_closed_port_url()])
    assert _resolves(vp2, "p_de_thorsten") == "Unresolvable"
    assert _resolves(vp2, "af_sky")[0] == "provider"


def test_an_endpoint_that_errors(make_package, endpoints):
    vp, _ = make_package([endpoints.url("piper", status=500, body={"error": "boom"})])
    assert _resolves(vp, "p_de_thorsten") == "Unresolvable"


def test_a_slow_endpoint_costs_at_most_the_short_timeout_once(make_package, endpoints):
    vp, pd = make_package([endpoints.url("piper", body=PIPER, delay=1.5)])
    pd.VOICE_LISTING_TIMEOUT = 0.3
    start = time.monotonic()
    assert _resolves(vp, "p_de_thorsten") == "Unresolvable"
    first = time.monotonic() - start
    start = time.monotonic()
    assert _resolves(vp, "p_de_thorsten") == "Unresolvable"   # remembered: no second wait
    second = time.monotonic() - start
    assert first < 1.2 and second < 0.2, (first, second)
    assert endpoints.requests == ["/piper/v1/audio/voices"]


def test_a_failed_endpoint_is_asked_again_later(make_package, endpoints):
    url = endpoints.url("piper", status=503, body={"error": "starting"})
    vp, pd = make_package([url])
    assert _resolves(vp, "p_de_thorsten") == "Unresolvable"
    endpoints.answers["piper"] = (200, PIPER, 0)
    assert _resolves(vp, "p_de_thorsten") == "Unresolvable"   # within the retry interval
    pd.VOICE_LISTING_RETRY = 0.0
    assert _resolves(vp, "p_de_thorsten")[0] == "provider"


def test_openai_and_cartesia_are_never_asked(make_package, monkeypatch):
    vp, pd = make_package(["https://api.openai.com/v1", "https://api.cartesia.ai/v1"])
    asked = []
    monkeypatch.setattr(pd.httpx, "get", lambda *a, **k: asked.append(a) or (_ for _ in ()).throw(AssertionError))
    assert _resolves(vp, "p_de_thorsten") == "Unresolvable"
    assert asked == []


def test_a_config_reload_is_followed(make_package, endpoints):
    vp, pd = make_package([])
    assert _resolves(vp, "p_de_thorsten") == "Unresolvable"
    pd.config.TTS_BASE_URLS = [endpoints.url("piper", body=PIPER)]
    assert _resolves(vp, "p_de_thorsten")[0] == "provider"


# --- the patch script ---------------------------------------------------------------------

@pytest.fixture
def pristine(tmp_path):
    d = tmp_path / "pristine"
    d.mkdir()
    for target in TARGETS:
        shutil.copy(_src() / target, d / target)
    return d


@pytest.mark.parametrize("target", TARGETS)
def test_idempotent(pristine, target):
    assert _run(pristine / target).returncode == 0
    once = (pristine / target).read_bytes()
    r = _run(pristine / target)
    assert r.returncode == 0 and "already patched" in r.stdout
    assert (pristine / target).read_bytes() == once and MARKER.encode() in once


@pytest.mark.parametrize("target,old", [
    ("provider_discovery.py", "def known_provider_voices() -> frozenset:\n"),
    ("voice_profiles.py", "        if name in known_provider_voices():\n"),
])
def test_drift_fails_loudly_and_writes_nothing(pristine, target, old):
    path = pristine / target
    text = path.read_text(encoding="utf-8").replace(old, old.replace("known_provider_voices", "kpv"))
    path.write_text(text, encoding="utf-8")
    r = _run(path)
    assert r.returncode == 1 and "ANCHOR DRIFT" in r.stderr
    assert path.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("target", TARGETS)
def test_crlf_is_kept(pristine, target):
    path = pristine / target
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert _run(path).returncode == 0
    data = path.read_bytes()
    assert MARKER.encode() in data and b"\n" not in data.replace(b"\r\n", b"")


def test_refuses_other_files(tmp_path):
    other = tmp_path / "converse.py"
    other.write_text("x = 1\n")
    assert _run(other).returncode == 2

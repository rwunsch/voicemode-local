"""piper-proxy.py: --no-download / VOICEMODE_PIPER_NO_DOWNLOAD, and sha256-checked downloads.

FELIX review, 2026-12-15: a listed model that disappeared while the proxy ran was downloaded
again from Hugging Face without any check, although FELIX pins its downloads. Reproduced in
process the same day: urlretrieve was called and its bytes were loaded as the model; corrupt
bytes then crashed the request handler (the connection closed with no answer) and stayed on disk.

Now, as kokoro-onnx-server.py --no-download: a missing model is an error naming the file and
where to get it (HTTP 503 per request; exit 1 at start for the default voice), never a download.
Without it a download is checked against the voice's "sha256" in the voices file when it has one,
written beside the target first and moved into place only when it matches.

In process, on loopback; downloads are faked, so nothing touches the network or ~/.voicemode."""
import hashlib
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

REPO = pathlib.Path(__file__).resolve().parent.parent
PROXY = REPO / "piper-proxy.py"
MODEL = "de_DE-eva_k-x_low"
GOOD_ONNX, GOOD_JSON = b"onnx bytes", b'{"audio": {"sample_rate": 16000}}'


def _load():
    spec = importlib.util.spec_from_file_location("piper_proxy_no_download_under_test", PROXY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sha(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def proxy(tmp_path, monkeypatch):
    """(module, base_url, models_dir, downloads): a handler serving one voice from an empty
    models dir. Downloads are faked: every URL asked is recorded and answered from ONLINE."""
    monkeypatch.delenv("VOICEMODE_PIPER_NO_DOWNLOAD", raising=False)
    pp = _load()
    models = tmp_path / "models"
    downloads = []
    online = {".onnx": GOOD_ONNX, ".onnx.json": GOOD_JSON}

    def fake_fetch(url, dest):
        downloads.append(url)
        suffix = ".onnx.json" if url.endswith(".onnx.json") else ".onnx"
        pathlib.Path(dest).write_bytes(online[suffix])

    def no_network(*args, **kwargs):
        raise AssertionError("a test must never reach the network")

    monkeypatch.setattr(pp, "fetch_url", fake_fetch)
    monkeypatch.setattr(pp.urllib.request, "urlretrieve", no_network)
    # Synthesis is not under test: a "model" loads as an object that speaks silence.
    monkeypatch.setattr(pp, "load_piper_voice", lambda path: object())
    monkeypatch.setattr(pp, "synthesize_wav_bytes", lambda voice, text: b"RIFF")
    monkeypatch.setattr(pp, "convert_wav", lambda wav, fmt: (b"\0\0", "audio/pcm"))

    class Handler(pp.PiperProxyHandler):
        voices_config = {"default_voice": "p_de_eva",
                         "voices": [{"id": "p_de_eva", "language_name": "German", "piper_model": MODEL}]}
        models_dir = models
        no_download = False

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield pp, Handler, f"http://127.0.0.1:{httpd.server_address[1]}", models, downloads, online
    httpd.shutdown()
    httpd.server_close()


def _speak(base, voice="p_de_eva"):
    req = urllib.request.Request(f"{base}/v1/audio/speech", method="POST",
                                 data=json.dumps({"input": "Hallo", "voice": voice,
                                                  "response_format": "pcm"}).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read().decode("latin-1")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def _voices(base):
    with urllib.request.urlopen(f"{base}/v1/audio/voices", timeout=10) as resp:
        return [v["id"] for v in json.loads(resp.read())["data"]]


def _install(models, onnx=GOOD_ONNX, js=GOOD_JSON):
    models.mkdir(parents=True, exist_ok=True)
    (models / f"{MODEL}.onnx").write_bytes(onnx)
    (models / f"{MODEL}.onnx.json").write_bytes(js)


# -- the setting ----------------------------------------------------------------------------

@pytest.mark.parametrize("flag,env,want", [
    (False, None, False), (True, None, True), (False, "1", True), (False, "true", True),
    (False, " Yes ", True), (False, "on", True), (False, "0", False), (False, "false", False),
    (False, "", False), (True, "0", True),
])
def test_no_download_follows_the_flag_or_the_environment(monkeypatch, flag, env, want):
    pp = _load()
    if env is None:
        monkeypatch.delenv("VOICEMODE_PIPER_NO_DOWNLOAD", raising=False)
    else:
        monkeypatch.setenv("VOICEMODE_PIPER_NO_DOWNLOAD", env)
    assert pp.no_download_enabled(flag) is want


# -- no download ----------------------------------------------------------------------------

def test_without_no_download_a_missing_model_is_still_downloaded(proxy):
    """Today's default stays: the proxy fetches a listed voice's model on first use."""
    pp, handler, base, models, downloads, _ = proxy
    status, _ = _speak(base)
    assert status == 200 and len(downloads) == 2
    assert (models / f"{MODEL}.onnx").read_bytes() == GOOD_ONNX


def test_no_download_answers_503_naming_the_file_and_downloads_nothing(proxy):
    pp, handler, base, models, downloads, _ = proxy
    handler.no_download = True
    status, body = _speak(base)
    assert status == 503 and downloads == []
    assert f"{MODEL}.onnx" in body and "--no-download" in body
    assert "huggingface.co/rhasspy/piper-voices" in body   # where to get it
    assert not (models / f"{MODEL}.onnx").exists()


def test_no_download_also_needs_the_config_file(proxy):
    """piper loads <model>.onnx.json beside the model: missing, it is the same error."""
    pp, handler, base, models, downloads, _ = proxy
    handler.no_download = True
    _install(models)
    (models / f"{MODEL}.onnx.json").unlink()
    status, body = _speak(base)
    assert status == 503 and f"{MODEL}.onnx.json" in body and downloads == []


def test_no_download_with_the_files_in_place_speaks(proxy):
    pp, handler, base, models, downloads, _ = proxy
    handler.no_download = True
    _install(models)
    status, _ = _speak(base)
    assert status == 200 and downloads == []


def test_no_download_lists_only_the_voices_it_can_speak(proxy):
    """/v1/audio/voices is what the voice fallback and the pill take as installed: with
    --no-download a voice whose files are missing would only fail, so it is not listed."""
    pp, handler, base, models, downloads, _ = proxy
    handler.no_download = True
    assert _voices(base) == []
    _install(models)
    assert _voices(base) == ["p_de_eva"]
    handler.no_download = False
    (models / f"{MODEL}.onnx").unlink()
    assert _voices(base) == ["p_de_eva"]       # it would be downloaded: listed, as before


# -- the hash check on download ---------------------------------------------------------------

def _pin(handler, onnx=GOOD_ONNX, js=GOOD_JSON):
    handler.voices_config["voices"][0]["sha256"] = {"onnx": _sha(onnx), "onnx.json": _sha(js)}


def test_a_download_matching_its_sha256_is_kept(proxy):
    pp, handler, base, models, downloads, _ = proxy
    _pin(handler)
    status, _ = _speak(base)
    assert status == 200 and len(downloads) == 2
    assert (models / f"{MODEL}.onnx").read_bytes() == GOOD_ONNX
    assert sorted(p.name for p in models.iterdir()) == [f"{MODEL}.onnx", f"{MODEL}.onnx.json"]


def test_a_download_not_matching_its_sha256_is_refused_and_removed(proxy):
    pp, handler, base, models, downloads, online = proxy
    _pin(handler)
    online[".onnx"] = b"tampered"
    status, body = _speak(base)
    assert status == 502 and "sha256" in body and f"{MODEL}.onnx" in body
    assert not (models / f"{MODEL}.onnx").exists()            # never moved into place
    assert [p.name for p in models.iterdir() if p.name.startswith(MODEL + ".onnx.")] in ([], [f"{MODEL}.onnx.json"])
    assert not any(p.name.endswith(".part") for p in models.iterdir())


def test_a_corrupt_model_answers_500_instead_of_dropping_the_connection(proxy, monkeypatch):
    """Found while reproducing: PiperVoice.load raising (a corrupt file) escaped the handler,
    so the client saw "Remote end closed connection without response"."""
    pp, handler, base, models, downloads, _ = proxy
    _install(models)

    def broken(path):
        raise ValueError("Expecting value: line 1 column 1 (char 0)")

    monkeypatch.setattr(pp, "load_piper_voice", broken)
    status, body = _speak(base)
    assert status == 500 and "could not load" in body


def test_the_repo_voices_file_pins_what_the_windows_install_pins():
    """voices/piper-voices.json's sha256 for p_de_thorsten and p_de_eva equal
    scripts/windows/dependencies.json's, the hashes taken by downloading and hashing the files."""
    deps = json.loads((REPO / "scripts/windows/dependencies.json").read_text(encoding="utf-8"))
    pinned = {pathlib.Path(m["path"]).name: m["sha256"] for m in deps["models"] if m.get("feature") == "piper"}
    voices = json.loads((REPO / "voices/piper-voices.json").read_text(encoding="utf-8"))["voices"]
    checked = 0
    for voice in voices:
        for suffix, sha in (voice.get("sha256") or {}).items():
            assert pinned[f"{voice['piper_model']}.{suffix}"] == sha, voice["id"]
            checked += 1
    assert checked == 4      # thorsten and eva, .onnx and .onnx.json


# -- at start -------------------------------------------------------------------------------

def test_no_download_at_start_exits_1_naming_the_default_voices_missing_file(tmp_path):
    voices = tmp_path / "voices.json"
    voices.write_text(json.dumps({"default_voice": "p_de_eva",
                                  "voices": [{"id": "p_de_eva", "piper_model": MODEL}]}))
    env = {**os.environ, "VOICEMODE_PIPER_WARMUP": "0"}
    env.pop("VOICEMODE_PIPER_NO_DOWNLOAD", None)
    run = subprocess.run([sys.executable, str(PROXY), "--host", "127.0.0.1", "--port", "0",
                          "--voices-file", str(voices), "--models-dir", str(tmp_path / "models"),
                          "--no-download"], capture_output=True, text=True, timeout=60, env=env)
    assert run.returncode == 1
    assert f"{MODEL}.onnx" in run.stderr and "--no-download" in run.stderr
    assert not (tmp_path / "models").exists() or not any((tmp_path / "models").iterdir())


def test_two_downloads_of_the_same_file_each_use_their_own_part(tmp_path, monkeypatch):
    """Review 2026-12-15: two first requests for a voice (ThreadingHTTPServer) both downloaded
    to <name>.part, so one could replace or remove the other's half-written file. Each now gets
    its own temporary file beside the target; both end with the checked file in place."""
    pp = _load()
    dest = tmp_path / f"{MODEL}.onnx"
    parts, inside = [], threading.Barrier(2, timeout=10)

    def fake_fetch(url, part):
        parts.append(pathlib.Path(part))
        inside.wait()                          # both downloads are writing at the same time
        pathlib.Path(part).write_bytes(GOOD_ONNX)

    monkeypatch.setattr(pp, "fetch_url", fake_fetch)
    errors = []

    def one():
        try:
            pp.download_checked("https://example.invalid/x.onnx", dest, _sha(GOOD_ONNX))
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=one) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(15)
    assert errors == []
    assert len(set(parts)) == 2 and all(p.parent == dest.parent for p in parts)
    assert dest.read_bytes() == GOOD_ONNX
    assert sorted(p.name for p in tmp_path.iterdir()) == [dest.name]     # no part left behind


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_a_downloaded_model_gets_the_umask_mode_not_mkstemp_0600(tmp_path, monkeypatch):
    pp = _load()
    monkeypatch.setattr(pp, "_UMASK", 0o022)
    monkeypatch.setattr(pp, "fetch_url", lambda url, part: pathlib.Path(part).write_bytes(GOOD_ONNX))
    dest = tmp_path / f"{MODEL}.onnx"
    pp.download_checked("https://example.invalid/x.onnx", dest, _sha(GOOD_ONNX))
    assert (dest.stat().st_mode & 0o777) == 0o644

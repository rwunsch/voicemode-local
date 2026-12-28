"""patches/voice_languages.py and patches/voice_fallback.py: an uninstalled voice is spoken
with an installed voice of the same language, never a 500 (Stephan, 2026-11-16: FELIX's chat
asked for a voice that was not installed and its first reply failed with HTTP 500).

Only local servers are asked which voices they have, and OpenAI is never the fallback (no
silent cloud substitution). Any failure that is not "unknown voice" keeps today's result."""
import asyncio
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

PATCHES = Path(__file__).resolve().parent.parent / "patches"
if str(PATCHES) not in sys.path:
    sys.path.insert(0, str(PATCHES))

import voice_fallback as vf  # noqa: E402
import voice_languages as vl  # noqa: E402


# -- languages --------------------------------------------------------------------------

@pytest.mark.parametrize("voice,language", [
    ("af_sky", "English"), ("bm_george", "English"), ("ef_dora", "Spanish"), ("ff_siwis", "French"),
    ("hf_alpha", "Hindi"), ("im_nicola", "Italian"), ("jm_kumo", "Japanese"), ("pf_dora", "Portuguese"),
    ("zf_xiaobei", "Chinese"), ("dm_martin", "German"), ("p_de_thorsten", "German"), ("p_nl_nathalie", "Dutch"),
    ("p_pl_gosia", "Polish"), ("p_ru_dmitri", "Russian"), ("p_ko_hana", "Korean"),
    ("nova", None), ("", None), (None, None), ("xf_x", None),
])
def test_language_from_a_voice_id(voice, language):
    assert vl.language_from_id(voice) == language


@pytest.mark.parametrize("name,code", [
    ("English", "en"), ("German", "de"), ("Spanish", "es"), ("French", "fr"), ("Italian", "it"),
    ("Japanese", "ja"), ("Portuguese", "pt"), ("Chinese", "zh"), ("Hindi", "hi"), ("Dutch", "nl"),
    ("Polish", "pl"), ("Russian", "ru"), ("Korean", "ko"), ("german", "de"), (" English ", "en"),
    ("Klingon", None), ("", None), (None, None),
])
def test_iso_code_of_a_language_name(name, code):
    assert vl.iso_code(name) == code


def test_voice_pairs_reads_both_answer_shapes():
    assert vl.voice_pairs({"data": [{"id": "af_sky", "language_name": "English"},
                                    {"id": "p_de_eva", "language_name": "German"},
                                    {"id": "odd"}, "junk"]}) == [("af_sky", "English"), ("p_de_eva", "German")]
    assert vl.voice_pairs({"voices": ["af_sky", "ef_dora", "zz"]}) == [("af_sky", "English"), ("ef_dora", "Spanish")]
    # The Piper proxy answers both keys, "voices" holding dicts: "data" wins.
    assert vl.voice_pairs({"data": [{"id": "p_de_eva", "language_name": "German"}],
                           "voices": [{"id": "p_de_eva"}]}) == [("p_de_eva", "German")]
    assert vl.voice_pairs(["af_sky"]) == [] and vl.voice_pairs(None) == []


# -- what counts as "unknown voice" ------------------------------------------------------

LOCAL_K, LOCAL_P, CLOUD = "http://127.0.0.1:8880/v1", "http://localhost:8881/v1", "https://api.openai.com/v1"


def _local(url):
    return "127.0.0.1" in url or "localhost" in url


def _attempt(base, error, voice="af_nobody"):
    return {"endpoint": f"{base}/audio/speech", "provider": "kokoro", "voice": voice, "model": "tts-1",
            "error": error}


@pytest.mark.parametrize("error", [
    "Error code: 404 - {'error': \"Voice 'af_nobody' not found\"}",                 # our kokoro-onnx server
    "Error code: 404 - <p>Message: Voice &#x27;af_nobody&#x27; not found.</p>",     # piper-proxy send_error
    "Error code: 400 - {'detail': {'error': 'validation_error', 'message': \"Voice 'af_nobody' not found. "
    "Available voices: af_sky\"}}",                                                 # Kokoro-FastAPI
    "Error code: 500 - {'error': \"'af_nobody'\"}",                                 # kokoro-onnx-server before 404
    "Unknown voice: af_nobody",
])
def test_unknown_voice_errors_are_recognised(error):
    assert vf.is_unknown_voice_error(error, "af_nobody")


@pytest.mark.parametrize("error", [
    "Connection error.", "Request timed out.", "Error code: 500 - {'error': 'CUDA out of memory'}",
    "Error code: 401 - invalid api key", "", None,
    "Error code: 500 - {'error': \"'af_sky'\"}",   # another voice's KeyError is not ours
])
def test_other_errors_are_not(error):
    assert not vf.is_unknown_voice_error(error, "af_nobody")


def test_unknown_everywhere_needs_every_local_endpoint_to_say_so():
    unknown = "Error code: 404 - {'error': \"Voice 'af_nobody' not found\"}"
    both = {"attempted_endpoints": [_attempt(LOCAL_K, unknown), _attempt(LOCAL_P, "Error code: 404 - Voice "
                                                                         "&#x27;af_nobody&#x27; not found"),
                                    _attempt(CLOUD, "Error code: 400 - invalid voice")]}
    assert vf.unknown_everywhere(both, "af_nobody", _local)
    one_down = {"attempted_endpoints": [_attempt(LOCAL_K, unknown), _attempt(LOCAL_P, "Connection error.")]}
    assert not vf.unknown_everywhere(one_down, "af_nobody", _local)
    cloud_only = {"attempted_endpoints": [_attempt(CLOUD, unknown)]}
    assert not vf.unknown_everywhere(cloud_only, "af_nobody", _local)
    assert not vf.unknown_everywhere({}, "af_nobody", _local)
    assert not vf.unknown_everywhere(None, "af_nobody", _local)


# -- choosing the fallback ---------------------------------------------------------------

INSTALLED = [("af_sky", "English"), ("bm_george", "English"), ("ef_dora", "Spanish"), ("dm_martin", "German"),
             ("p_de_thorsten", "German")]


@pytest.mark.parametrize("voice,configured,expected", [
    ("af_nobody", [], "af_sky"),                       # same language, first installed
    ("bf_nobody", ["bm_george", "af_sky"], "bm_george"),  # a configured voice of that language first
    ("p_de_nobody", [], "dm_martin"),                  # German from Piper's id
    ("em_nobody", ["af_sky"], "ef_dora"),
    ("jm_nobody", ["af_sky", "ef_dora"], "af_sky"),    # no Japanese: the first VOICEMODE_VOICES entry
    ("nova", ["bm_george"], "bm_george"),              # unknown language: the first configured
    ("jm_nobody", [], None),                           # nothing to fall back to
])
def test_choose(voice, configured, expected):
    installed = [pair for pair in INSTALLED if pair[0] != voice]
    assert vf.choose(voice, installed, configured) == expected


def test_never_fall_back_to_the_same_voice():
    assert vf.choose("af_sky", [("af_sky", "English")], ["af_sky"]) is None


# -- asking the local servers ------------------------------------------------------------

class _Voices(BaseHTTPRequestHandler):
    answers = {}

    def log_message(self, *args):
        pass

    def do_GET(self):
        body = self.answers.get(self.server.server_address[1])
        if body is None or self.path != "/v1/audio/voices":
            self.send_response(404)
            self.end_headers()
            return
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def servers():
    started = []

    def start(body):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Voices)
        _Voices.answers[httpd.server_address[1]] = body
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        started.append(httpd)
        return f"http://127.0.0.1:{httpd.server_address[1]}/v1"

    yield start
    for httpd in started:
        httpd.shutdown()
        httpd.server_close()


def test_installed_voices_asks_local_servers_only(servers):
    kokoro = servers({"voices": ["af_sky", "ef_dora"]})
    piper = servers({"object": "list", "data": [{"id": "p_de_eva", "language_name": "German"}],
                     "voices": [{"id": "p_de_eva"}]})
    asked = []
    real = vf._fetch_json

    def fetch(url):
        asked.append(url)
        return real(url)

    pairs = vf.installed_voices([kokoro, "http://127.0.0.1:1/v1", piper, CLOUD], _local, fetch=fetch)
    assert pairs == [("af_sky", "English"), ("ef_dora", "Spanish"), ("p_de_eva", "German")]
    assert all("openai" not in url for url in asked)


# -- the whole retry ---------------------------------------------------------------------

def _failure(voice, error="Error code: 404 - {'error': \"Voice '%s' not found\"}"):
    attempts = [_attempt(LOCAL_K, error % voice if "%s" in error else error, voice),
                _attempt(CLOUD, "Error code: 400 - invalid voice", voice)]
    return False, None, {"error_type": "all_providers_failed", "attempted_endpoints": attempts}


def _speaker(installed=("af_sky", "bm_george"), error=None):
    calls = []

    async def call(text, voice, model=None, **kwargs):
        calls.append((text, voice, model, kwargs))
        if voice in installed:
            return True, {"ttfa": 0.1}, {"base_url": LOCAL_K, "voice": voice, "provider": "kokoro"}
        return _failure(voice, error) if error else _failure(voice)

    return call, calls


def _run(call, voice, *, configured=("af_sky",), installed=INSTALLED):
    async def go():
        with vf.notes_scope() as notes:
            result = await vf.with_fallback(call, "Hello", voice, None, {"speed": 1.0},
                                            base_urls=[LOCAL_K, CLOUD], configured=list(configured),
                                            is_local=_local, installed=lambda: list(installed))
        return result, notes
    return asyncio.run(go())


def test_an_unknown_voice_is_spoken_with_an_installed_one_of_its_language():
    call, calls = _speaker()
    (ok, metrics, config), notes = _run(call, "bf_nobody", configured=["bm_george", "af_sky"])
    assert ok and config["voice"] == "bm_george"
    assert [c[1] for c in calls] == ["bf_nobody", "bm_george"]
    assert calls[1][3] == {"speed": 1.0}                      # the same request, another voice
    assert notes == ["Voice bf_nobody is not installed here; spoke with bm_george."]
    assert config["requested_voice"] == "bf_nobody"
    assert config["voice_fallback_note"] == notes[0]


def test_a_working_voice_is_called_once():
    call, calls = _speaker()
    (ok, _, config), notes = _run(call, "af_sky")
    assert ok and [c[1] for c in calls] == ["af_sky"] and notes == []


def test_a_failure_that_is_neither_unknown_nor_a_server_failure_keeps_todays_result():
    # Was "Connection error." until 2026-12-15: a local server failure now falls back too
    # (the tests at the end of this file); a 401 still keeps today's result.
    call, calls = _speaker(error="Error code: 401 - invalid api key")
    result, notes = _run(call, "bf_nobody")
    assert result[0] is False and result[2]["error_type"] == "all_providers_failed"
    assert [c[1] for c in calls] == ["bf_nobody"] and notes == []


def test_nothing_to_fall_back_to_keeps_todays_result():
    call, calls = _speaker()
    result, notes = _run(call, "jm_nobody", configured=[], installed=[("af_sky", "English")])
    assert result[0] is False and len(calls) == 1 and notes == []


def test_the_fallback_is_tried_once_and_a_second_failure_is_returned():
    call, calls = _speaker(installed=())
    result, notes = _run(call, "af_nobody")
    assert result[0] is False and [c[1] for c in calls] == ["af_nobody", "af_sky"]
    assert notes == [vf.note_failed("af_nobody", "af_sky")]


def test_a_five_tuple_synthesis_result_works_too():
    calls = []

    async def synth(text, voice, model=None, **kwargs):
        calls.append(voice)
        if voice == "af_sky":
            return True, [0.0], 24000, {}, {"voice": voice}
        failure = _failure(voice)
        return False, None, None, None, failure[2]

    (ok, samples, rate, _, config), notes = _run(synth, "af_nobody")
    assert ok and rate == 24000 and config["voice"] == "af_sky" and calls == ["af_nobody", "af_sky"]
    assert notes == ["Voice af_nobody is not installed here; spoke with af_sky."]


def test_without_a_scope_the_note_is_only_logged(caplog):
    call, _ = _speaker()

    async def go():
        return await vf.with_fallback(call, "Hi", "af_nobody", None, {}, base_urls=[LOCAL_K],
                                      configured=["af_sky"], is_local=_local,
                                      installed=lambda: list(INSTALLED))
    import logging
    with caplog.at_level(logging.WARNING, logger="voicemode"):
        ok, _, config = asyncio.run(go())
    assert ok and "spoke with af_sky" in caplog.text


def test_a_fallback_is_never_a_cloud_voice():
    """Only local servers are asked, and only a voice they have is chosen: a configured cloud
    voice (nova) is skipped, so the retry can never become OpenAI speech."""
    assert vf.choose("af_nobody", [], ["nova"]) is None
    assert vf.choose("jm_nobody", [("af_sky", "English")], ["nova", "af_sky"]) == "af_sky"
    assert vf.installed_voices([CLOUD], _local, fetch=lambda url: pytest.fail("asked the cloud")) == []


def test_suffix():
    assert vf.suffix([]) == ""
    assert vf.suffix(["A.", "B."]) == " | A. B."


# -- at resolution time (voice-mode 9.x: the resolver refuses before any endpoint is tried) --

AT_RESOLUTION = [("af_sky", "English"), ("bm_george", "English"), ("p_de_thorsten", "German")]


def _resolution_fallback(voice, configured=("bm_george", "af_sky"), installed=AT_RESOLUTION):
    return vf.resolution_fallback(voice, base_urls=["http://127.0.0.1:1/v1"], configured=list(configured),
                                  is_local=lambda url: True, installed=lambda: list(installed))


@pytest.mark.parametrize("voice,expected", [
    ("dm_martin", "p_de_thorsten"),     # German, not installed: an installed German voice
    ("p_de_eva", "p_de_thorsten"),
    ("bf_nobody", "bm_george"),         # English: the first configured English voice
    ("ff_nobody", "bm_george"),         # French, none installed: the first configured voice
])
def test_resolution_fallback_chooses_as_with_fallback(voice, expected):
    with vf.notes_scope() as notes:
        assert _resolution_fallback(voice) == expected
        assert notes == []                  # not yet spoken
        vf._confirm_spoken(expected)        # the TTS request with it succeeded
    assert notes == [vf.note(voice, expected)]


@pytest.mark.parametrize("voice", ["xx_nonexistent", "nova", "", None, "af_sky/x", "af_nobody[1]",
                                   "./clip.wav", "/abs/clip.wav", "~/clip.wav"])
def test_resolution_fallback_leaves_names_without_a_language_or_not_bare_refused(voice):
    """A typo that names no language, a path, a group walk or an index stays Unresolvable."""
    with vf.notes_scope() as notes:
        assert _resolution_fallback(voice) is None
    assert notes == []


def test_resolution_fallback_with_nothing_installed_is_none():
    with vf.notes_scope() as notes:
        assert _resolution_fallback("dm_martin", installed=[]) is None
    assert notes == []


def test_the_note_is_recorded_once_per_converse_call():
    """The resolver runs several times in one turn (converse, then each TTS request)."""
    with vf.notes_scope() as notes:
        for _ in range(3):
            assert _resolution_fallback("dm_martin") == "p_de_thorsten"
            vf._confirm_spoken("p_de_thorsten")
    assert notes == [vf.note("dm_martin", "p_de_thorsten")]


def test_resolution_fallback_never_raises():
    def broken():
        raise OSError("down")
    assert vf.resolution_fallback("dm_martin", base_urls=[], configured=[], is_local=lambda u: True,
                                  installed=broken) is None


def test_resolution_fallback_asks_local_servers_only(servers):
    """Through installed_voices: a non-local endpoint is never asked, so never chosen."""
    local = servers({"voices": ["af_sky", "p_de_thorsten"]})
    remote = servers({"voices": ["dm_cloud"]})
    with vf.notes_scope() as notes:
        used = vf.resolution_fallback("dm_martin", base_urls=[remote, local], configured=[],
                                      is_local=lambda url: url == local)
        vf._confirm_spoken(used)
    assert used == "p_de_thorsten" and notes == [vf.note("dm_martin", "p_de_thorsten")]


def test_resolution_fallback_keeps_the_requested_voice_when_a_server_lists_it_again():
    """Talos #2219 r2: the resolver refused dm_martin while its voice list was stale (a listing
    that failed once), but the live listing has it again. choose() leaves the requested voice
    out, so the German request was spoken with an English voice. A voice a local server lists
    is spoken as itself, with no note."""
    back = [("af_sky", "English"), ("bm_george", "English"), ("dm_martin", "German")]
    with vf.notes_scope() as notes:
        assert _resolution_fallback("dm_martin", installed=back) == "dm_martin"
    assert notes == []


def _after_resolution(spoken_ok):
    """resolution_fallback, then the turn's TTS request with the voice it chose."""
    async def tts(text, voice, model=None, **kwargs):
        if spoken_ok:
            return True, {"ttfa": 0.1}, {"base_url": LOCAL_K, "voice": voice}
        return False, None, {"error_type": "all_providers_failed", "attempted_endpoints": [
            _attempt(LOCAL_K, "Error code: 503 - busy", voice)]}

    with vf.notes_scope() as notes:
        used = _resolution_fallback("dm_martin")
        before = list(notes)
        result = asyncio.run(vf.with_fallback(tts, "Hallo", used, None, {}, base_urls=[LOCAL_K],
                                              configured=[], is_local=_local, installed=lambda: []))
    return used, before, result, notes


def test_the_resolution_note_waits_for_the_speech():
    """Talos #2219 r2: the note says "spoke with" only once the stand-in voice has spoken."""
    used, before, result, notes = _after_resolution(spoken_ok=True)
    assert used == "p_de_thorsten" and before == [] and result[0]
    assert notes == [vf.note("dm_martin", "p_de_thorsten")]


def test_no_spoke_with_note_when_the_speech_failed():
    used, before, result, notes = _after_resolution(spoken_ok=False)
    assert used == "p_de_thorsten" and not result[0]
    assert "spoke with" not in " ".join(notes)


def test_a_failed_stand_in_says_it_was_tried():
    """Talos #2219 r2: the agent must tell "voice missing" from "TTS down"."""
    used, before, result, notes = _after_resolution(spoken_ok=False)
    assert notes == ["Voice dm_martin is not installed here; tried p_de_thorsten, which failed."]
    assert notes == [vf.note_failed("dm_martin", "p_de_thorsten")]


# -- a local server that FAILED, not one that lacks the voice (FELIX review, 2026-12-15) --------
# Piper dead (connection refused), answering 500, or timing out for p_de_thorsten lost the turn:
# with_fallback only fell back when every local server said "unknown voice". Now a local server
# failure falls back too, by the same rules (same language first, then VOICEMODE_VOICES; local
# servers only, never OpenAI), and the note says the voice failed rather than "not installed".

KOKORO, PIPER = "http://127.0.0.1:8880/v1", "http://127.0.0.1:8881/v1"
KOKORO_VOICES = {"voices": ["af_sky", "bm_george"]}                     # no German model
KOKORO_DE_VOICES = {"voices": ["af_sky", "bm_george", "dm_martin"]}     # German model installed
PIPER_VOICES = {"object": "list", "data": [{"id": "p_de_thorsten", "language_name": "German"},
                                           {"id": "p_de_eva", "language_name": "German"}]}

REFUSED = "Connection error."
SERVER_500 = "Error code: 500 - <p>Message: piper synthesis failed: boom</p>"
TIMED_OUT = ("Request timed out after 30 s. Not sent again without streaming: the local speech "
             "service would generate the same speech a second time.")


def _fetcher(answers, asked=None):
    """fetch(url) for installed_voices: answers maps a base URL to its /audio/voices body;
    a base without one is down."""
    def fetch(url):
        if asked is not None:
            asked.append(url)
        base = url[:-len("/audio/voices")]
        if base not in answers:
            raise OSError("connection refused")
        return answers[base]
    return fetch


def _piper_failure(voice, error):
    """The failover's result for a Piper voice: Kokoro rejects it as unknown, Piper fails with
    error, OpenAI rejects it."""
    return False, None, {"error_type": "all_providers_failed", "attempted_endpoints": [
        _attempt(KOKORO, f"Error code: 404 - {{'error': \"Voice '{voice}' not found\"}}", voice),
        _attempt(PIPER, error, voice),
        _attempt(CLOUD, "Error code: 400 - invalid voice", voice)]}


def _served_by(speaks, error):
    """A fake failover: a voice in speaks succeeds on the server named there; any other voice
    fails as _piper_failure with error."""
    calls = []

    async def call(text, voice, model=None, **kwargs):
        calls.append(voice)
        if voice in speaks:
            return True, {"ttfa": 0.1}, {"base_url": speaks[voice], "voice": voice}
        return _piper_failure(voice, error)

    return call, calls


def _run_live(call, voice, answers, configured=("af_sky",), asked=None):
    async def go():
        with vf.notes_scope() as notes:
            result = await vf.with_fallback(call, "Guten Tag", voice, None, {},
                                            base_urls=[KOKORO, PIPER, CLOUD], configured=list(configured),
                                            is_local=_local, fetch=_fetcher(answers, asked))
        return result, notes
    return asyncio.run(go())


@pytest.mark.parametrize("error", [REFUSED, "Error code: 503 - busy", SERVER_500, TIMED_OUT,
                                   "Request timed out.", "[Errno 111] Connection refused",
                                   "All connection attempts failed", "Server disconnected without sending a response."])
def test_server_failures_are_recognised(error):
    assert vf.is_server_failure(error)


@pytest.mark.parametrize("error", ["TTS request failed", "Error code: 401 - invalid api key",
                                   "Error code: 400 - bad request", "", None,
                                   "Error code: 404 - {'error': \"Voice 'x' not found\"}"])
def test_other_errors_are_not_server_failures(error):
    assert not vf.is_server_failure(error)


def test_piper_down_speaks_german_with_dm_martin_where_it_can_speak():
    """Connection refused: Piper lists nothing, so its voices are not candidates; Kokoro lists
    dm_martin only where the German model is installed (kokoro-onnx-server list_voices)."""
    call, calls = _served_by({"dm_martin": KOKORO}, REFUSED)
    (ok, _, config), notes = _run_live(call, "p_de_thorsten", {KOKORO: KOKORO_DE_VOICES})
    assert ok and calls == ["p_de_thorsten", "dm_martin"]
    assert notes == ["Voice p_de_thorsten failed; spoke with dm_martin."]
    assert config["requested_voice"] == "p_de_thorsten" and config["voice_fallback_note"] == notes[0]


def test_piper_down_without_another_german_voice_has_no_stand_in():
    """Review ruling 2026-12-15: after a server failure a stand-in must speak the requested
    voice's language. No other German voice can speak (no German Kokoro model): the failure
    stands, with a truthful note; never bm_george reading German text."""
    call, calls = _served_by({"bm_george": KOKORO}, REFUSED)
    result, notes = _run_live(call, "p_de_thorsten", {KOKORO: KOKORO_VOICES},
                              configured=["nova", "bm_george", "af_sky"])
    assert result[0] is False and calls == ["p_de_thorsten"]
    assert notes == ["Voice p_de_thorsten failed; no other German voice is available here."]


def test_an_english_voice_is_never_stood_in_by_a_german_one():
    """The reviewer's lang.py: Piper first, Kokoro refused, af_sky asked for, p_de_thorsten
    configured first. It was spoken by p_de_thorsten (English text in a German voice)."""
    calls = []

    async def call(text, voice, model=None, **kwargs):
        calls.append(voice)
        if voice.startswith("p_de"):
            return True, {}, {"base_url": PIPER}
        return False, None, {"attempted_endpoints": [
            _attempt(PIPER, f"Error code: 404 - Voice '{voice}' not found", voice),
            _attempt(KOKORO, REFUSED, voice), _attempt(CLOUD, "not an OpenAI voice", voice)]}

    async def go():
        with vf.notes_scope() as notes:
            result = await vf.with_fallback(call, "Hello, how are you today?", "af_sky", None, {},
                                            base_urls=[PIPER, KOKORO, CLOUD], configured=["p_de_thorsten"],
                                            is_local=_local, fetch=_fetcher({PIPER: PIPER_VOICES}))
        return result, notes
    result, notes = asyncio.run(go())
    assert result[0] is False and calls == ["af_sky"]
    assert notes == ["Voice af_sky failed; no other English voice is available here."]


def test_a_failed_voice_whose_language_is_unknown_has_no_stand_in():
    call, calls = _served_by({"af_sky": KOKORO}, REFUSED)
    result, notes = _run_live(call, "nova", {KOKORO: KOKORO_VOICES})
    assert result[0] is False and calls == ["nova"]
    assert notes == ["Voice nova failed; no other voice of its language is available here."]


def test_piper_500_prefers_a_configured_german_voice_then_the_listed_order():
    call, calls = _served_by({"p_de_eva": PIPER}, SERVER_500)
    (ok, _, _), notes = _run_live(call, "p_de_thorsten", {KOKORO: KOKORO_VOICES, PIPER: PIPER_VOICES})
    assert ok and calls == ["p_de_thorsten", "p_de_eva"]
    assert notes == ["Voice p_de_thorsten failed; spoke with p_de_eva."]


def test_piper_timeout_never_sends_a_second_synthesis_to_piper():
    """patch_tts_no_double_synthesis: a timed-out local server is still generating the first
    request. A stand-in on ANOTHER server is a different request and is fine; a stand-in on the
    server that timed out (p_de_eva) would make it synthesise twice, so its voices are skipped."""
    call, calls = _served_by({"p_de_eva": PIPER, "dm_martin": KOKORO}, TIMED_OUT)
    asked = []
    (ok, _, _), notes = _run_live(call, "p_de_thorsten", {KOKORO: KOKORO_DE_VOICES, PIPER: PIPER_VOICES},
                                  asked=asked)
    assert ok and calls == ["p_de_thorsten", "dm_martin"]
    assert notes == ["Voice p_de_thorsten failed; spoke with dm_martin."]
    assert all(not url.startswith(PIPER) for url in asked)    # not even asked for its list


def test_piper_timeout_and_no_other_german_voice_has_no_stand_in():
    """p_de_eva is on the server that timed out, and af_sky speaks another language."""
    call, calls = _served_by({"af_sky": KOKORO, "p_de_eva": PIPER}, TIMED_OUT)
    result, notes = _run_live(call, "p_de_thorsten", {KOKORO: KOKORO_VOICES, PIPER: PIPER_VOICES})
    assert result[0] is False and calls == ["p_de_thorsten"]
    assert notes == ["Voice p_de_thorsten failed; no other German voice is available here."]


def test_the_stand_in_fails_too():
    call, calls = _served_by({}, REFUSED)
    result, notes = _run_live(call, "p_de_thorsten", {KOKORO: KOKORO_DE_VOICES})
    assert result[0] is False and calls == ["p_de_thorsten", "dm_martin"]
    assert notes == ["Voice p_de_thorsten failed; tried dm_martin, which failed."]
    assert "spoke with" not in " ".join(notes)


def test_nothing_local_to_stand_in_keeps_todays_result():
    call, calls = _served_by({}, REFUSED)
    result, notes = _run_live(call, "p_de_thorsten", {}, configured=["nova"])
    assert result[0] is False and calls == ["p_de_thorsten"]
    assert notes == ["Voice p_de_thorsten failed; no other German voice is available here."]


def test_the_fallback_after_a_failure_is_never_a_cloud_voice():
    """Only local servers are asked: a voice only the cloud lists is never chosen, and OpenAI is
    never asked for its list."""
    asked = []
    call, calls = _served_by({}, REFUSED)
    answers = {"https://api.openai.com/v1": {"voices": ["dm_cloud", "nova"]}}
    result, notes = _run_live(call, "p_de_thorsten", answers, configured=["nova"], asked=asked)
    assert result[0] is False and calls == ["p_de_thorsten"]
    assert all("openai" not in url for url in asked)


def test_english_voices_are_unaffected_by_a_dead_piper():
    """Kokoro speaks af_sky first time: one call, no note, Piper never asked."""
    call, calls = _served_by({"af_sky": KOKORO}, REFUSED)
    asked = []
    (ok, _, config), notes = _run_live(call, "af_sky", {KOKORO: KOKORO_VOICES}, asked=asked)
    assert ok and calls == ["af_sky"] and notes == [] and asked == []
    assert "voice_fallback_note" not in config


def test_a_local_playback_failure_is_not_a_server_failure():
    """text_to_speech returns False for a local playback problem ("TTS request failed"): the
    speech was made, so speaking it again with another voice would not help."""
    call, calls = _served_by({"dm_martin": KOKORO}, "TTS request failed")
    result, notes = _run_live(call, "p_de_thorsten", {KOKORO: KOKORO_DE_VOICES})
    assert result[0] is False and calls == ["p_de_thorsten"] and notes == []


def test_a_cloud_only_failure_is_not_a_local_server_failure():
    async def call(text, voice, model=None, **kwargs):
        return False, None, {"error_type": "all_providers_failed",
                             "attempted_endpoints": [_attempt(CLOUD, "Connection error.", voice)]}
    result, notes = _run_live(call, "nova", {KOKORO: KOKORO_VOICES}, configured=["af_sky"])
    assert result[0] is False and notes == []


def test_no_fallback_once_parts_of_the_reply_were_spoken():
    """tts_chunks: part 3 of a reply timed out after parts 1 and 2 played. with_fallback re-sends
    the WHOLE text, so a stand-in would repeat what the user heard: today's result is kept."""
    async def call(text, voice, model=None, **kwargs):
        calls.append(voice)
        failure = _piper_failure(voice, TIMED_OUT)
        failure[2]["parts_spoken"] = 2
        return failure
    calls = []
    result, notes = _run_live(call, "p_de_thorsten", {KOKORO: KOKORO_DE_VOICES})
    assert result[0] is False and calls == ["p_de_thorsten"] and notes == []


def test_a_first_part_failure_still_falls_back():
    call_inner, calls = _served_by({"dm_martin": KOKORO}, REFUSED)

    async def call(text, voice, model=None, **kwargs):
        result = await call_inner(text, voice, model, **kwargs)
        if not result[0]:
            result[2]["parts_spoken"] = 0
        return result
    (ok, _, _), notes = _run_live(call, "p_de_thorsten", {KOKORO: KOKORO_DE_VOICES})
    assert ok and calls == ["p_de_thorsten", "dm_martin"]



# -- where the stand-in request goes (review 2026-12-15, findings 2 and 4) --------------------
# with_fallback only chose the voice; the failover then tried every TTS_BASE_URLS endpoint again:
# a server that timed out (double synthesis) and the cloud (with VOICEMODE_TTS_VOICE_SUBSTITUTION
# on, OpenAI speaks any voice). The stand-in request is now restricted (restrict_endpoints, read
# by the wrapped _resolve_tts_endpoints) to local servers that did not time out or refuse.

K0, K2 = "http://127.0.0.1:8880/v1", "http://127.0.0.1:8882/v1"


def _router(behaviour, routes):
    """A failover that routes as the patched one does: endpoints from restrict_endpoints over
    [K0, K2, CLOUD]; behaviour(base, voice) -> None (spoke) or an error string."""
    async def call(text, voice, model=None, **kwargs):
        endpoints = vf.restrict_endpoints([K0, K2, CLOUD], _local)
        routes.append((voice, list(endpoints)))
        attempts = []
        for base in endpoints:
            error = behaviour(base, voice)
            if error is None:
                return True, {}, {"base_url": base, "voice": voice}
            attempts.append(_attempt(base, error, voice))
        return False, None, {"error_type": "all_providers_failed", "attempted_endpoints": attempts}
    return call


def _route_run(call, voice, answers, configured=()):
    async def go():
        with vf.notes_scope() as notes:
            result = await vf.with_fallback(call, "Hello there", voice, None, {},
                                            base_urls=[K0, K2, CLOUD], configured=list(configured),
                                            is_local=_local, fetch=_fetcher(answers))
        return result, notes
    return asyncio.run(go())


def test_restrict_endpoints_changes_nothing_outside_a_stand_in():
    assert vf.restrict_endpoints([K0, CLOUD], _local) == [K0, CLOUD]


def test_the_stand_in_never_goes_to_a_server_that_timed_out():
    """8880 timed out on bf_emma, 8882 answered 5xx for it but lists af_sky: af_sky is sent to
    8882 only, never to 8880 (it is still generating bf_emma) and never to the cloud."""
    routes = []

    def behaviour(base, voice):
        if base == K0:
            return TIMED_OUT
        if base == K2:
            return None if voice == "af_sky" else "Error code: 500 - boom"
        return "Error code: 400 - invalid voice"

    (ok, _, config), notes = _route_run(_router(behaviour, routes), "bf_emma",
                                        {K0: {"voices": ["af_sky"]}, K2: {"voices": ["af_sky"]}})
    assert ok and config["base_url"] == K2
    assert routes == [("bf_emma", [K0, K2, CLOUD]), ("af_sky", [K2])]
    assert notes == ["Voice bf_emma failed; spoke with af_sky."]


def test_the_stand_in_never_goes_to_a_server_that_refused():
    routes = []

    def behaviour(base, voice):
        if base == K0:
            return REFUSED
        return None if (base, voice) == (K2, "af_sky") else "Error code: 503 - busy"

    (ok, _, _), _ = _route_run(_router(behaviour, routes), "bf_emma", {K2: {"voices": ["af_sky"]}})
    assert ok and routes[1] == ("af_sky", [K2])


def test_the_stand_in_never_reaches_the_cloud_even_where_the_cloud_would_speak_it():
    """VOICEMODE_TTS_VOICE_SUBSTITUTION=true: OpenAI speaks af_sky as one of its own voices. The
    stand-in fails on the local server: the failure stands, nothing is sent to the cloud."""
    routes = []

    def behaviour(base, voice):
        if base == CLOUD:
            return None if voice == "af_sky" else "Error code: 400 - invalid voice"
        if voice == "af_sky":
            return "Error code: 500 - boom"
        return f"Error code: 404 - {{'error': \"Voice '{voice}' not found\"}}"

    result, notes = _route_run(_router(behaviour, routes), "bf_nobody", {K0: {"voices": ["af_sky"]}})
    assert result[0] is False
    assert routes == [("bf_nobody", [K0, K2, CLOUD]), ("af_sky", [K0, K2])]
    assert notes == ["Voice bf_nobody is not installed here; tried af_sky, which failed."]
    assert vf.restrict_endpoints([K0, CLOUD], _local) == [K0, CLOUD]      # reset afterwards


# -- never the same voice twice in one turn (review 2026-12-15, finding 3) ---------------------

def test_the_voice_the_resolver_already_substituted_is_not_tried_again():
    """The reviewer's res.py: the resolver turned the refused p_de_thorsten into dm_martin, whose
    request failed with a 500. with_fallback then chose dm_martin again (sending the same text
    to the same failing voice) and the turn carried two contradictory notes."""
    calls = []

    async def call(text, voice, model=None, **kwargs):
        resolved = vf.resolution_fallback(voice, base_urls=[KOKORO], configured=["af_sky"], is_local=_local,
                                          installed=lambda: [("af_sky", "English"), ("dm_martin", "German")]) \
            if voice == "p_de_thorsten" else voice
        calls.append((voice, resolved))
        return False, None, {"attempted_endpoints": [
            {"endpoint": KOKORO + "/audio/speech", "voice": resolved, "error": "Error code: 500 - onnx runtime error"}]}

    async def go():
        with vf.notes_scope() as notes:
            result = await vf.with_fallback(call, "Guten Tag", "p_de_thorsten", None, {}, base_urls=[KOKORO],
                                            configured=["af_sky"], is_local=_local,
                                            fetch=_fetcher({KOKORO: {"voices": ["af_sky", "dm_martin"]}}))
        return result, notes
    result, notes = asyncio.run(go())
    assert result[0] is False and calls == [("p_de_thorsten", "dm_martin")]
    assert notes == ["Voice p_de_thorsten is not installed here; tried dm_martin, which failed."]


def test_a_voice_an_endpoint_already_spoke_with_this_turn_is_not_the_stand_in():
    """The attempts name the voice each endpoint was sent (the resolved one): it is not retried."""
    calls = []

    async def call(text, voice, model=None, **kwargs):
        calls.append(voice)
        if voice == "p_de_eva":
            return True, {}, {"base_url": PIPER, "voice": voice}
        return False, None, {"attempted_endpoints": [_attempt(PIPER, SERVER_500, "dm_martin")]}

    (ok, _, _), notes = _run_live(call, "p_de_thorsten", {KOKORO: KOKORO_DE_VOICES, PIPER: PIPER_VOICES},
                                  configured=["dm_martin"])
    assert ok and calls == ["p_de_thorsten", "p_de_eva"]


# -- no stand-in after the user stopped (review 2026-12-15, finding 5) -------------------------

class _Snap:
    def __init__(self, **flags):
        self.is_stopped = flags.get("is_stopped", False)
        self.is_skip_forward = flags.get("is_skip_forward", False)
        self.is_holding = flags.get("is_holding", False)


class _Control:
    def __init__(self, **flags):
        self.snap = _Snap(**flags)

    def snapshot(self):
        return self.snap


def _run_with_control(control, voice="p_de_thorsten"):
    call, calls = _served_by({"dm_martin": KOKORO}, REFUSED)

    async def go():
        with vf.notes_scope() as notes:
            result = await vf.with_fallback(call, "Guten Tag", voice, None, {},
                                            base_urls=[KOKORO, PIPER, CLOUD], configured=[], is_local=_local,
                                            fetch=_fetcher({KOKORO: KOKORO_DE_VOICES}), control_state=control)
        return result, notes
    result, notes = asyncio.run(go())
    return result, notes, calls


@pytest.mark.parametrize("flag", ["is_stopped", "is_skip_forward", "is_holding"])
def test_no_stand_in_after_a_stop_hold_or_barge_in(flag):
    """Stop and Voice off (is_stopped), barge-in / skip (is_skip_forward), push-to-talk hold
    (is_holding): the user ended this speech, so nothing more is sent, and no note claims a retry."""
    result, notes, calls = _run_with_control(_Control(**{flag: True}))
    assert result[0] is False and calls == ["p_de_thorsten"] and notes == []


def test_a_stand_in_without_a_stop():
    (ok, _, _), notes, calls = _run_with_control(_Control())
    assert ok and calls == ["p_de_thorsten", "dm_martin"]


def test_a_broken_control_state_does_not_stop_the_fallback():
    class Broken:
        def snapshot(self):
            raise RuntimeError("socket gone")
    (ok, _, _), _, calls = _run_with_control(Broken())
    assert ok and calls == ["p_de_thorsten", "dm_martin"]


def test_a_stop_during_the_voice_list_fetch_sends_no_stand_in():
    """The stop arrives while the servers' voice lists are fetched (up to 2 s each): the
    stand-in is not sent and no note says "spoke with"."""
    control = _Control()

    def fetch(url):
        control.snap.is_stopped = True
        return {"voices": ["dm_martin"]}
    call, calls = _served_by({"dm_martin": KOKORO}, REFUSED)

    async def go():
        with vf.notes_scope() as notes:
            result = await vf.with_fallback(call, "Guten Tag", "p_de_thorsten", None, {},
                                            base_urls=[KOKORO, PIPER, CLOUD], configured=[], is_local=_local,
                                            fetch=fetch, control_state=control)
        return result, notes
    result, notes = asyncio.run(go())
    assert result[0] is False and calls == ["p_de_thorsten"] and notes == []


# -- a bare 404: the openai client's streaming path drops the body (FELIX, 2026-12-28) ----------
# Kokoro answers 404 "Voice 'p_de_thorsten' not found", the client reports "Error code: 404".

BARE_404 = "Error code: 404"


def _bare_kokoro(voice, piper_error=None):
    attempts = [_attempt(KOKORO, BARE_404, voice)]
    if piper_error:
        attempts.append(_attempt(PIPER, piper_error, voice))
    return False, None, {"error_type": "all_providers_failed", "attempted_endpoints": attempts}


def _bare_call(piper_error, speaks=("dm_martin",)):
    calls = []

    async def call(text, voice, model=None, **kwargs):
        calls.append(voice)
        if voice in speaks:
            return True, {}, {"base_url": KOKORO, "voice": voice}
        return _bare_kokoro(voice, piper_error)

    return call, calls


def test_bare_404_and_a_refused_piper_speaks_german_with_dm_martin():
    call, calls = _bare_call(REFUSED)
    (ok, _, _), notes = _run_live(call, "p_de_thorsten", {KOKORO: KOKORO_DE_VOICES})
    assert ok and calls == ["p_de_thorsten", "dm_martin"]
    assert notes == ["Voice p_de_thorsten failed; spoke with dm_martin."]


def test_bare_404_with_kokoro_only_speaks_german_with_dm_martin():
    call, calls = _bare_call(None)
    (ok, _, _), notes = _run_live(call, "p_de_thorsten", {KOKORO: KOKORO_DE_VOICES})
    assert ok and calls == ["p_de_thorsten", "dm_martin"]
    assert notes == ["Voice p_de_thorsten is not installed here; spoke with dm_martin."]


def test_bare_404_from_a_server_that_lists_the_voice_is_not_called_uninstalled():
    """The voice's own server lists it, so a bare 404 there is a failure: same language only."""
    call, calls = _bare_call(None, speaks=("bm_george",))
    result, notes = _run_live(call, "p_de_thorsten",
                              {KOKORO: KOKORO_VOICES, PIPER: {"voices": ["p_de_thorsten"]}},
                              configured=["bm_george"])
    assert result[0] is False and calls == ["p_de_thorsten"]
    assert notes == ["Voice p_de_thorsten failed; no other German voice is available here."]


@pytest.mark.parametrize("error", ["Error code: 404 - {'detail': 'Not Found'}", "Error code: 400"])
def test_only_a_404_without_a_body_counts(error):
    assert not vf.is_unknown_voice_error(error, "af_nobody")


# tts_chunks adds its own note to each attempt's error when part 1 of a long reply fails
CHUNK_NOTE = " (part 1 of 3; 0 parts were spoken before it, and the rest of the reply was not sent)"


def test_bare_404_on_the_first_part_of_a_long_reply_still_gets_a_stand_in():
    calls = []

    async def call(text, voice, model=None, **kwargs):
        calls.append(voice)
        if voice == "dm_martin":
            return True, {}, {"base_url": KOKORO, "voice": voice}
        return False, None, {"parts_spoken": 0, "attempted_endpoints": [
            _attempt(KOKORO, BARE_404 + CHUNK_NOTE, voice), _attempt(PIPER, REFUSED + CHUNK_NOTE, voice)]}

    (ok, _, _), notes = _run_live(call, "p_de_thorsten", {KOKORO: KOKORO_DE_VOICES})
    assert ok and calls == ["p_de_thorsten", "dm_martin"]
    assert notes == ["Voice p_de_thorsten failed; spoke with dm_martin."]


def test_bare_404_for_a_listed_voice_takes_another_of_its_language():
    call, calls = _bare_call(None, speaks=("af_sky",))
    (ok, _, _), notes = _run_live(call, "af_heart", {KOKORO: {"voices": ["af_heart", "af_sky"]}},
                                  configured=["af_sky"])
    assert ok and calls == ["af_heart", "af_sky"]
    assert notes == ["Voice af_heart failed; spoke with af_sky."]

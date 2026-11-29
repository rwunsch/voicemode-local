#!/usr/bin/env python3
"""Patch voice_mode: the resolver accepts a voice a configured local endpoint lists.

Why
===
voice-mode 9.x resolves every voice before it speaks (voice_profiles.resolve_voice; converse
refuses an unresolvable voice before the conch). A bare provider voice passes only when
provider_discovery.known_provider_voices() names it, and that answer comes from the registry's
seed: every non-OpenAI endpoint is seeded with the 67 Kokoro voices (KNOWN_KOKORO_VOICES), and
nothing replaces the seed with an endpoint's real list unless refresh_provider_registry is run
by hand (_discover_endpoints has no caller). So Piper's p_de_thorsten and p_de_eva, and
dm_martin on a Kokoro with German, raise Unresolvable although a configured endpoint serves
them (validated on 9.2.0, 2026-11-29). Upstream issue to come; ours on Piper: #535.

What it changes
===============
provider_discovery.py, appended at the end:
* endpoint_voice_listing(url): GET {url}/audio/voices, synchronously, with a 2 s timeout
  (VOICE_LISTING_TIMEOUT); the ids from {"voices": [...]} or a bare list, as _discover_voices
  reads them, or from {"data": [...]} (OpenAI-style; our Kokoro servers before 79fa5ef), items
  either ids or {"id": ...}. Remembered per endpoint: an answer for 300 s
  (VOICE_LISTING_TTL), no answer for 30 s (VOICE_LISTING_RETRY), so an endpoint that is down
  costs one short wait, and one that starts later is found.
* endpoint_lists_voice(name): does a configured TTS endpoint other than OpenAI and Cartesia
  list name? Reads config.TTS_BASE_URLS on each call, as known_provider_voices() does.
voice_profiles.py, _is_provider_native: after the seed check, endpoint_lists_voice(name).
So a voice in the seed never causes a request; only an unknown name does, once per endpoint.
An endpoint that does not answer, or answers with anything else, changes nothing, and a name
no endpoint lists (xx_nonexistent) still raises Unresolvable.

Why not upstream's own _discover_endpoints: it is async (the resolver is synchronous and runs
on converse's event loop), skips every URL the registry already holds (all of them after
initialize()), and also lists models with a 10 s timeout. Writing the listing into the
registry instead would change known_provider_voices() for seeded voices too; this keeps the
change to names the seed does not know.

Idempotent (marker). On drift prints ANCHOR DRIFT, exits 1 and leaves the file untouched.
Keeps CRLF. Anchors verified against voice-mode 9.2.0.

Usage: patch_local_voice_discovery.py <path to provider_discovery.py | voice_profiles.py>
"""
import sys
from pathlib import Path

MARKER = "LOCAL VOICE DISCOVERY (voicemode-local)"

DISCOVERY_ANCHORS = ("def known_provider_voices() -> frozenset:\n",
                     "import httpx\n",
                     "from . import config\n")
DISCOVERY_APPEND = '''

# LOCAL VOICE DISCOVERY (voicemode-local): a voice the seed above does not know (Piper's
# p_de_thorsten, a Kokoro with German's dm_martin) is accepted when a configured endpoint
# lists it at /audio/voices. Asked only for such a name, once per endpoint, briefly.
VOICE_LISTING_TIMEOUT = 2.0   # seconds; these endpoints are local
VOICE_LISTING_TTL = 300.0     # an endpoint's answer is reused this long
VOICE_LISTING_RETRY = 30.0    # an endpoint that did not answer is asked again after this
_voice_listings: Dict[str, tuple] = {}   # url -> (time.monotonic(), frozenset or None)


def _voice_ids(data) -> Optional[List[str]]:
    """Voice ids from a /audio/voices answer: {"voices": [...]} or a bare list, as
    _discover_voices reads it, and also {"data": [...]}, the OpenAI-style list (our Kokoro
    servers before 79fa5ef send only that). "voices" wins when both are lists. Each item an
    id or {"id": ...}. None otherwise."""
    if isinstance(data, dict) and isinstance(data.get("voices"), list):
        items = data["voices"]
    elif isinstance(data, dict) and isinstance(data.get("data"), list):
        items = data["data"]
    elif isinstance(data, list):
        items = data
    else:
        return None
    ids = [v.get("id") if isinstance(v, dict) else v for v in items]
    return [v for v in ids if isinstance(v, str) and v]


def endpoint_voice_listing(base_url: str) -> Optional[frozenset]:
    """The voices base_url lists, or None when it did not answer with a list.

    Synchronous, VOICE_LISTING_TIMEOUT at most, and remembered per endpoint (see above), so
    the resolver can call it."""
    now = time.monotonic()
    cached = _voice_listings.get(base_url)
    if cached is not None:
        at, voices = cached
        if now - at < (VOICE_LISTING_TTL if voices is not None else VOICE_LISTING_RETRY):
            return voices
    voices = None
    try:
        response = httpx.get(f"{base_url.rstrip('/')}/audio/voices", timeout=VOICE_LISTING_TIMEOUT)
        if response.status_code == 200:
            ids = _voice_ids(response.json())
            if ids is not None:
                voices = frozenset(ids)
        else:
            logger.debug(f"{base_url}/audio/voices answered {response.status_code}")
    except Exception as e:
        logger.debug(f"Could not list the voices at {base_url}/audio/voices: {e}")
    _voice_listings[base_url] = (time.monotonic(), voices)
    return voices


def endpoint_lists_voice(name: str) -> bool:
    """Does a configured TTS endpoint (not OpenAI or Cartesia, whose voices are known
    without asking) list name at /audio/voices? For names known_provider_voices() lacks:
    it may ask the network, once per endpoint (endpoint_voice_listing)."""
    for url in config.TTS_BASE_URLS:
        if detect_provider_type(url) in ("openai", "cartesia"):
            continue
        voices = endpoint_voice_listing(url)
        if voices and name in voices:
            return True
    return False
'''

PROFILES_OLD = (
    "        from .provider_discovery import known_provider_voices\n"
    "        if name in known_provider_voices():\n"
    "            return True\n"
    "    except Exception:  # pragma: no cover — never let registry state break resolution\n"
    "        pass\n"
    "    return False\n"
)
PROFILES_NEW = PROFILES_OLD[:-len("    return False\n")] + (
    "    # LOCAL VOICE DISCOVERY (voicemode-local): not in the seed, but a configured local\n"
    "    # endpoint lists it at /audio/voices (Piper's p_de_thorsten, ...). Asks the network\n"
    "    # only for such a name, once per endpoint; one that does not answer changes nothing.\n"
    "    try:\n"
    "        from .provider_discovery import endpoint_lists_voice\n"
    "        if endpoint_lists_voice(name):\n"
    "            return True\n"
    "    except Exception:  # pragma: no cover — never let discovery break resolution\n"
    "        pass\n"
    "    return False\n"
)


def _read(target: Path):
    """The file as LF text, and whether it used CRLF. UTF-8 whatever the locale."""
    text = target.read_bytes().decode("utf-8")
    return text.replace("\r\n", "\n"), "\r\n" in text


def _write(target: Path, text: str, crlf: bool) -> None:
    target.write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))


def _drift(target, what, count):
    print(f"ANCHOR DRIFT: {what!r} matched {count} times (expected 1) in {target}. "
          "Upstream changed -- update patch_local_voice_discovery.py.", file=sys.stderr)
    return 1


def apply(target: Path) -> int:
    src, crlf = _read(target)
    if MARKER in src:
        print(f"  already patched (local voice discovery): {target}")
        return 0
    if target.name == "provider_discovery.py":
        for anchor in DISCOVERY_ANCHORS:   # each at the start of a line, once
            if ("\n" + src).count("\n" + anchor) != 1:
                return _drift(target, anchor.strip(), ("\n" + src).count("\n" + anchor))
        out = src.rstrip("\n") + "\n" + DISCOVERY_APPEND
    else:
        if src.count(PROFILES_OLD) != 1:
            return _drift(target, "_is_provider_native's known_provider_voices check",
                          src.count(PROFILES_OLD))
        out = src.replace(PROFILES_OLD, PROFILES_NEW)
    compile(out, str(target), "exec")
    _write(target, out, crlf)
    print(f"  patched (local voice discovery): {target}")
    return 0


def main(argv) -> int:
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    target = Path(argv[1])
    if target.name not in ("provider_discovery.py", "voice_profiles.py"):
        print(f"ERROR: patch_local_voice_discovery.py patches provider_discovery.py and "
              f"voice_profiles.py, not {target.name}", file=sys.stderr)
        return 2
    return apply(target)


if __name__ == "__main__":
    sys.exit(main(sys.argv))

# Draft: local voices that are not Kokoro voices are refused by the resolver (9.2.0)

Status: **draft, not posted.** Our code is `patches/patch_local_voice_discovery.py`
(tests: `tests/test_local_voice_discovery_patch.py`). Related, ours and open: #535 (a Piper
provider). Before posting, re-run the probe on the newest voice-mode release; the maintainer
may have changed this already (see `docs/upstream/README.md`).

---

## Issue text

**Title:** A voice served by a configured local TTS endpoint is "Unresolvable" unless it is a
Kokoro voice

**What happens.** With a local TTS endpoint that serves voices outside the standard Kokoro set
(for example a Piper server behind an OpenAI-compatible proxy, or a Kokoro build with extra
languages), `converse` refuses those voices before it speaks:

```
❌ Error: Unresolvable voice 'p_de_thorsten': no voice, group, or known provider voice named 'p_de_thorsten'. See ...
```

The endpoint lists the voice at `GET /v1/audio/voices`, and speaks it when asked directly.

**Why.** `voice_profiles._is_provider_native()` accepts a bare provider voice when
`provider_discovery.known_provider_voices()` names it. That answer comes from the registry,
and `ProviderRegistry.initialize()` seeds every non-OpenAI, non-Cartesia endpoint with
`KNOWN_KOKORO_VOICES` (provider_discovery.py, the `else:` branch in `initialize`). Nothing
replaces the seed with the endpoint's real list in normal use: `_discover_endpoints()` has no
caller, and `refresh_provider_registry` runs only when someone calls that tool. So any voice
outside the 67 Kokoro names is refused, even though a configured endpoint serves it.

**Reproduction.** Three TTS endpoints configured, the resolver called directly in a throwaway
HOME (no voice profiles). Script: `resolve_probe.py <dir holding voice_mode> [VOICEMODE_VOICES]`,
which sets `VOICEMODE_TTS_BASE_URLS=http://127.0.0.1:8880/v1,http://127.0.0.1:8881/v1,http://127.0.0.1:8882/v1`
and prints `resolve_voice(v)` for eight names. Output on pristine voice-mode 9.2.0
(2026-11-29; the pristine resolver makes no network call, so the endpoints do not matter):

```
am_puck          -> provider/provider-native
af_sky           -> provider/provider-native
bm_daniel        -> provider/provider-native
dm_martin        -> Unresolvable: Unresolvable voice 'dm_martin': no voice, group, or known provider voice named 'dm_martin'. See `voi
p_de_thorsten    -> Unresolvable: Unresolvable voice 'p_de_thorsten': no voice, group, or known provider voice named 'p_de_thorsten'.
p_de_eva         -> Unresolvable: Unresolvable voice 'p_de_eva': no voice, group, or known provider voice named 'p_de_eva'. See `voice
jf_alpha         -> provider/provider-native
xx_nonexistent   -> Unresolvable: Unresolvable voice 'xx_nonexistent': no voice, group, or known provider voice named 'xx_nonexistent'
```

On that machine the endpoint on :8881 lists `p_de_thorsten` and `p_de_eva` at
`/v1/audio/voices`, and the ones on :8880 and :8882 list `dm_martin`.

**Expected.** A voice that a configured endpoint lists resolves; a name that no endpoint lists
(`xx_nonexistent`) is still refused, as VM-1901 intends.

---

## PR description

**Resolve voices that a configured local TTS endpoint lists**

The resolver accepts a bare provider voice only when it is in the registry's seed, and every
non-OpenAI endpoint is seeded with the Kokoro set. So Piper voices, or Kokoro voices in extra
languages, are refused although the endpoint serves them (issue above).

This change asks the endpoints, but only when it has to. When a name is not in
`known_provider_voices()`, `_is_provider_native()` now calls a new
`provider_discovery.endpoint_lists_voice(name)`. That function asks each configured TTS
endpoint other than OpenAI and Cartesia for `GET {base_url}/audio/voices`, reading the answer
the same way `_discover_voices()` does (`{"voices": [...]}` or a bare list, items either ids or
`{"id": ...}`), and also the OpenAI-style `{"data": [...]}` (`"voices"` wins when both are
lists), and says whether any of them lists the name.

- **No change for known voices.** A voice in the seed resolves exactly as before, with no
  network call.
- **Short and remembered.** The request is synchronous with a 2 s timeout, because the
  resolver is synchronous and runs on converse's event loop. Each endpoint's answer is kept
  for 300 s; an endpoint that did not answer is asked again after 30 s. An endpoint that is
  down therefore costs one short wait, and one that starts later is still found.
- **Nothing gets looser.** An endpoint that does not answer, or answers with anything other
  than a voice list, changes nothing. A name no endpoint lists still raises `Unresolvable`.
  OpenAI and Cartesia are never asked; their voices are known without asking.
- **Config reloads are followed.** The endpoint list is read from `config.TTS_BASE_URLS` on
  each call, as `known_provider_voices()` does.

Why not `_discover_endpoints()`: it is async, skips every URL the registry already holds
(which is all of them after `initialize()`), and also lists models with a 10 s timeout. Why not
write the listing into the registry: that would also change what `known_provider_voices()`
returns for seeded voices; this keeps the change to names the seed does not know. Happy to do
either instead if you prefer.

Tests: a local HTTP server stands in for the endpoints. A listed voice resolves; a seeded
voice makes no request; each endpoint is asked once across repeated lookups; an endpoint that
is down, answers 500, or answers too slowly changes nothing (and a slow one costs one timeout,
not one per lookup); OpenAI and Cartesia URLs are never asked; an unknown name still raises.

After the change, the probe above against the same three endpoints (2026-11-29):

```
dm_martin        -> Unresolvable: ...   (see the note below)
p_de_thorsten    -> provider/provider-native
p_de_eva         -> provider/provider-native
xx_nonexistent   -> Unresolvable: ...
```

(The other four lines are unchanged.) Note for us, not for the PR: dm_martin stayed refused in
that run because the two Kokoro servers then running on :8880 and :8882 were started on
2026-11-28, before our kokoro-onnx-server.py added the `"voices"` key next to `"data"`
(79fa5ef, 2026-11-29); they answered `{"object": "list", "data": [...]}` only, which
upstream's `_discover_voices` does not read. Since B3 (2026-11-29) our patch also reads
`"data"`; re-run live against the same two servers, dm_martin resolves (n=1). Whether the PR
should read the OpenAI list shape too, or leave it to `_discover_voices`' two shapes, is a
question for the maintainer; the PR text above says it does.

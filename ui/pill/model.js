// Pure view logic for the voice pill. No DOM. Classic script so it loads from file://
// in a WebView, and CommonJS-exported so `node --test` can import it.
(function () {
  var STALE_MS = 3000, MAX_ROWS = 10;
  var VOICES = ["af_sky", "af_bella", "af_heart", "af_jessica", "af_nicole", "af_nova", "af_sarah", "af_alloy",
    "am_adam", "am_echo", "am_eric", "am_michael", "am_liam", "am_puck", "am_fenrir",
    "bf_alice", "bf_emma", "bf_lily", "bm_daniel", "bm_george", "bm_lewis"];
  var GERMAN_VOICES = ["dm_martin", "p_de_thorsten", "p_de_eva"];
  var LANGUAGES = ["English", "German"];
  // A voice's language from its id: Piper's p_<code>_..., else Kokoro's first letter; else English.
  var KOKORO_LANGUAGES = { a: "English", b: "English", e: "Spanish", f: "French", h: "Hindi", i: "Italian",
    j: "Japanese", p: "Portuguese", z: "Chinese", d: "German" };
  var PIPER_LANGUAGES = { de: "German", nl: "Dutch", pl: "Polish", ru: "Russian", ko: "Korean" };
  function languageOf(voice) {
    if (typeof voice !== "string" || !voice) return "English";
    var parts = voice.split("_");
    if (parts[0] === "p" && parts.length >= 3) return PIPER_LANGUAGES[parts[1]] || "English";
    return KOKORO_LANGUAGES[voice.charAt(0)] || "English";
  }
  // The backend's {language: [voice ids]} from the local TTS servers, or null when it has none
  // (an older backend, or no server answered): then the lists above are used, as before.
  function usableVbl(vbl) {
    if (!vbl || typeof vbl !== "object" || Array.isArray(vbl)) return null;
    var keys = Object.keys(vbl).filter(function (k) { return Array.isArray(vbl[k]) && vbl[k].length; });
    return keys.length ? keys : null;
  }
  // The voice to send with a chosen language: the current one if it is in that language's list,
  // else the list's first voice; null when the language has no list (send no voice).
  function voiceForLanguage(vbl, language, current) {
    var list = usableVbl(vbl) && Array.isArray(vbl[language]) ? vbl[language] : null;
    if (!list || !list.length) return null;
    return list.indexOf(current) >= 0 ? current : list[0];
  }
  var PAUSE = "\u23F8\uFE0E", RESUME = "\u23EF\uFE0E"  /* play/pause, not a plain play: no second play-like icon */;
  var STOP = "\u25A0\uFE0E", DONE = "\u21B5\uFE0E" /* return arrow (Robert 2026-11-27) */;
  // Hover hints: shown in the status line too, since a Mac panel that never takes focus shows
  // no native tooltip (title).
  var HINTS = { pause: "Pause: hold voice; the mic closes and the reply waits",
    resume: "Resume: continue the voice turn", done: "Done: send what you said now",
    voiceoff: "Voice off: continue in text", resumevoice: "Resume voice: listen to you again",
    mute: "Mute mic: keep the microphone closed; replies still play",
    unmute: "Unmute mic: listen to you again" };
  function closeHint(platform) {
    return platform === "mac" ? "Minimize; click the dot to quit"
      : "Minimize; right-click the icon to quit";
  }
  var LABELS = { speaking: "Speaking", listening: "Listening", holding: "Holding\u2026", working: "Between turns",
    idle: "Not in a voice turn", paused: "Paused", "mic-muted": "Waiting with microphone muted",
    stopped: "Voice off", disconnected: "Disconnected", not_responding: "Not responding" };
  // The status line's longer text where the short label would leave the user guessing.
  // FELIX #2107: the backend sets still_listening after N s of listening (VOICEMODE_PILL_STILL_LISTENING_S).
  var STILL_LISTENING_TEXT = "Still listening. Press \u21B5\uFE0E Done when you have finished";
  var STATE_TEXT = { stopped: "Voice off: continuing in text. Ask for voice to resume",
    // It ends itself after VOICEMODE_LOOP_STALL_EXIT_S; whether the host starts a new one is
    // not known (Copilot desktop unmeasured, FELIX's launch.js does not respawn): no promise.
    not_responding: "Voice server not responding: it will stop itself. Then restart the chat" };

  // The coloured indicator (2026-11-17): who is speaking, as a tone and always a text label too.
  var TONES = { speaking: "speaking", listening: "listening", holding: "neutral", working: "neutral", idle: "neutral",
    stopped: "neutral", paused: "muted", disconnected: "off", not_responding: "interrupted" };
  var TONE_TEXT = { speaking: "Assistant speaking", listening: "Listening to you", paused: "Paused",
    interrupted: "Interrupted", disconnected: "Disconnected",
    // FELIX #2095: the voice server's loop is stuck; it ends itself after 90 s.
    not_responding: "Voice server not responding" };
  function indicatorFor(phase, who, interrupted) {
    if (phase === "disconnected") return { tone: "off", text: TONE_TEXT.disconnected, who: "" };
    if (interrupted) return { tone: "interrupted", text: TONE_TEXT.interrupted, who: who };
    return { tone: TONES[phase] || "neutral", text: TONE_TEXT[phase] || LABELS[phase] || LABELS.idle, who: who };
  }
  // Two spots, always in the same place (FELIX #2094, UX review 2026-11-27): the left one
  // (primary) changes with the phase; the right one (end) is always Voice off, so it never
  // moves under a pointer aimed at Pause as a reply ends.
  function button(kind, cmd, text, icon, enabled, extra) {
    return Object.assign({ kind: kind, cmd: cmd, text: text, icon: icon, enabled: enabled,
      visible: true, hint: HINTS[kind] || text, toggle: false, pressed: false }, extra || {});
  }
  // A click on a button whose meaning changed less than this long ago is ignored (app.js).
  var GUARD_MS = 500;
  var HIDDEN = { kind: null, cmd: null, text: "", icon: "", enabled: false, visible: false, hint: "",
    toggle: false, pressed: false };
  // When barge.count rises between two snapshots, "Interrupted" shows until the returned time.
  // The first snapshot (prev null), the same count, or a lower one (a new day) change nothing.
  var FLASH_MS = 1500;
  function interruptFlash(prevCount, count, now, until) {
    if (typeof prevCount === "number" && typeof count === "number" && count > prevCount) return now + FLASH_MS;
    return until == null ? null : until;
  }

  function ordinal(n) {
    var s = ["th", "st", "nd", "rd"], v = n % 100;
    return n + (s[(v - 20) % 10] || s[v] || s[0]);
  }

  function rowRank(r) {
    if (r.state === "talking") return 0;
    return r.state === "waiting" ? r.position || 1e6 : 2e6;
  }

  // keys: the talk key's caps from the snapshot (VOICEMODE_PTT_KEY, Task 7); none from an
  // older backend: the platform's default. On a Mac the stop key is its modifiers + Escape,
  // and a key with no modifiers has none.
  function keysFor(platform, keys) {
    if (Array.isArray(keys) && keys.length) {
      var rows = [{ keys: keys.slice(), text: "tap: voice off, hold: talk" }];
      if (platform === "mac" && keys.length > 1) {
        rows.push({ keys: keys.slice(0, -1).concat(["Escape"]), text: "voice off" });
      }
      return rows;
    }
    if (platform === "mac") {
      return [{ keys: ["Control", "Option", "Space"], text: "tap: voice off, hold: talk" },
        { keys: ["Control", "Option", "Escape"], text: "voice off" }];
    }
    // Same rule everywhere (2026-11-07): a tap under 0.8 s stops, back to text; a hold talks.
    return [{ keys: ["Ctrl", "Space"], text: "tap: voice off, hold: talk" }];
  }

  // The classic pill's window shape from the saved UI state.
  function presentation(ui) {
    if (ui.minimized) return "dot";
    return ui.docked ? (ui.tucked ? "tab" : ui.dockOpen ? "docked" : "rail") : ui.expanded ? "expanded" : "pill";
  }

  // Which look the page shows (Robert, 2026-11-29). The backend's appearance {value, locked}
  // resolves VOICEMODE_PILL_APPEARANCE (wins when set, locked) and the saved choice; the
  // page's own ui.appearance wins while not locked, so a switch shows at once. An older
  // backend without the field: its orb flag; neither: classic.
  var APPEARANCES = ["orb", "classic"];
  function appearanceOf(snapshot, ui) {
    var a = snapshot && snapshot.appearance;
    var value = a && APPEARANCES.indexOf(a.value) >= 0 ? a.value : snapshot && snapshot.orb === true ? "orb" : "classic";
    var locked = !!(a && a.locked && APPEARANCES.indexOf(a.value) >= 0);
    var chosen = ui && ui.appearance;
    if (!locked && a && APPEARANCES.indexOf(chosen) >= 0) value = chosen;
    return { orb: value === "orb", value: value, locked: locked };
  }

  // The 500 ms click guard (v1.2.26) for any page: seen() each render with what a button
  // means now, allows() at a click. First sight counts as a change, as in app.js setSpot.
  function createGuard(ms) {
    var wait = ms == null ? GUARD_MS : ms, kinds = {}, at = {};
    return {
      seen: function (which, kind, now) {
        if (kinds[which] !== kind || !(which in kinds)) { kinds[which] = kind; at[which] = now; }
      },
      allows: function (which, now) { return !(which in at) || now - at[which] >= wait; },
    };
  }

  function orbLevel(snapshot, phase, lastSeenMs, nowMs) {
    var level = snapshot && snapshot.audio_level;
    return (phase === "speaking" || phase === "listening") && lastSeenMs != null &&
      nowMs - lastSeenMs <= 500 && Number.isFinite(level) && level >= 0 && level <= 1 ? level : null;
  }

  // Whether the Orb animates (app.js render; pure so node tests it, review 2026-12-04).
  // The surface counts as shown when the backend says visible, the native window or the
  // page is not hidden, and the page has not been dismissed.
  function orbSurfaceVisible(visible, surfaceVisible, hidden) {
    return !!(visible && surfaceVisible && !hidden);
  }
  // o: {orbEnabled, visible, surfaceVisible, hidden, mode, tone}.
  function orbMotion(o) {
    return !!(o.orbEnabled && orbSurfaceVisible(o.visible, o.surfaceVisible, o.hidden) &&
      o.mode !== "dot" && o.mode !== "tab" && (o.tone === "speaking" || o.tone === "listening"));
  }
  // The approved still shows until this reply has produced audio, then the FELIX frames
  // (felixFrames); a pause keeps them, anything else but speaking resets.
  function felixStep(prev, orbEnabled, phase, playbackId, level) {
    var playback = prev.playback, hasSignal = prev.hasSignal;
    if (orbEnabled && phase === "speaking") {
      if (playback !== playbackId) hasSignal = false;
      playback = playbackId;
      if (level > 0) hasSignal = true;
    } else if (!orbEnabled || phase !== "paused") {
      playback = null;
      hasSignal = false;
    }
    return { playback: playback, hasSignal: hasSignal };
  }
  // The level halo (v1.4.4, Robert 2026-12-05/07: "moves, but weakly"). Levels are linear RMS,
  // 0.0005-0.105 while speaking (Mac status pill_levels, n=5), so the target is mapped in dB
  // between a floor (room noise stays at 0) and a ceiling (loud speech fills the halo). The
  // page eases towards it every display frame: fast attack, slower release, so it rises with
  // loudness and falls in pauses although levels come only every 250 ms.
  var ORB_HALO = { FLOOR_DB: -50, CEIL_DB: -20, ATTACK_MS: 50, RELEASE_MS: 300, SCALE: 0.30, OPACITY: 0.7, STALE_MS: 500 };
  function orbLevelTarget(level) {
    if (typeof level !== "number" || !(level > 0) || !Number.isFinite(level)) return 0;
    var db = 20 * Math.log10(level);
    return Math.max(0, Math.min(1, (db - ORB_HALO.FLOOR_DB) / (ORB_HALO.CEIL_DB - ORB_HALO.FLOOR_DB)));
  }
  // The target for this frame: 0 once the level is older than STALE_MS (as orbLevel's 500).
  function orbHaloTarget(level, seenMs, nowMs) {
    if (level === null || seenMs == null || nowMs - seenMs > ORB_HALO.STALE_MS) return 0;
    return orbLevelTarget(level);
  }
  // One frame of easing (exponential, so 30 and 60 frames a second follow the same curve).
  function orbLevelFollow(current, target, dtMs) {
    var tau = target > current ? ORB_HALO.ATTACK_MS : ORB_HALO.RELEASE_MS;
    var next = current + (target - current) * (1 - Math.exp(-Math.max(0, dtMs) / tau));
    if (target === 0 && next < 0.002) return 0;   // settled: the frame loop may stop
    return Math.max(0, Math.min(1, next));
  }
  // The halo's frame loop. env: state {level, seen, value, last, raf, on, shown}, now(), reduced(),
  // raf(fn), caf(id), draw(value), clear(). It reschedules only while there is something to
  // ease (value or target above 0), so a silent turn does not wake the page every frame;
  // start() is called on every snapshot and restarts it.
  function orbHaloLoop(env) {
    var s = env.state;
    function frame(t) {
      s.raf = null;
      var dt = s.last === null ? 16 : Math.min(250, t - s.last);
      s.last = t;
      var target = s.on && !env.reduced() ? orbHaloTarget(s.level, s.seen, env.now()) : 0;
      s.value = orbLevelFollow(s.value, target, dt);
      env.draw(s.value);
      if (s.value > 0 || target > 0) s.raf = env.raf(frame);
      else s.last = null;
    }
    function start() {
      if (env.reduced()) {   // the stylesheet's steady halo, not the frames' last value
        if (s.raf !== null) env.caf(s.raf);
        s.raf = s.last = null; s.value = 0; s.shown = "";
        env.clear();
        return;
      }
      if (s.raf === null && (s.on || s.value > 0) && env.raf) s.raf = env.raf(frame);
    }
    return { start: start, frame: frame };
  }
  function orbHaloStyle(v) {
    return { transform: "scale(" + (1 + ORB_HALO.SCALE * v).toFixed(3) + ")", opacity: (ORB_HALO.OPACITY * v).toFixed(3) };
  }
  // The surface after a signal: {native: v} from the wrapper's pillSurfaceVisible, or
  // {documentHidden: h} from visibilitychange. The last signal wins either way.
  function surfaceVisibleAfter(current, signal) {
    if (signal && "native" in signal) return signal.native;
    if (signal && "documentHidden" in signal) return !signal.documentHidden;
    return current;
  }

  // Dictation (Task 6): the words while the dictation shortcut is held. s.dictation is the
  // backend's {state, text, message, lasting} from the dictation helper, or null. Where they show
  // (spec, Robert 2026-12-03): "pill" = look A, the classic pill grows in place or the Orb gets a
  // bubble beside it; "box" = look B, the box at the bottom of the screen, when the pill is not
  // on screen as a pill (closed or quit, minimized, slid out of view, the narrow strip); null =
  // nothing to show. One place per snapshot, so the box never shows beside the grown pill.
  // opts: {ui: the page's own UI state (default s.ui), hidden: the page was quit, connected}.
  // note: an idle helper's message (ruling R17: an invalid shortcut setting) or a lasting
  // problem (the shortcut is taken), shown in the pill's status line, never in the box.
  var DICTATION_CHARS = 230;
  var DICTATION_TITLES = { listening: "Listening", writing: "Writing" };
  function dictationView(s, opts) {
    var o = opts || {}, d = s && s.dictation;
    var none = { place: null, state: "", title: "", text: "", note: "" };
    if (!d || typeof d !== "object" || o.connected === false) return none;
    var message = typeof d.message === "string" ? d.message : "";
    if (d.state === "idle" || (d.state === "problem" && d.lasting === true)) {
      return Object.assign(none, { note: message ? "Dictation: " + message : "" });
    }
    var title = DICTATION_TITLES[d.state] || (d.state === "problem" ? message : "");
    if (!title) return none;
    var text = d.state === "problem" || typeof d.text !== "string" ? "" : Array.from(d.text).slice(-DICTATION_CHARS).join("");
    var ui = o.ui || s.ui || {};
    var place;
    if (s.visible !== true || o.hidden) place = "box";
    else if (appearanceOf(s, ui).orb) place = ui.minimized && s.platform !== "mac" ? "box" : "pill";
    else {
      var mode = presentation(ui);
      place = mode === "pill" || mode === "expanded" || mode === "docked" ? "pill" : "box";
    }
    return { place: place, state: d.state, title: title, text: text, note: "" };
  }

  function viewModel(snapshot, lastSeenMs, nowMs, extra) {
    var connected = !!snapshot && lastSeenMs != null && nowMs - lastSeenMs <= STALE_MS;
    var off = { enabled: false };
    if (!connected) {
      // Never show the last known state: a stale "Listening" is worse than none.
      return { connected: false, phase: "disconnected", label: LABELS.disconnected, mode: "pill", side: null,
        primary: HIDDEN, end: button("voiceoff", "stop", "Voice off", STOP, false), mic: HIDDEN, stop: off,
        close: { action: "minimize", hint: closeHint(snapshot && snapshot.platform) },
        indicator: indicatorFor("disconnected", "", false),
        inTurn: false, pickersEnabled: false, minimizeEnabled: true, queue: [], queueMore: "", voice: null, language: null, keys: [], session: "", stateText: LABELS.disconnected, waitingText: "",
        barge: { visible: false, on: false, enabled: false, countText: "" }, beeps: { on: false }, voices: VOICES, languages: LANGUAGES,
        wakeText: "", dictationNote: "" };
    }
    var s = snapshot, phase = s.phase || "idle", ui = s.ui || {}, barge = s.barge || {};
    var count = barge.count || 0;
    var rows = (s.sessions || []).map(function (r, i) { return { r: r, i: i }; }).sort(function (a, b) {
      return rowRank(a.r) - rowRank(b.r) || a.i - b.i; // whoever is talking first, then the queue in order
    }).map(function (x) { return x.r; });
    var waiting = (s.sessions || []).filter(function (r) { return r.state === "waiting"; }).length;
    var name = s.floor ? (s.floor.label || "") : "";
    var language = s.language || languageOf(s.voice);
    // German only where a German voice can speak; an older backend that does not say keeps it.
    var german = s.german_available !== false;
    // A session already in German keeps German listed, so the select shows its real value.
    var languages, base;
    var vblKeys = usableVbl(s.voices_by_language);
    if (vblKeys) {
      // Every local language, English first, then alphabetical; the session's own stays listed.
      languages = vblKeys.filter(function (k) { return k !== "English"; }).sort();
      if (vblKeys.indexOf("English") >= 0) languages.unshift("English");
      if (languages.indexOf(language) < 0) languages = languages.concat([language]);
      base = s.voices_by_language[language] || [];
      if (!base.length && !s.voice) base = s.voices_by_language[languages[0]] || []; // never an empty select
    } else {
      languages = german || language === "German" ? LANGUAGES : ["English"];
      // The German voices that can speak here (backend's german_voices); an older backend: all.
      var germanList = Array.isArray(s.german_voices) && s.german_voices.length ? s.german_voices : GERMAN_VOICES;
      base = german && language === "German" ? germanList : VOICES;
    }
    var voices = s.voice && base.indexOf(s.voice) < 0 ? base.concat([s.voice]) : base;
    var inTurn = phase === "speaking" || phase === "listening" || phase === "holding" ||
      phase === "paused" || phase === "mic-muted";
    var wakeable = !!s.play && (phase === "idle" || phase === "working" || phase === "stopped");
    var floorOn = !!s.floor;
    var wakeTitle = "Wake " + (s.play && s.play.label || "the last session");
    var primary = phase === "listening" ? button("done", "done", "Done", DONE, floorOn)
      : phase === "speaking" || phase === "holding"
        ? button("pause", "pause", "Pause", PAUSE, floorOn, { toggle: true })
      : phase === "paused" ? button("resume", "resume", "Resume", RESUME, true, { toggle: true, pressed: true })
      : wakeable && phase === "stopped" ? button("resumevoice", "wake", "Resume voice", "", true, { title: wakeTitle })
      : wakeable ? button("wake", "wake", "Wake", "", true, { hint: wakeTitle, title: wakeTitle })
      : HIDDEN;
    // Voice off: in a turn, or between turns when nobody can be woken (one button between
    // turns, never Wake and Voice off together: Robert 2026-11-07).
    var endShown = inTurn || (!wakeable && floorOn && (phase === "working" || phase === "idle"));
    var end = endShown ? button("voiceoff", "stop", "Voice off", STOP, floorOn) : HIDDEN;
    var wakeText = s.wake && s.wake.text ? s.wake.text : "";
    var interrupted = !!(extra && extra.interruptedUntil != null && nowMs < extra.interruptedUntil);
    var mode = presentation(ui);
    var dictationNote = dictationView(s).note;
    return {
      connected: true, phase: phase, inTurn: inTurn, label: LABELS[phase] || LABELS.idle, mode: mode,
      side: mode === "docked" || mode === "rail" || mode === "tab" ? (ui.side === "left" ? "left" : "right") : null,
      primary: primary,
      end: end,
      // Panel only: the Orb's one Mute, same words and command (Robert's review 2026-11-29:
      // "keep Pause and one clearly named Mute"; it replaced the old mic pause).
      mic: muteButton(s, true),
      // The close button shrinks to the tray / menu bar; Quit is in that icon's menu.
      close: { action: "minimize", hint: closeHint(s.platform) },
      indicator: indicatorFor(phase, name, interrupted),
      stop: { enabled: floorOn && phase !== "stopped" },
      pickersEnabled: !!s.floor, minimizeEnabled: true,
      queue: rows.slice(0, MAX_ROWS).map(function (r) {
        var text = r.state === "waiting" && r.position ? "waiting, " + ordinal(r.position) : r.state;
        return { name: r.label || "session " + r.pid, text: text, state: r.state };
      }),
      queueMore: rows.length > MAX_ROWS ? "+" + (rows.length - MAX_ROWS) + " more queued" : "",
      voice: s.voice || null, language: language,
      keys: s.ptt === false ? [] : keysFor(s.platform, s.ptt_keys), // no listener runs: no shortcut to show
      barge: { visible: !!barge.available, on: !!barge.enabled, enabled: true,
        countText: count + (count === 1 ? " interruption today" : " interruptions today") },
      beeps: { on: !!s.beeps },
      voices: voices, languages: languages,
      session: name,
      stateText: interrupted ? TONE_TEXT.interrupted : wakeText
        || (phase === "listening" && s.still_listening ? STILL_LISTENING_TEXT : "")
        || ((phase === "idle" || phase === "working") && dictationNote)
        || STATE_TEXT[phase] || LABELS[phase] || LABELS.idle,
      dictationNote: dictationNote,
      wakeText: wakeText,
      waitingText: waiting ? "+" + waiting + " waiting" : "",
    };
  }

  // Mute mic / Unmute mic, the one Mute of both looks: a toggle of the persistent input-only
  // mute (set_mic_muted). on = the state a click asks for. Disabled until the backend says
  // whether the mic is muted (an older backend has no mute).
  function muteButton(s, connected) {
    var known = typeof s.mic_muted === "boolean", muted = s.mic_muted === true;
    return button(muted ? "unmute" : "mute", "set_mic_muted", muted ? "Unmute mic" : "Mute mic", "",
      !!connected && known, { on: !muted, toggle: true, pressed: muted });
  }

  // The message a button sends. Voice off and Done carry the floor pid the page saw, so a
  // click that lands after the floor moved to another chat is dropped (voice_pill.py). The
  // Mute carries the state it asks for (b.on).
  function commandFor(cmd, snapshot, b) {
    if (cmd === "set_mic_muted") {
      return b && typeof b.on === "boolean" ? { cmd: cmd, on: b.on } : { cmd: cmd };
    }
    var floor = snapshot && snapshot.floor;
    return (cmd === "stop" || cmd === "done") && floor && typeof floor.pid === "number"
      ? { cmd: cmd, pid: floor.pid } : { cmd: cmd };
  }

  // A voice, language or Another voice message names the session its menu showed (the floor
  // pid of that render), so one landing after the floor moved to another chat is dropped by
  // voice_pill.py (review 2026-11-29). No number, no pid: the backend then acts as before.
  function aimedAt(msg, pid) {
    var out = {};
    Object.keys(msg).forEach(function (k) { out[k] = msg[k]; });
    if (typeof pid === "number") out.pid = pid;
    return out;
  }

  // The Orb's controls and texts: the classic pill's, under the same words (PR #8 review,
  // Robert 2026-11-28/29). Left spot = the classic primary (Pause, Done, Resume, Wake, Resume
  // voice); right spot = Voice off; one Mute beside them, the classic panel's Mute (muteButton).
  function orbView(vm, snapshot) {
    var s = snapshot || {};
    var mute = muteButton(s, vm.connected);
    var floating = !!(s.ui && s.ui.orbDocked === false);
    return {
      primary: vm.primary, end: vm.end, mute: mute,
      stateText: vm.stateText, session: vm.session, waitingText: vm.waitingText,
      queue: vm.queue, queueMore: vm.queueMore, barge: vm.barge, beeps: vm.beeps, keys: vm.keys,
      // Shown even with the controls folded away: they need the person now.
      attention: !!vm.connected && ((vm.phase === "listening" && !!s.still_listening) || vm.phase === "not_responding"),
      menu: {
        settings: { text: "Voice settings" },
        dock: { text: floating ? "Dock" : "Undock" },
        tray: { text: s.platform === "mac" ? "Minimize to menu bar" : "Minimize to system tray",
          visible: s.platform !== "mac" },
        keyboard: { text: "Keyboard controls" },
        quit: { text: "Quit pill", hint: "Hide the pill until voice starts again" },
      },
      panels: { close: "Close" },
    };
  }

  // The voice menu for the speaking session (docs/voice-pill/per-chat-interface.md). With the
  // per-chat fields (voice_per_chat, voice_choices, floor.voice) it lists the floor language's
  // voices, names the session using each taken one, and offers Another voice; without them
  // (an older backend) it is today's list, and set_voice acts as before.
  function voiceMenu(vm, snapshot) {
    var s = snapshot || {}, floor = s.floor || {};
    var current = floor.voice || vm.voice || null;
    var perChat = s.voice_per_chat === true && Array.isArray(s.voice_choices) && s.voice_choices.length > 0;
    var names = {};
    (s.sessions || []).forEach(function (r) { names[r.pid] = r.label || "session " + r.pid; });
    var items;
    if (perChat) {
      items = s.voice_choices.filter(function (c) { return c && typeof c.id === "string"; }).map(function (c) {
        var by = c.in_use_by != null && c.in_use_by !== floor.pid ? names[c.in_use_by] || "session " + c.in_use_by : null;
        return { id: c.id, takenBy: by, label: by ? c.id + " (" + by + ")" : c.id };
      });
      if (current && !items.some(function (i) { return i.id === current; })) {
        items.push({ id: current, takenBy: null, label: current });
      }
    } else {
      items = (vm.voices || []).map(function (id) { return { id: id, takenBy: null, label: id }; });
    }
    var free = items.some(function (i) { return i.id !== current && !i.takenBy; });
    return { session: vm.session, pid: typeof floor.pid === "number" ? floor.pid : null,
      current: current, language: floor.language || vm.language, items: items,
      another: { visible: perChat, enabled: perChat && !!vm.connected && !!vm.pickersEnabled && free,
        text: "Another voice", cmd: "random_voice" } };
  }

  // Whether a dismissed page stays hidden after a snapshot. The wrapper hides from `visible`;
  // the page only decides when its own hidden flag clears.
  function nextHidden(hidden, prevVisible, snapshotVisible, wasStale) {
    if (!hidden) return false;
    return !(snapshotVisible === true && (wasStale || prevVisible === false));
  }

  // Quit: asked again on each snapshot that still shows the pill, until one shows the close was
  // written (or the window ended). A backend that is restarting or was killed cannot lose it.
  function quitStep(quitting, snapshotVisible) {
    var on = quitting && snapshotVisible === true;
    return { quitting: on, resend: on };
  }

  // A barge click: the switch shows the wanted state at once, marked pending, until a snapshot
  // agrees or PENDING_MS passes (Mac, 2026-11-13: the label waited 1-2 s for the next tick, and
  // a click with no visible change read as "I can't click it"). keep is what the page holds on to.
  var PENDING_MS = 5000;
  // A pending click ends when the backend has moved since the click and now agrees, or after
  // PENDING_MS. "Moved" matters for On-then-Off before the backend moved (Talos on FELIX #1813):
  // the Off matches the backend's old Off, but the backend still passes through On first.
  function bargeShown(enabled, pending, now) {
    enabled = !!enabled;
    if (!pending || now - pending.at > PENDING_MS) {
      return { on: enabled, pending: false, keep: null };
    }
    var from = "from" in pending ? !!pending.from : !pending.on;   // the backend at the first click
    var moved = !!pending.moved || enabled !== from;
    if (moved && enabled === !!pending.on) {
      return { on: enabled, pending: false, keep: null };
    }
    var keep = moved === !!pending.moved ? pending : Object.assign({}, pending, { moved: true });
    return { on: !!pending.on, pending: true, keep: keep };
  }

  // The pending state a click starts: the opposite of what the switch shows now. A click while an
  // earlier one is pending and the backend has not moved keeps that click's starting point.
  function clickBarge(enabled, pending, now) {
    var shown = bargeShown(enabled, pending, now);
    var held = shown.keep;
    var from = held && !held.moved ? ("from" in held ? !!held.from : !held.on) : !!enabled;
    return { on: !shown.on, at: now, from: from, moved: false };
  }

  // The voice preview's line and button from the backend's last answer (voice_pill.py _preview).
  // answer: {preview, reason, detail, voice, at} or null. A result stays PREVIEW_SHOW_MS; a
  // request with no answer frees the button after PREVIEW_PENDING_MS.
  var PREVIEW_SHOW_MS = 6000, PREVIEW_PENDING_MS = 45000;
  function previewView(answer, now, connected, inTurn) {
    var a = answer || {}, age = now - (a.at || 0), state = a.preview;
    var pending = state === "loading" || state === "playing";
    var text = "";
    if (pending && age >= PREVIEW_PENDING_MS) {
      pending = false;
      if (age < PREVIEW_PENDING_MS + PREVIEW_SHOW_MS) text = "No answer from the preview";
    } else if (state === "loading") text = "Preparing a sample\u2026";
    else if (state === "playing") text = "Playing " + (a.voice || "the sample") + "\u2026";
    else if (age < PREVIEW_SHOW_MS) {
      if (state === "busy") text = a.reason === "preview" ? "A sample is already playing" : "Preview works between voice turns";
      else if (state === "stopped") text = "Sample stopped: a voice turn started";
      else if (state === "unavailable") text = "Preview unavailable: " + (a.detail || "no audio output here");
      else if (state === "error") text = "Preview failed: " + (a.detail || "unknown error");
    }
    return { text: text, pending: pending, enabled: !!connected && !pending && !inTurn,
      title: inTurn ? "Preview works between voice turns" : "Hear a short sample of this voice" };
  }

  // Another voice that changed nothing (voice_pill.py answers {"another_voice":"none"}): shown in
  // the voice settings' status line for PREVIEW_SHOW_MS, so a click is never a silent no-op.
  // The answer keeps the floor it was given for (anotherVoiceFloor); once the floor or its voice
  // changed, or a new Another voice was sent (anotherAnswerAfterSend), it is no longer true.
  function anotherVoiceFloor(snapshot) {
    var f = (snapshot && snapshot.floor) || {};
    return { pid: typeof f.pid === "number" ? f.pid : null, voice: typeof f.voice === "string" ? f.voice : null };
  }

  function anotherVoiceText(answer, now, floor) {
    var a = answer || {};
    if (a.another_voice !== "none" || now - (a.at || 0) >= PREVIEW_SHOW_MS) return "";
    if (a.floor && floor && (a.floor.pid !== floor.pid || a.floor.voice !== floor.voice)) return "";
    return "No other voice" + (a.detail ? ": " + a.detail : "");
  }

  function anotherAnswerAfterSend(answer, msg) {
    return msg && msg.cmd === "random_voice" ? null : answer;
  }

  // What an incoming message is: the tray's "restore", a command the window could not
  // deliver ("dropped": the backend is restarting), another window message, or a snapshot.
  // FELIX #2177: "show the pill" while the pill runs minimized. The backend sends when it was
  // last asked (show_at); a new value restores. The first value a page sees is only noted: a
  // request from before this window opened is not for it (a new window starts shown anyway).
  // seen: undefined until the first snapshot.
  function showRequest(seen, at) {
    var valid = typeof at === "number" && isFinite(at);
    if (seen === undefined) return { seen: valid ? at : null, restore: false };
    if (!valid || at === seen) return { seen: seen, restore: false };
    return { seen: at, restore: true };
  }

  function incomingKind(s) {
    if (!s || typeof s !== "object") return "ignore";
    if (s.cmd === "restore") return "restore";
    if (s.cmd === "quit") return "quit";   // "Quit pill" in the tray / menu bar icon's menu
    if (s.window && typeof s.window === "object") {
      if ("dropped" in s.window) return "dropped";
      if ("another_voice" in s.window) return "another_voice";
      return "preview" in s.window ? "preview" : "window";
    }
    return "snapshot";
  }

  var api = { previewView: previewView, anotherVoiceText: anotherVoiceText, anotherVoiceFloor: anotherVoiceFloor,
    anotherAnswerAfterSend: anotherAnswerAfterSend, PREVIEW_SHOW_MS: PREVIEW_SHOW_MS, PREVIEW_PENDING_MS: PREVIEW_PENDING_MS,
    interruptFlash: interruptFlash, FLASH_MS: FLASH_MS, GUARD_MS: GUARD_MS, STILL_LISTENING_TEXT: STILL_LISTENING_TEXT, clickBarge: clickBarge, bargeShown: bargeShown, PENDING_MS: PENDING_MS, incomingKind: incomingKind, showRequest: showRequest, nextHidden: nextHidden, quitStep: quitStep, presentation: presentation, orbLevel: orbLevel, viewModel: viewModel,
    orbSurfaceVisible: orbSurfaceVisible, orbMotion: orbMotion, felixStep: felixStep, orbLevelTarget: orbLevelTarget, orbHaloTarget: orbHaloTarget, orbLevelFollow: orbLevelFollow, orbHaloStyle: orbHaloStyle, orbHaloLoop: orbHaloLoop, ORB_HALO: ORB_HALO, surfaceVisibleAfter: surfaceVisibleAfter,
    orbView: orbView, voiceMenu: voiceMenu, dictationView: dictationView, DICTATION_CHARS: DICTATION_CHARS, commandFor: commandFor, aimedAt: aimedAt,
    LABELS: LABELS, STATE_TEXT: STATE_TEXT, HINTS: HINTS, appearanceOf: appearanceOf, createGuard: createGuard, languageOf: languageOf, voiceForLanguage: voiceForLanguage, VOICES: VOICES, GERMAN_VOICES: GERMAN_VOICES, LANGUAGES: LANGUAGES, STALE_MS: STALE_MS };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (typeof window !== "undefined") window.PillModel = api;
})();

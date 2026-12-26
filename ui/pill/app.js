// Renders the pill from model.js. Talks to the native wrapper only through
// window.pillTransport.send(json) and window.pillReceive(json).
// Window messages: {"window":{"mode":"pill"|"expanded"|"dot"|"docked"|"hidden","side":...}} and
// {"window":{"drag":true}}. "hidden" is sent once on Dismiss; the wrapper then hides the window.
(function () {
  var M = window.PillModel, $ = function (id) { return document.getElementById(id); };
  // The same page in the dictation box, the window host's second window (?view=dictation,
  // look B): it only shows the words. The main page decides whether the box is on screen.
  var view = null;
  try { view = new URLSearchParams(window.location.search).get("view"); } catch (e) { /* no URL */ }
  if (view === "dictation") { dictationBox(); return; }
  var orbButton = $("orbAction"), card = $("card"), orbBubble = orbButton.querySelector(".orb-bubble");
  var lastVisible = false, surfaceVisible = true;
  // The level halo (model.js ORB_HALO): eased every display frame, transform and opacity only.
  var halo = { level: null, seen: null, value: 0, last: null, raf: null, on: false, shown: "" };
  var reducedMotion = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : null;
  var orbPress = null, orbMoved = false;
  var orbPalette = null;
  var felix = { playback: null, hasSignal: false };   // model.js felixStep
  var bargePending = null, bargeLastShown = null;
  var lastBargeCount = null, interruptedUntil = null;   // the Interrupted flash (model.js interruptFlash)
  var anotherAnswer = null;   // the backend's answer to an Another voice that changed nothing
  var previewAnswer = null;   // the backend's last preview answer, stamped with when it came
  var hidden = false, quitting = false, snapshot = null, lastSeen = null, ui = null, lastMode = null, lastPhase = null, floorPid = null, filled = false, showSeen; // showSeen: undefined until the first snapshot
  var orbPill = window.setupOrbPill(send, saveUi, card, orbButton);
  var lastDictationPlace = null;   // what the window host was last told: "pill", "box" or "none"

  function send(obj) {
    anotherAnswer = M.anotherAnswerAfterSend(anotherAnswer, obj);   // a new Another voice: the old answer is moot
    try { if (window.pillTransport) window.pillTransport.send(JSON.stringify(obj)); } catch (e) { /* no transport */ }
  }
  function saveUi(patch) {
    ui = Object.assign({}, ui, patch);
    send({ cmd: "save_ui", ui: ui });
    render();
  }
  function fill(select, items, current) {
    var have = Array.prototype.map.call(select.options, function (o) { return o.value; });
    if (have.join("|") !== items.join("|")) { // first fill, or the floor session uses a voice not in the list
      var keep = select.value;
      select.replaceChildren();
      items.forEach(function (v) { var o = document.createElement("option"); o.value = o.textContent = v; select.appendChild(o); });
      select.value = keep;
    }
    if (select === document.activeElement) return;
    if (current) select.value = current; else select.selectedIndex = -1; // unknown is not shown as a value
  }
  function keysNode(k) {
    var d = document.createElement("div");
    k.keys.forEach(function (name, i) {
      if (i) d.appendChild(document.createTextNode(" "));
      var e = document.createElement("kbd"); e.textContent = name; d.appendChild(e);
    });
    d.appendChild(document.createTextNode(" " + k.text));
    return d;
  }

  var changedAt = {}, shownKind = {}, hovered = null;
  function setPanelOnly(el, b) {
    var shown = b.visible ? b.kind : null;   // appearing counts as a change for the click guard
    if (shownKind.mic !== shown) { shownKind.mic = shown; changedAt.mic = Date.now(); }
    el.hidden = !b.visible; el.disabled = !b.enabled;
    el.dataset.kind = b.kind || "";
    el.dataset.hint = b.hint || ""; el.title = b.hint || ""; el.setAttribute("aria-label", b.hint || b.text || "");
    if (b.toggle) el.setAttribute("aria-pressed", String(!!b.pressed)); else el.removeAttribute("aria-pressed");
    $("ctlMicText").textContent = b.text || "";
  }
  function setSpot(icon, ctl, ctlIcon, ctlText, b) {
    var which = icon.id === "main" ? "primary" : "end";
    if (shownKind[which] !== b.kind) { shownKind[which] = b.kind; changedAt[which] = Date.now(); }
    [icon, ctl].forEach(function (el) {
      el.hidden = !b.visible; el.disabled = !b.enabled;
      el.dataset.kind = b.kind || "";
      el.dataset.hint = b.hint || "";
      el.title = b.title || b.hint || b.text || "";  // native tooltip where there is one (Windows, Linux)
      el.setAttribute("aria-label", b.hint || b.text || "");
      if (b.toggle) el.setAttribute("aria-pressed", String(!!b.pressed)); else el.removeAttribute("aria-pressed");
    });
    if (icon.id === "pause") icon.textContent = b.icon;
    else { // the left button: a glyph, or the sunrise for Wake and Resume voice
      $("mainStop").textContent = b.icon || ""; $("mainStop").hidden = !b.icon;
      $("mainWake").hidden = !!b.icon || !b.visible;
    }
    ctlIcon.textContent = b.icon || ""; ctlText.textContent = b.text || "";
  }
  // Hover hints in the status line: a Mac panel that never takes focus shows no native
  // tooltip, and a tooltip would be cut off by the small window. The Mac wrapper reports the
  // pointer (pillHover, below); elsewhere mouseover does the same.
  function hoverHint() {
    var el = hovered && hovered.closest ? hovered.closest(".btn") : null;
    return el && !el.hidden && el.dataset && el.dataset.hint ? el.dataset.hint : "";
  }
  // Levels come with the snapshots, about every 250 ms; between them the halo eases towards
  // the last one (fast up, slower down) at the display's frame rate. Reduced motion: no
  // pulsing, the CSS holds a steady halo instead. The loop stops once the halo has settled (model.js orbHaloLoop).
  function reduced() { return !!(reducedMotion && reducedMotion.matches); }
  function drawHalo(v) {
    var key = v.toFixed(3);
    if (key === halo.shown) return;
    halo.shown = key;
    var st = M.orbHaloStyle(v);
    orbBubble.style.transform = st.transform;
    orbBubble.style.opacity = st.opacity;
  }
  var haloLoop = M.orbHaloLoop({
    state: halo, now: Date.now, reduced: reduced, draw: drawHalo,
    raf: window.requestAnimationFrame ? function (fn) { return window.requestAnimationFrame(fn); } : null,
    caf: function (id) { window.cancelAnimationFrame(id); },
    clear: function () { orbBubble.style.transform = orbBubble.style.opacity = ""; }
  });
  function startHalo() { haloLoop.start(); }
  if (reducedMotion && reducedMotion.addEventListener) reducedMotion.addEventListener("change", startHalo);
  function render() {
    var vm = M.viewModel(snapshot, lastSeen, Date.now(), { interruptedUntil: interruptedUntil });
    // Orb or classic (Robert, 2026-11-29): the page's own choice wins at once unless
    // VOICEMODE_PILL_APPEARANCE pins it (model.js appearanceOf).
    var look = M.appearanceOf(snapshot, ui), orbEnabled = look.orb;
    if (ui) { // local ui wins: it is what the user just chose, and the backend echoes it back
      var mode = M.presentation(ui);
      vm.mode = mode; vm.side = mode === "docked" || mode === "rail" || mode === "tab" ? (ui.side || "right") : null;
    }
    // Migrate old presentations to the compact/strip surface. On Mac this
    // also recovers a Pill saved in the menu bar before that action was removed.
    if (orbEnabled && (snapshot.platform === "mac" || vm.mode !== "dot")) vm.mode = "pill";
    document.body.dataset.mode = vm.mode;
    document.body.dataset.phase = vm.phase;
    document.body.dataset.tone = vm.indicator.tone;
    document.body.dataset.orb = orbEnabled ? "animated" : "classic";
    if (vm.indicator.tone === "speaking" || vm.indicator.tone === "listening") orbPalette = vm.indicator.tone;
    else if (vm.phase !== "paused") orbPalette = null;
    document.body.dataset.orbPalette = orbPalette || "";
    document.body.dataset.orbMotion = String(M.orbMotion({ orbEnabled: orbEnabled, visible: lastVisible,
      surfaceVisible: surfaceVisible, hidden: hidden, mode: vm.mode, tone: vm.indicator.tone }));
    var interruptible = vm.phase === "speaking" && snapshot && snapshot.playback_id;
    var orbText = interruptible ? (snapshot.mic_muted ? "Interrupt speech" : "Interrupt speech and listen") : "Toggle voice controls";
    var orbState = [vm.indicator.who, vm.indicator.text].filter(Boolean).join(": ");
    if (snapshot && snapshot.mic_muted) orbState += " — microphone muted";
    orbButton.setAttribute("aria-label", orbText + " — " + orbState);
    orbButton.title = orbText + (orbEnabled && ui && ui.orbDocked === false ? " · Drag to move" : "");
    // Classic: the dot is only an indicator (#orb role=img keeps its label), not a control.
    orbButton.tabIndex = orbEnabled ? 0 : -1;
    if (orbEnabled) orbButton.removeAttribute("role"); else orbButton.setAttribute("role", "presentation");
    [["orb", $("appearanceOrb")], ["classic", $("appearanceClassic")]].forEach(function (p) {
      p[1].setAttribute("aria-checked", String(look.value === p[0]));
      p[1].disabled = look.locked;
    });
    $("appearanceNote").textContent = look.locked ? "Set by VOICEMODE_PILL_APPEARANCE" : "";
    var level = orbEnabled && document.body.dataset.orbMotion === "true" ?
      M.orbLevel(snapshot, vm.phase, lastSeen, Date.now()) : null;
    // Keep the approved still until this reply has actually produced audio.
    felix = M.felixStep(felix, orbEnabled, vm.phase, vm.phase === "speaking" ? snapshot.playback_id : null, level);
    document.body.dataset.felixFrames = String(felix.hasSignal);
    halo.level = level; halo.seen = lastSeen;
    halo.on = document.body.dataset.orbMotion === "true";
    startHalo();
    $("orb").setAttribute("aria-label", [vm.indicator.who, vm.indicator.text].filter(Boolean).join(": "));
    $("label").textContent = hoverHint() || vm.stateText;
    $("classicUnmute").hidden = orbEnabled || !vm.connected || !(snapshot && snapshot.mic_muted);
    $("waiting").textContent = vm.waitingText;
    $("sub").textContent = vm.session || "Voice pill";
    var pid = snapshot && snapshot.floor ? snapshot.floor.pid : null;
    if (pid !== floorPid) { // a focused select is not refreshed: let go when the floor moves
      floorPid = pid;
      var f = document.activeElement;
      if (f === $("voice") || f === $("language")) document.activeElement.blur();
    }
    document.body.hidden = hidden;
    [["voice", vm.pickersEnabled], ["language", vm.pickersEnabled], ["barge", vm.barge.enabled],
      ["minimize", vm.minimizeEnabled], ["expand", true], ["dock", true]]
      .forEach(function (p) { $(p[0]).disabled = !p[1]; });
    // Two spots in a fixed place (FELIX #2094, UX review 2026-11-27): left = primary (Pause,
    // Done, Resume, Wake, Resume voice), right = Voice off. The compact row shows icons; the
    // panel shows the same two buttons with words (CSS hides the icons when the panel is open).
    // The element ids are older than this layout: #main and #ctlPause are the left spot,
    // #pause and #ctlMain the right one.
    setSpot($("main"), $("ctlPause"), $("ctlPauseIcon"), $("ctlPauseText"), vm.primary);
    setSpot($("pause"), $("ctlMain"), $("ctlMainIcon"), $("ctlMainText"), vm.end);
    setPanelOnly($("ctlMic"), vm.mic);   // Mute mic / Unmute mic, panel only (the Orb's Mute)
    $("minimize").dataset.hint = vm.close.hint; $("minimize").title = vm.close.hint;
    $("minimize").setAttribute("aria-label", vm.close.hint);
    $("expand").setAttribute("aria-expanded", String(vm.mode === "expanded" || vm.mode === "docked"));
    $("dock").textContent = vm.mode === "docked" ? "Undock" : "Dock";
    $("tuck").textContent = vm.side === "left" ? "\u2039" : "\u203A";
    $("tuck").title = vm.mode === "docked" ? "Collapse" : "Slide out of view";
    $("tuck").setAttribute("aria-label", $("tuck").title);
    var rail = vm.mode === "rail";
    $("expand").textContent = rail ? (vm.side === "left" ? "\u203A" : "\u2039") : "\u2304";
    $("drag").title = [vm.session, vm.stateText, vm.waitingText].filter(Boolean).join(" \u00b7 ");
    $("tab").textContent = vm.side === "left" ? "\u203A" : "\u2039";
    fill($("voice"), vm.voices, vm.voice); fill($("language"), vm.languages, vm.language); filled = true;
    var pv = M.previewView(previewAnswer, Date.now(), vm.connected, vm.inTurn);
    $("preview").disabled = !pv.enabled || !$("voice").value;
    $("preview").title = pv.title;
    $("preview").setAttribute("aria-busy", String(pv.pending));
    $("previewStatus").textContent = pv.text || M.anotherVoiceText(anotherAnswer, Date.now(), M.anotherVoiceFloor(snapshot));
    $("bargeRow").style.display = vm.barge.visible ? "" : "none";
    var bs = M.bargeShown(vm.barge.on, bargePending, Date.now());
    bargePending = bs.keep;
    $("barge").textContent = bs.on ? "On" : "Off";
    $("barge").setAttribute("aria-checked", String(bs.on));
    $("barge").setAttribute("aria-busy", String(bs.pending));
    $("barge").classList.toggle("pending", bs.pending);
    if (bs.on !== bargeLastShown) { // the window log shows when the switch changed on screen
      bargeLastShown = bs.on;
      send({ window: { log: "barge shown " + (bs.on ? "on" : "off") + (bs.pending ? " (pending)" : "") } });
    }
    $("beeps").textContent = vm.beeps.on ? "On" : "Off";
    $("beeps").setAttribute("aria-checked", String(vm.beeps.on));
    $("count").textContent = vm.barge.visible ? vm.barge.countText : "";
    var q = $("queue"); q.replaceChildren();
    vm.queue.forEach(function (r) {
      var d = document.createElement("div"); d.className = "q";
      var a = document.createElement("span"), b = document.createElement("span");
      a.textContent = r.name; b.textContent = r.text; b.className = "m"; d.append(a, b); q.appendChild(d);
    });
    if (vm.queueMore) {
      var more = document.createElement("div"); more.className = "q m"; more.textContent = vm.queueMore; q.appendChild(more);
    }
    $("keys").replaceChildren.apply($("keys"), vm.keys.map(keysNode));
    if (vm.dictationNote) { // ruling R17: why the dictation shortcut is not what was set
      var note = document.createElement("div"); note.textContent = vm.dictationNote; $("keys").appendChild(note);
    }
    // Dictation (model.js dictationView): the classic pill grows in place (CSS data-dictation),
    // the Orb gets its bubble (orb-pill.js, vm.dictation), or the host shows the box. One view
    // decides all three, so the box never shows beside the grown pill. Words only as text.
    var dv = M.dictationView(snapshot, { ui: ui || (snapshot && snapshot.ui) || {}, hidden: hidden || quitting,
      connected: vm.connected });
    vm.dictation = dv;
    document.body.dataset.dictation = dv.place || "";
    $("dictation").dataset.state = dv.state;
    $("dictationTitle").textContent = dv.title;
    $("dictationText").textContent = dv.text;
    if ((dv.place || "none") !== lastDictationPlace) {
      lastDictationPlace = dv.place || "none";
      send({ window: { dictation: dv.place || "none" } });   // the place only, never the words
    }
    if (vm.phase !== lastPhase) { lastPhase = vm.phase; send({ window: { phase: vm.phase } }); } // tray colour
    orbPill.update(vm, snapshot, ui, orbEnabled && vm.mode !== "dot" && !hidden, M.orbSurfaceVisible(lastVisible, surfaceVisible, hidden));
    if (orbPill.active) lastMode = null;
    else if (vm.mode !== lastMode) {
      lastMode = vm.mode; window.pillHover(-1, -1);
      send({ window: { mode: vm.mode, side: vm.side } });
    }
  }

  window.pillReceive = function (json) {
    var s; try { s = JSON.parse(json); } catch (e) { return; }
    var kind = M.incomingKind(s);
    if (kind === "ignore") return;
    if (kind === "restore") { saveUi({ minimized: false }); return; } // the tray icon was clicked
    if (kind === "quit") { quitPill(); return; }                       // "Quit pill" in the tray menu
    if (kind === "dropped") { lastSeen = null; render(); return; }    // backend restarting: say so now
    if (kind === "another_voice") { anotherAnswer = Object.assign({ at: Date.now(), floor: M.anotherVoiceFloor(snapshot) }, s.window); render(); return; }
    if (kind === "preview") { previewAnswer = Object.assign({ at: Date.now() }, s.window); render(); return; }
    if (kind === "window") return;
    var wasStale = lastSeen === null || Date.now() - lastSeen > M.STALE_MS;
    var prevVisible = snapshot ? snapshot.visible : null;
    snapshot = s; lastSeen = Date.now(); lastVisible = s.visible === true;
    var count = s.barge && typeof s.barge.count === "number" ? s.barge.count : null;
    interruptedUntil = M.interruptFlash(wasStale ? null : lastBargeCount, count, lastSeen, interruptedUntil);
    lastBargeCount = count;
    var q = M.quitStep(quitting, s.visible);
    quitting = q.quitting;
    if (q.resend) send({ cmd: "dismiss" });
    var h = quitting || M.nextHidden(hidden, prevVisible, s.visible, wasStale);
    if (hidden && !h) lastMode = null; // resend the mode so the wrapper shows the window again
    hidden = h;
    if (ui === null) ui = Object.assign({}, s.ui); // restore once; afterwards the page owns it
    var asked = M.showRequest(showSeen, s.show_at); // "show the pill" (FELIX #2177)
    showSeen = asked.seen;
    if (asked.restore && ui.minimized) saveUi({ minimized: false });
    if (M.appearanceOf(s, ui).orb && s.platform === "mac" && ui.minimized === true) {
      ui = Object.assign({}, ui, { minimized: false });
      send({ cmd: "save_ui", ui: ui });
    }
    render();
  };

  function cmd(c, extra) { return function () { send(Object.assign({ cmd: c }, extra)); }; }
  // A click lands on what the button showed when it was aimed at: a button whose meaning
  // changed in the last GUARD_MS (a reply ending turns Pause into Done) ignores the click. The
  // click names the session the page showed, so a late Voice off or Done never hits the next chat.
  function press(which) {
    return function () {
      var b = M.viewModel(snapshot, lastSeen, Date.now())[which];
      if (!b.visible || !b.enabled || !b.cmd) return;
      if (Date.now() - (changedAt[which] || 0) < M.GUARD_MS) return;
      send(M.commandFor(b.cmd, snapshot, b));   // Voice off and Done name the floor; Mute its state
    };
  }
  $("main").onclick = press("primary"); $("ctlPause").onclick = press("primary");
  $("pause").onclick = press("end"); $("ctlMain").onclick = press("end");
  $("ctlMic").onclick = press("mic");
  $("classicUnmute").onclick = function () {
    if (!this.hidden && snapshot && snapshot.mic_muted) send({ cmd: "set_mic_muted", on: false });
  };
  // Close shrinks to the tray / menu bar (Robert 2026-11-27); quitting the pill is in that
  // icon's menu, whose wrapper sends {"cmd":"quit"}: the backend writes the close and
  // ends the pill's process (hides it where nothing could start it again), and the pill stays away
  // until voice restarts from scratch or it is asked for.
  // If quitting from the tray, the next voice session would come back as a tray icon only
  // if ui.minimized stayed true (code review of 33d87cb). Un-minimize first,
  // without showing the window now: lastMode is set so render does not send the mode.
  function quitPill() {
    ui = Object.assign({}, ui, { minimized: false });
    send({ cmd: "save_ui", ui: ui });
    quitting = true; send({ cmd: "dismiss" }); hidden = true; send({ window: { mode: "hidden" } });
    lastMode = M.appearanceOf(snapshot, ui).orb ? "pill" : M.presentation(ui);
    render();
  }
  window.pillQuit = quitPill;   // the Orb's Quit pill (its gear menu)
  // Hear the voice shown in the list; one at a time (the button waits for the answer).
  $("preview").onclick = function () {
    if (!$("voice").value) return;
    previewAnswer = { preview: "loading", voice: $("voice").value, at: Date.now() };
    send({ cmd: "preview_voice", voice: $("voice").value });
    render();
  };
  // floorPid: the session the menus showed at the last render (a late pick is then dropped).
  $("voice").onchange = function () { send(M.aimedAt({ cmd: "set_voice", voice: this.value }, floorPid)); this.blur(); };
  $("language").onchange = function () {
    // A voice speaks its own language: switch to that language's voice first (the current one if
    // it is listed there, else the first), then the language. Nothing listed: the language alone.
    var voice = M.voiceForLanguage(snapshot && snapshot.voices_by_language, this.value, snapshot && snapshot.voice);
    if (voice && voice !== (snapshot && snapshot.voice)) send(M.aimedAt({ cmd: "set_voice", voice: voice }, floorPid));
    send(M.aimedAt({ cmd: "set_language", language: this.value }, floorPid));
    this.blur();
  };
  $("barge").onclick = function () {
    bargePending = M.clickBarge(snapshot && snapshot.barge && snapshot.barge.enabled, bargePending, Date.now());
    send({ window: { log: "click barge " + (bargePending.on ? "on" : "off") } });
    send({ cmd: "set_barge", on: bargePending.on });
    render();
  };
  $("beeps").onclick = function () { send({ cmd: "set_beeps", on: !(snapshot && snapshot.beeps) }); };
  $("expand").onclick = function () { if (ui && ui.docked) { saveUi({ dockOpen: true }); return; } saveUi({ expanded: !(ui && ui.expanded) && !(ui && ui.docked), docked: false }); };
  $("minimize").onclick = function () { saveUi({ minimized: true }); };
  // Appearance (classic's settings, beside Interrupt by voice and Beeps): switches at once.
  $("appearanceOrb").onclick = function () {
    if (!this.disabled && !M.appearanceOf(snapshot, ui).locked) saveUi({ appearance: "orb" });
  };
  $("appearanceClassic").onclick = function () {
    if (!this.disabled && !M.appearanceOf(snapshot, ui).locked) saveUi({ appearance: "classic" });
  };
  // The host calls this once the keyboard really is here (Windows, Mac): then the Orb opens
  // its keyboard help. pillKeyboardRefused: Windows refused the foreground.
  window.pillFocusControls = function () {
    card.dataset.keyboard = "true";
    orbButton.focus();
    orbPill.keyboardFocused();
    orbPill.reveal();
  };
  window.pillKeyboardRefused = function () { orbPill.keyboardRefused(); };
  window.addEventListener("blur", function () {
    if (card.dataset.keyboard === "true") {
      delete card.dataset.keyboard;
      orbPill.closeKeyboardHelp();
    }
    orbPill.reveal();
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && e.target.tagName !== "SELECT" && !e.target.open) {
      delete card.dataset.keyboard;
      document.activeElement.blur();
      orbPill.reveal();
      send({ window: { keyboard: false } });
    }
  });
  window.pillOrbDragging = function (moving) {
    if (moving) orbMoved = true;
    card.toggleAttribute("data-dragging", moving);
    orbPill.reveal();
  };
  orbButton.onpointerdown = function (e) {
    orbPress = null;
    orbMoved = false;
    if (orbPill.active && e.button === 0 && ui && ui.orbDocked === false) {
      orbPress = [e.screenX, e.screenY];
      send({ window: { drag: true, fromOrb: true } });
    }
  };
  orbButton.onclick = function (e) {
    if (!orbPill.active) return;   // classic: the dot is an indicator only
    if (e.detail && orbPress) {
      var travelled = Math.max(Math.abs(e.screenX - orbPress[0]), Math.abs(e.screenY - orbPress[1]));
      orbPress = null;
      if (orbMoved || travelled >= 5) return;
    }
    orbPill.orbClick();
  };
  $("dock").onclick = $("dockTop").onclick = function () { var d = !(ui && ui.docked); saveUi({ docked: d, expanded: false, tucked: false, dockOpen: false, side: (ui && ui.side) || "right" }); };
  $("drag").onmousedown = $("label").onmousedown = function (e) { if (e.button === 0 && !(orbPill.active && e.target.closest(".orb-action"))) send({ window: { drag: true } }); };
  // The wrapper moves the window off the edge; the page swaps to the tab once it has gone.
  $("tuck").onclick = function () {
    if (ui && ui.dockOpen) { saveUi({ dockOpen: false }); return; } // full panel: back to the rail
    send({ window: { slide: "out" } }); setTimeout(function () { saveUi({ tucked: true }); }, 170); };
  $("tab").onclick = function () { saveUi({ tucked: false }); };
  // The wrapper runs the resize loop, as it does for a drag.
  $("edgeL").onmousedown = function (e) { if (e.button === 0) { e.preventDefault(); send({ window: { resize: "left" } }); } };
  $("edgeR").onmousedown = function (e) { if (e.button === 0) { e.preventDefault(); send({ window: { resize: "right" } }); } };
  // Mac: WebKit gives a panel that never takes focus no hover, so the wrapper reports the pointer.
  function setHovered(el) {
    if (el === hovered) return;
    if (hovered) hovered.classList.remove("hover");
    if (el) el.classList.add("hover");
    hovered = el;
    $("label").textContent = hoverHint() || M.viewModel(snapshot, lastSeen, Date.now(),
      { interruptedUntil: interruptedUntil }).stateText;
  }
  window.pillHover = function (x, y) {
    var el = x < 0 ? null : document.elementFromPoint(x, y);
    orbPill.point(el);
    setHovered(el && el.closest(".btn,.tab,.edge"));
  };
  card.addEventListener("pointerover", function (e) { orbPill.point(e.target); });
  card.addEventListener("pointerleave", function () { orbPill.point(null); });
  card.addEventListener("focusin", function () { orbPill.reveal(); });
  card.addEventListener("focusout", function () { setTimeout(function () { orbPill.reveal(); }, 0); });
  window.pillSurfaceVisible = function (visible) { surfaceVisible = M.surfaceVisibleAfter(surfaceVisible, { native: visible }); render(); };
  document.addEventListener("visibilitychange", function () {
    surfaceVisible = M.surfaceVisibleAfter(surfaceVisible, { documentHidden: document.hidden });
    render();
  });
  document.addEventListener("mouseover", function (e) {
    setHovered(e.target && e.target.closest ? e.target.closest(".btn,.tab,.edge") : null);
  });
  // Leaving the window: mouseleave on the root element, and mouseout with no target, since
  // WebView2 may not send mouseleave for the document (code review of 33d87cb).
  document.documentElement.addEventListener("mouseleave", function () { setHovered(null); });
  document.addEventListener("mouseout", function (e) { if (!e.relatedTarget) setHovered(null); });
  setInterval(render, 1000);
  render();

  // The box page: snapshots in, the words out, nothing sent back but its height (the host's
  // bridge measures #card). A snapshot older than STALE_MS shows nothing.
  function dictationBox() {
    var last = null, at = null;
    document.body.dataset.view = "dictation";
    function show() {
      var connected = at !== null && Date.now() - at <= M.STALE_MS;
      var dv = M.dictationView(last, { connected: connected });
      $("dictation").dataset.state = dv.state;
      $("dictationTitle").textContent = dv.title;
      $("dictationText").textContent = dv.text;
      document.body.dataset.dictation = dv.title ? "box" : "";
    }
    window.pillReceive = function (json) {
      var s; try { s = JSON.parse(json); } catch (e) { return; }
      if (M.incomingKind(s) !== "snapshot") return;
      last = s; at = Date.now();
      show();
    };
    setInterval(show, 1000);
    show();
  }
  // end dictationBox
})();

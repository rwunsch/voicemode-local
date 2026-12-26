/* The Orb appearance: a Spectrum surface over the classic pill's model (model.js orbView,
   voiceMenu). The controls and words are the classic pill's (PR #8 review, Robert
   2026-11-28/29); audio and session state belong to app.js and the backend. */
(function () {
  var INTRO_MS = 4800, EXIT_MS = 185, MUTE_PENDING_MS = 2200;
  // hooks: { now } for tests; the page passes nothing.
  window.setupOrbPill = function (send, save, card, orb, hooks) {
    var M = window.PillModel, now = hooks && hooks.now || Date.now;
    var $ = function (id) { return document.getElementById(id); };
    var body = document.body, theme = $("pillTheme");
    var lang = $("orbLanguage"), voice = $("orbVoice"), mute = $("orbMute"), end = $("orbEnd");
    var primary = $("orbPrimary"), gear = $("orbSettingsToggle"), strip = $("orbStrip");
    var menu = $("orbMenu"), settings = $("orbSettings"), keys = $("orbKeyboardHelp"), tray = $("orbTray");
    var panel = "", active = false, opened = false, hover = false, intro = false, pinned = false;
    var introTimer, closeTimer, lastFrame = "", mutePending = null, vm, view, voices, snapshot, ui;
    var watchingMenu = false, rendered = { language: null, voice: null, pid: null }, keyboardAsked = false;
    var guard = M.createGuard();
    var scheme = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
    function syncTheme() { if (theme && scheme) theme.setAttribute("color", scheme.matches ? "dark" : "light"); }
    syncTheme();
    if (scheme && scheme.addEventListener) scheme.addEventListener("change", syncTheme);

    // Dictation's look A in the Orb (Robert, 2026-12-03): a bubble beside the Orb, its own
    // window shape, while app.js shows the words in the pill (model.js dictationView). It
    // outranks the strip and the panels for as long as it shows; they come back after.
    function dictating() { return !!(vm && vm.dictation && vm.dictation.place === "pill"); }
    function surfaceFor(visible) {
      if (dictating()) return "dictation";
      if (!visible) return "compact";
      return panel === "settings" ? "settings" : panel ? "menu" : "strip";   // the keyboard help is menu-sized
    }
    function layout(surface) {
      var side = ui && ui.side === "left" ? "left" : "right";
      var mode = ui && ui.orbDocked === false ? "orb-floating" : "orb-docked";
      var key = mode + ":" + side + ":" + surface;
      body.dataset.orbSide = side;
      body.dataset.orbSurface = surface;
      if (key === lastFrame) return;
      lastFrame = key;
      send({ window: { mode: mode, side: side, surface: surface } });
    }
    function watchMenu(open) {
      if (watchingMenu === open) return;
      watchingMenu = open;
      send({ window: { orbMenuOpen: open } });
    }
    function showRegion() {
      if (!active) return;
      var keyFocus = card.dataset.keyboard === "true" || !!card.querySelector(":focus-visible");
      var attention = !!(view && view.attention);
      var visible = !!(intro || hover || panel || pinned || attention || keyFocus || card.hasAttribute("data-dragging"));
      var was = body.dataset.orbReveal === "true";
      var first = !lastFrame;
      body.dataset.orbReveal = String(visible);
      orb.setAttribute("aria-expanded", String(visible));
      gear.setAttribute("aria-expanded", String(panel === "menu"));
      strip.inert = !visible;
      menu.hidden = panel !== "menu";
      settings.hidden = panel !== "settings";
      keys.hidden = panel !== "keyboard";
      if (visible || first || dictating()) {
        clearTimeout(closeTimer);
        layout(surfaceFor(visible));
      } else if (body.dataset.orbSurface === "dictation") {
        layout("compact");                  // the words have gone: straight back to the Orb
      } else if (was) {
        clearTimeout(closeTimer);
        closeTimer = setTimeout(function () {
          if (active && body.dataset.orbReveal === "false" && !dictating()) layout("compact");
        }, EXIT_MS);
      }
      watchMenu(opened && panel === "menu");
    }
    function finishIntro() { clearTimeout(introTimer); intro = false; }
    function beginIntro() {
      finishIntro();
      intro = true;
      introTimer = setTimeout(function () { intro = false; showRegion(); }, INTRO_MS);
    }
    function backToOrb() {
      panel = "";
      if (card.dataset.keyboard === "true") gear.focus();
      showRegion();
    }
    function closeKeyboardHelp() {
      if (panel === "keyboard") panel = "";
      showRegion();
    }
    function releaseKeyboard() {
      delete card.dataset.keyboard;
      if (card.contains(document.activeElement)) document.activeElement.blur();
      closeKeyboardHelp();
      send({ window: { keyboard: false } });
    }
    function setText(el, value) { if (el.textContent !== value) el.textContent = value; }
    // The classic button object on a Spectrum button; the guard learns its meaning now.
    function spot(el, which, b) {
      guard.seen(which, b.visible ? b.kind : null, now());
      el.hidden = !b.visible;
      el.disabled = !b.enabled;
      el.dataset.kind = b.kind || "";
      setText(el, b.text || "");
      el.setAttribute("aria-label", b.hint || b.text || "");
      el.title = b.title || b.hint || b.text || "";
      if (b.toggle) el.toggleAttribute("selected", !!b.pressed); else el.removeAttribute("selected");
    }
    function picker(el, items, value, key) {
      var sig = items.map(function (i) { return i.id + "\u0001" + i.label; }).join("\u0000");
      if (el.dataset.values !== sig) {
        el.dataset.values = sig;
        el.replaceChildren.apply(el, items.map(function (i) {
          var item = document.createElement("sp-menu-item");
          item.setAttribute("value", i.id);
          item.textContent = i.label;
          return item;
        }));
      }
      rendered[key] = value || "";
      if (!el.open && el.value !== rendered[key]) el.value = rendered[key];
    }
    function rows(el, list, make) {
      el.replaceChildren.apply(el, list.map(make));
    }
    function queueRow(r) {
      var d = document.createElement("div"), a = document.createElement("span"), b = document.createElement("span");
      d.className = "q"; a.textContent = r.name; b.textContent = r.text; b.className = "m";
      d.append(a, b);
      return d;
    }
    function keysRow(k) {
      var d = document.createElement("div");
      k.keys.forEach(function (name, i) {
        if (i) d.appendChild(document.createTextNode(" "));
        var e = document.createElement("kbd"); e.textContent = name; d.appendChild(e);
      });
      d.appendChild(document.createTextNode(" " + k.text));
      return d;
    }
    function appearanceButtons(a) {
      [["orb", $("orbAppearanceOrb")], ["classic", $("orbAppearanceClassic")]].forEach(function (p) {
        p[1].setAttribute("aria-checked", String(a.value === p[0]));
        p[1].toggleAttribute("selected", a.value === p[0]);
        p[1].disabled = a.locked;
      });
      setText($("orbAppearanceNote"), a.locked ? "Set by VOICEMODE_PILL_APPEARANCE" : "");
    }
    function update(model, data, state, isActive, isShown) {
      vm = model; snapshot = data; ui = state;
      if (!isActive) {
        if (active) {
          delete body.dataset.orbLayout;
          delete body.dataset.orbReveal;
          delete body.dataset.orbAbove;
          delete body.dataset.orbFloating;
          delete body.dataset.orbSurface;
          orb.removeAttribute("aria-expanded");
        }
        active = opened = pinned = hover = false; panel = ""; lastFrame = "";
        menu.hidden = settings.hidden = keys.hidden = true;
        watchMenu(false);
        finishIntro(); clearTimeout(closeTimer);
        return;
      }
      active = true;
      view = M.orbView(vm, data);
      voices = M.voiceMenu(vm, data);
      body.dataset.orbLayout = "";
      body.toggleAttribute("data-orb-floating", !!(ui && ui.orbDocked === false));
      if (isShown && !opened) beginIntro();
      if (!isShown && opened) { finishIntro(); pinned = hover = false; panel = ""; lastFrame = ""; }
      opened = isShown;
      var muted = !!(data && data.mic_muted);
      body.dataset.micMuted = String(muted);
      if (mutePending && (mutePending.on === muted || now() >= mutePending.until || !vm.connected)) mutePending = null;
      spot(primary, "primary", view.primary);
      spot(mute, "mute", view.mute);
      if (mutePending) mute.disabled = true;
      spot(end, "end", view.end);
      setText($("orbSession"), view.session || "Voice pill");
      setText($("orbState"), view.stateText);
      setText($("orbWaiting"), view.waitingText);
      body.toggleAttribute("data-orb-attention", view.attention);
      setText($("orbDock"), view.menu.dock.text);
      setText($("orbSettingsClose"), view.panels.close);
      setText($("orbKeyboardClose"), view.panels.close);
      setText(tray, view.menu.tray.text);
      tray.hidden = !view.menu.tray.visible;
      if (panel === "settings") {
        setText($("orbVoiceFor"), voices.session ? "Voice for " + voices.session : "");
        if (voices.pid !== rendered.pid && (lang.open || voice.open)) {
          // The floor moved under an open list (as classic, app.js): let go of it. Its pid
          // stays this render, so a pick landing late names the old chat and the backend drops it.
          lang.open = voice.open = false;
        } else {
          rendered.pid = voices.pid;   // the session this menu shows: its picks name it
        }
        picker(lang, vm.languages.map(function (l) { return { id: l, label: l }; }), voices.language, "language");
        picker(voice, voices.items, voices.current, "voice");
        lang.disabled = voice.disabled = !vm.pickersEnabled;
        var another = $("orbAnotherVoice");
        another.hidden = !voices.another.visible;
        another.disabled = !voices.another.enabled;
        $("orbPreview").disabled = $("preview").disabled;
        $("orbPreview").setAttribute("aria-busy", $("preview").getAttribute("aria-busy") || "false");
        $("orbPreview").title = $("preview").title;
        setText($("orbPreviewStatus"), $("previewStatus").textContent);
        $("orbBarge").checked = $("barge").getAttribute("aria-checked") === "true";
        $("orbBarge").disabled = !view.barge.enabled;
        $("orbBarge").hidden = !view.barge.visible;
        setText($("orbCount"), view.barge.visible ? view.barge.countText : "");
        $("orbBeeps").checked = view.beeps.on;
        $("orbBeeps").disabled = !vm.connected;
        appearanceButtons(M.appearanceOf(data, ui));
        rows($("orbQueue"), view.queue.concat(view.queueMore ? [{ name: view.queueMore, text: "" }] : []), queueRow);
        $("orbQueueTitle").hidden = !view.queue.length;
      }
      if (panel === "keyboard") rows($("orbKeys"), view.keys, keysRow);
      showRegion();
    }
    function point(el) {
      if (!active) return;
      var inside = !!(el && (el === orb || orb.contains(el) ||
        (body.dataset.orbReveal === "true" && card.contains(el))));
      if (hover && !inside) { finishIntro(); pinned = false; }
      if (hover !== inside) { hover = inside; showRegion(); }
    }
    function openedPanel(next) {
      panel = panel === next ? "" : next;
      update(vm, snapshot, ui, active, opened);
      if (panel === "settings" && card.dataset.keyboard === "true") $("orbSettingsClose").focus();
      if (panel === "menu" && card.dataset.keyboard === "true") $("orbOpenSettings").focus();
    }
    // A click lands on what the button showed when it was aimed at (v1.2.26), and a stop or
    // Done names the session it was aimed at (voice_pill.py drops it if the floor moved).
    function pressed(el, which) {
      var b = view && view[which];
      if (!active || el.disabled || !b || !b.visible || !b.enabled || !b.cmd) return null;
      if (!guard.allows(which, now())) return null;
      return b;
    }
    window.pillOrbAbove = function (above) { body.dataset.orbAbove = String(above); };
    window.pillOrbDismissMenu = function () {
      if (panel !== "menu") return;
      panel = "";
      hover = pinned = false;
      finishIntro();
      if (card.dataset.keyboard === "true") releaseKeyboard(); else showRegion();
    };
    document.addEventListener("click", function (e) {
      if (panel !== "menu" || !e.detail) return;
      var path = e.composedPath();
      if (path.includes(menu) || path.includes(gear)) return;
      // The first click around an open menu dismisses it, even over Voice off.
      e.preventDefault();
      e.stopImmediatePropagation();
      backToOrb();
    }, true);
    primary.addEventListener("click", function () {
      var b = pressed(primary, "primary");
      if (b) send(M.commandFor(b.cmd, snapshot));
    });
    mute.addEventListener("click", function () {
      var b = pressed(mute, "mute");
      if (!b || mutePending) return;
      mutePending = { on: b.on, until: now() + MUTE_PENDING_MS };
      mute.disabled = true;
      send({ cmd: "set_mic_muted", on: b.on });
    });
    end.addEventListener("click", function () {
      var b = pressed(end, "end");
      if (!b) return;
      send(M.commandFor(b.cmd, snapshot));
      finishIntro(); pinned = false; panel = "";
      showRegion();
    });
    gear.addEventListener("click", function () { openedPanel("menu"); });
    $("orbOpenSettings").addEventListener("click", function () { openedPanel("settings"); });
    $("orbSettingsClose").addEventListener("click", backToOrb);
    $("orbDock").addEventListener("click", function () {
      panel = ""; save({ orbDocked: ui && ui.orbDocked === false });
    });
    window.pillOrbDocked = function (side) {
      if (!active || !ui || ui.orbDocked !== false || (side !== "left" && side !== "right")) return;
      panel = "";
      save({ orbDocked: true, side: side });
    };
    tray.addEventListener("click", function () {
      if (!tray.hidden) { panel = ""; save({ minimized: true }); }
    });
    $("orbQuit").addEventListener("click", function () {
      panel = "";
      if (hooks && hooks.quit) hooks.quit(); else if (window.pillQuit) window.pillQuit();
    });
    // The help opens when the host confirms that the keyboard is here (keyboardFocused), not
    // at the click: Windows may refuse the foreground to a no-activate window (PR #8 review).
    $("orbKeyboard").addEventListener("click", function () {
      keyboardAsked = true;
      send({ window: { keyboard: true } });
    });
    $("orbKeyboardClose").addEventListener("click", releaseKeyboard);
    // Preview goes through classic's button, which hears classic's list: give it the Orb's
    // voice first, so Preview right after a pick here hears that voice (Talos #2219 r2).
    $("orbPreview").addEventListener("click", function () {
      if (voice.value) $("voice").value = voice.value;
      $("preview").click();
    });
    $("orbBarge").addEventListener("change", function () { $("barge").click(); });
    $("orbBeeps").addEventListener("change", function () { $("beeps").click(); });
    $("orbAnotherVoice").addEventListener("click", function () {
      if (voices && voices.another.enabled && panel === "settings") send(M.aimedAt({ cmd: voices.another.cmd }, rendered.pid));
    });
    function chooseAppearance(value) {
      var a = M.appearanceOf(snapshot, ui);
      if (a.locked || a.value === value) return;
      panel = "";
      save({ appearance: value });
    }
    $("orbAppearanceOrb").addEventListener("click", function () { chooseAppearance("orb"); });
    $("orbAppearanceClassic").addEventListener("click", function () { chooseAppearance("classic"); });
    // Only a person's choice is sent (#1901: no late voice push by the page). A change with the
    // value this page itself rendered, or with the panel closed, is not one.
    lang.addEventListener("change", function () {
      if (panel !== "settings" || lang.value === rendered.language) return;
      rendered.language = lang.value;
      $("language").value = lang.value;   // classic shows it too
      // As classic's handler (app.js), but aimed at the chat this menu showed (rendered.pid), as
      // the voice picks are: classic's floorPid has already moved to a new floor, so a late pick
      // went out for the new chat and the backend applied it there (Talos on FELIX #2219).
      var current = snapshot && snapshot.voice;
      var next = M.voiceForLanguage(snapshot && snapshot.voices_by_language, lang.value, current);
      if (next && next !== current) send(M.aimedAt({ cmd: "set_voice", voice: next }, rendered.pid));
      send(M.aimedAt({ cmd: "set_language", language: lang.value }, rendered.pid));
    });
    voice.addEventListener("change", function () {
      if (panel !== "settings" || voice.value === rendered.voice) return;
      rendered.voice = voice.value;
      $("voice").value = voice.value;   // classic shows it too, and its Preview hears it
      send(M.aimedAt({ cmd: "set_voice", voice: voice.value }, rendered.pid));
    });
    card.addEventListener("keydown", function (e) {
      if (!active || e.key !== "Escape" || !panel || voice.open || lang.open) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      if (panel === "keyboard") releaseKeyboard(); else backToOrb();
    });
    return {
      update: update, point: point, reveal: showRegion, closeKeyboardHelp: closeKeyboardHelp,
      orbClick: function () {
        if (!active) return false;
        if (panel === "keyboard") releaseKeyboard();
        else if (panel) backToOrb();
        else if (vm.phase === "speaking" && snapshot.playback_id) {
          send({ cmd: "interrupt_playback", playback_id: snapshot.playback_id });
        } else { pinned = !pinned; showRegion(); }
        return true;
      },
      keyboardFocused: function () {
        if (!active || !keyboardAsked) return;
        keyboardAsked = false;
        panel = "";
        openedPanel("keyboard");
      },
      keyboardRefused: function () { keyboardAsked = false; },
      get active() { return active; },
      get panel() { return panel; },
    };
  };
})();

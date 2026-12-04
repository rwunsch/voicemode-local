/* Spectrum surface for the orb. Audio and session state still belong to app.js/the backend. */
(function () {
  var INTRO_MS = 4800, EXIT_MS = 185;
  window.setupOrbPill = function (send, save, card, orb, quit) {
    var $ = function (id) { return document.getElementById(id); };
    var body = document.body, theme = $("pillTheme");
    var lang = $("orbLanguage"), voice = $("orbVoice"), mute = $("orbMute"), end = $("orbEnd");
    var menu = $("orbMenu"), settings = $("orbSettings"), strip = $("orbStrip"), keys = $("orbKeyboardHelp");
    var tray = $("orbTray"), pause = $("orbPause"), gear = $("orbSettingsToggle");
    var context = $("orbContext"), chatsPanel = $("orbChats"), chatToggle = $("orbChatToggle");
    var chatChoices = $("orbChatChoices"), chatEmpty = $("orbChatEmpty");
    var handoffRow = $("orbHandoff"), cancelChat = $("orbCancelChat");
    var sendNow = $("orbSend"), sentRecording, returnFocus;
    var panel = "", active = false, opened = false, hover = false, intro = false, pinned = false;
    var introTimer, closeTimer, lastFrame = "", mutePending, muted, vm, snapshot, ui, watchingMenu = false;
    var appearance = matchMedia("(prefers-color-scheme: dark)");
    function syncTheme() { theme.setAttribute("color", appearance.matches ? "dark" : "light"); }
    syncTheme();
    appearance.addEventListener("change", syncTheme);

    function layout(surface) {
      var side = ui && ui.side === "left" ? "left" : "right";
      var mode = ui && ui.orbDocked === false ? "orb-floating" : "orb-docked";
      var key = mode + ":" + side + ":" + surface;
      body.dataset.orbSide = side;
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
      var visible = !!(intro || hover || panel || pinned || keyFocus || card.hasAttribute("data-dragging"));
      var was = body.dataset.orbReveal === "true";
      var first = !lastFrame;
      body.dataset.orbReveal = String(visible);
      orb.setAttribute("aria-expanded", String(visible));
      gear.setAttribute("aria-expanded", String(panel === "menu"));
      chatToggle.setAttribute("aria-expanded", String(panel === "chats"));
      strip.inert = context.inert = !visible;
      menu.hidden = panel !== "menu";
      settings.hidden = panel !== "settings";
      keys.hidden = panel !== "keyboard";
      chatsPanel.hidden = panel !== "chats";
      if (visible || first) {
        clearTimeout(closeTimer);
        var surface = panel === "keyboard" ? "menu" : panel === "chats" && !chatEmpty.hidden ? "chats-empty"
          : panel || (handoffRow.hidden ? "strip" : "strip-pending");
        layout(visible ? surface : "compact");
      } else if (was) {
        clearTimeout(closeTimer);
        closeTimer = setTimeout(function () {
          if (active && body.dataset.orbReveal === "false") layout("compact");
        }, EXIT_MS);
      }
      watchMenu(opened && (panel === "menu" || panel === "chats"));
    }
    function finishIntro() { clearTimeout(introTimer); intro = false; }
    function beginIntro() {
      finishIntro();
      intro = true;
      introTimer = setTimeout(function () { intro = false; showRegion(); }, INTRO_MS);
    }
    function backToOrb() {
      panel = "";
      if (card.dataset.keyboard === "true") (returnFocus && !returnFocus.hidden ? returnFocus : orb).focus();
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
    function updateContext(model, data) {
      var chats = data.chats || {}, rows = model.connected && Array.isArray(chats.choices) ? chats.choices : [];
      var current = rows.find(function (row) { return row.id === chats.current; });
      var label = current ? current.label : model.connected && data.floor && data.floor.label || "";
      chatToggle.setAttribute("aria-label", label ? "Chat wechseln, aktiv: " + label : "Voice-Chats");
      chatToggle.title = label ? "Chat wechseln: " + label : "Voice-Chats";
      setText($("orbChatCaption"), label ? "Chat" : "Voice-Chats");
      setText($("orbChatName"), label);
      $("orbChatName").hidden = !label;
      chatEmpty.hidden = rows.length > 0;
      setText(chatEmpty, !model.connected ? "Keine Verbindung zum Sprachdienst."
        : !data.chats ? "Chatwechsel erfordert eine aktuelle VoiceMode-Pill."
        : label ? "Dieser Voice-Chat unterstützt noch keinen Wechsel."
        : "Keine Voice-Chats verbunden. Starte eine Sprachsession in einem Chat, damit er hier erscheint.");
      var handoff = model.connected && data.chat_handoff;
      var pending = handoff && handoff.state === "pending", switching = handoff && handoff.state === "switching";
      handoffRow.hidden = !handoff;
      body.toggleAttribute("data-orb-handoff", !!handoff);
      cancelChat.hidden = !pending;
      if (handoff) {
        var prefix = pending ? "Danach: " : switching ? "Wechsel zu " : handoff.state === "no_answer" ? "Keine Antwort von " : "Nicht verfügbar: ";
        setText($("orbHandoffText"), prefix + handoff.label);
        $("orbHandoffText").title = prefix + handoff.label;
      }
      var recording = model.connected && model.phase === "listening" && !data.mic_muted &&
        data.still_listening === true && data.send_recording;
      var recordingKey = recording && recording.pid + ":" + recording.started;
      if (sentRecording !== recordingKey) sentRecording = null;
      sendNow.hidden = !recording;
      sendNow.disabled = !recording || !!sentRecording || !!mutePending;
      setText(sendNow, sentRecording ? "Wird gesendet …" : "Jetzt senden");
      var statusNode = $("orbStatus"), processing = model.phase === "working" && data.turn_in_progress;
      var listening = model.phase === "listening";
      var status = listening ? (data.still_listening ? "Hört noch zu" : "Hört zu")
        : processing ? "Verarbeitet …" : model.stateText || model.label;
      setText(statusNode, status);
      statusNode.title = status;
      statusNode.lang = listening || processing ? "de" : "en";
      if (panel !== "chats") return;
      var focus = Array.from(chatChoices.children).find(function (el) { return el.matches(":focus-within"); });
      var key = JSON.stringify([rows, chats.active, handoff && handoff.id, pending, switching]);
      if (chatChoices.dataset.rows === key) return;
      chatChoices.dataset.rows = key;
      chatChoices.replaceChildren.apply(chatChoices, rows.map(function (row) {
        var button = document.createElement("sp-action-button"), content = document.createElement("span"), name = document.createElement("span");
        var detail = document.createElement("span"), activeChat = row.id === chats.active;
        var duplicate = rows.some(function (other) { return other.id !== row.id && other.label === row.label; });
        var status = activeChat ? "Aktiv" : (pending || switching) && handoff.id === row.id ? "Als Nächstes"
          : row.waiting ? "Wartet" : "";
        button.className = "orb-chat-choice";
        button.setAttribute("size", "s");
        button.setAttribute("quiet", "");
        button.dataset.chat = row.id;
        button.disabled = !!switching && !activeChat;
        if (activeChat) button.setAttribute("aria-current", "true");
        button.toggleAttribute("data-next", (pending || switching) && handoff.id === row.id);
        name.className = "orb-chat-label";
        name.textContent = duplicate ? row.label + " · " + row.id.slice(0, 8) : row.label;
        detail.className = "orb-chat-detail";
        detail.textContent = status;
        button.title = name.textContent;
        content.className = "orb-chat-content";
        content.append(name, detail);
        button.append(content);
        if (focus && focus.dataset.chat === row.id && !button.disabled) requestAnimationFrame(function () { button.focus(); });
        return button;
      }));
    }
    function picker(el, values, value) {
      var key = values.join("\u0000");
      if (el.dataset.values !== key) {
        el.dataset.values = key;
        el.replaceChildren.apply(el, values.map(function (name) {
          var item = document.createElement("sp-menu-item");
          item.setAttribute("value", name);
          item.textContent = name;
          return item;
        }));
      }
      if (!el.open && el.value !== (value || "")) el.value = value || "";
    }
    function update(model, data, state, isActive, isShown) {
      vm = model; snapshot = data; ui = state;
      if (!isActive) {
        if (active) {
          delete body.dataset.orbLayout;
          delete body.dataset.orbReveal;
          delete body.dataset.orbAbove;
          delete body.dataset.orbFloating;
          delete body.dataset.orbHandoff;
          orb.removeAttribute("aria-expanded");
        }
        active = opened = pinned = hover = false; panel = ""; lastFrame = "";
        menu.hidden = settings.hidden = keys.hidden = chatsPanel.hidden = true;
        watchMenu(false);
        finishIntro(); clearTimeout(closeTimer);
        return;
      }
      active = true;
      body.dataset.orbLayout = "";
      body.toggleAttribute("data-orb-floating", !!(ui && ui.orbDocked === false));
      if (isShown && !opened) beginIntro();
      if (!isShown && opened) { finishIntro(); pinned = hover = false; panel = ""; lastFrame = ""; }
      opened = isShown;
      muted = !!(data && data.mic_muted);
      body.dataset.micMuted = String(muted);
      if (mutePending && (mutePending.on === muted || Date.now() >= mutePending.until || !vm.connected)) mutePending = null;
      setText(mute, muted ? "Unmute" : "Mute");
      mute.setAttribute("aria-label", muted ? "Unmute microphone" : "Mute microphone");
      mute.toggleAttribute("selected", muted);
      mute.disabled = !vm.connected || typeof data.mic_muted !== "boolean" || !!mutePending;
      var actions = vm.orbControls;
      var wake = actions.end.kind === "wake", paused = actions.pause.pressed;
      setText(end, wake ? "Start voice" : "Voice off");
      end.variant = wake ? "accent" : "negative";
      end.disabled = !actions.end.enabled;
      end.hidden = !wake && (vm.phase === "idle" || vm.phase === "stopped");
      setText(pause, paused ? "Resume" : "Pause");
      pause.setAttribute("aria-label", paused ? "Resume voice" : "Pause voice");
      pause.toggleAttribute("selected", paused);
      pause.disabled = !actions.pause.enabled;
      pause.hidden = vm.phase !== "speaking" && vm.phase !== "holding" && vm.phase !== "paused";
      setText($("orbDock"), ui && ui.orbDocked === false ? "Redock" : "Undock");
      tray.hidden = data.platform === "mac";
      if (panel === "settings") {
        picker(lang, vm.languages, vm.language);
        picker(voice, vm.voices, vm.voice);
        lang.disabled = voice.disabled = !vm.pickersEnabled;
        $("orbPreview").disabled = $("preview").disabled;
        $("orbPreview").setAttribute("aria-busy", $("preview").getAttribute("aria-busy") || "false");
        $("orbPreview").title = $("preview").title;
        setText($("orbPreviewStatus"), $("previewStatus").textContent);
        $("orbBarge").checked = $("barge").getAttribute("aria-checked") === "true";
        $("orbBarge").disabled = !vm.barge.enabled;
        $("orbBarge").hidden = !vm.barge.visible;
        $("orbBargeCount").hidden = !vm.barge.visible;
        setText($("orbBargeCount"), vm.barge.countText);
        $("orbBeeps").checked = vm.beeps.on;
        $("orbBeeps").disabled = !vm.connected;
      }
      if (panel === "keyboard") {
        var shortcuts = $("orbPttKeys"), source = $("keys");
        shortcuts.hidden = !source.childElementCount;
        if (shortcuts.textContent !== source.textContent) {
          shortcuts.replaceChildren.apply(shortcuts, Array.from(source.children, function (key) { return key.cloneNode(true); }));
        }
      }
      updateContext(vm, data);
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
      if (panel === "settings" && card.dataset.keyboard === "true") $("orbSettingsDone").focus();
      if (panel === "menu" && card.dataset.keyboard === "true") $("orbOpenSettings").focus();
      if (panel === "chats" && card.dataset.keyboard === "true") {
        var first = chatChoices.querySelector("sp-action-button:not([disabled]):not([aria-current])") || chatChoices.firstElementChild;
        (first || chatsPanel).focus();
      }
    }
    window.pillOrbAbove = function (above) { body.dataset.orbAbove = String(above); };
    window.pillOrbDismissMenu = function () {
      if (panel !== "menu" && panel !== "chats") return;
      panel = "";
      hover = pinned = false;
      finishIntro();
      if (card.dataset.keyboard === "true") releaseKeyboard(); else showRegion();
    };
    document.addEventListener("click", function (e) {
      if ((panel !== "menu" && panel !== "chats") || !e.detail) return;
      var path = e.composedPath();
      if (path.includes(panel === "menu" ? menu : chatsPanel) || path.includes(gear) || path.includes(chatToggle)) return;
      // Dismissing a popover must not also activate an underlying control.
      e.preventDefault();
      e.stopImmediatePropagation();
      backToOrb();
    }, true);
    mute.addEventListener("click", function () {
      if (mute.disabled) return;
      mutePending = { on: !muted, until: Date.now() + 2200 };
      mute.disabled = true;
      send({ cmd: "set_mic_muted", on: mutePending.on });
    });
    end.addEventListener("click", function () {
      if (end.disabled) return;
      var cmd = vm.orbControls.end.cmd;
      if (cmd === "wake") send({ cmd: cmd });
      else if (cmd === "end_voice" && snapshot.floor) send({ cmd: cmd, pid: snapshot.floor.pid });
      finishIntro(); pinned = false; panel = "";
      showRegion();
    });
    gear.addEventListener("click", function () { returnFocus = gear; openedPanel("menu"); });
    $("orbQuit").addEventListener("click", quit);
    chatToggle.addEventListener("click", function () { returnFocus = chatToggle; openedPanel("chats"); });
    chatChoices.addEventListener("click", function (event) {
      var target = event.composedPath().find(function (el) { return el.dataset && el.dataset.chat; });
      if (!target || target.disabled || target.hasAttribute("aria-current")) return;
      send({ cmd: "select_chat", id: target.dataset.chat });
      backToOrb();
    });
    cancelChat.addEventListener("click", function () {
      if (snapshot.chat_handoff && snapshot.chat_handoff.state === "pending") {
        send({ cmd: "cancel_chat", id: snapshot.chat_handoff.id });
        if (card.dataset.keyboard === "true") (chatToggle.hidden ? orb : chatToggle).focus();
      }
    });
    sendNow.addEventListener("click", function () {
      var recording = snapshot.send_recording;
      if (sendNow.disabled || sendNow.hidden || !recording) return;
      sentRecording = recording.pid + ":" + recording.started;
      send({ cmd: "send_recording", pid: recording.pid, started: recording.started });
      if (card.dataset.keyboard === "true") (chatToggle.hidden ? orb : chatToggle).focus();
      updateContext(vm, snapshot);
    });
    $("orbOpenSettings").addEventListener("click", function () { openedPanel("settings"); });
    $("orbSettingsDone").addEventListener("click", function () { openedPanel("menu"); });
    pause.addEventListener("click", function () { if (!pause.disabled) send({ cmd: vm.orbControls.pause.cmd }); });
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
    $("orbKeyboard").addEventListener("click", function () {
      openedPanel("keyboard");
      send({ window: { keyboard: true } });
    });
    $("orbKeyboardDone").addEventListener("click", function () { openedPanel("menu"); });
    $("orbPreview").addEventListener("click", function () { $("preview").click(); });
    $("orbBarge").addEventListener("change", function () { $("barge").click(); });
    $("orbBeeps").addEventListener("change", function () { $("beeps").click(); });
    [[lang, $("language")], [voice, $("voice")]].forEach(function (pair) {
      pair[0].addEventListener("change", function () {
        pair[1].value = pair[0].value;
        pair[1].onchange();
      });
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
      get active() { return active; },
    };
  };
})();

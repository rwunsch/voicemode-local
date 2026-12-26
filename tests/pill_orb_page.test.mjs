// The Orb page's routing (ui/pill/orb-pill.js) against a small fake DOM: what a click sends,
// and what the page must never send by itself. PR #8 review: "a jsdom-level test of
// setupOrbPill with a fake send would catch FELIX regressions after vendoring". No browser
// or npm package is needed: only the DOM calls orb-pill.js makes are faked here.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { page } from "./pill_orb_dom.mjs";

const UI = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "ui", "pill");

const snap = (o = {}) => ({
  visible: true, phase: "speaking", floor: { pid: 7, label: "alpha" },
  sessions: [{ pid: 7, label: "alpha", state: "talking" }], voice: "af_sky", language: "English",
  barge: { enabled: true, available: true, count: 1 }, platform: "windows", ui: {}, mic_muted: false,
  orb: true, appearance: { value: "orb", locked: false }, playback_id: "11", ...o,
});

test("Done and Voice off carry the floor pid; the guard drops a click on a just-changed button", () => {
  let t = 0;
  const p = page({ now: () => t });
  p.show(snap({ phase: "speaking" }), {}, t);
  t = 1000;
  p.show(snap({ phase: "listening" }), {}, t);           // Pause became Done
  t = 1200; p.$("orbPrimary").click();
  assert.deepEqual(p.commands(), []);                      // aimed at Pause, landed on Done: dropped
  t = 1600; p.$("orbPrimary").click();
  assert.deepEqual(p.commands(), [{ cmd: "done", pid: 7 }]);
  p.$("orbEnd").click();
  assert.deepEqual(p.commands().at(-1), { cmd: "stop", pid: 7 });
  assert.equal(p.$("orbPrimary").textContent, "Done");
  assert.equal(p.$("orbEnd").textContent, "Voice off");
});

test("Mute: one message per click, the switch waits for the backend, Unmute after", () => {
  let t = 0;
  const p = page({ now: () => t });
  p.show(snap({ phase: "listening" }));
  t = 600; p.$("orbMute").click(); p.$("orbMute").click();
  assert.deepEqual(p.commands(), [{ cmd: "set_mic_muted", on: true }]);
  t = 700; p.show(snap({ phase: "mic-muted", mic_muted: true }), {}, t);
  assert.equal(p.$("orbMute").textContent, "Unmute mic");
  p.$("orbMute").click();                                   // meaning changed 0 ms ago: dropped
  t = 1300; p.$("orbMute").click();
  assert.deepEqual(p.commands().at(-1), { cmd: "set_mic_muted", on: false });
});

test("no late voice push by the page (#1901): rendering never sends voice or language", () => {
  const p = page();
  p.show(snap());
  p.$("orbSettingsToggle").click(); p.$("orbOpenSettings").click();
  for (const voice of ["af_sky", "af_bella", "am_adam"]) {
    p.show(snap({ voice, floor: { pid: 7, label: "alpha", voice } }));
    p.$("orbVoice").dispatch("change");                     // a change event with the rendered value
    p.$("orbLanguage").dispatch("change");
  }
  assert.deepEqual(p.commands(), []);
  p.$("orbVoice").value = "bm_george"; p.$("orbVoice").dispatch("change");   // a person's pick
  assert.deepEqual(p.commands(), [{ cmd: "set_voice", voice: "bm_george", pid: 7 }]);   // the menu's session
  p.$("orbSettingsClose").click();
  p.$("orbVoice").value = "af_nova"; p.$("orbVoice").dispatch("change");      // panel closed: not a person
  assert.equal(p.commands().length, 1);
});

test("per-chat: the voice menu names taken voices and Another voice sends random_voice", () => {
  const p = page();
  const s = snap({ floor: { pid: 7, label: "alpha", voice: "af_bella" }, voice_per_chat: true,
    sessions: [{ pid: 7, label: "alpha", state: "talking" }, { pid: 8, label: "beta", state: "waiting", position: 1 }],
    voice_choices: [{ id: "af_bella", in_use_by: 7 }, { id: "af_sky", in_use_by: 8 }, { id: "am_adam", in_use_by: null }] });
  p.show(s);
  p.$("orbSettingsToggle").click(); p.$("orbOpenSettings").click();
  p.show(s);
  const labels = p.$("orbVoice").children.map((c) => c.textContent);
  assert.deepEqual(labels, ["af_bella", "af_sky (beta)", "am_adam"]);
  assert.equal(p.$("orbVoice").value, "af_bella");
  assert.equal(p.$("orbVoiceFor").textContent, "Voice for alpha");
  assert.equal(p.$("orbAnotherVoice").hidden, false);
  p.$("orbAnotherVoice").click();
  assert.deepEqual(p.commands(), [{ cmd: "random_voice", pid: 7 }]);
  // an older backend: no Another voice
  p.show(snap());
  assert.equal(p.$("orbAnotherVoice").hidden, true);
});

test("Appearance in the Orb's settings: Classic is saved with the UI state; a pinned one is locked", () => {
  const p = page();
  p.show(snap());
  p.$("orbSettingsToggle").click(); p.$("orbOpenSettings").click();
  p.show(snap());
  assert.equal(p.$("orbAppearanceOrb").getAttribute("aria-checked"), "true");
  p.$("orbAppearanceClassic").click();
  assert.deepEqual(p.saved, [{ appearance: "classic" }]);
  const pinned = snap({ appearance: { value: "orb", locked: true } });
  p.$("orbSettingsToggle").click(); p.$("orbOpenSettings").click();
  p.show(pinned);
  assert.equal(p.$("orbAppearanceClassic").disabled, true);
  assert.equal(p.$("orbAppearanceNote").textContent, "Set by VOICEMODE_PILL_APPEARANCE");
  p.$("orbAppearanceClassic").click();
  assert.equal(p.saved.length, 1);
});

test("still listening and not responding open the strip by themselves, with the words", () => {
  const p = page();
  p.show(snap({ phase: "listening" }));
  p.timers.forEach((x) => x.fn());                          // the intro ends
  p.show(snap({ phase: "listening" }));
  assert.equal(p.doc.body.dataset.orbReveal, "false");
  p.show(snap({ phase: "listening", still_listening: true }));
  assert.equal(p.doc.body.dataset.orbReveal, "true");
  assert.match(p.$("orbState").textContent, /^Still listening/);
  p.show(snap({ phase: "not_responding" }));
  assert.equal(p.doc.body.dataset.orbReveal, "true");
  assert.match(p.$("orbState").textContent, /not responding/);
});

test("the gear menu: Quit pill, Dock words, tray only off the Mac; panels close with Close", () => {
  const p = page();
  p.show(snap({ ui: { orbDocked: false } }), { orbDocked: false });
  assert.equal(p.$("orbDock").textContent, "Dock");
  assert.equal(p.$("orbTray").textContent, "Minimize to system tray");
  assert.equal(p.$("orbTray").hidden, false);
  p.$("orbQuit").click();
  assert.equal(p.quits.length, 1);
  p.show(snap({ platform: "mac" }));
  assert.equal(p.$("orbTray").hidden, true);
  p.$("orbSettingsToggle").click(); p.$("orbKeyboard").click();
  p.orbPill.keyboardFocused();                              // the host confirmed focus
  p.show(snap({ platform: "mac" }));
  const keys = p.$("orbKeys").children.map((d) => d.children.map((c) => c.textContent).join(""));
  assert.match(keys[0], /^Control Option Space tap: voice off, hold: talk$/);   // the push-to-talk hint
  const html = fs.readFileSync(path.join(UI, "index.html"), "utf8");
  for (const id of ["orbSettingsClose", "orbKeyboardClose"]) {
    assert.match(html, new RegExp(`id="${id}">Close<`));
  }
  assert.doesNotMatch(html, /id="orb[A-Za-z]*"[^>]*>(Done|End voice|Start voice|Feedback sounds|Pause mic)</);
});

test("every element orb-pill.js looks up exists in index.html", () => {
  const js = fs.readFileSync(path.join(UI, "orb-pill.js"), "utf8");
  const html = fs.readFileSync(path.join(UI, "index.html"), "utf8");
  const ids = [...js.matchAll(/\$\("([A-Za-z]+)"\)/g)].map((m) => m[1]);
  assert.ok(ids.length > 20);
  for (const id of new Set(ids)) assert.match(html, new RegExp(`id="${id}"`), id);
});

test("Keyboard controls: the help opens only once the host confirms focus (PR #8 review)", () => {
  const p = page();
  p.show(snap());
  p.$("orbSettingsToggle").click(); p.$("orbKeyboard").click();
  assert.deepEqual(p.sent.at(-1), { window: { keyboard: true } });
  assert.notEqual(p.orbPill.panel, "keyboard");             // asked, not yet focused
  p.orbPill.keyboardRefused();                              // Windows refused the foreground
  p.orbPill.keyboardFocused();                              // a late confirmation of nothing asked
  assert.notEqual(p.orbPill.panel, "keyboard");
  p.$("orbSettingsToggle").click(); p.$("orbKeyboard").click();
  p.orbPill.keyboardFocused();
  assert.equal(p.orbPill.panel, "keyboard");
  assert.equal(p.$("orbKeyboardHelp").hidden, false);
});

// With OS animations off (Windows "show animations", macOS reduce motion) the Orb holds
// still and stays usable (Robert's review, 2026-11-28). Checked in headless Chrome with
// reducedMotion "reduce" (2026-11-29, n=1); here the rules that do it.
test("animations off: the Orb holds still and its controls stay usable", () => {
  const css = fs.readFileSync(path.join(UI, "orb-pill.css"), "utf8");
  const pill = fs.readFileSync(path.join(UI, "pill.css"), "utf8");
  const reduced = (text) => text.slice(text.indexOf("@media (prefers-reduced-motion: reduce)"));
  const orbReduced = reduced(css), pillReduced = reduced(pill);
  assert.match(orbReduced, /\.orb-pigment:not\(\.orb-blue\)::after \{ display: none; \}/);   // the recorded motion frames
  assert.match(orbReduced, /\[data-orb-reveal\] :is\(#orbStrip, #orbStatus\) \{ transition: none; transform: none; \}/);
  assert.match(pillReduced, /\.orb-pigment, \.orb-stars \{ animation: none; \}/);
  // the level halo holds a steady ring instead of pulsing (v1.4.4; before, it was hidden)
  assert.match(pillReduced, /\[data-orb-motion=true\] \.orb-bubble \{ opacity: \.\d+; transform: scale\(1\.\d+\); \}/);
  // no rule there hides a control
  for (const m of (orbReduced + pillReduced).matchAll(/([^{}]+)\{([^}]*)\}/g)) {
    if (/#orb(Strip|Status|Primary|End|Mute)|sp-(action-)?button/.test(m[1])) {
      assert.doesNotMatch(m[2], /display: none|visibility: hidden|opacity: 0\b/, m[1]);
    }
  }
});

test("idle shows the artwork dimmed, never a grey disc", () => {
  const css = fs.readFileSync(path.join(UI, "orb-pill.css"), "utf8");
  assert.match(css, /body\[data-orb-layout\]:not\(\[data-tone=speaking\]\):not\(\[data-tone=listening\]\):not\(\[data-mic-muted=true\]\)\s*\.orb-pigment:not\(\.orb-blue\) \{ opacity: \.55; filter: saturate\(\.55\); \}/);
  assert.match(css, /\.orb-pigment:not\(\.orb-blue\) \{\s*background: url\(orb-felix\.png\)/);    // the still is the art
});

test("a voice pick names the session the menu showed, not a later floor", () => {
  const p = page();
  const s7 = snap({ floor: { pid: 7, label: "alpha", voice: "af_sky" } });
  p.show(s7);
  p.$("orbSettingsToggle").click(); p.$("orbOpenSettings").click();
  p.show(s7);
  p.$("orbVoice").value = "am_adam"; p.$("orbVoice").dispatch("change");
  assert.deepEqual(p.commands().at(-1), { cmd: "set_voice", voice: "am_adam", pid: 7 });
  const s8 = snap({ floor: { pid: 8, label: "beta", voice: "bf_emma" },
    sessions: [{ pid: 8, label: "beta", state: "talking" }] });
  p.show(s8);                                                // the menu now shows beta
  p.$("orbVoice").value = "af_nova"; p.$("orbVoice").dispatch("change");
  assert.deepEqual(p.commands().at(-1), { cmd: "set_voice", voice: "af_nova", pid: 8 });
});

test("a late language pick in the Orb names the session the menu showed, not a later floor", () => {
  // The Orb's language change goes through classic's handler; it must carry the Orb's own pid
  // (rendered.pid), not classic's floorPid, which render() has already moved (reviewer, 2026-11-29).
  const p = page();
  const s7 = snap({ floor: { pid: 7, label: "alpha", voice: "af_sky" } });
  p.show(s7);
  p.$("orbSettingsToggle").click(); p.$("orbOpenSettings").click();
  p.show(s7);
  p.$("orbLanguage").open = true;                             // the list is open for alpha
  const s8 = snap({ floor: { pid: 8, label: "beta", voice: "bf_emma" },
    sessions: [{ pid: 8, label: "beta", state: "talking" }] });
  p.show(s8);                                                 // the floor moves to beta meanwhile
  const before = p.commands().length;
  p.$("orbLanguage").value = "German"; p.$("orbLanguage").dispatch("change");   // the late pick
  const sent = p.commands().slice(before);
  // Named for alpha, so the backend drops it (_aimed_elsewhere); never sent for beta.
  assert.ok(sent.length > 0 && sent.every((c) => c.pid === 7), JSON.stringify(sent));
});

test("a language pick in the Orb switches to that language's voice first, both for the menu's chat", () => {
  const p = page();
  const s7 = snap({ floor: { pid: 7, label: "alpha", voice: "af_sky" },
    voices_by_language: { English: ["af_sky"], German: ["p_de_thorsten"] } });
  p.show(s7);
  p.$("orbSettingsToggle").click(); p.$("orbOpenSettings").click();
  p.show(s7);
  const before = p.commands().length;
  p.$("orbLanguage").value = "German"; p.$("orbLanguage").dispatch("change");
  assert.deepEqual(p.commands().slice(before), [
    { cmd: "set_voice", voice: "p_de_thorsten", pid: 7 }, { cmd: "set_language", language: "German", pid: 7 }]);
});

test("an open list lets go when the floor moves: a pick in it is never sent for the new chat", () => {
  // Classic does the same (app.js: a focused select is blurred when the floor pid changes).
  for (const which of ["orbVoice", "orbLanguage"]) {
    const p = page();
    const s7 = snap({ floor: { pid: 7, label: "alpha", voice: "af_sky" } });
    p.show(s7);
    p.$("orbSettingsToggle").click(); p.$("orbOpenSettings").click();
    p.show(s7);
    p.$(which).open = true;                                  // the list is open for alpha
    const s8 = snap({ floor: { pid: 8, label: "beta", voice: "bf_emma" },
      sessions: [{ pid: 8, label: "beta", state: "talking" }] });
    p.show(s8);                                              // the floor moves to beta meanwhile
    assert.equal(p.$("orbVoice").open, false);               // both lists closed
    assert.equal(p.$("orbLanguage").open, false);
    p.$("orbVoice").value = "af_nova"; p.$("orbVoice").dispatch("change");   // a pick landing late
    for (const c of p.commands()) assert.notEqual(c.pid, 8, JSON.stringify(c));
    p.show(s8);                                              // closed: the menu is beta's now
    p.$("orbVoice").value = "am_adam"; p.$("orbVoice").dispatch("change");
    assert.deepEqual(p.commands().at(-1), { cmd: "set_voice", voice: "am_adam", pid: 8 });
  }
});

// Dictation (Task 6), the Orb's look A: a bubble beside the Orb, as its own window shape.
test("dictation: the Orb asks for its bubble shape while the words show there, and lets it go after", () => {
  const p = page();
  const s = snap({ phase: "working", dictation: { state: "listening", text: "hi", message: "" } });
  const vm = (dv) => Object.assign(p.M.viewModel(s, 0, 0), { dictation: dv });
  const surfaces = () => p.sent.filter((m) => m.window && m.window.surface).map((m) => m.window.surface);
  p.orbPill.update(vm({ place: "pill", title: "Listening", text: "hi", note: "" }), s, {}, true, true);
  assert.equal(surfaces().at(-1), "dictation");
  assert.equal(p.doc.body.dataset.orbSurface, "dictation");
  // The box is elsewhere: the Orb keeps its own shapes.
  p.orbPill.update(vm({ place: "box", title: "Listening", text: "hi", note: "" }), s, {}, true, true);
  assert.notEqual(surfaces().at(-1), "dictation");
  p.orbPill.update(vm({ place: "pill", title: "Writing", text: "hi", note: "" }), s, {}, true, true);
  assert.equal(surfaces().at(-1), "dictation");
  p.orbPill.update(vm({ place: null, title: "", text: "", note: "" }), s, {}, true, true);
  assert.notEqual(surfaces().at(-1), "dictation");
  // Nothing about the dictation is saved with the UI state.
  assert.deepEqual(p.saved, []);
});

test("Preview right after picking another Orb voice previews the new voice (Talos #2219 r2)", () => {
  const p = page();
  const s7 = snap({ floor: { pid: 7, label: "alpha", voice: "af_sky" } });
  p.show(s7);
  p.$("orbSettingsToggle").click(); p.$("orbOpenSettings").click();
  p.show(s7);
  p.$("orbVoice").value = "am_adam"; p.$("orbVoice").dispatch("change");
  p.$("orbPreview").click();                                  // before the backend's next snapshot
  assert.deepEqual(p.commands().at(-1), { cmd: "preview_voice", voice: "am_adam" });
});

// Mac report 2026-12-07 (n=1): "Classic looked highlighted while the Orb was active". Which
// button is marked (Spectrum's `selected`, the highlight, and aria-checked) for each look,
// whether the backend's value, the page's own choice, or a pinned one decides it.
test("Appearance marks exactly the look in force, in the Orb's settings", () => {
  const cases = [
    [{ value: "orb", locked: false }, {}, "orb"],
    [{ value: "classic", locked: false }, { appearance: "orb" }, "orb"],     // just chosen here, not yet echoed
    [{ value: "orb", locked: true }, { appearance: "classic" }, "orb"],    // pinned wins over the page
    [{ value: "classic", locked: true }, {}, "classic"],
    [{ value: "orb", locked: false }, { appearance: "classic" }, "classic"],
  ];
  for (const [appearance, ui, want] of cases) {
    const p = page();
    p.show(snap({ appearance, orb: appearance.value === "orb" }), ui);
    p.$("orbSettingsToggle").click(); p.$("orbOpenSettings").click();
    const orb = p.$("orbAppearanceOrb"), classic = p.$("orbAppearanceClassic");
    const what = JSON.stringify([appearance, ui]);
    assert.equal(orb.hasAttribute("selected"), want === "orb", what);
    assert.equal(classic.hasAttribute("selected"), want === "classic", what);
    assert.equal(orb.getAttribute("aria-checked"), String(want === "orb"), what);
    assert.equal(classic.getAttribute("aria-checked"), String(want === "classic"), what);
    // and again after another snapshot with the panel open
    p.show(snap({ appearance, orb: appearance.value === "orb" }), ui);
    assert.equal(orb.hasAttribute("selected"), want === "orb", what);
    assert.equal(classic.hasAttribute("selected"), want === "classic", what);
  }
});

// The static markup, before any render: the Orb's row marks Orb (the panel only exists in the
// Orb), classic's row marks Classic. Neither starts with `selected` on the wrong one.
test("Appearance markup starts on the right look in each panel", () => {
  const html = fs.readFileSync(path.join(UI, "index.html"), "utf8");
  const tag = (id) => html.match(new RegExp("<[^>]*id=\"" + id + "\"[^>]*>"))[0];
  assert.match(tag("orbAppearanceOrb"), /aria-checked="true"/);
  assert.match(tag("orbAppearanceClassic"), /aria-checked="false"/);
  assert.doesNotMatch(tag("orbAppearanceClassic"), /\sselected/);
  assert.match(tag("appearanceClassic"), /aria-checked="true"/);
  assert.match(tag("appearanceOrb"), /aria-checked="false"/);
});

// In the light theme Spectrum marks a selected quiet button with a dark fill, so the
// unselected one is the lighter of the two and can read as the lit one (browser renders
// 2026-12-15, WebKit and Chromium). Emphasized marks the selected one with the accent blue
// in both themes.
test("Appearance buttons are emphasized, so the selected one is the accent-coloured one", () => {
  const html = fs.readFileSync(path.join(UI, "index.html"), "utf8");
  for (const id of ["orbAppearanceOrb", "orbAppearanceClassic"]) {
    assert.match(html.match(new RegExp("<[^>]*id=\"" + id + "\"[^>]*>"))[0], /\semphasized[\s>]/, id);
  }
});

// Talos on FELIX #2219 r3: with the controls opened above the anchor, .top is bottom-aligned
// but #drag kept top: 0, so the Orb sat 34 px above its row, over the status text (checked in
// headless WebKit and Chromium, 2026-12-15). In above mode the Orb sits on the last row.
test("controls above: the Orb stays on its row, level with the strip", () => {
  const css = fs.readFileSync(path.join(UI, "orb-pill.css"), "utf8");
  assert.match(css, /body\[data-orb-layout\]\[data-orb-above=true\] #drag \{ top: auto; bottom: 0; \}/);
  assert.match(css, /\[data-orb-above=true\] #orbStatus \{ top: auto; bottom: calc\(var\(--orb-row\) - 6px\); \}/);
});

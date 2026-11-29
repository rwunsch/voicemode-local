// The Orb page's routing (ui/pill/orb-pill.js) against a small fake DOM: what a click sends,
// and what the page must never send by itself. PR #8 review: "a jsdom-level test of
// setupOrbPill with a fake send would catch FELIX regressions after vendoring". No browser
// or npm package is needed: only the DOM calls orb-pill.js makes are faked here.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import path from "node:path";
import { fileURLToPath } from "node:url";

const UI = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "ui", "pill");

class El {
  constructor(id, doc) {
    this.id = id; this.doc = doc; this.hidden = false; this.disabled = false; this.dataset = {};
    this.attrs = {}; this.listeners = {}; this.children = []; this.parent = null;
    this.textContent = ""; this.title = ""; this.value = ""; this.open = false; this.checked = false;
    this.className = ""; this.style = { setProperty() {} };
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  removeAttribute(k) { delete this.attrs[k]; }
  hasAttribute(k) { return k in this.attrs; }
  toggleAttribute(k, on) { const v = on === undefined ? !(k in this.attrs) : !!on; if (v) this.attrs[k] = ""; else delete this.attrs[k]; return v; }
  addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
  dispatch(type, extra = {}) {
    const e = { type, target: this, detail: 1, key: extra.key, defaultPrevented: false,
      preventDefault() { this.defaultPrevented = true; }, stopImmediatePropagation() { this.stopped = true; },
      composedPath: () => { const p = []; for (let n = this; n; n = n.parent) p.push(n); return p; } };
    for (const fn of this.doc.captures[type] || []) { fn(e); if (e.stopped) return e; }
    for (const fn of this.listeners[type] || []) fn.call(this, e);
    return e;
  }
  click() { return this.dispatch("click"); }
  focus() { this.doc.activeElement = this; }
  blur() { if (this.doc.activeElement === this) this.doc.activeElement = this.doc.body; }
  contains(el) { for (let n = el; n; n = n.parent) if (n === this) return true; return false; }
  querySelector() { return null; }
  replaceChildren(...nodes) { this.children = nodes; nodes.forEach((n) => { n.parent = this; }); }
  append(...nodes) { nodes.forEach((n) => this.appendChild(n)); }
  appendChild(n) { this.children.push(n); n.parent = this; return n; }
}

function page({ now = () => 0 } = {}) {
  const doc = { els: {}, captures: {}, activeElement: null };
  doc.getElementById = (id) => doc.els[id] || (doc.els[id] = new El(id, doc));
  doc.createElement = (tag) => new El("", doc);
  doc.createTextNode = (text) => ({ textContent: text });
  doc.addEventListener = (type, fn, capture) => { if (capture) (doc.captures[type] = doc.captures[type] || []).push(fn); };
  doc.body = new El("body", doc);
  doc.activeElement = doc.body;
  const timers = [];
  const sent = [], saved = [], quits = [];
  const ctx = { document: doc, console, timers,
    setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; }, clearTimeout() {},
    matchMedia: () => ({ matches: false, addEventListener() {} }) };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(UI, "model.js"), "utf8"), ctx);
  vm.runInContext(fs.readFileSync(path.join(UI, "orb-pill.js"), "utf8"), ctx);
  // The classic elements the Orb drives (app.js renders them; here they only need to exist).
  const classicLanguage = doc.getElementById("language");
  classicLanguage.onchange = () => sent.push({ cmd: "set_language", language: classicLanguage.value });
  doc.getElementById("preview").setAttribute("aria-busy", "false");
  // The tree the outside-click check walks: the gear menu's items sit inside #orbMenu.
  for (const id of ["orbOpenSettings", "orbDock", "orbTray", "orbKeyboard", "orbQuit"]) {
    doc.getElementById(id).parent = doc.getElementById("orbMenu");
  }
  const card = doc.getElementById("card"), orb = doc.getElementById("orbAction");
  const plain = (x) => JSON.parse(JSON.stringify(x));   // out of the vm realm
  const orbPill = ctx.setupOrbPill((m) => sent.push(plain(m)), (u) => saved.push(plain(u)), card, orb,
    { now, quit: () => quits.push(1) });
  const M = ctx.PillModel;
  return { doc, M, orbPill, sent, saved, quits, timers, $: (id) => doc.getElementById(id),
    show(s, ui = {}, t = 0) { orbPill.update(M.viewModel(s, t, t), s, ui, true, true); },
    commands: () => sent.filter((m) => m.cmd) };
}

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
  assert.deepEqual(p.commands(), [{ cmd: "set_voice", voice: "bm_george" }]);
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
  assert.deepEqual(p.commands(), [{ cmd: "random_voice" }]);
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
  assert.match(pillReduced, /\[data-orb-motion=true\] \.orb-bubble \{ opacity: 0; \}/);       // the level halo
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

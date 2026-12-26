// "Nothing lost" (Robert, 2026-11-29: "build in all the tools and learnings we had without
// losing anything"). Every control and state of the classic pill must have an equivalent in
// the Orb. The classic inventory is DERIVED from the code, not listed by hand:
//   controls: every <button>/<select> of the classic markup (index.html, ids not "orb...")
//             and every element app.js binds a handler to;
//   states:   every phase in model.js LABELS, with and without the flags that change the
//             words or the buttons (still_listening, a session to wake, mic muted);
//   fields:   every field of the classic view model (model.js viewModel).
// A new classic control, phase or field fails here until it has an Orb equivalent (or a
// reason in NOT_IN_THE_ORB, which Robert reviews).
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import model from "../ui/pill/model.js";

const UI = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "ui", "pill");
const html = fs.readFileSync(path.join(UI, "index.html"), "utf8");
const appJs = fs.readFileSync(path.join(UI, "app.js"), "utf8");
const orbJs = fs.readFileSync(path.join(UI, "orb-pill.js"), "utf8");

// Classic control -> the Orb element(s) that do the same.
const ORB_EQUIVALENT = {
  main: ["orbPrimary"], ctlPause: ["orbPrimary"],          // Pause / Done / Resume / Wake / Resume voice
  pause: ["orbEnd"], ctlMain: ["orbEnd"],                  // Voice off
  ctlMic: ["orbMute"],                                     // the one Mute, same words in both (Robert, 2026-11-29)
  classicUnmute: ["orbMute"],                              // Unmute mic
  voice: ["orbVoice"], language: ["orbLanguage"], preview: ["orbPreview"],
  barge: ["orbBarge"], beeps: ["orbBeeps"],
  appearanceOrb: ["orbAppearanceOrb"], appearanceClassic: ["orbAppearanceClassic"],
  dock: ["orbDock"], dockTop: ["orbDock"],
  expand: ["orbAction", "orbSettingsToggle"],              // more: reveal the strip, the gear
  minimize: ["orbTray", "orbQuit"],                        // to the tray (Windows); Quit pill
  tuck: ["orbAction"], tab: ["orbAction"],                 // the docked Orb is the tucked form
  drag: ["orbAction"], label: ["orbAction"],               // move: drag the undocked Orb
};
// Classic-only, with the reason. Not a voice function; reviewed by Robert.
const NOT_IN_THE_ORB = {
  edgeL: "width resize of the classic window; the Orb's surfaces have fixed sizes",
  edgeR: "width resize of the classic window; the Orb's surfaces have fixed sizes",
};

function classicControls() {
  const ids = new Set();
  const classic = html.slice(0, html.indexOf('<div id="orbStrip"')) + html.slice(html.indexOf('<section id="more"'));
  for (const m of classic.matchAll(/<(button|select)\b[^>]*\bid="([A-Za-z]+)"/g)) ids.add(m[2]);
  for (const m of appJs.matchAll(/\$\("([A-Za-z]+)"\)\.on[a-z]+\s*=/g)) ids.add(m[1]);
  ids.delete("orbAction");   // the Orb's own face (the classic dot is an indicator, not a control)
  return [...ids].filter((id) => !id.startsWith("orb")).sort();
}

test("the derivation finds the classic pill's controls (sanity: it is not empty or stale)", () => {
  const ids = classicControls();
  for (const id of ["main", "pause", "ctlPause", "ctlMain", "ctlMic", "voice", "language", "barge", "beeps", "dock"]) {
    assert.ok(ids.includes(id), id);
  }
  assert.ok(ids.length >= 20, ids.join(","));
});

test("every classic control has an Orb equivalent that exists and is wired", () => {
  const missing = [];
  for (const id of classicControls()) {
    if (id in NOT_IN_THE_ORB) continue;
    const targets = ORB_EQUIVALENT[id];
    if (!targets) { missing.push(`${id}: no Orb equivalent`); continue; }
    for (const orbId of targets) {
      if (!new RegExp(`id="${orbId}"`).test(html)) missing.push(`${id} -> ${orbId}: not in index.html`);
      const wired = orbId === "orbAction"
        ? /orbButton\.onclick/.test(appJs) && /orbClick/.test(orbJs)
        : new RegExp(`\\$\\("${orbId}"\\)\\.addEventListener|\\b\\w+ = \\$\\("${orbId}"\\)`).test(orbJs);
      if (!wired) missing.push(`${id} -> ${orbId}: orb-pill.js never wires it`);
    }
  }
  assert.deepEqual(missing, []);
});

const snap = (o = {}) => ({
  visible: true, phase: "idle", floor: { pid: 1, label: "alpha" },
  sessions: [{ pid: 1, label: "alpha", state: "talking" }, { pid: 2, label: "beta", state: "waiting", position: 1 }],
  voice: "af_sky", language: "English", barge: { enabled: true, available: true, count: 2 }, beeps: true,
  platform: "windows", ui: {}, mic_muted: false, orb: true, appearance: { value: "orb", locked: false }, ...o,
});

function scenarios() {
  const out = [];
  for (const phase of Object.keys(model.LABELS)) {
    for (const play of [null, { label: "beta" }]) {
      for (const still of [false, true]) {
        for (const muted of [false, true]) {
          out.push(snap({ phase, play, still_listening: still, mic_muted: muted }));
        }
      }
    }
  }
  return out;
}

test("in every classic state the Orb shows the same words and offers the same actions", () => {
  const gaps = [];
  for (const s of scenarios()) {
    const tag = `${s.phase}${s.play ? "+play" : ""}${s.still_listening ? "+still" : ""}${s.mic_muted ? "+muted" : ""}`;
    const connected = s.phase !== "disconnected";
    const vm = model.viewModel(s, connected ? 0 : null, 0);
    const orb = model.orbView(vm, s);
    if (orb.stateText !== vm.stateText) gaps.push(`${tag}: words differ`);
    if (!orb.stateText) gaps.push(`${tag}: no words`);
    for (const [spot, b] of [["primary", vm.primary], ["end", vm.end]]) {
      if (!b.visible) continue;
      const o = orb[spot];
      if (!o.visible || o.cmd !== b.cmd || o.text !== b.text || o.enabled !== b.enabled) gaps.push(`${tag}: ${spot} ${b.text}`);
    }
    // The classic panel's Mute and the Orb's Mute are one control: same words, command,
    // value and state wherever the pill is connected (Robert's review, 2026-11-29).
    if (connected) {
      const c = vm.mic, o = orb.mute;
      if (!c.visible || !o.visible || c.text !== o.text || c.cmd !== o.cmd || c.on !== o.on ||
          c.enabled !== o.enabled || c.pressed !== o.pressed) {
        gaps.push(`${tag}: Mute differs (classic ${c.visible ? c.text : "hidden"}, Orb ${o.text})`);
      }
    }
    // Classic's Unmute mic (shown while muted) -> the Orb's Unmute mic.
    if (connected && s.mic_muted && orb.mute.text !== "Unmute mic") gaps.push(`${tag}: no Unmute mic`);
  }
  assert.deepEqual(gaps, []);
  assert.ok(scenarios().length >= Object.keys(model.LABELS).length * 8);
});

// Every field of the classic view model, and where the Orb has it.
const VM_FIELD_IN_THE_ORB = {
  connected: "vm", phase: "vm", inTurn: "orbView.primary", label: "orbView.stateText",
  mode: "layout", side: "layout",                         // the classic window's layout; the Orb has its own
  primary: "orbView", end: "orbView", mic: "orbView.mute", stop: "orbView.end",
  close: "orbView.menu",                                  // minimize hint -> tray / Quit pill
  indicator: "app.js",                                    // the face's aria-label, both looks
  pickersEnabled: "vm", minimizeEnabled: "orbView.menu", queue: "orbView", queueMore: "orbView",
  voice: "voiceMenu.current", language: "voiceMenu.language", keys: "orbView",
  barge: "orbView", beeps: "orbView", voices: "voiceMenu.items", languages: "vm",
  session: "orbView", stateText: "orbView", wakeText: "orbView.stateText", waitingText: "orbView",
  dictationNote: "orbView.stateText",                     // R17: the status line between turns, both looks
};

test("every field of the classic view model reaches the Orb", () => {
  const vm = model.viewModel(snap({ phase: "listening" }), 0, 0);
  const orb = model.orbView(vm, snap({ phase: "listening" }));
  const voices = model.voiceMenu(vm, snap({ phase: "listening" }));
  const missing = [];
  for (const key of Object.keys(vm)) {
    const where = VM_FIELD_IN_THE_ORB[key];
    if (!where) { missing.push(`${key}: not mapped`); continue; }
    const [obj, field] = where.split(".");
    if (obj === "orbView" && !((field || key) in orb)) missing.push(`${key}: orbView has no ${field || key}`);
    if (obj === "voiceMenu" && !(field in voices)) missing.push(`${key}: voiceMenu has no ${field}`);
    if (obj === "vm" && !new RegExp(`vm\\.${key}\\b`).test(orbJs)) missing.push(`${key}: orb-pill.js never reads vm.${key}`);
    if (obj === "app.js" && !new RegExp(`vm\\.${key}\\b`).test(appJs)) missing.push(`${key}: app.js never reads vm.${key}`);
  }
  assert.deepEqual(missing, []);
});

test("the Orb renders what the parity relies on: every orbView field reaches orb-pill.js", () => {
  const vm = model.viewModel(snap(), 0, 0);
  for (const key of Object.keys(model.orbView(vm, snap()))) {
    assert.match(orbJs, new RegExp(`view\\.${key}\\b`), key);
  }
});

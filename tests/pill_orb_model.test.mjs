// The Orb's view logic (model.js): the same controls and words as the classic pill, plus
// the per-chat voice menu (docs/voice-pill/per-chat-interface.md). Pure, no DOM.
import test from "node:test";
import assert from "node:assert/strict";
import model from "../ui/pill/model.js";
const { viewModel, orbView, appearanceOf, createGuard, voiceMenu, GUARD_MS } = model;

const snap = (o = {}) => ({
  visible: true, phase: "speaking", floor: { pid: 1, label: "alpha" },
  sessions: [{ pid: 1, label: "alpha", state: "talking" }], voice: "af_sky", language: "English",
  barge: { enabled: true, available: true, count: 3 }, platform: "windows", ui: {}, mic_muted: false,
  orb: true, appearance: { value: "orb", locked: false }, ...o,
});
const orb = (o, extra) => orbView(viewModel(snap(o), 0, 0, extra), snap(o));

test("the Orb's left button follows the phase as classic: Pause, Done, Resume, Wake", () => {
  assert.equal(orb({ phase: "speaking" }).primary.cmd, "pause");
  assert.equal(orb({ phase: "speaking" }).primary.text, "Pause");
  assert.equal(orb({ phase: "listening" }).primary.cmd, "done");
  assert.equal(orb({ phase: "listening" }).primary.text, "Done");
  assert.equal(orb({ phase: "paused" }).primary.text, "Resume");
  const wake = orb({ phase: "idle", play: { label: "alpha" } }).primary;
  assert.deepEqual([wake.cmd, wake.text], ["wake", "Wake"]);
  const back = orb({ phase: "stopped", play: { label: "alpha" } }).primary;
  assert.deepEqual([back.cmd, back.text], ["wake", "Resume voice"]);
  // the very same button object as the classic left spot
  const vm = viewModel(snap({ phase: "listening" }), 0, 0);
  assert.deepEqual(orbView(vm, snap({ phase: "listening" })).primary, vm.primary);
});

test("the Orb's stop is Voice off, with the stop command, never End voice", () => {
  for (const phase of ["speaking", "listening", "paused", "holding", "mic-muted"]) {
    const end = orb({ phase }).end;
    assert.deepEqual([end.kind, end.cmd, end.text, end.visible], ["voiceoff", "stop", "Voice off", true], phase);
  }
  assert.equal(orb({ phase: "stopped", play: { label: "a" } }).end.visible, false);  // Resume voice instead
  const words = JSON.stringify(orb({ phase: "speaking" }));
  assert.ok(!/End voice|Start voice|end_voice/.test(words));
});

test("one Mute, named Mute mic / Unmute mic, next to Pause; no Pause mic in the Orb", () => {
  const m = orb({ phase: "listening" }).mute;
  assert.deepEqual([m.kind, m.cmd, m.text, m.on, m.enabled], ["mute", "set_mic_muted", "Mute mic", true, true]);
  const u = orb({ phase: "mic-muted", mic_muted: true }).mute;
  assert.deepEqual([u.kind, u.text, u.on, u.pressed], ["unmute", "Unmute mic", false, true]);
  assert.equal(orb({ mic_muted: undefined }).mute.enabled, false);       // a backend without mute
  assert.ok(!JSON.stringify(orb({ phase: "listening" })).includes("Pause mic"));
});

test("the Orb shows the state in words: still listening, not responding, voice off", () => {
  assert.equal(orb({ phase: "listening", still_listening: true }).stateText, model.STILL_LISTENING_TEXT);
  assert.match(orb({ phase: "not_responding" }).stateText, /not responding/);
  assert.match(orb({ phase: "stopped" }).stateText, /^Voice off: continuing in text/);
  assert.equal(orb({ phase: "speaking" }).session, "alpha");
  // these need the person even when the controls are folded away
  assert.equal(orb({ phase: "listening", still_listening: true }).attention, true);
  assert.equal(orb({ phase: "not_responding" }).attention, true);
  assert.equal(orb({ phase: "listening" }).attention, false);
});

test("the Orb carries the queue, the waiting count, interruptions today and the PTT hint", () => {
  const o = orb({ sessions: [{ pid: 1, label: "alpha", state: "talking" },
    { pid: 2, label: "beta", state: "waiting", position: 1 }] });
  assert.equal(o.waitingText, "+1 waiting");
  assert.deepEqual(o.queue.map((r) => r.name), ["alpha", "beta"]);
  assert.equal(o.barge.countText, "3 interruptions today");
  assert.deepEqual(o.keys[0].keys, ["Ctrl", "Space"]);
  assert.deepEqual(orb({ platform: "mac" }).keys[0].keys, ["Control", "Option", "Space"]);
});

test("Quit, Dock and the tray use the classic words", () => {
  const o = orb({ platform: "windows", ui: { orbDocked: false } });
  assert.equal(o.menu.quit.text, "Quit pill");
  assert.equal(o.menu.dock.text, "Dock");
  assert.equal(orb({ ui: {} }).menu.dock.text, "Undock");
  assert.equal(o.menu.tray.text, "Minimize to system tray");
  assert.equal(o.menu.tray.visible, true);
  assert.equal(orb({ platform: "mac" }).menu.tray.visible, false);   // the Mac Orb has no menu bar icon
  assert.equal(o.panels.close, "Close");
});

test("appearance: Orb by default; the saved UI choice switches it live; a pinned setting wins", () => {
  assert.deepEqual(appearanceOf(snap(), {}), { orb: true, value: "orb", locked: false });
  assert.deepEqual(appearanceOf(snap(), { appearance: "classic" }), { orb: false, value: "classic", locked: false });
  const pinned = snap({ orb: false, appearance: { value: "classic", locked: true } });
  assert.deepEqual(appearanceOf(pinned, { appearance: "orb" }), { orb: false, value: "classic", locked: true });
  // an older backend: no appearance field, its orb flag decides; neither: classic
  assert.equal(appearanceOf(snap({ appearance: undefined, orb: false }), {}).orb, false);
  assert.equal(appearanceOf(snap({ appearance: undefined, orb: undefined }), {}).orb, false);
  assert.equal(appearanceOf(null, null).orb, false);
  assert.equal(appearanceOf(snap(), { appearance: "rainbow" }).orb, true);
});

test("the click guard: a button whose meaning changed within GUARD_MS ignores a click", () => {
  const g = createGuard();
  g.seen("primary", "pause", 1000);
  assert.equal(g.allows("primary", 1000 + GUARD_MS), true);         // shown long enough... from first sight
  const h = createGuard();
  h.seen("primary", "pause", 0);
  h.seen("primary", "pause", 900);                                    // same meaning: no reset
  h.seen("primary", "done", 1000);                                    // a reply ended: Pause became Done
  assert.equal(h.allows("primary", 1000 + GUARD_MS - 1), false);
  assert.equal(h.allows("primary", 1000 + GUARD_MS), true);
  assert.equal(h.allows("mute", 0), true);                            // never seen: nothing changed
});

const choices = (list) => ({ voice_per_chat: true, voice_choices: list });

test("voice menu: acts on the speaking session and shows its voice", () => {
  const s = snap({ floor: { pid: 1, label: "alpha", voice: "af_bella", language: "English" }, voice: "af_sky" });
  const m = voiceMenu(viewModel(s, 0, 0), s);
  assert.equal(m.session, "alpha");
  assert.equal(m.current, "af_bella");
});

test("voice menu: marks voices in use by other sessions, with their names", () => {
  const s = snap({ floor: { pid: 1, label: "alpha", voice: "af_sky" },
    sessions: [{ pid: 1, label: "alpha", state: "talking" }, { pid: 2, label: "beta", state: "waiting", position: 1 }],
    ...choices([{ id: "af_sky", in_use_by: 1 }, { id: "af_bella", in_use_by: 2 }, { id: "am_adam", in_use_by: null }]) });
  const m = voiceMenu(viewModel(s, 0, 0), s);
  assert.deepEqual(m.items.map((i) => [i.id, i.takenBy]), [["af_sky", null], ["af_bella", "beta"], ["am_adam", null]]);
  assert.equal(m.items[1].label, "af_bella (beta)");
  assert.deepEqual(m.another, { visible: true, enabled: true, text: "Another voice", cmd: "random_voice" });
});

test("voice menu: Another voice is off when every other voice is taken", () => {
  const s = snap({ floor: { pid: 1, label: "alpha", voice: "af_sky" },
    ...choices([{ id: "af_sky", in_use_by: 1 }, { id: "af_bella", in_use_by: 2 }]) });
  assert.equal(voiceMenu(viewModel(s, 0, 0), s).another.enabled, false);
});

test("voice menu: an older backend without the per-chat fields degrades to today's list", () => {
  const s = snap();
  const vm = viewModel(s, 0, 0);
  const m = voiceMenu(vm, s);
  assert.deepEqual(m.items.map((i) => i.id), vm.voices);
  assert.ok(m.items.every((i) => i.takenBy === null && i.label === i.id));
  assert.equal(m.current, "af_sky");
  assert.equal(m.another.visible, false);
  // per chat switched off (VOICEMODE_VOICE_PER_CHAT=false): no Another voice either
  const off = snap({ voice_per_chat: false, voice_choices: [{ id: "af_sky", in_use_by: null }] });
  assert.equal(voiceMenu(viewModel(off, 0, 0), off).another.visible, false);
});

test("commandFor: Voice off and Done name the floor session they were aimed at; others do not", () => {
  const s = snap({ floor: { pid: 7, label: "a" } });
  assert.deepEqual(model.commandFor("stop", s), { cmd: "stop", pid: 7 });
  assert.deepEqual(model.commandFor("done", s), { cmd: "done", pid: 7 });
  assert.deepEqual(model.commandFor("pause", s), { cmd: "pause" });
  assert.deepEqual(model.commandFor("wake", s), { cmd: "wake" });
  assert.deepEqual(model.commandFor("stop", snap({ floor: null })), { cmd: "stop" });
});

// Review 2026-11-29: a late voice / language / Another voice command must not hit the next
// session. The menu names the session it showed, and the message carries that pid.
test("aimedAt adds the menu's pid; no number, no pid (the backend then acts as before)", () => {
  assert.deepEqual(model.aimedAt({ cmd: "set_voice", voice: "am_adam" }, 7), { cmd: "set_voice", voice: "am_adam", pid: 7 });
  assert.deepEqual(model.aimedAt({ cmd: "set_language", language: "German" }, null), { cmd: "set_language", language: "German" });
  assert.deepEqual(model.aimedAt({ cmd: "random_voice" }, "7"), { cmd: "random_voice" });
  const msg = { cmd: "set_voice", voice: "x" };
  model.aimedAt(msg, 7);
  assert.deepEqual(msg, { cmd: "set_voice", voice: "x" });            // a copy, not changed
});

test("voiceMenu names the floor pid it was built for", () => {
  const { voiceMenu, viewModel } = model;
  const s = snap({ floor: { pid: 9, label: "b", voice: "af_sky" } });
  assert.equal(voiceMenu(viewModel(s, 0, 0), s).pid, 9);
  const none = snap({ floor: null });
  assert.equal(voiceMenu(viewModel(none, 0, 0), none).pid, null);
});

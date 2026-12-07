// Whether the Orb animates (review 2026-12-04): the decisions app.js render() makes, as pure
// functions in model.js, plus a check that app.js really routes through them.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import model from "../ui/pill/model.js";
const { orbMotion, orbSurfaceVisible, felixStep, surfaceVisibleAfter, orbLevel, orbLevelCss, levelResetMs } = model;

const APP = fs.readFileSync(path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "ui", "pill", "app.js"), "utf8");
const on = { orbEnabled: true, visible: true, surfaceVisible: true, hidden: false, mode: "pill", tone: "speaking" };

test("motion is on while the Orb is shown and speaking or listening", () => {
  assert.equal(orbMotion(on), true);
  assert.equal(orbMotion({ ...on, tone: "listening" }), true);
});

test("motion is off when hidden, not visible, behind the surface, idle, classic, dot or tab", () => {
  assert.equal(orbMotion({ ...on, hidden: true }), false);
  assert.equal(orbMotion({ ...on, visible: false }), false);
  assert.equal(orbMotion({ ...on, surfaceVisible: false }), false);
  assert.equal(orbMotion({ ...on, tone: "idle" }), false);
  assert.equal(orbMotion({ ...on, tone: "paused" }), false);
  assert.equal(orbMotion({ ...on, orbEnabled: false }), false);
  assert.equal(orbMotion({ ...on, mode: "dot" }), false);
  assert.equal(orbMotion({ ...on, mode: "tab" }), false);
});

test("speaking with levels gives a moving --level while motion is on", () => {
  const snap = { audio_level: 0.25 };
  const level = orbLevel(snap, "speaking", 1000, 1200);
  assert.equal(level, 0.25);
  assert.ok(orbLevelCss(level) > 0);
  assert.equal(orbLevelCss(null), 0);
  assert.equal(orbLevelCss(1), 1);   // capped
});

test("the --level timer zeroes the level once the snapshot is 501 ms old", () => {
  assert.equal(levelResetMs(1000, 1000), 501);
  assert.equal(levelResetMs(1300, 1000), 201);
  assert.equal(levelResetMs(5000, 1000), 0);
});

test("felixFrames turns on when audio_level > 0 arrives for the playback", () => {
  let s = { playback: null, hasSignal: false };
  s = felixStep(s, true, "speaking", "11", 0);
  assert.equal(s.hasSignal, false);   // the still until there is audio
  s = felixStep(s, true, "speaking", "11", null);
  assert.equal(s.hasSignal, false);
  s = felixStep(s, true, "speaking", "11", 0.3);
  assert.equal(s.hasSignal, true);
  s = felixStep(s, true, "speaking", "11", null);   // stays on for the same playback
  assert.equal(s.hasSignal, true);
  s = felixStep(s, true, "speaking", "12", null);   // a new reply starts with the still
  assert.deepEqual(s, { playback: "12", hasSignal: false });
});

test("felixFrames keep through a pause and stop when idle or classic", () => {
  let s = felixStep({ playback: null, hasSignal: false }, true, "speaking", "11", 0.3);
  assert.deepEqual(felixStep(s, true, "paused", "11", null), s);
  assert.deepEqual(felixStep(s, true, "idle", null, null), { playback: null, hasSignal: false });
  assert.deepEqual(felixStep(s, false, "speaking", "11", 0.3), { playback: null, hasSignal: false });
  assert.deepEqual(felixStep(s, false, "paused", "11", null), { playback: null, hasSignal: false });
});

test("the surface comes back visible after a visible signal", () => {
  let v = true;
  v = surfaceVisibleAfter(v, { native: false });
  assert.equal(v, false);
  v = surfaceVisibleAfter(v, { native: true });
  assert.equal(v, true);
  v = surfaceVisibleAfter(v, { documentHidden: true });
  assert.equal(v, false);
  v = surfaceVisibleAfter(v, { documentHidden: false });
  assert.equal(v, true);
  assert.equal(orbSurfaceVisible(true, v, false), true);
  assert.equal(orbSurfaceVisible(true, v, true), false);
});

test("app.js decides through these functions (render, the native signal, visibilitychange)", () => {
  assert.match(APP, /dataset\.orbMotion = String\(M\.orbMotion\(/);
  assert.match(APP, /M\.felixStep\(/);
  assert.match(APP, /dataset\.felixFrames = String\(felix\.hasSignal\)/);
  assert.match(APP, /setProperty\("--level", M\.orbLevelCss\(level\)\)/);
  assert.match(APP, /M\.levelResetMs\(Date\.now\(\), lastSeen\)/);
  assert.match(APP, /pillSurfaceVisible = function \(visible\) \{ surfaceVisible = M\.surfaceVisibleAfter\(surfaceVisible, \{ native: visible \}\)/);
  assert.match(APP, /surfaceVisible = M\.surfaceVisibleAfter\(surfaceVisible, \{ documentHidden: document\.hidden \}\)/);
  assert.doesNotMatch(APP, /felixHasSignal/);
});

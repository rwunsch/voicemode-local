// Whether the Orb animates (review 2026-12-04): the decisions app.js render() makes, as pure
// functions in model.js, plus a check that app.js really routes through them.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import model from "../ui/pill/model.js";
const { orbMotion, orbSurfaceVisible, felixStep, surfaceVisibleAfter, orbLevel, orbLevelTarget, orbLevelFollow, orbHaloTarget, orbHaloStyle, ORB_HALO } = model;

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

test("speaking with levels gives a moving halo target while motion is on", () => {
  const snap = { audio_level: 0.25 };
  const level = orbLevel(snap, "speaking", 1000, 1200);
  assert.equal(level, 0.25);
  assert.ok(orbLevelTarget(level) > 0);
  assert.equal(orbLevelTarget(null), 0);
  assert.equal(orbLevelTarget(1), 1);   // capped
});

// The levels are small linear RMS values: 0.0005-0.105 while speaking (status pill_levels,
// Mac, 2026-12-07, n=5). A square-root map left them nearly invisible; a dB map spreads them.
test("the halo target maps linear levels in dB: room noise stays down, speech fills the range", () => {
  assert.equal(orbLevelTarget(0), 0);
  assert.equal(orbLevelTarget(0.0005), 0);                 // the quietest sample: below the floor
  assert.ok(orbLevelTarget(0.005) > 0.1 && orbLevelTarget(0.005) < 0.3);
  assert.ok(orbLevelTarget(0.03) > 0.55);
  assert.ok(orbLevelTarget(0.105) >= 0.99);                // the loudest sample: full
  let prev = -1;
  for (const l of [0.001, 0.003, 0.01, 0.03, 0.06, 0.1]) { const v = orbLevelTarget(l); assert.ok(v >= prev); prev = v; }
  for (const bad of [-1, NaN, Infinity, "0.5", undefined]) assert.equal(orbLevelTarget(bad), 0);
});

test("the halo rises fast and falls slower (attack and release, per frame)", () => {
  const run = (from, to, ms, step = 16) => { let v = from; for (let t = 0; t < ms; t += step) v = orbLevelFollow(v, to, step); return v; };
  assert.ok(run(0, 1, 150) > 0.85);                         // a syllable shows within 150 ms
  assert.ok(run(1, 0, 150) > 0.4);                          // a short gap does not collapse it
  assert.ok(run(1, 0, 1000) < 0.05);                        // a pause brings it down
  assert.equal(run(0.0005, 0, 16), 0);                      // and it settles at 0, so the loop can stop
  assert.equal(orbLevelFollow(0.5, 0.5, 16), 0.5);
  // frame rate does not change the curve much: 60 Hz and 30 Hz agree within 0.02
  assert.ok(Math.abs(run(0, 1, 96, 16) - run(0, 1, 96, 32)) < 0.02);
  assert.ok(orbLevelFollow(0, 1, 10000) <= 1 && orbLevelFollow(0, 1, -5) === 0);
});

test("the halo target drops to 0 once the level is older than 500 ms", () => {
  assert.ok(orbHaloTarget(0.05, 1000, 1400) > 0);
  assert.equal(orbHaloTarget(0.05, 1000, 1501), 0);
  assert.equal(orbHaloTarget(null, 1000, 1000), 0);
  assert.equal(orbHaloTarget(0.05, null, 1000), 0);
});

// Visible at the measured levels (the ring is the part of the halo outside the 40 px face,
// drawn by a 42 px disc): before, 0.03 gave 2.4 px at opacity 0.09 (sqrt map x1.8, scale .22,
// opacity .30).
test("the halo is clearly visible at the measured speech levels and gone at rest", () => {
  const ring = (v) => (42 * (1 + ORB_HALO.SCALE * v) - 40) / 2;
  const v = orbLevelTarget(0.03);
  assert.ok(ring(v) >= 4, "ring " + ring(v));
  assert.ok(ORB_HALO.OPACITY * v >= 0.4);
  assert.ok(42 * (1 + ORB_HALO.SCALE) <= 56);              // never past the 56 px window row
  assert.deepEqual(orbHaloStyle(0), { transform: "scale(1.000)", opacity: "0.000" });
  assert.deepEqual(orbHaloStyle(1), { transform: "scale(" + (1 + ORB_HALO.SCALE).toFixed(3) + ")", opacity: ORB_HALO.OPACITY.toFixed(3) });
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
  // the halo moves per display frame, by transform and opacity only, never a CSS variable
  assert.match(APP, /M\.orbHaloLoop\(/);
  assert.match(APP, /window\.requestAnimationFrame\(fn\)/);
  assert.match(APP, /style\.transform = /);
  assert.match(APP, /style\.opacity = /);
  assert.doesNotMatch(APP, /--level|levelTimer/);
  assert.match(APP, /matchMedia\("\(prefers-reduced-motion: reduce\)"\)/);
  assert.match(APP, /pillSurfaceVisible = function \(visible\) \{ surfaceVisible = M\.surfaceVisibleAfter\(surfaceVisible, \{ native: visible \}\)/);
  assert.match(APP, /surfaceVisible = M\.surfaceVisibleAfter\(surfaceVisible, \{ documentHidden: document\.hidden \}\)/);
  assert.doesNotMatch(APP, /felixHasSignal/);
});

test("the halo's CSS: no transition fights the frames; reduced motion shows a steady halo", () => {
  const css = fs.readFileSync(path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "ui", "pill", "pill.css"), "utf8");
  const rule = css.match(/\n\.orb-bubble \{([^}]*)\}/)[1];
  assert.doesNotMatch(rule, /transition|var\(--level\)/);
  assert.match(rule, /will-change: transform, opacity/);
  const reduced = css.slice(css.indexOf("@media (prefers-reduced-motion: reduce)"));
  const steady = reduced.match(/\[data-orb-motion=true\] \.orb-bubble \{([^}]*)\}/)[1];
  assert.match(steady, /opacity: \.\d+/);
  assert.doesNotMatch(steady, /opacity: 0;/);
  assert.match(steady, /transform: scale\(1\.\d+\)/);
});

// The halo's frame loop (review 2026-12-15): it must stop once settled, not wake the page 60x/s
// through a silent turn. Driven with a fake requestAnimationFrame and a fake clock.
function haloRig({ reducedNow = false } = {}) {
  const r = { clock: 1000, queue: [], drawn: [], cleared: 0, reduced: reducedNow };
  r.state = { level: null, seen: null, value: 0, last: null, raf: null, on: false, shown: "" };
  r.loop = model.orbHaloLoop({
    state: r.state, now: () => r.clock, reduced: () => r.reduced,
    raf: (fn) => { r.queue.push(fn); return r.queue.length; },
    caf: () => { r.queue.length = 0; },
    draw: (v) => r.drawn.push(v), clear: () => { r.cleared++; },
  });
  // run frames at 16 ms until the loop stops or the cap is hit; returns the frame count
  r.run = (cap = 600) => {
    let n = 0;
    while (r.queue.length && n < cap) { const fn = r.queue.shift(); r.clock += 16; fn(r.clock); n++; }
    return n;
  };
  return r;
}

test("halo loop: at rest with motion on and level 0 it stops after settling", () => {
  const r = haloRig();
  r.state.on = true; r.state.level = 0; r.state.seen = r.clock;
  r.loop.start();
  assert.equal(r.queue.length, 1);
  const frames = r.run();
  assert.ok(frames <= 2, "frames: " + frames);
  assert.equal(r.queue.length, 0);
  assert.equal(r.state.raf, null);
});

test("halo loop: a non-zero level keeps it going until settled, then it stops", () => {
  const r = haloRig();
  r.state.on = true; r.state.level = 0.05; r.state.seen = r.clock;
  r.loop.start();
  for (let i = 0; i < 5; i++) { r.queue.shift()(r.clock += 16); }
  assert.ok(r.state.value > 0.3, "risen: " + r.state.value);
  assert.equal(r.queue.length, 1);          // still running while there is something to ease
  r.run(20);                                // the level goes stale after 500 ms: target 0
  const frames = r.run();
  assert.equal(r.state.value, 0);
  assert.equal(r.queue.length, 0);
  assert.ok(frames < 200);
});

test("halo loop: a new snapshot restarts a stopped loop", () => {
  const r = haloRig();
  r.state.on = true; r.state.level = 0; r.state.seen = r.clock;
  r.loop.start(); r.run();
  assert.equal(r.queue.length, 0);
  r.state.level = 0.05; r.state.seen = r.clock;   // what render() sets, then calls start()
  r.loop.start();
  assert.equal(r.queue.length, 1);
  r.loop.start();                                  // not queued twice
  assert.equal(r.queue.length, 1);
  r.run(10);
  assert.ok(r.state.value > 0);
});

test("halo loop: reduced motion clears the inline halo and never schedules", () => {
  const r = haloRig({ reducedNow: true });
  r.state.on = true; r.state.level = 0.05; r.state.seen = r.clock; r.state.value = 0.5;
  r.loop.start();
  assert.equal(r.queue.length, 0);
  assert.equal(r.state.value, 0);
  assert.equal(r.cleared, 1);
});

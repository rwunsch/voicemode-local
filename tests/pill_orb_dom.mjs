// The fake DOM the Orb page runs in (ui/pill/model.js + ui/pill/orb-pill.js), shared by
// pill_orb_page.test.mjs and pill_orb_real_backend.mjs (driven by tests/test_orb_real_backend.py
// with snapshots from the real voice_pill backend). Only the DOM calls orb-pill.js makes are faked.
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

export function page({ now = () => 0 } = {}) {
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
  // Its language handler as app.js has it: aimed at classic's floorPid, which app.js's render()
  // moves to the new floor before the Orb renders (Talos on FELIX #2219: a fake without the pid
  // let a test of the late pick pass whatever pid the real handler sent).
  const classicLanguage = doc.getElementById("language");
  let floorPid = null, last = null;
  classicLanguage.onchange = () => {
    const M = ctx.PillModel;
    const voice = M.voiceForLanguage(last && last.voices_by_language, classicLanguage.value, last && last.voice);
    if (voice && voice !== (last && last.voice)) sent.push(plain(M.aimedAt({ cmd: "set_voice", voice }, floorPid)));
    sent.push(plain(M.aimedAt({ cmd: "set_language", language: classicLanguage.value }, floorPid)));
  };
  doc.getElementById("preview").setAttribute("aria-busy", "false");
  // Classic's voice list and Preview as app.js has them: render() fills the list with the
  // snapshot's voice, and Preview hears whatever the classic list holds (Talos #2219 r2).
  const classicVoice = doc.getElementById("voice");
  doc.getElementById("preview").addEventListener("click", () => {
    if (classicVoice.value) sent.push({ cmd: "preview_voice", voice: classicVoice.value });
  });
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
    show(s, ui = {}, t = 0) {
      last = s; floorPid = s && s.floor ? s.floor.pid : null;   // app.js render(), before the Orb's
      classicVoice.value = (s && s.voice) || "";
      orbPill.update(M.viewModel(s, t, t), s, ui, true, true);
    },
    commands: () => sent.filter((m) => m.cmd) };
}

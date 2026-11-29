// Drives the Orb page (fake DOM, tests/pill_orb_dom.mjs) with one snapshot from the real
// voice_pill backend, for tests/test_orb_real_backend.py.
//   node pill_orb_real_backend.mjs <snapshot.json> [another | pick:<voice id>]
// Prints the voice menu as rendered and the commands the action sent, as JSON.
import fs from "node:fs";
import { page } from "./pill_orb_dom.mjs";

const snapshot = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const action = process.argv[3] || "";
const p = page();
p.show(snapshot);
p.$("orbSettingsToggle").click(); p.$("orbOpenSettings").click();
p.show(snapshot);
if (action === "another") p.$("orbAnotherVoice").click();
if (action.startsWith("pick:")) { p.$("orbVoice").value = action.slice(5); p.$("orbVoice").dispatch("change"); }
const another = p.$("orbAnotherVoice");
console.log(JSON.stringify({
  labels: p.$("orbVoice").children.map((c) => c.textContent),
  value: p.$("orbVoice").value,
  voiceFor: p.$("orbVoiceFor").textContent,
  anotherHidden: another.hidden, anotherDisabled: another.disabled,
  commands: p.commands(),
}));

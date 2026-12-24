import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

// The affectUI Pro files may sit in a public repository only with this notice as their first line
// (https://www.affectui.com/license). Replacing a file with a newer copy of the pack drops it: put it back.
const NOTICE =
  "// affectUI Pro – licensed under https://www.affectui.com/license, not under this project's open-source license. Don't copy it out of this project.";

const PRO_FILES = [
  "components/ui/app-shell.tsx",
  "components/ui/command-menu-clean.tsx",
  "components/ui/setup-guide-clean.tsx",
  // Our own file, with code adapted from the Pro screens `kanban` and `agent-inbox-board`
  "relentless/board.tsx",
];

for (const file of PRO_FILES) {
  test(`${file} starts with the affectUI Pro notice`, () => {
    const first = readFileSync(new URL(file, import.meta.url), "utf8").split("\n", 1)[0];
    assert.equal(first, NOTICE);
  });
}

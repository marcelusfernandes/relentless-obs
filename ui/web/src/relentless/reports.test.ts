import test from "node:test";
import assert from "node:assert/strict";
import { quality } from "./reports.ts";

test("unrated issues do not fail quality, and a run can hit multiple role limits", () => {
  assert.deepEqual(quality([
    {scope: true, hygiene: false, capped: true, roles: ["planner", "qa"]},
    {scope: null, hygiene: null, capped: false, roles: null},
    {scope: false, hygiene: true, capped: true, roles: ["qa"]},
  ]), {scope:[1,2], hygiene:[1,2], uncapped:[1,3], noPR:1, caps:[["qa",2],["planner",1]]});
});

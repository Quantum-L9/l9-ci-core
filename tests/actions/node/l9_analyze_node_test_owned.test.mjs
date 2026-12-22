// The node:test session reporter inside another run (CI-RECEIPT-INTEGRITY):
// L9_ANALYZE_REPORT_OWNER names another process, so this run records nothing,
// as a test that runs the test runner must not add a session.

import assert from "node:assert/strict";
import { existsSync, rmSync } from "node:fs";
import path from "node:path";
import { test } from "node:test";

import { SAMPLE, drive, load, scratch, workspace } from "./support.mjs";

const report = path.join(scratch(), "report.jsonl");
const reporter = await load({ L9_ANALYZE_REPORT: report, L9_ANALYZE_REPORT_OWNER: "1" });

test("a run owned by another process writes nothing", async () => {
  const directory = workspace({ "sample.test.mjs": SAMPLE });
  try {
    const output = await drive(reporter, directory, ["sample.test.mjs"]);
    assert.ok(output.length > 0, "the default output still flows");
    assert.equal(existsSync(report), false);
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});

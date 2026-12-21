// The node:test session reporter with a report it cannot write
// (CI-RECEIPT-INTEGRITY): the run is never failed over its report.

import assert from "node:assert/strict";
import { existsSync, rmSync } from "node:fs";
import path from "node:path";
import { test } from "node:test";

import { SAMPLE, drive, load, scratch, workspace } from "./support.mjs";

const report = path.join(scratch(), "missing-directory", "report.jsonl");
const reporter = await load({ L9_ANALYZE_REPORT: report, L9_ANALYZE_REPORT_OWNER: undefined });

test("an unwritable report never fails the run", async () => {
  const directory = workspace({ "sample.test.mjs": SAMPLE });
  try {
    const output = await drive(reporter, directory, ["sample.test.mjs"]);
    assert.ok(output.length > 0);
    assert.equal(existsSync(report), false);
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});

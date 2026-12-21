// The node:test session reporter where it must write nothing
// (CI-RECEIPT-INTEGRITY): no report file is named. The run's own output still
// flows through the default reporter.

import assert from "node:assert/strict";
import { readdirSync, rmSync } from "node:fs";
import { test } from "node:test";

import { SAMPLE, drive, load, workspace } from "./support.mjs";

const reporter = await load({ L9_ANALYZE_REPORT: undefined, L9_ANALYZE_REPORT_OWNER: undefined });

test("without a report file the output flows and nothing is written", async () => {
  const directory = workspace({ "sample.test.mjs": SAMPLE });
  try {
    const output = await drive(reporter, directory, ["sample.test.mjs"]);
    assert.ok(output.length > 0);
    assert.deepEqual(readdirSync(directory), ["sample.test.mjs"]);
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});

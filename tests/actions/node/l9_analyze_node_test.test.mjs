// The node:test session reporter with a report file it owns
// (CI-RECEIPT-INTEGRITY). Driven in-process over node:test run() so Node's
// coverage measures it; tests/actions/test_repository_verification_node_test_report.py
// runs it end to end through NODE_OPTIONS.

import assert from "node:assert/strict";
import { readFileSync, rmSync } from "node:fs";
import path from "node:path";
import { afterEach, test } from "node:test";

import { FAILING, HOOK, SAMPLE, drive, load, scratch, workspace } from "./support.mjs";

const reportDirectory = scratch();
const report = path.join(reportDirectory, "report.jsonl");
const reporter = await load({ L9_ANALYZE_REPORT: report, L9_ANALYZE_REPORT_OWNER: undefined });

function lines() {
  return readFileSync(report, "utf8").trim().split("\n").map((line) => JSON.parse(line));
}

afterEach(() => rmSync(report, { force: true }));

test("a run's tests, outcomes and identities become one session line", async () => {
  const directory = workspace({ "sample.test.mjs": SAMPLE, "failing.test.mjs": FAILING });
  try {
    const output = await drive(reporter, directory, ["sample.test.mjs", "failing.test.mjs"]);
    assert.ok(output.length > 0, "the default reporter's output is yielded");
    const [line, ...rest] = lines();
    assert.deepEqual(rest, []);
    assert.equal(line.schema, "l9.analyze-pytest-session/v2");
    assert.equal(line.runner, "node-test");
    assert.equal(line.rootdir, directory);
    assert.deepEqual(line.items, [
      "failing.test.mjs::boom",
      "sample.test.mjs::c",
      "sample.test.mjs::group::a",
      "sample.test.mjs::group::b",
      "sample.test.mjs::group::t",
    ]);
    assert.deepEqual(
      [line.selected, line.passed, line.failed, line.errored, line.skipped, line.exitstatus],
      [5, 2, 1, 0, 2, 1],
    );
    assert.deepEqual(line.outcomes.failed, ["failing.test.mjs::boom"]);
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});

test("a test a failing hook kept from running is errored", async () => {
  const directory = workspace({ "hook.test.mjs": HOOK });
  try {
    await drive(reporter, directory, ["hook.test.mjs"]);
    const [line] = lines();
    // `before` cancels its suite's tests (cancelledByParent); `beforeEach`
    // fails the test itself (hookFailed).
    assert.deepEqual(line.outcomes.errored, ["hook.test.mjs::each::eh", "hook.test.mjs::hooked::never"]);
    assert.deepEqual([line.failed, line.errored, line.exitstatus], [0, 2, 1]);
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});

// The node:test session reporter, driven in-process (CI-RECEIPT-INTEGRITY).
//
// Each case loads a fresh copy of the reporter (a distinct module URL), so its
// load-time ownership claim sees the case's own environment, and feeds it the
// real event stream of node:test `run()` over small fixture files. Run by
// self-ci.yml with Node's own coverage, so Sonar measures the reporter
// (tests/actions/test_repository_verification_node_test_report.py runs it
// end to end through NODE_OPTIONS).

import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, writeFileSync, existsSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { run, test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const REPORTER = path.resolve(
  here,
  "../../../.github/actions/run-repository-verification/pytest_report/l9_analyze_node_test.mjs",
);

const SAMPLE = `import test, { describe } from "node:test";
describe("group", () => {
  test("a", () => {});
  test("b", { skip: true }, () => {});
  test("t", { todo: true }, () => {});
});
test("c", () => {});
`;
const FAILING = `import test from "node:test";
test("boom", () => { throw new Error("x"); });
`;
const HOOK = `import { describe, test, before, beforeEach } from "node:test";
describe("hooked", () => {
  before(() => { throw new Error("setup"); });
  test("never", () => {});
});
describe("each", () => {
  beforeEach(() => { throw new Error("setup"); });
  test("eh", () => {});
});
`;

let copies = 0;

async function fresh(env) {
  const saved = {};
  for (const [key, value] of Object.entries(env)) {
    saved[key] = process.env[key];
    if (value === undefined) delete process.env[key];
    else process.env[key] = value;
  }
  try {
    copies += 1;
    const url = `${pathToFileURL(REPORTER).href}?copy=${copies}`;
    return (await import(url)).default;
  } finally {
    for (const [key, value] of Object.entries(saved)) {
      if (value === undefined) delete process.env[key];
      else process.env[key] = value;
    }
  }
}

function workspace(files) {
  const directory = mkdtempSync(path.join(tmpdir(), "l9-node-report-"));
  for (const [name, text] of Object.entries(files)) {
    writeFileSync(path.join(directory, name), text, "utf8");
  }
  return directory;
}

async function drive(reporter, directory, names) {
  const cwd = process.cwd();
  const context = process.env.NODE_TEST_CONTEXT;
  delete process.env.NODE_TEST_CONTEXT;
  process.chdir(directory);
  try {
    let output = "";
    const stream = run({ files: names.map((name) => path.join(directory, name)) });
    for await (const chunk of reporter(stream)) output += String(chunk);
    return output;
  } finally {
    process.chdir(cwd);
    if (context !== undefined) process.env.NODE_TEST_CONTEXT = context;
  }
}

test("a run's tests, outcomes and identities become one session line", async () => {
  const directory = workspace({ "sample.test.mjs": SAMPLE, "failing.test.mjs": FAILING });
  const report = path.join(directory, "report.jsonl");
  try {
    const reporter = await fresh({ L9_ANALYZE_REPORT: report, L9_ANALYZE_REPORT_OWNER: undefined });
    const output = await drive(reporter, directory, ["sample.test.mjs", "failing.test.mjs"]);
    assert.ok(output.length > 0, "the default reporter's output is yielded");
    const [line, ...rest] = readFileSync(report, "utf8").trim().split("\n").map((l) => JSON.parse(l));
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
  const report = path.join(directory, "report.jsonl");
  try {
    const reporter = await fresh({ L9_ANALYZE_REPORT: report, L9_ANALYZE_REPORT_OWNER: undefined });
    await drive(reporter, directory, ["hook.test.mjs"]);
    const line = JSON.parse(readFileSync(report, "utf8"));
    // `before` cancels its suite's tests (cancelledByParent); `beforeEach`
    // fails the test itself (hookFailed).
    assert.deepEqual(line.outcomes.errored, ["hook.test.mjs::each::eh", "hook.test.mjs::hooked::never"]);
    assert.deepEqual([line.failed, line.errored, line.exitstatus], [0, 2, 1]);
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});

test("without a report file, or owned by another run, nothing is written", async () => {
  const directory = workspace({ "sample.test.mjs": SAMPLE });
  const report = path.join(directory, "report.jsonl");
  try {
    for (const env of [
      { L9_ANALYZE_REPORT: undefined, L9_ANALYZE_REPORT_OWNER: undefined },
      { L9_ANALYZE_REPORT: report, L9_ANALYZE_REPORT_OWNER: "1" },
    ]) {
      const reporter = await fresh(env);
      const output = await drive(reporter, directory, ["sample.test.mjs"]);
      assert.ok(output.length > 0, "the default output still flows");
      assert.equal(existsSync(report), false);
    }
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});

test("an unwritable report never fails the run", async () => {
  const directory = workspace({ "sample.test.mjs": SAMPLE });
  try {
    const report = path.join(directory, "missing-directory", "report.jsonl");
    const reporter = await fresh({ L9_ANALYZE_REPORT: report, L9_ANALYZE_REPORT_OWNER: undefined });
    const output = await drive(reporter, directory, ["sample.test.mjs"]);
    assert.ok(output.length > 0);
    assert.equal(existsSync(report), false);
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});

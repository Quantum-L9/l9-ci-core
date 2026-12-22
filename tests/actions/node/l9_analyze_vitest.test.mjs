// The vitest session reporter (CI-RECEIPT-INTEGRITY), driven with objects of
// the shape vitest 5 hands a reporter (TestModule, TestSuite, TestCase). Core
// installs no vitest; the shapes were taken from real vitest 5.1.2 runs.

import assert from "node:assert/strict";
import { existsSync, readFileSync, rmSync } from "node:fs";
import path from "node:path";
import { test } from "node:test";

import { scratch } from "./support.mjs";

const directory = scratch();
const report = path.join(directory, "report.jsonl");
process.env.L9_ANALYZE_REPORT = report;
delete process.env.L9_ANALYZE_REPORT_OWNER;
const {
  default: Reporter,
  isFiltered,
  sessionLine,
} = await import(
  "../../../.github/actions/run-repository-verification/pytest_report/l9_analyze_vitest.mjs"
);

const CONFIG = { root: "/repo", testNamePattern: undefined };

function container(type, fields, parent, errors) {
  const node = { type, parent, tests: [], errors: () => errors, ...fields };
  node.children = { allTests: () => node.tests.values() };
  return node;
}

const moduleOf = (id, errors = []) =>
  container("module", { moduleId: `/repo/${id}`, relativeModuleId: id }, undefined, errors);
const suiteOf = (parent, name, errors = []) => container("suite", { name }, parent, errors);

function add(testModule, parent, name, state, mode = "run") {
  testModule.tests.push({
    type: "test",
    name,
    parent,
    options: { mode },
    result: () => ({ state }),
  });
}

function sample() {
  const testModule = moduleOf("tests/a.test.ts");
  const group = suiteOf(testModule, "group");
  add(testModule, suiteOf(group, "inner"), "a", "passed");
  add(testModule, group, "b", "skipped", "skip");
  add(testModule, group, "t", "skipped", "todo");
  add(testModule, testModule, "ctx", "skipped");
  add(testModule, testModule, "boom", "failed");
  return testModule;
}

const counts = (line) =>
  ["selected", "deselected", "passed", "failed", "errored", "skipped", "collection_errors"].map(
    (name) => line[name],
  );

test("a session line names every test and outcome", () => {
  const line = sessionLine([sample()], [], "failed", CONFIG);
  assert.equal(line.schema, "l9.analyze-pytest-session/v2");
  assert.deepEqual([line.role, line.runner, line.rootdir], ["session", "vitest", "/repo"]);
  assert.deepEqual(line.items, [
    "tests/a.test.ts::boom",
    "tests/a.test.ts::ctx",
    "tests/a.test.ts::group::b",
    "tests/a.test.ts::group::inner::a",
    "tests/a.test.ts::group::t",
  ]);
  assert.deepEqual(counts(line), [5, 0, 1, 1, 0, 3, 0]);
  assert.deepEqual(line.outcomes.failed, ["tests/a.test.ts::boom"]);
  assert.equal(line.exitstatus, 1);
});

test("a test whose suite setup failed is errored, its own skip is not", () => {
  const testModule = moduleOf("tests/h.test.ts");
  const hooked = suiteOf(testModule, "hooked", [{ message: "beforeAll" }]);
  add(testModule, hooked, "never", "skipped");
  add(testModule, hooked, "own", "skipped", "skip");
  const line = sessionLine([testModule], [], "failed", CONFIG);
  assert.deepEqual(counts(line), [2, 0, 0, 0, 1, 1, 0]);
  assert.deepEqual(line.outcomes.errored, ["tests/h.test.ts::hooked::never"]);
});

test("a module that failed to load is a collection error and names no test", () => {
  const line = sessionLine([moduleOf("tests/x.test.ts", [{ message: "x" }])], [], "failed", CONFIG);
  assert.deepEqual(counts(line), [0, 0, 0, 0, 0, 0, 1]);
  assert.deepEqual(line.items, []);
});

test("a test the run never finished has no outcome", () => {
  const testModule = moduleOf("tests/p.test.ts");
  add(testModule, testModule, "done", "passed");
  add(testModule, testModule, "left", "pending");
  const line = sessionLine([testModule], [], "interrupted", CONFIG);
  assert.deepEqual(counts(line), [2, 0, 1, 0, 0, 0, 0]);
  assert.deepEqual(line.outcomes.unreported, ["tests/p.test.ts::left"]);
});

test("a filter's leftovers are deselected and not listed", () => {
  const line = sessionLine([sample()], [], "passed", CONFIG, true);
  assert.deepEqual(counts(line), [2, 3, 1, 1, 0, 0, 0]);
  assert.deepEqual(line.items, ["tests/a.test.ts::boom", "tests/a.test.ts::group::inner::a"]);
});

test("a name, tag, line, id or per-file name filter is a filter", () => {
  assert.equal(isFiltered(CONFIG, [{ testLines: undefined }]), false);
  assert.equal(isFiltered({ ...CONFIG, tagsFilter: [] }, [{ testIds: [] }]), false);
  assert.equal(isFiltered({ ...CONFIG, testNamePattern: /a/ }, []), true);
  assert.equal(isFiltered({ ...CONFIG, tagsFilter: ["fast"] }, []), true);
  for (const spec of [
    { testLines: [3] },
    { testIds: ["1"] },
    { testNames: ["a"] },
    { testNamePattern: /a/ },
    { testTagsFilter: ["fast"] },
  ]) {
    assert.equal(isFiltered(CONFIG, [{}, spec]), true);
  }
});

test("projects with the same file name keep their own paths", () => {
  const files = ["packages/a/tests/x.test.ts", "packages/b/tests/x.test.ts"];
  const testModules = files.map((file) => {
    const testModule = moduleOf(file);
    testModule.relativeModuleId = "tests/x.test.ts";
    add(testModule, testModule, "t", "passed");
    return testModule;
  });
  const line = sessionLine(testModules, [], "passed", CONFIG, false);
  assert.deepEqual(
    line.items,
    files.map((file) => `${file}::t`),
  );
});

test("an unhandled error is not a clean exit", () => {
  assert.equal(sessionLine([], [], "passed", CONFIG).exitstatus, 0);
  assert.equal(sessionLine([], [{ message: "x" }], "passed", CONFIG).exitstatus, 1);
});

test("the reporter appends one line, and a nested or unreported run none", () => {
  const drive = (reporter) => {
    reporter.onInit({ config: CONFIG });
    reporter.onTestRunStart([{ testLines: [3] }]);
    reporter.onTestRunEnd([sample()], [], "failed");
  };
  try {
    drive(new Reporter());
    assert.equal(process.env.L9_ANALYZE_REPORT_OWNER, String(process.pid));
    process.env.L9_ANALYZE_REPORT_OWNER = "1";
    drive(new Reporter());
    delete process.env.L9_ANALYZE_REPORT;
    drive(new Reporter());
    const lines = readFileSync(report, "utf8").trim().split("\n");
    assert.equal(lines.length, 1);
    const line = JSON.parse(lines[0]);
    assert.deepEqual([line.runner, line.deselected], ["vitest", 3]);
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});

test("a selection that cannot be read counts skips as left out", () => {
  const reporter = new Reporter();
  reporter.onInit({ config: CONFIG });
  reporter.onTestRunStart(undefined);
  assert.equal(reporter.filtered, true);
});

test("an unwritable report never fails the run", () => {
  process.env.L9_ANALYZE_REPORT = path.join(directory, "gone", "report.jsonl");
  delete process.env.L9_ANALYZE_REPORT_OWNER;
  const reporter = new Reporter();
  reporter.onInit({ config: CONFIG });
  reporter.onTestRunEnd([sample()], [], "failed");
  assert.equal(existsSync(path.join(directory, "gone")), false);
});

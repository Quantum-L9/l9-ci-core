// Structured vitest counts for the Analyze receipt (CI-RECEIPT-INTEGRITY).
//
// vitest has no environment or NODE_OPTIONS path that adds a reporter, so a
// consumer opts in with one line in its own vitest config:
//
//   reporters: [...configDefaults.reporters, process.env.L9_ANALYZE_VITEST_REPORTER ?? ""].filter(Boolean),
//
// (`configDefaults` from "vitest/config": a bare "default" would drop the
// github-actions reporter vitest adds on GitHub Actions.)
//
// run.py sets that variable to this file for a repository Core declares
// `vitest`; anywhere else it is unset and the config is what it was.
//
// When the run ends the reporter appends one line to the JSON Lines file named
// by L9_ANALYZE_REPORT, the same file and schema (l9.analyze-pytest-session/v2,
// role "session") the pytest plugin writes, tagged `runner: "vitest"`. It
// prints nothing, changes no outcome and never fails a run: every error is
// swallowed, and a missing report is recorded by the receipt as counts unknown.
//
// Identities are `path::suite::...::test`, the path relative to the vitest root
// (`rootdir`). Skip and todo count as skipped. A test vitest skipped because
// its suite's or module's beforeAll failed is errored, as a pytest setup error
// is. A test that never finished (an interrupted run, bail) is named in
// `items` and `outcomes.unreported` with no outcome, so the receipt sees a
// partial run. A module that failed before defining a test is a collection
// error. A vitest started from inside a test inherits L9_ANALYZE_REPORT_OWNER
// naming another process and records nothing.

import { appendFileSync } from "node:fs";

const SCHEMA = "l9.analyze-pytest-session/v2";
const REPORT_ENV = "L9_ANALYZE_REPORT";
const OWNER_ENV = "L9_ANALYZE_REPORT_OWNER";
const OUTCOMES = { passed: "passed", failed: "failed", skipped: "skipped" };

function claim() {
  const report = (process.env[REPORT_ENV] || "").trim();
  if (!report) return null;
  const owner = (process.env[OWNER_ENV] || "").trim();
  if (owner && owner !== String(process.pid)) return null;
  process.env[OWNER_ENV] = String(process.pid);
  return report;
}

// The suites and the module a test sits in, innermost first.
function ancestors(test) {
  const found = [];
  for (let node = test.parent; node; node = node.parent) found.push(node);
  return found;
}

function identity(testModule, test) {
  const names = ancestors(test)
    .filter((node) => node.type === "suite")
    .map((suite) => suite.name);
  names.reverse();
  return [testModule.relativeModuleId, ...names, test.name].join("::");
}

function outcome(test) {
  const state = test.result().state;
  const ownSkip = test.options.mode === "skip" || test.options.mode === "todo";
  if (state === "skipped" && !ownSkip && ancestors(test).some((node) => node.errors().length > 0)) {
    return "errored";
  }
  return OUTCOMES[state] || "unreported";
}

const byCodeUnit = (a, b) => (a < b ? -1 : Number(a > b));

// Each test's identity and outcome, and how many tests a name filter left out.
// With a name filter (`-t`) vitest reports those as skipped. As with pytest, a
// deselected test is counted, never listed, so a filtered run never reads whole.
function results(testModules, filtered) {
  const found = [];
  let deselected = 0;
  for (const testModule of testModules) {
    for (const test of testModule.children.allTests()) {
      const result = outcome(test);
      if (filtered && result === "skipped") deselected += 1;
      else found.push({ id: identity(testModule, test), result });
    }
  }
  return { found, deselected };
}

function failedToLoad(testModule) {
  return testModule.errors().length > 0 && [...testModule.children.allTests()].length === 0;
}

export function sessionLine(testModules, unhandledErrors, reason, config) {
  const { found, deselected } = results(testModules, Boolean(config.testNamePattern));
  const named = (result) =>
    found
      .filter((test) => test.result === result)
      .map((test) => test.id)
      .sort(byCodeUnit);
  const outcomes = {
    failed: named("failed"),
    errored: named("errored"),
    skipped: named("skipped"),
    unreported: named("unreported"),
  };
  return {
    schema: SCHEMA,
    role: "session",
    runner: "vitest",
    pid: process.pid,
    testrunuid: null,
    xdist: false,
    selected: found.length,
    deselected,
    passed: named("passed").length,
    failed: outcomes.failed.length,
    errored: outcomes.errored.length,
    skipped: outcomes.skipped.length,
    collection_errors: testModules.filter(failedToLoad).length,
    exitstatus: reason === "passed" && unhandledErrors.length === 0 ? 0 : 1,
    items: found.map((test) => test.id).sort(byCodeUnit),
    rootdir: config.root,
    outcomes,
  };
}

export default class L9AnalyzeVitest {
  config = null;

  constructor() {
    // Claimed when vitest creates its reporters, before it starts a worker:
    // every process the run spawns then inherits this run as the owner.
    this.report = claim();
  }

  onInit(vitest) {
    this.config = vitest.config;
  }

  onTestRunEnd(testModules, unhandledErrors, reason) {
    if (this.report === null) return;
    try {
      const line = sessionLine(testModules, unhandledErrors, reason, this.config);
      appendFileSync(this.report, `${JSON.stringify(line)}\n`, "utf8");
    } catch {
      // never fail a run over its report
    }
  }
}

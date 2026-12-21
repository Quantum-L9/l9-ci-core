// Structured node:test counts for the Analyze receipt (CI-RECEIPT-INTEGRITY).
//
// run.py attaches this reporter to every `node --test` run of a phase through
// NODE_OPTIONS, beside the run's own default reporter (tap, or spec on a TTY),
// whose output is therefore unchanged. When the run ends it appends one line
// to the JSON Lines file named by L9_ANALYZE_REPORT, the same file and schema
// (l9.analyze-pytest-session/v2, role "session") the pytest plugin writes, and
// tags it `runner: "node-test"`; tools/analyze_receipt.py reads it like any
// other session. It yields no output, changes no outcome and never fails a
// run: every error writing the report is swallowed, and a missing report is
// recorded by the receipt as counts unknown.
//
// Identities are `path::suite::...::test`, the path relative to the working
// directory (`rootdir`). A test is a non-suite test:pass or test:fail event;
// skip and todo count as skipped; a failure in a hook is errored. A
// `node --test` started from inside another one (a test that runs the test
// runner) inherits L9_ANALYZE_REPORT_OWNER naming another process and records
// nothing, as the pytest plugin does.

import { appendFileSync } from "node:fs";
import path from "node:path";

const SCHEMA = "l9.analyze-pytest-session/v2";
const REPORT_ENV = "L9_ANALYZE_REPORT";
const OWNER_ENV = "L9_ANALYZE_REPORT_OWNER";

function claim() {
  const report = (process.env[REPORT_ENV] || "").trim();
  if (!report) return null;
  const owner = (process.env[OWNER_ENV] || "").trim();
  if (owner && owner !== String(process.pid)) return null;
  process.env[OWNER_ENV] = String(process.pid);
  return report;
}

function identity(rootdir, file, ancestry, name) {
  const relative = file ? path.relative(rootdir, file).split(path.sep).join("/") : "<unknown>";
  return [relative, ...ancestry, name].join("::");
}

// Claimed when the runner loads its reporters, before it starts a test file:
// every process the run spawns then inherits this run as the owner.
let REPORT = null;
try {
  REPORT = claim();
} catch {
  REPORT = null;
}

export default async function* l9AnalyzeNodeTest(source) {
  const report = REPORT;
  const rootdir = process.cwd();
  // Open test names by file and nesting level, from test:start.
  const open = new Map();
  const results = new Map();
  for await (const event of source) {
    if (report === null) continue;
    try {
      const data = event.data || {};
      const file = data.file || "";
      if (event.type === "test:start") {
        const stack = open.get(file) || [];
        stack.length = data.nesting;
        stack[data.nesting] = data.name;
        open.set(file, stack);
        continue;
      }
      if (event.type !== "test:pass" && event.type !== "test:fail") continue;
      const details = data.details || {};
      if (details.type === "suite") continue;
      const ancestry = (open.get(file) || []).slice(0, data.nesting);
      const id = identity(rootdir, file, ancestry, data.name);
      let state = "passed";
      if (data.skip !== undefined || data.todo !== undefined) state = "skipped";
      else if (event.type === "test:fail") {
        state = details.error && details.error.failureType === "hookFailed" ? "errored" : "failed";
      }
      results.set(id, state);
    } catch {
      // never fail a run over its report
    }
  }
  if (report === null) return;
  try {
    const counts = { passed: 0, failed: 0, errored: 0, skipped: 0 };
    const outcomes = { failed: [], errored: [], skipped: [], unreported: [] };
    const items = [...results.keys()].sort();
    for (const id of items) {
      const state = results.get(id);
      counts[state] += 1;
      if (state !== "passed") outcomes[state].push(id);
    }
    const line = {
      schema: SCHEMA,
      role: "session",
      runner: "node-test",
      pid: process.pid,
      testrunuid: null,
      xdist: false,
      selected: items.length,
      deselected: 0,
      ...counts,
      collection_errors: 0,
      exitstatus: counts.failed + counts.errored > 0 ? 1 : 0,
      items,
      rootdir,
      outcomes,
    };
    appendFileSync(report, `${JSON.stringify(line)}\n`, "utf8");
  } catch {
    // never fail a run over its report
  }
}

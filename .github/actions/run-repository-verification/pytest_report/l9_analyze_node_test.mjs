// Structured node:test counts for the Analyze receipt (CI-RECEIPT-INTEGRITY).
//
// run.py attaches this reporter to every `node --test` run of a phase through
// NODE_OPTIONS. Naming a reporter replaces node:test's default one, so this
// reporter passes every event on, unchanged, to the default the running Node
// would have used (spec from Node 23 on; before that spec on a TTY and tap
// otherwise) and yields its output: the run's log is what it would have been.
// When the run ends it appends one line to the JSON Lines file named by
// L9_ANALYZE_REPORT, the same file and schema (l9.analyze-pytest-session/v2,
// role "session") the pytest plugin writes, tagged `runner: "node-test"`;
// tools/analyze_receipt.py reads it like any other session. It changes no
// outcome and never fails a run: every error writing the report is swallowed,
// and a missing report is recorded by the receipt as counts unknown.
//
// Identities are `path::suite::...::test`, the path relative to the working
// directory (`rootdir`). A test is a non-suite test:pass or test:fail event;
// skip and todo count as skipped; a failure in a hook is errored. A
// `node --test` started from inside another one (a test that runs the test
// runner) inherits L9_ANALYZE_REPORT_OWNER naming another process and records
// nothing, as the pytest plugin does.

import { appendFileSync } from "node:fs";
import path from "node:path";
import { PassThrough } from "node:stream";
import * as reporters from "node:test/reporters";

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

// Claimed when the runner loads its reporters, before it starts a test file:
// every process the run spawns then inherits this run as the owner.
let REPORT = null;
try {
  REPORT = claim();
} catch {
  REPORT = null;
}

// The reporter node:test uses when none is named, decided in the runner
// process by the Node that actually runs.
function defaultReporter() {
  const major = Number.parseInt(process.versions.node.split(".")[0], 10);
  return major >= 23 || process.stdout.isTTY ? "spec" : "tap";
}

function identity(rootdir, file, ancestry, name) {
  const relative = file ? path.relative(rootdir, file).split(path.sep).join("/") : "<unknown>";
  return [relative, ...ancestry, name].join("::");
}

// A test that never ran its body because a hook failed is errored, as a
// pytest setup error is: its own beforeEach failed (hookFailed), or its
// suite's before failed and cancelled it (cancelledByParent).
const SETUP_FAILURES = new Set(["hookFailed", "cancelledByParent"]);

function outcome(event) {
  const data = event.data;
  if (data.skip !== undefined || data.todo !== undefined) return "skipped";
  if (event.type !== "test:fail") return "passed";
  const error = (data.details || {}).error;
  return error && SETUP_FAILURES.has(error.failureType) ? "errored" : "failed";
}

// One event into `state`: test:start opens a name at its nesting level; a
// non-suite test:pass or test:fail records the test under its open ancestry.
function record(state, event) {
  const data = event.data || {};
  const file = data.file || "";
  if (event.type === "test:start") {
    const stack = state.open.get(file) || [];
    stack.length = data.nesting;
    stack[data.nesting] = data.name;
    state.open.set(file, stack);
    return;
  }
  if (event.type !== "test:pass" && event.type !== "test:fail") return;
  if ((data.details || {}).type === "suite") return;
  const ancestry = (state.open.get(file) || []).slice(0, data.nesting);
  state.results.set(identity(state.rootdir, file, ancestry, data.name), outcome(event));
}

function writeLine(report, state) {
  const counts = { passed: 0, failed: 0, errored: 0, skipped: 0 };
  const outcomes = { failed: [], errored: [], skipped: [], unreported: [] };
  const items = [...state.results.keys()].sort((a, b) => (a < b ? -1 : Number(a > b)));
  for (const id of items) {
    const result = state.results.get(id);
    counts[result] += 1;
    if (result !== "passed") outcomes[result].push(id);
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
    rootdir: state.rootdir,
    outcomes,
  };
  appendFileSync(report, `${JSON.stringify(line)}\n`, "utf8");
}

async function collect(source, feed) {
  const state = { rootdir: process.cwd(), open: new Map(), results: new Map() };
  try {
    for await (const event of source) {
      feed.write(event);
      if (REPORT === null) continue;
      try {
        record(state, event);
      } catch {
        // never fail a run over its report
      }
    }
  } finally {
    feed.end();
  }
  if (REPORT === null) return;
  try {
    writeLine(REPORT, state);
  } catch {
    // never fail a run over its report
  }
}

export default async function* l9AnalyzeNodeTest(source) {
  const feed = new PassThrough({ objectMode: true });
  const output =
    defaultReporter() === "spec" ? feed.pipe(new reporters.spec()) : reporters.tap(feed);
  const collected = collect(source, feed);
  for await (const chunk of output) yield chunk;
  await collected;
}

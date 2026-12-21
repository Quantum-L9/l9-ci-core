// Helpers for the node:test session reporter's own tests (CI-RECEIPT-INTEGRITY).
//
// The reporter claims ownership of the report when it is loaded, so each test
// file sets its environment and then loads the reporter once, by its plain
// path: node --test runs every file in its own process, and Node's coverage
// counts the module only under that path (a query-string copy is a different
// URL that --test-coverage-include does not match on Node 24).

import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { run } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
export const REPORTER = path.resolve(
  here,
  "../../../.github/actions/run-repository-verification/pytest_report/l9_analyze_node_test.mjs",
);

export const SAMPLE = `import test, { describe } from "node:test";
describe("group", () => {
  test("a", () => {});
  test("b", { skip: true }, () => {});
  test("t", { todo: true }, () => {});
});
test("c", () => {});
`;

export const FAILING = `import test from "node:test";
test("boom", () => { throw new Error("x"); });
`;

export const HOOK = `import { describe, test, before, beforeEach } from "node:test";
describe("hooked", () => {
  before(() => { throw new Error("setup"); });
  test("never", () => {});
});
describe("each", () => {
  beforeEach(() => { throw new Error("setup"); });
  test("eh", () => {});
});
`;

export function scratch() {
  return mkdtempSync(path.join(tmpdir(), "l9-node-report-"));
}

export function workspace(files) {
  const directory = scratch();
  for (const [name, text] of Object.entries(files)) {
    writeFileSync(path.join(directory, name), text, "utf8");
  }
  return directory;
}

// Set the environment the reporter reads when it loads, then load it.
export async function load(env) {
  for (const [key, value] of Object.entries(env)) {
    if (value === undefined) delete process.env[key];
    else process.env[key] = value;
  }
  return (await import(pathToFileURL(REPORTER).href)).default;
}

// The reporter's output over the real event stream of node:test run().
export async function drive(reporter, directory, names) {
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

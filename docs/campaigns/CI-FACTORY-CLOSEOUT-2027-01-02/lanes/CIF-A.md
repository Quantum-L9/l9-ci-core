# CIF-A: l9-conformance runs its changed tests on pull requests

Campaign: CI-FACTORY-CLOSEOUT-2027-01-02. This file is the spec of pull request #887 only. #888 and
#879 follow `docs/pr-test-scope.md`, which they change.

## Objective

Bring the started pull request #887 to ready-to-merge, with no new scope. It gives l9-conformance
the standard entry in `.l9/pr-test-scope.json`: `mode: on`, `full_suite: nightly`,
`test_phase: pull_request`.

## Write paths

- `.l9/pr-test-scope.json`
- `tests/actions/test_repository_verification_test_phase_nightly.py`
- `tests/actions/test_repository_verification_test_scope.py`
- this file

## Order of merging

1. #878, merged: a changed test that the time limit cuts is red.
2. #888: a repository's own fast tests run before the ones a change only reaches.
3. #887: this entry. Without #888, slow files can use up the 120 s first, and the check is then green
   after a few tests.
4. #879: the same entry for l9-repo-template. It needs neither #888 nor #887. It changes the same
   three files as #887, in other places, and the two merge without a conflict in either order.

## Acceptance criteria

- [ ] The entry equals the one of the other repositories without `relaxed`.
- [ ] No other repository's entry changes.
- [ ] The tests that pin the shipped policy name the entry and pass, alone and together with #888
      and #879.
- [ ] Every check at the live head is green.
- [ ] No test is skipped, weakened, deleted or quarantined.

## Known limit

Two slow test files there do not fit 120 s. A change to either is red until they are split.

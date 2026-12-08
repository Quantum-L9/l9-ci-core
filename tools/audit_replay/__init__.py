"""Historical audit replay benchmark (conformance-auditor-2026-12-08, lane C2).

Replays a versioned corpus of independently confirmed audit findings against
three arms -- existing CI alone, CI plus a DeepSeek audit, CI plus a Mistral
audit -- and reports, per arm, matched and unique reproducible findings, false
positives, inference cost, wall time and avoided downstream repair.

The harness runs outside required CI. Its default mode is ``--dry-run``:
deterministic fixture responses and no network. A model finding counts only
when it matches a confirmed finding that carries an executable witness; a
model's claim that a change is correct is never scored.
"""

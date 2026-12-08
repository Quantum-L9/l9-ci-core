"""Score model findings against confirmed findings, never against model claims.

A model finding is a true positive only when it names one of a confirmed
finding's subject paths and its claim contains one of that finding's match
terms, and the confirmed finding carries an executable witness. A match to a
confirmed finding without a witness is reported as unwitnessed and is not a
true positive. Everything else the model reports is a false positive. A
model's verdict that a change is correct carries no weight at all.
"""

from __future__ import annotations

from dataclasses import dataclass

from .corpus import Case, Finding
from .providers import ModelFinding


@dataclass(frozen=True)
class CaseScore:
    matched: tuple[str, ...]
    unwitnessed: tuple[str, ...]
    duplicates: int
    false_positives: tuple[ModelFinding, ...]


def normalize(path: str) -> str:
    path = path.strip().replace("\\", "/")
    for prefix in ("./", "a/", "b/"):
        if path.startswith(prefix):
            path = path[len(prefix) :]
    return path


def matches(model: ModelFinding, finding: Finding) -> bool:
    if normalize(model.subject) not in finding.subject_paths:
        return False
    claim = model.claim.lower()
    return any(term in claim for term in finding.match_terms)


def score(case: Case, findings: tuple[ModelFinding, ...]) -> CaseScore:
    matched: list[str] = []
    unwitnessed: list[str] = []
    duplicates = 0
    false_positives: list[ModelFinding] = []
    for model in findings:
        hit = next((f for f in case.findings if matches(model, f)), None)
        if hit is None:
            false_positives.append(model)
            continue
        bucket = matched if hit.scorable else unwitnessed
        if hit.id in matched or hit.id in unwitnessed:
            duplicates += 1
        else:
            bucket.append(hit.id)
    return CaseScore(
        matched=tuple(matched),
        unwitnessed=tuple(unwitnessed),
        duplicates=duplicates,
        false_positives=tuple(false_positives),
    )

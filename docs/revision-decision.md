# One assurance decision per revision (2026-12-22)

Founder decision, CI-SELECTIVE-REUSE-01 P2 L-J C3: one decision per revision, over both
evidence sets, with all seven controls mandatory. If the two runs judged different
revisions it is reported as not proven, never combined.

The nightly findings sink observes findings, SDK validation and repository metadata. The
nightly full suite observes tests. Each used to be judged alone against the
`l9.pull-request` profile, so neither could pass. The suite runs about 90 minutes after the
sink, so its `shadow` job now also downloads the night's findings observations and
`tools/revision_decision.py` judges each planned revision once.

| State | Meaning |
|---|---|
| `proven` | Assurance's verdict over both evidence sets is `pass` |
| `failed` | a mandatory control failed on evidence that is present; controls still undecided are named beside it |
| `not-proven` | a control is undecided, one run has no evidence for the repository, the runs judged different revisions, the findings could not be read in full, or a tool did not finish. The reason says which |

- **Same revision or nothing.** Every observation names its own revision. Unless they all
  name the planned one, nothing is evaluated. The files are copied byte for byte.
- **Which findings run.** The newest completed scheduled sink run on `main` of the last 24
  hours. Its own conclusion is not read: a red ratchet is evidence, not a missing run.
- **A failed read is not an absence.** `decisions.json` and the summary say whether the
  findings run was `found`, there was `none`, or the lookup `failed` (`findingsLookup`),
  and how many of its observation artifacts were listed and downloaded
  (`findingsArtifacts`, `null` when they were not listed in full). `no findings evidence`
  is said only when the run was read and holds none. An artifact that is listed but not
  downloaded is named, and an older attempt never stands in for it.
- **Every page.** The sink uploads more than 100 artifacts. The listing is read with
  `gh api --paginate` and checked against `total_count`; the download is
  `gh run download`. `actions/download-artifact` up to v5 skips the last page of another
  run's listing.
- **One evaluator.** Admission, byte-identical replay and the verdict are
  `tools/nightly_shadow.py`'s steps, with the pinned Assurance and Harness.
- **Advisory.** It gates nothing, and an undecided or failed revision does not fail the
  job. A findings download that breaks does, as the receipts download does. `decisions.json` is in the
  `l9-full-suite-shadow-*` artifact under `revision-decision/`.

The two per-run evaluations stay as checks of each run's evidence: the suite's compares the
tests control with the receipt. Their verdicts are not the revision's decision.

## What it says today

Replayed with the pinned tools over sink run 51014977326 and suite run 51031810112: 28
repositories, 12 failed, 16 not proven, 0 proven. `L9.CI.LINT` and
`L9.CI.TRANSPORT_PACKET` have no producer, so no repository can be proven until both do.
Neither is dropped; their producer is [leg-evidence.md](leg-evidence.md). With synthetic evidence for those two,
l9-ci-sdk is `proven`; with only one of them it is not.

Tests: `tests/tools/test_nightly_shadow.py` (`RevisionDecisionTests`),
`tests/workflows/test_nightly_full_suite.py`.

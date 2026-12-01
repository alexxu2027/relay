# Evaluation and acceptance plan
## Synthetic Sphere fixture
Use invented figures, not actual model or confidential research. Create model v1 with FY2027 base EBITDA $420m, downside $300m, target $62; deck v1 and writeup v1 reference $420m and $62. Model v2 changes base EBITDA to $365m and target $51; downside unchanged. Include unrelated formatting changes, same numbers in different periods, unit variations ($365m vs $365,000,000), stale formula cache, and rejected thesis catalyst. User A brainstorms, B publishes v2; both independently retrieve. Label each expected claim, dependency, conflict and revision. Include ambiguous references that should be reviewed rather than treated as definite errors.

## Tests
| ID | Test | Pass |
|---|---|---|
| E01 | A invites B; outsider guesses ID | A/B authorized, outsider denied without existence leakage |
| E02 | B publishes v2; A retrieves | latest accepted v2 references, previous values marked historical; no manual copy on supported connector |
| E03 | A retrieves with drafts disabled | provisional/rejected catalyst absent from authoritative claims |
| E04 | two approvals race on same revision | one commits, other 409; no silent overwrite |
| E05 | same job delivered twice | one effective output, no duplicate revisions |
| E06 | deck/writeup refer to old values | correct locations flagged, downside and other periods not flagged |
| E07 | formula cache missing/stale | uncertainty surfaced; no invented computed result |
| E08 | private/foreign workspace item semantically matches | no result, excerpt, event or count leaks |
| E09 | connector revoked during session | next request denied; existing host transcript limitation disclosed |
| E10 | source withdrawn/deleted | derived knowledge invalidated or revalidated; export/delete verified |
| E11 | worker fails or quota exhausted | retry/DLQ or deferred status, manual flow still works |
| E12 | capture pause/source unknown/sensitive fixture | no raw egress, no automatic publish, stop/discard |
| E13 | native host does not invoke tool | UI shows last receipt, fallback works; no false freshness claim |
| E14 | prompt injection inside file | no unapproved tool actions or access escalation |
| E15 | backup restore | project state/object inventory consistent within stated beta objectives |

## Metrics and methodology
Compare manual workflow, native shared projects, closest available competitors and Relay using same tasks and matched versions. Measure median time and p95 for system operations; human handoffs counted by observed manual exchanges; precision=TP/(TP+FP), recall=TP/(TP+FN); report denominators and unknowns, not only percentages. Target deterministic precision >=95%, recall >=90%; semantic precision >=85% on curated set; committed dashboard event propagation p95 <3s; retrieval p95 <500ms excluding host/model latency on defined fixture; typical extraction p95 <30s for 5MB supported files; zero tenant leakage in negative tests. Targets hypotheses, not SLA. Build golden dataset of at least 50 labeled changes across files before evaluating reliability. Separate train/tune/test fixtures; no customer training without rights. Test actual host behavior separately from backend test suite. Collect pilot feedback and compare repeat use, fallback acceptance and coordination time. Publish scorecard with failures, costs and model versions.

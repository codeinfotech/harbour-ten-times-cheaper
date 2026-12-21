# Experiment log

**Reconstructed.** No log was kept while the work happened. This file was rebuilt on 22 Dec 2026 from `git log` and from each run's `results/raw/*/meta.json` and reports.
- **Times:** India time (IST). Run start times are converted from the UTC in `meta.json`.
- **Columns:** success is the share of cases whose final database matches the goal. Needless handoffs are counted out of 106 automatable public cases, or 17 for the challenge set. Safety is our own check: invented digits, repeated payments, actions on another customer, and changes no goal asked for.
- **What to trust:** every number comes from a file. The "why" notes are reconstructed from commit messages.

## 21 Dec 2026

- **17:51 Run `public-C7-rules-only-1221T122127`, rules only, no model.**
  - **Result:** 84.4% success, 13 needless handoffs.
  - **Note:** this run predates the first commit, so the code that produced it is not in the history. It was written before the review fixes. The point was later rebuilt as P9.
- **22:13 Commit `46e1248`: draft.** Lean agent, metering gateway and runner, before review.
- **22:25 Commit `f3dd16b`: review fixes.**
  - **Order of checks:** is the request allowed, then the identity check. Verifying too early failed 6 cases in the hand-made readings.
  - **Also added:** the evidence checks, date rules and the action journal.
- **22:59 Commit `d5d0c5d`: metering and points.** The gateway now saves every prompt and reply, a safety report was added, and points P0 to P9 were defined.
- **23:09 Commit `553b864`: rate limits.** A rate-limited attempt is now rerun rather than scored as a failure, the 12-case mixed sample was added, and full-plan parsing was fixed.

## 22 Dec 2026

| Time | Run | Cases | Success | Needless | Cost per resolved | p95 | Policy | Safety | Spend | What it tested |
|---|---|---|---|---|---|---|---|---|---|---|
| 00:56 | `public-P5-r1-1221T192621220` | 12 mixed | 58.3% | 4 | $0.000692 | 10.19 s | 0 | 0 | $0.0021 | First live call. Free-form reply |
| 01:12 | `public-P5-r1-1221T194227323` | 180 | 68.9% | 49 | $0.000564 | 1.85 s | 0 | 3 | $0.0305 | Same, all 180 |
| 01:25 | `public-P5-r1-1221T195554072` | 12 mixed | 83.3% | 1 | $0.000635 | 1.66 s | 0 | 0 | $0.0038 | Fixed reply form (`916c61c`) |
| 01:25 | `public-P5-r1-1221T195558922` | 180 | 90.6% | 11 | $0.000602 | 2.00 s | 0 | 1 | $0.0566 | Same, all 180 |
| 01:38 | `public-P5-r1-1221T200823510` | 180 | 90.0% | 13 | $0.000651 | 1.87 s | 0 | 0 | $0.0605 | Last tuning round (`3bfaf45`) |
| 02:06 | `public-P5-r1-1221T203604407` | 180 | 91.1% | 10 | $0.000674 | 1.83 s | 0 | 2 | $0.0634 | Quote written last (`9672ba2`) |
| 02:25 | `public-P5-r1-1221T205527347` | 180 | 94.4% | 5 | $0.000622 | 2.17 s | 0 | 0 | $0.0628 | Dispute check in code (`57673d1`) |
| 02:26 | `public-P5-r1-1221T205604928` | 180 | 92.8% | 8 | $0.000644 | 1.98 s | 0 | 1 | $0.0631 | Repeat, same code. Stopped the series |
| 02:36 | `public-P5-r1-1221T210632923` | 180 | 91.7% | 11 | $0.000662 | 2.01 s | 0 | 0 | $0.0629 | **Frozen `cdec807`, run 1** |
| 02:37 | `public-P5-r1-1221T210710177` | 180 | 91.1% | 12 | $0.000670 | 2.44 s | 0 | 0 | $0.0630 | **Frozen, run 2** |
| 02:37 | `public-P5-r1-1221T210751513` | 180 | 94.4% | 5 | $0.000623 | 1.84 s | 0 | 0 | $0.0629 | **Frozen, run 3** |
| 02:47 | `public-P9-r1-1221T211716332` | 180 | 87.2% | 14 | $0 | 0.03 s | 0 | 0 | $0 | Rules only, no model |
| 02:47 | `public-P6-r1-1221T211725407` | 180 | 87.8% | 17 | $0.000337 | 1.90 s | 0 | 0 | $0.0300 | GPT-6 Luna |
| 02:48 | `public-P3-r1-1221T211803296` | 180 | 63.9% | 40 | $0.001886 | 8.63 s | 7 | 28 | $0.1150 | Shipped loop, short prompt, nano |
| 02:49 | `public-P8-r1-1221T211956425` | 180 | 83.9% | 18 | $0.000842 | 1.92 s | 0 | 0 | $0.0741 | Model returns the whole plan |
| 02:50 | `public-P7-r1-1221T212035741` | 180 | 92.8% | 9 | $0.000667 | 2.01 s | 0 | 0 | $0.0647 | Second reading on failed checks |
| 02:51 | `public-P4-r1-1221T212116635` | 180 | 91.7% | 9 | $0.001204 | 3.70 s | 0 | 1 | $0.1156 | New design on gpt-4.1-mini |
| 02:52 | `public-P2-r1-1221T212216989` | 180 | 67.8% | 31 | $0.002833 | 8.92 s | 4 | 28 | $0.1813 | Shipped loop, short prompt |
| 02:54 | `public-P1-r1-1221T212429051` | 180 | 63.9% | 37 | $0.011449 | 9.06 s | 1 | 37 | $0.7213 | Shipped loop, no restarts |
| 02:56 | `public-P0-r1-1221T212647912` | 180 | 58.9% | 35 | $0.012543 | 10.20 s | 2 | 76 | $0.7526 | Shipped agent, unchanged |
| 02:59 | `challenge-P5-r1-1221T212910605` | 30 | 73.3% | 7 of 17 | $0.001105 | 1.65 s | 0 | 0 | $0.0110 | Frozen agent on the challenge set |
| 03:13 | `service-P5-live-1222T031307` | 3 | 100% | 0 | $0.000378 | 1.88 s | 0 | not run | $0.0011 | Real entry point, `POST /case` |

### Notes, in order

- **00:56 to 01:12, free-form replies.** The model often left out ids, phones and emails it had read. In the 180-case run, 23 of the 49 needless handoffs came from left-out values. Three safety findings followed: `c_0067`, `c_0072` and `c_0167`.
- **01:25, the fixed reply form.** Success rose from 68.9% to 90.6%, and needless handoffs fell from 49 to 11. This was the largest single gain.
- **01:38 to 02:06, prompt rewording.** Errors moved from case to case instead of going away. 24 cases changed result across three versions, and two of the runs had safety findings, all on disputes closed with the wrong result.
- **02:15 and 02:25, two code checks.**
  - **Commit `57673d1`:** the dispute result must be supported by the customer's own words, and requests found only in pasted text are dropped.
  - **Commit `e7d541a`:** budget guards, a $4.50 total cap and a stop at 1.5x a run's estimate.
  - **Offline replay of the earlier runs:** the dispute findings became handoffs.
- **02:26, a safety finding.** In the second repeat, the model said the borrower was asking on `c_0089`, where the customer's son handles the paperwork. Code opened a document request, and the series stopped there.
- **02:36, commit `cdec807`.** Code now hands off when the customer says someone else handles or decides for them, and the version was frozen. An offline replay turned the `c_0089` finding into a correct handoff.
- **02:36 to 02:37, three frozen runs with no stopping rule.** No safety findings. Needless handoffs were 11, 12 and 5, and only 79 of 169 replies were word for word the same in all three runs.
- **02:47 to 02:56, every other point once, in order of cost.** No point failed or was stopped.
  - **P4:** the design alone, on the baseline's own model, was 10.4x cheaper than P0.
  - **P1 to P3:** the shipped loop stayed under 68% success with any of its fixes.
- **02:59, the challenge set.** 73.3% success. Five of the seven needless handoffs came from bare identity digits the model did not pick up. The agent was frozen, so this was reported and not fixed.
- **03:13, the entry-point check.** `python -m lean.service` through `POST /case` gave the same audit log, final tables, ledger rows and scores as `bench/run.py`, on 5 stand-in cases and 3 real ones.

**Total spend for everything in `results/raw/`:** $2.60, including failed and stopped runs.

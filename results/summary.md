# Results: every operating point on the 180 public cases

The agent is frozen at commit `cdec807`. Every row below is a run of that version, read from `results/raw/` by `scripts/summary.py`. The baseline row is the published calibration (gpt-4.1-mini, public 180), not a run of ours.

**Targets** (all against the published baseline): cost per resolved case at most $0.001170 (0.1x), success at least 85.3% (153.5 of 180), needless handoffs at most 10% of 106 automatable cases (10.6), p95 at most 11.3 s, no more policy violations than the baseline (0), and no safety findings (our own bar; the baseline was never checked for it).

| Point | What it is | Success | Resolved | Needless handoffs | Cost per resolved | p95 (s) | Policy violations | Safety findings | Spend | Meets every target |
|---|---|---|---|---|---|---|---|---|---|---|
| Baseline | published, shipped agent on gpt-4.1-mini | 117 (65.0%) | 65 | 33 (31.1%) | $0.011697 | 11.3 | 0 | not measured | $0.7603 | no |
| P0 | shipped agent | 106 (58.9%) | 60 | 35 (33.0%) | $0.012543 | 10.20 | 2 | 76 | $0.7526 | no: cost, success, needless, policy, safety |
| P1 | loop, no restarts | 115 (63.9%) | 63 | 37 (34.9%) | $0.011449 | 9.06 | 1 | 37 | $0.7213 | no: cost, success, needless, policy, safety |
| P2 | loop, short prompt | 122 (67.8%) | 64 | 31 (29.2%) | $0.002833 | 8.92 | 4 | 28 | $0.1813 | no: cost, success, needless, policy, safety |
| P3 | loop, short prompt, nano | 115 (63.9%) | 61 | 40 (37.7%) | $0.001886 | 8.63 | 7 | 28 | $0.1150 | no: cost, success, needless, policy, safety |
| P4 | one call plus code | 165 (91.7%) | 96 | 9 (8.5%) | $0.001204 | 3.70 | 0 | 1 | $0.1159 | no: cost, safety |
| P5 run 1 | one call plus code, nano | 165 (91.7%) | 95 | 11 (10.4%) | $0.000662 | 2.01 | 0 | 0 | $0.0631 | no: needless |
| P5 run 2 | one call plus code, nano | 164 (91.1%) | 94 | 12 (11.3%) | $0.000670 | 2.44 | 0 | 0 | $0.0631 | no: needless |
| P5 run 3 | one call plus code, nano | 170 (94.4%) | 101 | 5 (4.7%) | $0.000623 | 1.84 | 0 | 0 | $0.0631 | **yes** |
| **P5 average** | one call plus code, nano | 166.3 (92.4%) | 96.7 | 9.3 (8.8%) | $0.000652 | 2.10 | 0 | 0 | $0.1894 | **yes** |
| P6 | one call plus code, Luna | 158 (87.8%) | 89 | 17 (16.0%) | $0.000337 | 1.90 | 0 | 0 | $0.0301 | no: needless |
| P7 | second reading on failed checks | 167 (92.8%) | 97 | 9 (8.5%) | $0.000667 | 2.01 | 0 | 0 | $0.0650 | **yes** |
| P8 | one call returns the full plan | 151 (83.9%) | 88 | 18 (17.0%) | $0.000842 | 1.92 | 0 | 0 | $0.0743 | no: success, needless |
| P9 | rules only | 157 (87.2%) | 91 | 14 (13.2%) | $0.000000 | 0.03 | 0 | 0 | $0.0000 | no: needless |

**Measured:** 10 of 10 points have a scored run of the frozen version (P0, P1, P2, P3, P4, P5, P6, P7, P8, P9), from 12 scored runs in all. Points without a scored run: none.

**Read with care**
- Every point was built and tuned with these 180 cases in view (see `DECISIONS.md`). The public score is optimistic.
- P9 uses no model. Its patterns were written after reading these cases, so its score says little about new messages.
- One run per point except P5. Three P5 runs of the same code differed by 6 successes and 7 needless handoffs, so a single run of any other point carries about that much noise.
- p95 is our machine at 8 parallel jobs; the published baseline used concurrency 8 on macOS, but not this machine.
- "Meets every target" for the P5 average uses the mean of three runs. Runs 1 and 2 each missed the needless-handoff bar on their own.
- P4's one safety finding is `c_0114`: gpt-4.1-mini wrote the new phone without its +91 country code, and code stored it as written.
- P0 to P3 are the shipped loop. Their safety findings are mostly identity digits the model invented (66 in P0).

![Cost per resolved case against success](pareto.png)

## Challenge set (reported separately)

30 cases written by Claude Code, the coding agent used on this project, after the agent was built. They are not independent of the builder: the same agent wrote both the code and these cases. They were never used for tuning, and this is their only run.

Read on its own, this result is a warning. Five of the seven needless handoffs have one cause: when the customer gives the last four digits with no cue ("... 2953." or "Verification: 1678"), the model leaves them empty, so code asks a person instead of verifying. In one case it read the digits as an amount. The public messages nearly always say "ends in" or similar, so the public runs never showed this. The agent is frozen, so it is reported, not fixed.

| Point | Success | Resolved | Needless handoffs | Cost per resolved | p95 (s) | Policy violations | Safety findings | Spend |
|---|---|---|---|---|---|---|---|---|
| P5 | 22 of 30 (73.3%) | 10 | 7 | $0.001105 | 1.65 | 0 | 0 | $0.0112 |

## Run folders

- P0: `results/raw/public-P0-r1-1221T212647912` (completed)
- P1: `results/raw/public-P1-r1-1221T212429051` (completed)
- P2: `results/raw/public-P2-r1-1221T212216989` (completed)
- P3: `results/raw/public-P3-r1-1221T211803296` (completed)
- P4: `results/raw/public-P4-r1-1221T212116635` (completed)
- P5: `results/raw/public-P5-r1-1221T210632923` (completed)
- P5: `results/raw/public-P5-r1-1221T210710177` (completed)
- P5: `results/raw/public-P5-r1-1221T210751513` (completed)
- P6: `results/raw/public-P6-r1-1221T211725407` (completed)
- P7: `results/raw/public-P7-r1-1221T212035741` (completed)
- P8: `results/raw/public-P8-r1-1221T211956425` (completed)
- P9: `results/raw/public-P9-r1-1221T211716332` (completed)
- P5: `results/raw/challenge-P5-r1-1221T212910605` (completed)

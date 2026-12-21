# Write-up: Harbour, ten times cheaper

## The problem

Harbour is a loan-servicing agent. The task was to cut its cost per **resolved** case 10x without losing quality, breaking policy or getting slower. A case counts as resolved only when it ends right and no person had to step in. Every failed or handed-off case still adds to the cost.

## The approach

The shipped agent re-sends its whole policy and 14 tool schemas on every step, and lets the model choose tools. That took 3.7 calls per case. Only one part of the job needs language: what is the customer asking for? So:
- **One small model call** reads the message into a fixed form.
- **Code checks every value against the customer's own words,** outside pasted text, and applies the policy.
- **Anything doubtful goes to a person,** with a reason code.

## The result

On the 180 public cases, the frozen agent was compared with our own run of the shipped agent. The agent is P5: `gpt-5.4-nano`, reasoning off, at commit `cdec807`, averaged over three runs.

| Target | Bar | Result |
|---|---|---|
| Cost per resolved case | 0.1x the baseline, at most $0.00117 | **$0.000652**, 19x cheaper than our shipped-agent run |
| Success | at least 85.3% | **92.4%** |
| Needless handoffs | at most 10% of 106 | **8.8%** on average. Two of the three runs were over the bar on their own, at 11 and 12 |
| p95 latency | at most 11.3 s | **2.1 s** |
| Policy violations | no more than the baseline | **0** |
| Measured points | at least 8 | **10**, plus earlier versions, all in `results/pareto.jsonl` |

The design alone, on the baseline's own model (P4), was 10.4x cheaper. The cheaper model gave the rest.

## Three trade-offs

1. **Caution costs handoffs.** The agent never acts on a value the customer did not write, so doubt becomes a handoff, never a wrong action. Needless handoffs are the tightest bar as a result, and they varied from 5 to 12 between identical runs.
2. **Policy in code is fixed.** Code makes the agent cheap, testable and the same every time. But it only covers what was foreseen: side questions such as "what do I still owe" are ignored, and some new wording is missed.
3. **The cheapest model is not the safest choice.** GPT-6 Luna halved the cost again, but went over the handoff bar (17 of 106). Nano meets the bars, but it shuts down on 1 April 2027.

## What did not work

- **Free-form replies:** 68.9% success. The model kept leaving out values it had read. A fixed form fixed it.
- **Rewording the prompt:** errors moved from case to case instead of going away. Code checks removed the safety findings.
- **Asking for the shortest quote:** it cut the answer out of the quote.
- **A second reasoning call when checks fail (P7):** no gain.
- **Letting the model plan the steps (P8):** cost more and scored 83.9%.
- **The shipped loop with every cheap fix (P1 to P3):** never passed 68% success, and the cheaper it got, the more policy violations it made.

## Limits

- **Built with the public cases in view.** Their score is optimistic.
- **Weaker on new cases.** On 30 new cases, written by Claude Code (which also wrote the agent), success was 73.3%. Most of the misses came from identity digits given with no cue.
- **Disclosure:** Claude Code wrote almost all the code, Claude in chat reviewed the work, and Aryan made the decisions.

**More detail:** [DECISIONS.md](DECISIONS.md) covers the decisions, what was tuned on the public cases and the disclosure. [results/summary.md](results/summary.md) has every point, and [MEMO.md](MEMO.md) is for the CFO. [PRODUCTION.md](PRODUCTION.md) covers the rollout.

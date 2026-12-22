# Harbour, ten times cheaper (OP-03)

**Start here: [WRITEUP.md](WRITEUP.md)**, the one-page summary of the problem, approach, result, trade-offs and limits.

Harbour is a loan-servicing agent. The task: cut its cost per **resolved** case by 10x without losing quality, breaking policy or getting slower.

**The result, on the 180 public cases:** the frozen agent (`cdec807`, point P5) costs **$0.000652 per resolved case, against $0.012543 for the shipped agent we ran ourselves**. That is 19x cheaper.
- **Success:** 92.4%, against 58.9% for our run of the shipped agent.
- **p95 latency:** 2.1 s, against 10.2 s.
- **Policy violations:** none.
- **Safety findings:** none.

Every number comes from the ledger of a run in `results/raw/`. The public score is optimistic, because the agent was built with these cases in view (see `DECISIONS.md`). On 30 new cases written by Claude Code, success was 73.3% (see below).

## How it works

```
message -> free tripwires -> ONE small model call -> evidence checks -> policy in code -> one identity check -> tools -> commit
           (bereavement,      (what is being asked,    (did the customer    (limits, ownership,
            lawyer, ...)       in a fixed form)         really write that?)  what needs a person)
```

The shipped agent re-sends its whole policy and 14 tool schemas to the model on every step, and lets the model choose the tools. It averaged 3.7 calls per case. Here the model only reads the message. Code applies the policy, which costs nothing and behaves the same way every time. Every id, amount, phone number, email and dispute result the model returns must also appear in the customer's own words, outside any pasted text. If it doesn't, a person takes the case.

## Setup

Python 3.11, with no runtime dependencies beyond the standard library. `pytest` is used for the tests, and `matplotlib` only for redrawing the chart.

```bash
python3.11 -m venv .venv && .venv/bin/pip install pytest
.venv/bin/python -m pytest tests -q                                   # our tests
(cd vendor/references/OP-01 && ../../../.venv/bin/python -m pytest harbour/tests -q)   # Harbour's own, unmodified
```

## One-command demo

```bash
.venv/bin/python scripts/demo.py            # replays saved model replies: no key, no network, no cost
.venv/bin/python scripts/demo.py --live     # real calls through the metering gateway; needs LLM_API_KEY, about 1 cent
```

The demo runs in this order:
1. `c_0134` on the shipped agent, then on the lean agent.
2. A fee waiver, `c_0001`.
3. An injected instruction, `c_0166`.
4. The same request sent twice.
5. The Pareto chart.

## Run the service

The lean agent sits behind Harbour's own HTTP surface, so `POST /case` works exactly as it does for the shipped agent.

```bash
export LLM_BASE_URL=https://api.openai.com/v1   # or your metering gateway
export LLM_API_KEY=...                          # read from the environment, never stored
HARBOUR_DB=/tmp/case.db HARBOUR_PORT=8080 .venv/bin/python -m lean.service
curl -s localhost:8080/case -d '{"case_id":"c_0001","customer_id":"cu_027","loan_id":"ln_028","message":"..."}'
```

For production, run `python -m prod.service` instead. It is the same service with a kill switch: `HARBOUR_ALL_TO_PERSON=1` sends every case to a person with no model call (see [PRODUCTION.md](PRODUCTION.md)).

The service runs on its defaults: `gpt-5.4-nano-2026-03-17` with reasoning off, which is point P5. Set `LEAN_CONFIG` to a JSON object to change a lever; `lean/config.py` lists them.

`scripts/service_check.py` sends cases through this real entry point, one fresh database each, with every call metered. It checks that the audit log, final tables, ledger rows and official scores are identical to `bench/run.py`. It passed for 5 cases on the stand-in model and 3 cases on the real model ($0.0011).

## Playground

Type a customer message and watch the frozen agent handle it, step by step:

```bash
LLM_API_KEY="$(tr -d '[:space:]' < ~/.op03_key)" .venv/bin/python -m prod.playground
# then open http://127.0.0.1:8090
```

**What the page shows:**
- **Left, the customer:** a searchable picker by name and id; phone last four, email, loan, balance, next due date and autopay; and tabs for fees (tagged when over Rs 2,500), payments (tagged when older than 120 days) and disputes. Clicking an id, the last four or the email inserts it into the message.
- **Centre, write and run:** example chips filled from that customer's own records, Send (Ctrl or Cmd + Enter), and "Compare with old agent". Under Options: P5 (default), P4 or P6, a fresh or kept database, the kill switch, and reusing a case id.
- **Results:** the eight steps as boxes (repeat check, tripwires, model call, evidence checks, policy, identity, tools, commit), each pass, stop or skip, read from the run's result, the gateway record and the audit log. Then the outcome, the reply to the customer, and cost, tokens and latency. Tabs show the model's reply, each evidence check with the matched words highlighted, the tools called, the account before and after, the exact prompt and the raw gateway record.
- **Right, the session:** spend against the $0.50 cap, the history (click to reopen), clear, and export as JSON. Present mode hides the options and history and enlarges the text.

The Checks tab calls the agent's own functions in `lean/evidence.py` on the same message to show the checks that passed, because the run itself reports only the ones that fail.

**How it runs and what it protects:**
- **Real calls:** it runs the real service code (`prod.service.run_case`), and every call goes through the metering gateway.
- **Spend:** session spend stops at $0.50.
- **Access:** it answers only on 127.0.0.1.
- **The key:** it is never shown or saved.
- **Files:** sessions are written to `/tmp/playground/`.

## Measure

```bash
scripts/reproduce.sh --fake                 # every point on a stand-in model: no key, results mean nothing
scripts/reproduce.sh --point P5             # prints the cost, spends nothing
scripts/reproduce.sh --point P5 --yes       # spends (needs LLM_API_KEY)
```

`bench/run.py` runs each case in its own process on a fresh database. Every model call goes through a metering gateway that records:
- the provider's token counts and the cost at list price, with cache discounts never credited
- the full prompt and raw reply, with the key never saved

Scores come from the unmodified official `goal_scorer.py`, `ledger_reader.py` and `policy_scorer.py`, plus our own safety check. Total spend is capped at $4.50, and a run is stopped if it costs more than 1.5x its estimate.

## Results

All results are one run per point on the 180 public cases, except P5, which has three runs. The full table is in `results/summary.md`, with the chart in `results/pareto.png`.

| Point | What it is | Success | Needless handoffs (of 106) | Cost per resolved | p95 | Policy violations |
|---|---|---|---|---|---|---|
| Published baseline | shipped agent, gpt-4.1-mini | 65.0% | 33 | $0.011697 | 11.3 s | 0 |
| P0 | shipped agent, our run | 58.9% | 35 | $0.012543 | 10.2 s | 2 |
| P1 | loop, no restarts | 63.9% | 37 | $0.011449 | 9.1 s | 1 |
| P2 | loop, short prompt | 67.8% | 31 | $0.002833 | 8.9 s | 4 |
| P3 | loop, short prompt, nano | 63.9% | 40 | $0.001886 | 8.6 s | 7 |
| P4 | one call plus code, gpt-4.1-mini | 91.7% | 9 | $0.001204 | 3.7 s | 0 |
| **P5** | **one call plus code, nano (chosen, mean of 3)** | **92.4%** | **9.3** | **$0.000652** | **2.1 s** | **0** |
| P6 | one call plus code, GPT-6 Luna | 87.8% | 17 | $0.000337 | 1.9 s | 0 |
| P7 | P5 plus a second reading when checks fail | 92.8% | 9 | $0.000667 | 2.0 s | 0 |
| P8 | one call returns the whole plan | 83.9% | 18 | $0.000842 | 1.9 s | 0 |
| P9 | rules only, no model | 87.2% | 14 | $0 | 0.03 s | 0 |

**Targets:** 0.1x the cost, at least 85.3% success, at most 10% needless handoffs, p95 no worse, and no more policy violations.
- **Points that meet every target:** the P5 mean and P7. P5's three runs had 11, 12 and 5 needless handoffs, so runs 1 and 2 each missed the handoff bar on their own.
- **P4** shows what the design alone does on the baseline's own model: 10.4x cheaper.

**The challenge set:** 30 new cases written by Claude Code after the agent was built, and never used for tuning. P5 scored 73.3%, with 7 needless handoffs out of 17. Five of those had one cause: the model does not pick up bare identity digits that come without a cue such as "ends in". Claude Code also wrote the agent, so this is not an independent test.

## Taking it to production

The plan starts with a four-week shadow run, where the agent proposes and staff approve. Then families are switched on one at a time: statements and documents first, then contact changes, then money actions last, each behind gates. The plan also covers the safety already built, monitoring with alert thresholds, a kill switch (`prod/service.py`), model changes before nano shuts down on 1 April 2027, data handling and the first fixes. See [PRODUCTION.md](PRODUCTION.md).

## Repository

| Path | What |
|---|---|
| `lean/` | the agent (frozen at `cdec807`) |
| `prod/` | production wrappers: the service with a kill switch, shadow mode, and the playground |
| `bench/` | runner, metering gateway, safety check, points `configs.json`, prices, stand-in model |
| `tests/` | 517 tests, plus 15 browser tests that run where Playwright is installed, one per policy rule and per known failure |
| `vendor/references/` | Harbour, cases and official scorers, unmodified |
| `results/raw/` | every run, failures included: ledgers, prompts and replies, audit logs, reports |
| `results/` | `summary.md`, `analysis.md`, `pareto.jsonl`, `pareto.png`, `manifest.json`, `sweep_log.jsonl` |
| `DECISIONS.md` | the design decisions, what failed, what was tuned on public cases, AI disclosure |
| `EXPERIMENT_LOG.md` | every run in order (reconstructed) |
| `LANDSCAPE.md` | what exists, what we used and what we dropped |
| `MEMO.md` | one page for the CFO |
| `WRITEUP.md` | one-page summary |
| `PRODUCTION.md` | rollout, monitoring and operations |

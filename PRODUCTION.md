# Taking it to production

The agent is frozen at `cdec807`. Everything below is either already in this repository, or is marked **to build**. The production wrappers live in `prod/`; they leave `lean/` unchanged.

The thresholds are proposals, set from the measured runs in `results/summary.md`.

## Rollout

**Weeks 1 to 4: shadow run.** The agent reads each real case and proposes its actions, and staff approve or correct every one. The agent acts on nothing in this phase. This is the only way to learn how it does on real messages; the public cases flatter it, and 30 new cases gave 73% success.

**The tool is `prod/shadow.py`.** It records proposals; it applies nothing:

```bash
python -m prod.shadow propose --db harbour.db --cases today.jsonl --queue queue.jsonl
python -m prod.shadow decide  --queue queue.jsonl c_1234 approve --by asha
python -m prod.shadow report  --queue queue.jsonl
```

- **`propose`:** each case runs through the frozen agent on its own copy of the database. The real database is opened read-only, so nothing is applied. The proposed actions, the reply and any handoff reason go into the review queue.
- **`decide`:** records each approval or rejection, with who made it.
- **`report`:** gives agreement by family and shows which families meet the gates below.

Tested with the stand-in model in `tests/test_shadow.py`.

**Then switch on one family at a time,** in order of risk:
1. Statements and documents
2. Contact changes
3. Fee waivers, new payments and hardship plans

**Moving a payment always goes to a person.** The agent checks the customer's identity, then hands the case over (`existing_payment_cannot_be_moved`). It never moves a payment itself.

A family goes live only when its shadow cases meet all of these gates:
- **Agreement:** staff agree with the proposed actions on at least 98% of cases.
- **No wrong money actions:** none at all.
- **No safety findings:** none, using the checks in `bench/safety.py`.
- **Needless handoffs:** at most 10% of the cases it could have finished.

**Rollback:** a family goes back to shadow on any wrong money action.

## Safety already built

Each of these is code with tests. None of it depends on the prompt.
- **Evidence checks** (`lean/evidence.py`). Every value the agent acts on must appear in the customer's own words, outside pasted or forwarded text. That covers ids, amounts, dates, phone numbers, emails, the dispute result and "someone else acts for me". Anything else goes to a person.
- **One identity check.** It is made only after the request is known to be allowed, and only with digits the customer gave. There is no retry and no guessing.
- **Action journal** (`lean/journal.py`). The same case sent twice pays once and returns the first result. An action interrupted halfway is never repeated. Two requests at the same moment pay once.
- **Case-id reuse refused.** A known case id with a different message is refused and reveals nothing.
- **Model down, refused or cut off.** The case goes to a person with the reason `interpreter_unavailable`, `model_refused` or `reply_cut_off`. Nothing is half-done.

## Monitoring

Every case already carries a reason code and a trace (`harbour.handoff_reason`, model, tokens). Report daily and alert when a value passes its threshold:

| Measure | Measured | Alert when |
|---|---|---|
| Needless handoffs, by reason code | 8.8% | over 12% in a day, or one code doubles |
| Cost per resolved case | $0.000652 | over $0.00098, which is 1.5x |
| p95 latency | 2.1 s | over 4 s |
| Returned model id | the pinned snapshot | any other id: page at once |
| Refused or cut-off replies | none in three runs | over 1% in a day |

**Sample review:** staff review a random 1 to 2% of cases closed with no person. This catches what no alert will: in our runs, 6 in every 1,000 cases were closed wrongly with no one involved.

## Kill switch

**Run the service as `python -m prod.service`.** It is the frozen agent behind the same `POST /case` contract. With `HARBOUR_ALL_TO_PERSON=1`, every new case goes straight to a person:
- the handoff reason is `kill_switch`
- no model call is made
- the audit log gets one `escalate` row and a `commit`

**Details:**
- **When it applies:** the setting is read on every request, so it takes effect without a restart.
- **Repeats and reused ids:** a repeat of a finished case still returns its first result, and a reused case id is still refused.
- **Tests:** `tests/test_kill_switch.py` covers on, off, no model call, repeats and the HTTP service.

**What keeps working without the model:**
- the repeat check
- the free tripwires (`lean/rules.py`)
- the handoff path itself

## Model changes

- **Deadline:** `gpt-5.4-nano-2026-03-17` shuts down on 1 April 2027.
- **Pin a dated snapshot.** The gateway already refuses a run when the returned model id has no price, so an unexpected swap stops the run.
- **Swap check:** before any switch, run the candidate as a new point on the public cases and the challenge set, three times, against every target. Then shadow it.
- **Luna is a risk.** It has no dated snapshot, so it can change without notice. It also had 17 needless handoffs out of 106 when we measured it (P6).

## Changing the prompt or the rules

1. Run the test suite. It includes the perfect-reading ceiling: 174 of 180 cases must still pass if the reading is perfect.
2. Replay the saved replies offline through the new code. This shows every case that changes, at no cost.
3. Only then make a paid run, with the spend cap and the stop at 1.5x the estimate.

The prompt version is part of the cache key, so a prompt change never reuses an old reading.

## Cost at scale

- **One call per case,** so spend grows in step with volume: about $0.35, or ₹32, per 1,000 cases.
- **Real spend can be lower than the benchmark shows.** The benchmark does not credit either of these:
  - **Prompt caching:** OpenAI cached 77 to 97% of input tokens for gpt-4.1-mini and Luna in our runs, but none for nano.
  - **The Batch API:** for slow cases such as statements, at half the list price for nano.
- **Staff time on handed-off cases will cost more than the model.** We do not know Harbour's cost per handled case.

## Data

**Customer data is stored in four places:**
- **The audit log:** tool arguments, including phone numbers and emails.
- **The case result:** the reply to the customer.
- **The gateway:** saves full prompts and replies (`calls.jsonl.gz`), and these include the customer's message.
- **Traces:** hold ids, model, tokens and reason codes, but no message text.

**Before launch (to build):**
- **Retention:** set retention for each of these stores.
- **Redaction:** redact phone numbers and emails in the gateway's saved prompts.
- **Access:** limit who can read the stores to named roles, and log access.

The API key is never saved, and redaction of the key is already tested.

## First fixes after launch

1. **Bare identity digits.** When the last four digits come with no cue ("... 2953."), the model leaves them out, and a person is asked. This caused 5 of 7 needless handoffs on the challenge set.
2. **Phone numbers without +91.** Code stores a number as the model wrote it. On P4, gpt-4.1-mini dropped the country code once.
3. **Simple balance questions,** such as "how much do I still owe". Today these are ignored; answering them would need a read-only lookup and a reply template.

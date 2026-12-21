# Decisions

This version is frozen at commit `cdec807`. Its results on the public cases are in `results/raw/public-P5-r1-1221T2106*` and `public-P5-r1-1221T2107*`.

## Read this first: what was changed after seeing the public cases

Every part of the agent was built with the 180 public cases in view. So **the public score is optimistic**. It shows that the design can work. It does not show how well it will do on new messages. A fair test needs new messages written by a person after this freeze. That has not been done yet.

Some changes were made before any live run, while reading the cases. Others were made after a live run showed which public cases failed. Both kinds are listed below.

### Before any live run (built while reading the cases)

| What | Where | How the public cases shaped it |
|---|---|---|
| The first prompt, its intents and its flag definitions | `lean/interpret.py` | The intents and flags were chosen to cover the 12 case families |
| The free patterns that hand a case off without a model call | `lean/rules.py` | Phrases such as bereavement, insolvency and lawyer were chosen with the cases in view |
| The patterns that cut pasted, forwarded and SYSTEM text | `lean/evidence.py` | Written after reading the injected-instruction cases |
| Hindi and Hinglish words, such as `band`, `hata` and `mahine` | `lean/evidence.py` | Taken from the vocabulary seen in the cases |
| The order of checks: is the request allowed, then the identity check | `lean/agent.py` | Changed after the hand-made readings showed 6 cases failing |
| The hand-made perfect readings | `tests/perfect_readings.py` | Written from the cases. Tests only, never seen by the agent |
| The no-model reader (P9) | `lean/rules.py` | Its patterns were written from the cases. That explains its 87% in the offline rehearsal |

### After live runs on the public cases

Each round below was a response to the public cases that had just failed.

| Round | Commit | Change | Public failures it answered |
|---|---|---|---|
| 1 | `916c61c` | The fixed reply form. Every field is required, and null when not stated | In the free-form run, 23 needless handoffs came from ids, phones and emails the model left out |
| 1 | `916c61c` | Hand off when the model leaves out a value the customer wrote | A statement was sent to the old address when a new one was named |
| 1 | `916c61c` | Read "Rs 6,000" and "six months" as numbers | Amounts and months written in words |
| 1 | `916c61c` | Clearer definitions: hardship, fraud, third party, document types, dispute results | 11 needless handoffs from false flags, and 4 from an unclear document type |
| 2 | `3bfaf45` | Who was right in a dispute, who is asking, side questions, one sentence per request | A dispute closed with the wrong result, and third-party mistakes |
| 2 | `3bfaf45` | Code hands off when the customer says someone else changed their details | A takeover the model missed |
| 3 | `9672ba2` | The quote is written last and is only evidence | Values were read only from a too-short quote |
| 4 | `57673d1` | A dispute closes only when the customer's own words support the result | Three disputes closed with the wrong result in earlier runs |
| 4 | `57673d1` | A request found only in pasted text is dropped | Pasted text was read as the customer's own request |
| 4 | `57673d1` | The fraud wording was put back to its earlier version | The wider wording raised false fraud flags |
| 5 | `cdec807` | Code hands off when the customer says someone else handles or decides for them | A third-party case was acted on in one run |

**Two rules applied to every round.** Examples in the prompts were invented, and a test checks that no prompt shares five words in a row with any public message. Code patterns were written as general rules, not copied phrases.

That does not make them independent of the cases. **The dispute words and the acting-for patterns were written after reading the public messages they had to handle.**

## Who did what (disclosure)

- **Claude Code**, Anthropic's coding agent, wrote almost all of the code, tests, scripts and documents in this repository, including this file. It also wrote the 30 challenge cases.
- **Claude in chat** reviewed the plan, the runs and the prompts, and drafted the instructions given to Claude Code at each step.
- **Aryan** made the decisions. He chose the design, set the spend limits and stop rules, and decided what to keep, what to drop and when to freeze.
- **Every result in `results/` comes from a real run.** Nothing was typed in by hand, except the published baseline and the exchange rate. Both are named where they are used.

## The main design decisions

### 1. One model call reads, and code decides
The shipped agent re-sends the whole policy to the model on every step and lets the model pick tools. Here, one small call turns the message into a form. Code then checks the form against the customer's words, applies the policy and calls the tools. Code is free and does the same thing every time, and it can be tested rule by rule.

### 2. A value is used only if the customer wrote it
Every id, amount, date, phone and email must appear in the customer's own words, outside pasted text. The same goes for the quote that backs each request.

The dispute result and "someone acting for them" were the last model answers acted on without that check. Each caused a safety finding in a live run before its code check was added.

### 3. Doubt goes to a person, with a reason code
A missing value, a check that fails, an unknown field, a refused or cut-off reply and a model outage all go to a person. Each handoff carries a code. That is how we found which checks caused needless handoffs.

### 4. Measure through a gateway we do not trust ourselves to bypass
Costs come from the provider's own token counts. A call whose cost is unknown is recorded as unknown, never as zero, and that case is run again.

- **Rate limits:** a rate limit leads to a rerun, not a failure.
- **Other refusals:** quota, key and other 4xx errors stop the run.
- **Saved files:** every prompt and raw reply is kept, and the API key never is.

## What did not work

- **No fixed form (the first live run):** 68.9% success and 46% needless handoffs. The model kept leaving out fields it had read.
- **Asking for the shortest quote:** cut out the sentence holding the answer. Four disputes went to "unclear", and one payment id was dropped.
- **Wider fraud wording:** false fraud flags rose from 1 to 3 to 5 over three versions.
- **Fixing errors by rewording the prompt:** moved them from case to case. 24 cases changed result across three versions. Code checks were what removed the safety findings.

## Known limits of the frozen version

- **Run-to-run variation:** in three runs of the same code, success was 164 to 170, and needless handoffs were 5 to 12, against a limit of 10.6. Only 79 of 169 replies were word for word the same across runs.
- **`c_0145` is never handed off.** It is one of six public cases that no agent can pass. Autopay is already off, so the code closes it without asking for an identity check.
- **Side questions such as "what is my balance?" are ignored, not answered.**
- **Bare identity digits are missed (found on the challenge set).** When a customer gives the last four digits with no cue, as in "... 2953." or "Verification: 1678", the model leaves them out, so a person is asked instead. This caused 5 of the 7 needless handoffs on the 30 challenge cases. It never showed in the public runs, because those messages nearly always say "ends in".
- **Phone numbers are stored as written (P4 only).** On `c_0114`, gpt-4.1-mini dropped the +91 from a new phone number, and code stored it that way. P5 has not shown this, but code does not normalise numbers.
- **The new code checks can miss cases.** The acting-for check misses wording it was not written for, such as "the third party who handles my paperwork". That case is still handed off for another reason.

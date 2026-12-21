# Landscape: what exists, what we used, what we dropped

Five common ways to cut what an LLM agent costs. For each one: what we did, and the evidence from our own runs. All runs were on the 180 public cases, and every figure comes from `results/raw/`.

## 1. Prompt caching

- **What it is:** providers store the start of a long prompt and charge less for it when it is sent again. Separately, an application can store answers and reuse them.
- **What we found:**
  - **OpenAI caches already.** It cached 82% of the shipped agent's input tokens (P0), 77% for P4 and 97% for GPT-6 Luna (P6), but none of nano's (P5).
  - **The benchmark ignores it.** It does not credit cache discounts, so every cost we report is at the full list price.
  - **Our own exact-match cache has nothing to hit here.** All 180 public messages are different, so it would never hit on this set and was not used in any measured point. It stores only what a message *means*, keyed by the exact message, the prompt version and the model. It never stores what to do, so a stale entry cannot approve a payment, and account state is read live every time.
- **What we dropped:** a cache that matches messages by similarity. It could return the reading of a *different* message that looks alike, such as another fee id. The saving would need the guard we were trying to avoid.

## 2. Model routing and cascades

- **What it is:** send each request to the cheapest model likely to get it right, and escalate only when needed.
- **The literature:**
  - **FrugalGPT** (Chen, Zaharia and Zou, 2023, arXiv 2305.05176) learns a cascade over several LLM APIs. It reports matching GPT-4's performance "with up to 98% cost reduction".
  - **RouteLLM** (Ong et al., 2024, arXiv 2406.18665) trains routers on preference data to choose between a strong and a weak model. It reports costs cut "by over 2 times in certain cases" without losing quality.
- **What we tried:** a cascade triggered by free code checks rather than a learned router. P7 sends a second, reasoning call only when the first reading fails its evidence checks.
  - **It rarely triggered:** the second call ran on only 4 of 180 cases. Cost was $0.000667 per resolved case, against $0.000652 for P5. Success was 92.8% against 92.4%, which is within the noise between runs.
- **What we dropped:** a learned router. It needs labelled traffic we do not have. In this design the checks already catch the bad readings for free, and a person is cheaper and safer than a second model for the few that remain.

## 3. Structured outputs

- **What it is:** the provider forces the reply to follow a JSON schema.
- **What we used:** a strict schema in which every field is required and set to null when the customer did not state it.
- **The evidence:** this was the largest single gain in the project, comparing the same model before and after.
  - **Success** rose from 68.9% to 90.6%, and needless handoffs fell from 49 to 11.
  - **Why:** in free form the model kept leaving out ids and contact details it had read.
- **The limit:** the form makes a reply well-formed, not true. The model still chose the wrong dispute result or the wrong speaker in some runs. Those were fixed by code checking each value against the customer's words, not by the form.

## 4. Small models for extraction

- **What it is:** use a small, cheap model only to turn text into fields, rather than to reason about the whole task.
- **What we used:** `gpt-5.4-nano-2026-03-17` with reasoning off, for reading only.
- **The evidence, from points that change one thing at a time:**
  - **The model matters less than the design.** The new design on the baseline's own model, gpt-4.1-mini (P4), was 10.4x cheaper than the shipped agent (P0). Moving it to nano (P5) gave another 1.8x at the same quality: 91.7% against 92.4%.
  - **The cheapest model cost quality.** GPT-6 Luna (P6) halved the cost again, to $0.000337, but needless handoffs rose to 17, above the bar.
  - **Code alone fell short.** A no-model rules reader (P9) reached 87.2%, but its patterns were written after reading these cases.
- **The risk we keep:** nano shuts down on 1 April 2027, and the replacement we measured (Luna) misses the handoff bar. On 30 new cases, nano did not pick up identity digits written without a cue, a gap that never showed on the public set.

## 5. Agent frameworks and tool-calling loops

- **What it is:** let the model choose tools step by step in a loop. LangChain, LlamaIndex and the provider agent SDKs all package this pattern.
- **What we dropped:** the loop itself. We tested the shipped loop with every cheap fix applied:

  | Point | Change | Cost per resolved | Success | Policy violations |
  |---|---|---|---|---|
  | P1 | no restarts | $0.011449 | 63.9% | 1 |
  | P2 | short prompt | $0.002833 | 67.8% | 4 |
  | P3 | nano | $0.001886 | 63.9% | 7 |

  - **No version reached the success bar.** The cheaper the loop got, the more policy violations it made.
  - **The cost:** P0 averaged 3.7 calls per case, re-sending the policy each time.
- **Why it fails here:** the work is closed, so code can apply the policy completely. A loop helps when the steps cannot be known in advance, which is not this task.
- **What we also dropped:** a framework. The agent is the standard library, with one HTTP call to the model. A framework would add dependencies and hide the prompt, with no lever we needed.
- **The closest rival design, measured:** the model returns the whole plan in one call (P8). It came out costlier and less accurate than P5: 83.9% success, against 92.4% for P5.

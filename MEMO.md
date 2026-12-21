# Memo: Harbour's model cost, before and after

**To:** CFO  **From:** Aryan Chopra  **Date:** 22 December 2026

## The cost

| | Shipped agent (before) | New agent (after) |
|---|---|---|
| Model cost per resolved case | ₹1.16 ($0.012543) | **₹0.06 ($0.000652)** |
| Model cost per 1,000 cases handled | ₹386 ($4.18) | **₹32 ($0.35)** |
| Cases resolved without a person | 33% | **54%** |
| Cases the agent got right | 59% | **92%** |
| Slowest 5% of cases take | 10.2 s | **2.1 s** |

**Staff time, per 1,000 cases:** a person handles 517 before and 457 after, and 333 before and 537 after are resolved with no person. The rest, 150 before and 6 after, were closed wrongly with no person involved. (Measured: P0 against the mean of three P5 runs. 411 of every 1,000 must go to a person by policy.)

**The new agent is 19x cheaper per resolved case, and it also gets more cases right.** Most of the saving comes from how the work is split. One cheap model call reads the customer's message, and ordinary code applies the lending policy, where the old agent paid the model to re-read the policy about 4 times per case. That change alone, on the old model, cut the cost 10x. A cheaper model provides the rest.

The figures come from 180 test cases we were given, measured at list price. Rupees are at ₹92.37 to the dollar, the RBI rate on 18 December. The model bill is now small next to the cost of staff time on the cases handed to them. We do not know Harbour's cost per handled case, so it is not included here.

## What was traded, and where customers feel it

- **Some customers wait for a person when they did not need to.** About 9 in every 100 cases the agent could have finished go to staff instead, down from 33 in 100. This happens most when a customer closes a dispute in words the agent cannot confirm, or when a forwarded note is mixed into their request.
- **When unsure, it does nothing.** It never invents a customer's details, and every value it acts on must appear in the customer's own words. The cost of that caution is a handoff, never a wrong payment. There were no policy violations and no unsafe actions in the final runs.
- **The test cases flatter it.** The agent was built with those cases in view. On 30 new ones it got 73% right. Its main weakness there was a customer who gives the last four digits of their phone with no explanation. It sent those cases to a person rather than act.

## When volume or the mix changes

- **Volume doubles:** the model bill doubles too, from ₹32 to ₹64 per 1,000 cases, because each case costs one call. Nothing else in the system grows faster than volume. We saw no rate limits at 8 cases at a time; higher volumes are untested.
- **More cases need a person:** cost per *resolved* case rises even though nothing breaks. Today 41% of cases must go to staff by policy.
  - **If only 40% of cases could be resolved, instead of 54%:** the cost is ₹0.08.
  - **At 27%:** the cost is ₹0.12.
  - **Staff hours rise far more than the model bill**, so a shift in the mix should be watched as a staffing question.
- **The model is withdrawn on 1 April 2027.** The cheaper replacement we tested keeps the cost low, but it sends 16 in 100 avoidable cases to staff. Plan for a re-test before April.

## The decision for you

**Should we fund a four-week shadow run before the agent acts on its own?** In a shadow run, the agent reads real cases and proposes actions, and staff approve each one. It costs staff time, not model spend: about ₹32 per 1,000 cases. It is the only way to learn how the agent does on real customers rather than test cases, and it would end in time for the April model change. Without it, I would only allow statements and document requests to run automatically, not fees, payments or hardship plans.

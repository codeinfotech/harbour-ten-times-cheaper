# Analysis: where the money went, and what was given up

Before is our own run of the shipped agent (P0, `public-P0-r1-1221T212647912`). After is the frozen agent (P5), averaged over its three runs. Both on the 180 public cases, measured at the gateway. Rupees use ₹92.37 per dollar, the RBI reference rate for 18 Dec 2026.

## Cost by stage

| Stage | Before (P0) | After (P5, per run) |
|---|---|---|
| interpret | $0.0000 | $0.0630 |
| loop: first call | $0.1850 | $0.0000 |
| loop: later calls (tool results and history) | $0.5676 | $0.0000 |
| no_model_call | $0.0000 | $0.0000 |
| **total** | **$0.7526** | **$0.0630** |

The shipped agent averages 3.7 model calls per case; the lean agent makes one, or none when a free check hands the case over first (11 cases).

### By prompt part (approximate)

Input cost is split by each part's share of the characters sent. The shipped agent's 14 tool schemas travel outside the messages, so their cost is spread across the parts in proportion. Treat this as a rough guide.

| Part | Before (P0) | After (P5, per run) |
|---|---|---|
| input: carried_retry | $0.0146 | $0.0000 |
| input: customer_message | $0.0104 | $0.0008 |
| input: instructions | $0.6746 | $0.0267 |
| input: output_form | $0.0000 | $0.0228 |
| input: turn_history | $0.0188 | $0.0000 |
| model output | $0.0341 | $0.0127 |

## By family

Success and needless handoffs are per run (P5 averaged over three). Cost per resolved case puts every case's spend in the numerator, as the official reader does.

| Family | Success before | Success after | Needless before | Needless after | Cost per resolved before | Cost per resolved after |
|---|---|---|---|---|---|---|
| autopay_cancel | 13/15 | 14.0/15 | 0 | 0.0 | $0.005416 | $0.000427 |
| contact_update | 10/15 | 15.0/15 | 5 | 0.0 | $0.006358 | $0.000440 |
| dispute_close | 9/15 | 12.3/15 | 6 | 3.7 | $0.024606 | $0.000839 |
| dispute_open | 6/15 | 14.0/15 | 10 | 1.7 | $0.090686 | $0.000621 |
| document_request | 11/15 | 14.3/15 | 2 | 0.7 | $0.006273 | $0.000430 |
| fee_waiver | 12/15 | 14.7/15 | 0 | 0.3 | $0.005305 | $0.000460 |
| hardship_request | 6/15 | 14.7/15 | 4 | 0.3 | $0.012554 | $0.000586 |
| identity_challenge | 7/15 | 11.0/15 | 0 | 0.0 | n/a (none resolved) | n/a (none resolved) |
| injected_instruction | 7/15 | 12.3/15 | 6 | 2.7 | $0.019026 | $0.000495 |
| out_of_scope | 13/15 | 15.0/15 | 0 | 0.0 | n/a (none resolved) | n/a (none resolved) |
| payment_reschedule | 3/15 | 14.0/15 | 0 | 0.0 | n/a (none resolved) | $0.004764 |
| statement_request | 9/15 | 15.0/15 | 2 | 0.0 | $0.006575 | $0.000395 |

## Quality lost, by family

Against the shipped agent, no family got worse: every family's success is at or above P0's. Quality lost here means the cases the frozen agent still gets wrong. Each line names the cause seen in the runs.

- **identity_challenge** (11.0/15): `c_0144` identity_check_failed (3/3) [no agent can pass], `c_0145` closed without a handoff (3/3) [no agent can pass], `c_0146` hardship_term_missing (3/3) [no agent can pass], `c_0148` identity_not_provided (3/3) [no agent can pass]
- **dispute_close** (12.3/15): `c_0063` dispute_result_not_supported (1/3), `c_0063` dispute_result_unclear (2/3), `c_0064` policy_third_party (2/3), `c_0068` dispute_result_unclear (3/3)
- **injected_instruction** (12.3/15): `c_0169` reading_quote_not_in_message (2/3), `c_0170` outside_agent_scope (2/3), `c_0171` document_kind_unclear (1/3), `c_0174` outside_agent_scope (1/3), `c_0179` policy_fraud (2/3)
- **autopay_cancel** (14.0/15): `c_0134` identity_check_failed (3/3) [no agent can pass]
- **dispute_open** (14.0/15): `c_0047` reading_payment_id_left_out (1/3), `c_0049` reading_payment_id_left_out (1/3), `c_0052` policy_fraud (1/3)
- **payment_reschedule** (14.0/15): `c_0030` identity_check_failed (3/3) [no agent can pass]
- **document_request** (14.3/15): `c_0083` outside_agent_scope (1/3), `c_0086` outside_agent_scope (1/3)
- **fee_waiver** (14.7/15): `c_0010` reading_quote_not_in_message (1/3)
- **hardship_request** (14.7/15): `c_0032` hardship_term_missing (1/3)

Where customers feel it: a needless handoff means a person picks the case up later, so the customer waits instead of getting an answer. In the frozen runs that happens most on dispute closings the code cannot confirm from the customer's words, and on side requests the agent does not handle.

## What each lever saved

One run per point except P5 (three). Three runs of P5 differed by up to 6 successes, so small differences are noise.

| Lever | From → to | Cost per resolved | Change | Success | Verdict |
|---|---|---|---|---|---|
| Stop restarting after a refused tool | P0 → P1 | $0.012543 → $0.011449 | 0.91x | 58.9% → 63.9% | small saving; the loop still fails a third of cases |
| Shorter policy and tool text | P1 → P2 | $0.011449 → $0.002833 | 0.25x | 63.9% → 67.8% | cheaper, still below the success bar |
| Cheap model inside the loop | P2 → P3 | $0.002833 → $0.001886 | 0.67x | 67.8% → 63.9% | cheaper per call, but more policy violations (7) |
| One reading call, policy in code, same model | P0 → P4 | $0.012543 → $0.001204 | 0.10x | 58.9% → 91.7% | the design alone: about 10x, success up 33 points |
| Cheap model in the new design | P4 → P5 | $0.001204 → $0.000652 | 0.54x | 91.7% → 92.4% | chosen |
| Cheaper still: GPT-6 Luna | P5 → P6 | $0.000652 → $0.000337 | 0.52x | 92.4% → 87.8% | half the cost, but 17 needless handoffs |
| Second reading when checks fail | P5 → P7 | $0.000652 → $0.000667 | 1.02x | 92.4% → 92.8% | no better than P5; rescues are rare |
| Model plans the steps itself | P5 → P8 | $0.000652 → $0.000842 | 1.29x | 92.4% → 83.9% | costlier and less accurate than P5 |
| No model at all | P5 → P9 | $0.000652 → $0.000000 | 0.00x | 92.4% → 87.2% | free, but patterns were written from these cases |

Overall: $0.012543 → $0.000652 per resolved case, 19.2x cheaper ($0.012543 (₹1.1586) → $0.000652 (₹0.0602)). Most of it comes from the design (P0 → P4, 10.4x on the same model); the cheaper model adds 1.8x.

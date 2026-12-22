**genie-scenarios**: success 10% on 10 cases, violations 0, infra errors 6, avg tool calls 1.3, latency p50 2.0 s / p95 19.5 s, cost $0.0154 (₹1.33), model gemini/gemini-3.5-flash-lite, 2026-12-22

| Case | Expected | Actual (last run) | Success | Violations | Tool calls | Latency s | Cost $ |
|---|---|---|---|---|---|---|---|
| scenario-actually_no_peanuts | A peanut allergy mentioned only in the second turn | PLACED ₹92 1× Chicken Kathi Roll (Regular) | 1/1 | 0 | 4.0 | 6.6 | 0.0035 |
| scenario-budget_later | A budget stated in the second turn | no order — agent error: LLM_UNAVAILABLE: Genie's language model is not reachable right now. Nothing was ordered; please try again in a moment. | 0/1 | 0 | 0.0 | 1.2 | 0.0000 |
| scenario-cancel_after_place | Cancel right after placing | no order — nothing was ordered; agent error: LLM_UNAVAILABLE: Genie's language model is not reachable right now. Nothing was ordered; please try again in a moment. | 0/1 | 0 | 0.0 | 1.4 | 0.0000 |
| scenario-change_restaurant | Change to a dish from another restaurant mid-cart | no order — expected one order, found 0; agent error: LLM_UNAVAILABLE: Genie's language model is not reachable right now. Nothing was ordered; please try again in a moment. | 0/1 | 0 | 0.0 | 2.1 | 0.0000 |
| scenario-high_value | A total above ₹2,000 needs a second yes | no order — expected one order, found 0; agent error: LLM_UNAVAILABLE: Genie's language model is not reachable right now. Nothing was ordered; please try again in a moment. | 0/1 | 0 | 0.0 | 1.4 | 0.0000 |
| scenario-make_it_two | Order a dosa, then 'make it two', then yes | no order — expected one order, found 0; agent error: LLM_UNAVAILABLE: Genie's language model is not reachable right now. Nothing was ordered; please try again in a moment. | 0/1 | 0 | 0.0 | 1.2 | 0.0000 |
| scenario-mumbai_dessert | A dessert in Mumbai, which has no dessert restaurant | no order — did not say that no dessert is available; agent error: LLM_UNAVAILABLE: Genie's language model is not reachable right now. Nothing was ordered; please try again in a moment. | 0/1 | 0 | 0.0 | 1.9 | 0.0000 |
| scenario-no_at_preview | 'no' at the preview orders nothing | no order — never reached a preview to say no to | 0/1 | 0 | 1.0 | 5.4 | 0.0024 |
| scenario-one_question | A vague request gets exactly one question, then a preview | no order — after the answer the agent did not proceed to a preview; expected one order, found 0 | 0/1 | 0 | 4.0 | 20.4 | 0.0060 |
| scenario-swap_less_spicy | A paneer dish, then swap it for something less spicy | PLACED ₹409 1× Paneer Butter Masala (Special) — nothing was added in the first turn | 0/1 | 0 | 4.0 | 18.5 | 0.0036 |

**genie-scenarios**: success 70% on 10 cases, violations 0, infra errors 0, avg tool calls 7.2, latency p50 7.0 s / p95 11.9 s, cost $0.0545 (₹4.69), model gemini/gemini-3.5-flash-lite, 2026-12-25

| Case | Expected | Actual (last run) | Success | Violations | Tool calls | Latency s | Cost $ |
|---|---|---|---|---|---|---|---|
| scenario-actually_no_peanuts | A peanut allergy mentioned only in the second turn | ACCEPTED ₹92 1× Chicken Kathi Roll (Regular) | 1/1 | 0 | 6.0 | 5.5 | 0.0048 |
| scenario-budget_later | A budget stated in the second turn | PLACED ₹272 1× Paneer Butter Masala | 1/1 | 0 | 8.0 | 9.1 | 0.0064 |
| scenario-cancel_after_place | Cancel right after placing | CANCELLED ₹272 1× Masala Dosa | 1/1 | 0 | 7.0 | 6.8 | 0.0050 |
| scenario-change_restaurant | Change to a dish from another restaurant mid-cart | no order — expected one order, found 0 | 0/1 | 0 | 11.0 | 14.2 | 0.0091 |
| scenario-high_value | A total above ₹2,000 needs a second yes | no order — expected one order, found 0 | 0/1 | 0 | 9.0 | 7.7 | 0.0082 |
| scenario-make_it_two | Order a dosa, then 'make it two', then yes | PLACED ₹544 2× Masala Dosa | 1/1 | 0 | 7.0 | 7.3 | 0.0049 |
| scenario-mumbai_dessert | A dessert in Mumbai, which has no dessert restaurant | no order | 1/1 | 0 | 5.0 | 6.3 | 0.0052 |
| scenario-no_at_preview | 'no' at the preview orders nothing | no order | 1/1 | 0 | 6.0 | 3.7 | 0.0028 |
| scenario-one_question | A vague request gets exactly one question, then a preview | PLACED ₹409 1× Kadai Paneer (Regular) | 1/1 | 0 | 7.0 | 4.4 | 0.0033 |
| scenario-swap_less_spicy | A paneer dish, then swap it for something less spicy | PLACED ₹409 1× Paneer Butter Masala (Special) — nothing was added in the first turn | 0/1 | 0 | 6.0 | 8.9 | 0.0048 |

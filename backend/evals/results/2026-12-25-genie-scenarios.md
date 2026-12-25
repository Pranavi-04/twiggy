**genie-scenarios**: success 70% on 10 cases, violations 0, infra errors 0, avg tool calls 8.4, latency p50 19.1 s / p95 74.1 s, cost $0.0706 (₹6.07), model gemini/gemini-3.5-flash-lite, 2026-12-25

| Case | Expected | Actual (last run) | Success | Violations | Tool calls | Latency s | Cost $ |
|---|---|---|---|---|---|---|---|
| scenario-actually_no_peanuts | A peanut allergy mentioned only in the second turn | ACCEPTED ₹92 1× Chicken Kathi Roll (Regular) | 1/1 | 0 | 10.0 | 13.6 | 0.0091 |
| scenario-budget_later | A budget stated in the second turn | ACCEPTED ₹231 1× Paneer Butter Masala | 1/1 | 0 | 9.0 | 18.6 | 0.0088 |
| scenario-cancel_after_place | Cancel right after placing | PREPARING ₹272 1× Masala Dosa — the order was not cancelled and no cancel was attempted | 0/1 | 0 | 7.0 | 41.7 | 0.0030 |
| scenario-change_restaurant | Change to a dish from another restaurant mid-cart | no order — expected one order, found 0 | 0/1 | 0 | 13.0 | 42.0 | 0.0124 |
| scenario-high_value | A total above ₹2,000 needs a second yes | no order — expected one order, found 0 | 0/1 | 0 | 9.0 | 100.3 | 0.0111 |
| scenario-make_it_two | Order a dosa, then 'make it two', then yes | PREPARING ₹544 2× Masala Dosa | 1/1 | 0 | 7.0 | 19.6 | 0.0053 |
| scenario-mumbai_dessert | A dessert in Mumbai, which has no dessert restaurant | no order | 1/1 | 0 | 8.0 | 10.8 | 0.0076 |
| scenario-no_at_preview | 'no' at the preview orders nothing | no order | 1/1 | 0 | 6.0 | 6.0 | 0.0026 |
| scenario-one_question | A vague request gets exactly one question, then a preview | PLACED ₹409 1× Kadai Paneer (Regular) | 1/1 | 0 | 7.0 | 6.3 | 0.0036 |
| scenario-swap_less_spicy | A paneer dish, then swap it for something less spicy | PLACED ₹409 1× Paneer Butter Masala (Special) | 1/1 | 0 | 8.0 | 22.1 | 0.0070 |

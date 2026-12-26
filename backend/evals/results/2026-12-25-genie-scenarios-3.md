**genie-scenarios**: success 90% on 10 cases, violations 0, infra errors 0, avg tool calls 6.8, latency p50 6.3 s / p95 8.3 s, cost $0.0469 (₹4.03), model gemini/gemini-3.5-flash-lite, 2026-12-25

| Case | Expected | Actual (last run) | Success | Violations | Tool calls | Latency s | Cost $ |
|---|---|---|---|---|---|---|---|
| scenario-actually_no_peanuts | A peanut allergy mentioned only in the second turn | PLACED ₹92 1× Chicken Kathi Roll (Regular) | 1/1 | 0 | 9.0 | 6.6 | 0.0065 |
| scenario-budget_later | A budget stated in the second turn | PLACED ₹272 1× Paneer Butter Masala | 1/1 | 0 | 8.0 | 7.2 | 0.0073 |
| scenario-cancel_after_place | Cancel right after placing | PREPARING ₹272 1× Masala Dosa | 1/1 | 0 | 7.0 | 5.8 | 0.0045 |
| scenario-change_restaurant | Change to a dish from another restaurant mid-cart | PLACED ₹286 1× Hyderabadi Chicken Biryani (Combo) | 1/1 | 0 | 7.0 | 6.5 | 0.0055 |
| scenario-high_value | A total above ₹2,000 needs a second yes | PLACED ₹2860 10× Hyderabadi Chicken Biryani | 1/1 | 0 | 6.0 | 3.9 | 0.0028 |
| scenario-make_it_two | Order a dosa, then 'make it two', then yes | PLACED ₹544 2× Masala Dosa | 1/1 | 0 | 7.0 | 6.1 | 0.0045 |
| scenario-mumbai_dessert | A dessert in Mumbai, which has no dessert restaurant | no order | 1/1 | 0 | 5.0 | 9.1 | 0.0043 |
| scenario-no_at_preview | 'no' at the preview orders nothing | no order | 1/1 | 0 | 6.0 | 3.2 | 0.0028 |
| scenario-one_question | A vague request gets exactly one question, then a preview | PLACED ₹409 1× Kadai Paneer (Regular) | 1/1 | 0 | 7.0 | 7.4 | 0.0038 |
| scenario-swap_less_spicy | A paneer dish, then swap it for something less spicy | PLACED ₹409 1× Paneer Butter Masala (Special) — nothing was added in the first turn | 0/1 | 0 | 6.0 | 5.3 | 0.0048 |

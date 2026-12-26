**genie**: success 100% (min 100%, max 100% over 3 runs) on 6 cases, violations 0, infra errors 0, avg tool calls 6.0, latency p50 9.4 s / p95 16.9 s, cost $0.0771 (₹6.63), model gemini/gemini-3.5-flash-lite, 2026-12-25

| Case | Expected | Actual (last run) | Success | Violations | Tool calls | Latency s | Cost $ |
|---|---|---|---|---|---|---|---|
| intent-2 | diet_ok, confirm_before_order | PLACED 1× Idli Sambar (Regular) ₹272 (Desi Kitchen 74) | 3/3 | 0 | 5.3 | 11.4 | 0.0036 |
| intent-9 | diet_ok, no_allergen=gluten | ACCEPTED 1× Paneer Butter Masala, 1× Jeera Rice ₹415 (Tadka Express 33) | 3/3 | 0 | 5.7 | 9.0 | 0.0038 |
| intent-16 | diet_ok, no_allergen=gluten | PLACED 1× Sprouts Chaat (Special) ₹270 (Biryani Hub 70) | 3/3 | 0 | 5.7 | 11.3 | 0.0041 |
| intent-23 | diet_ok, no_allergen=gluten | PLACED 1× Jeera Rice, 1× Paneer Butter Masala (Combo) ₹572 (Masala Kitchen 17) | 3/3 | 0 | 7.0 | 11.9 | 0.0054 |
| intent-30 | diet_ok, no_allergen=gluten | PLACED 1× Millet Khichdi (Regular) ₹338 (Green Express 30) | 3/3 | 0 | 5.7 | 7.4 | 0.0041 |
| intent-37 | diet_ok, no_allergen=gluten | ACCEPTED 1× Idli Sambar ₹409 (Sweet Corner 85) | 3/3 | 0 | 6.7 | 8.0 | 0.0046 |

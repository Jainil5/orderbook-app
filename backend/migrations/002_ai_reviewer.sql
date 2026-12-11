-- Per-review AI verdict, stored beside the review in the same row.
--
-- Shape written by backend/agents/reviews_agent:
--   {"sentiment": "positive",
--    "product_reviews": {"sandwich": "Not too good",
--                        "cold coffee": "bit more chocolate can be dark"},
--    "product_ids": ["p16"]}
--
-- product_reviews keeps the customer's own wording; product_ids is the same list
-- resolved against public.products for the brand on the review row (id + sku), so a
-- verdict can be joined to the catalogue without matching on spelling. Wording that
-- matches no product simply yields no id — nothing is guessed. Suggested near-miss
-- rows are returned by the API but deliberately not stored: a confirmation from a
-- person turns a candidate into data, a saved guess does not.
--
-- One JSONB column per review: no separate analysis table.
-- Whether that column has been written yet is tracked on the row itself, by
-- status_analysis in 003_review_analysis_status.sql.
ALTER TABLE public.crm_reviews
    ADD COLUMN IF NOT EXISTS ai_reviewer jsonb;

-- Review analysis queue state, on the review row itself.
--
-- A review is uploaded first and analysed after, so the row needs to say which of
-- those two things has happened. Without this, "never analysed" and "the AI was
-- down when we tried" look identical, and the only way to tell is to re-run the
-- model against every row.
--
--   pending  no verdict stored yet (the default for a new review, or the model was
--            unreachable so nothing was attempted)
--   done     ai_reviewer holds the verdict
--   failed   the agent answered but the verdict write was rejected — the reason is
--            in analysis_error, and it is almost always an unmigrated column
--
-- POST /api/reviews and /api/reviews/analyze move a row pending -> done (or
-- -> failed). POST /api/reviews/backfill retries anything that is not done.
--
-- The column is optional for the backend: with it absent, the agent derives the
-- same state from whether ai_reviewer is populated, so this migration can be
-- applied after the code ships rather than before.
--
-- Run in the Supabase Dashboard (SQL Editor). PostgREST cannot execute DDL.
ALTER TABLE public.crm_reviews
    ADD COLUMN IF NOT EXISTS status_analysis text
        NOT NULL DEFAULT 'pending'
        CHECK (status_analysis IN ('pending', 'done', 'failed')),
    ADD COLUMN IF NOT EXISTS analysis_error text;

-- The queue state lives on every review row, and a review uploaded from the app or
-- a receipt has no star rating yet. crm_reviews.rating is NOT NULL today, which
-- makes POST /api/reviews reject an unrated upload (verified live: 23502 on rating)
-- even though the agent classifies it from the text alone.
ALTER TABLE public.crm_reviews ALTER COLUMN rating DROP NOT NULL;

-- The backfill sweep reads this shape: pending rows for one brand, in id order.
CREATE INDEX IF NOT EXISTS crm_reviews_status_analysis_idx
    ON public.crm_reviews (brand_id, status_analysis);

-- Rows analysed before this column existed are done, not pending. Backfilling that
-- by hand would re-pay for every review the agent has already read, so it happens
-- here. Guarded because ai_reviewer only exists once 002_ai_reviewer.sql has run.
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'crm_reviews'
          AND column_name = 'ai_reviewer'
    ) THEN
        UPDATE public.crm_reviews
        SET status_analysis = 'done'
        WHERE ai_reviewer IS NOT NULL
          AND status_analysis = 'pending';
    END IF;
END $$;

-- Create the `reviews` table in Supabase for the reviews agent.
--
-- NOTE: the agent's live write target is the existing public.crm_reviews table
-- (columns: order_ids, ordered_items, sentiment, tags, complaint_id), so this
-- standalone table is only for a deployment that keeps review data separately.
--
-- Run this once in the Supabase Dashboard (SQL Editor) or via
-- `psql "$DATABASE_URL" -f reviews_table.sql`.
--
-- The reviews agent writes its per-product verdict into the ai_reviewer column
-- of the matching row, so that column is JSONB rather than text — PostgREST
-- stores dicts natively and reads them back as objects. The verdict carries the
-- customer's own wording plus the product_ids it resolved to against the
-- products table.

create table if not exists public.reviews (
  id              text primary key,
  brand_id        text references public.brands (id),
  customer_id     text,
  source          text,               -- Google / Zomato / in-app …
  rating          int check (rating between 1 and 5),
  text            text not null,
  reviewed_at     timestamptz,
  response_text   text,
  responded_at    timestamptz,
  sentiment       text,               -- positive / negative / neutral
  tags            jsonb default '[]'::jsonb,
  staff_mentioned jsonb default '[]'::jsonb,
  internal_notes  text,
  status          text,
  complaint_id    text,
  complaint_subject text,
  complaint_detail  text,
  complaint_severity text,
  complaint_status   text,
  complaint_owner_staff_id text,
  complaint_raised_at    timestamptz,
  complaint_resolved_at  timestamptz,
  complaint_interaction_id text,
  order_ids         jsonb default '[]'::jsonb,
  ordered_items_json jsonb,
  ai_reviewer       jsonb,            -- written by the reviews agent
  created_at        timestamptz default now()
);

create index if not exists reviews_brand_idx    on public.reviews (brand_id);
create index if not exists reviews_customer_idx on public.reviews (customer_id);
create index if not exists reviews_rating_idx   on public.reviews (rating);

-- RLS stays ON (service role bypasses it); no anon policies are granted, so
-- the publishable frontend key cannot read customer voice data.
alter table public.reviews enable row level security;

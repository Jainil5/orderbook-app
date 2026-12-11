-- Preserve historical order margins in Supabase.
ALTER TABLE public.order_items
    ADD COLUMN IF NOT EXISTS cost_price numeric NOT NULL DEFAULT 0;

UPDATE public.order_items AS oi
SET cost_price = p.cost_price
FROM public.products AS p
WHERE oi.product_id = p.id
  AND oi.brand_id = p.brand_id
  AND oi.cost_price = 0;

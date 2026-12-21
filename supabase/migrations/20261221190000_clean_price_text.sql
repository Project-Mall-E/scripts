-- One-time cleanup of screen-reader words ("Was $100, now $70", "Now:") saved in products.price_text.
-- Only price_text is written. Amounts, currency and on_sale stay as they are.
-- The old text is kept in products_price_text_backup (rollback: supabase/rollbacks/); drop that table later.

create table if not exists public.products_price_text_backup (
  id bigint primary key,
  price_text text,
  new_price_text text -- what this migration wrote; the rollback leaves rows that changed since
);

-- The table is in the exposed schema: no API role may read or write it.
alter table public.products_price_text_backup enable row level security;
revoke all on public.products_price_text_backup from public, anon, authenticated;

-- One block, so that the check at the end also undoes the update, however the file is run.
do $$
declare
  left_over bigint;
begin
  with target as materialized (
    select
      p.id,
      p.price_text as old_text,
      case
        -- A sale with a known currency: write "<original> <current>" from the stored numbers.
        when p.original_price_amount > p.price_amount and c.symbol is not null then
          c.symbol || regexp_replace(p.original_price_amount::text, '\.00$', '')
          || ' ' || c.symbol || regexp_replace(p.price_amount::text, '\.00$', '')
        -- No sale pair to build from (no amounts, or one amount for a price range): remove the words, keep the prices.
        else
          btrim(regexp_replace(
            regexp_replace(
              regexp_replace(
                regexp_replace(
                  p.price_text,
                  -- the sentence, only when the visible prices follow it
                  '\mwas\M\s*:?\s*[$€£¥]?[0-9]+(?:[.,][0-9]+)*\s*,?\s*\mnow\M\s*:?\s*[$€£¥]?[0-9]+(?:[.,][0-9]+)*(?=\s*[$€£¥])',
                  '', 'gi'),
                -- a sentence with nothing after it holds the only prices: keep both amounts
                '\mwas\M\s*:?\s*([$€£¥]?[0-9]+(?:[.,][0-9]+)*)\s*,?\s*\mnow\M\s*:?\s*([$€£¥]?[0-9]+(?:[.,][0-9]+)*)',
                '\1 \2', 'gi'),
              '\m(?:was|now)\M\s*:?\s*(?=[$€£¥])', '', 'gi'),
            '([0-9])([$€£¥])', '\1 \2', 'g'))
      end as new_text
    from public.products p
    left join (values ('USD', '$'), ('CAD', '$'), ('AUD', '$'), ('GBP', '£'), ('EUR', '€')) as c (code, symbol)
      on c.code = p.currency
    where p.price_text ~* '\y(was|now)\y'
    for update of p
  ),
  saved as (
    insert into public.products_price_text_backup (id, price_text, new_price_text)
    select id, old_text, new_text from target
    on conflict (id) do update set price_text = excluded.price_text, new_price_text = excluded.new_price_text
  )
  update public.products p
  set price_text = t.new_text
  from target t
  where p.id = t.id;

  select count(*) into left_over from public.products where price_text ~* '\y(was|now)\y';
  if left_over > 0 then
    raise exception 'price text cleanup: % rows still hold "was" or "now"; nothing was changed', left_over;
  end if;
end;
$$;

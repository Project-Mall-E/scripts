-- LLM tags per product (enrich command). One row per product; the scraper never writes it.
-- Filter fields use fixed word lists; search_terms are free text for search only.

create table if not exists public.product_enrichment (
  product_id bigint primary key references public.products (id) on delete cascade,
  content_hash text not null,
  tags jsonb not null default '{}'::jsonb,
  search_terms text[] not null default array[]::text[],
  enrichment_model text not null,
  enrichment_version integer not null,
  enriched_at timestamptz not null default now()
);

alter table public.product_enrichment enable row level security;

revoke all on public.product_enrichment from public, anon;
grant select on public.product_enrichment to authenticated;
grant all on public.product_enrichment to service_role;

drop policy if exists product_enrichment_select_authenticated on public.product_enrichment;
create policy product_enrichment_select_authenticated
  on public.product_enrichment
  for select
  to authenticated
  using (true);

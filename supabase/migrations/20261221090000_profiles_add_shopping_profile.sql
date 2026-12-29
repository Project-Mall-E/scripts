-- Shopping profile on the account. All columns are nullable.
-- Existing rows get onboarded_at = null, so each existing user sees onboarding once.
-- Access: the existing "Users can read own profile" and "Users can update own profile"
-- policies (id = auth.uid()) already cover these columns, so no policy change is needed.
ALTER TABLE public.profiles
  ADD COLUMN IF NOT EXISTS onboarded_at timestamptz,
  ADD COLUMN IF NOT EXISTS gender_preference text,
  ADD COLUMN IF NOT EXISTS category_preferences text[],
  ADD COLUMN IF NOT EXISTS price_min numeric,
  ADD COLUMN IF NOT EXISTS price_max numeric;

COMMENT ON COLUMN public.profiles.onboarded_at IS 'When the user finished onboarding. Null means onboarding not done yet.';
COMMENT ON COLUMN public.profiles.gender_preference IS 'Value of the gender facet from search_catalog_facets (mens, womens). Null means show everything.';
COMMENT ON COLUMN public.profiles.category_preferences IS 'Values of the category facet from search_catalog_facets.';
COMMENT ON COLUMN public.profiles.price_min IS 'Lower bound of the preferred price range.';
COMMENT ON COLUMN public.profiles.price_max IS 'Upper bound of the preferred price range.';

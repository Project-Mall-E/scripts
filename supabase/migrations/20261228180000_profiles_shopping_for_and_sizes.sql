-- Who a user shops for, and their sizes, on the profile.
-- Dry run (read only), the rows that the backfill writes:
--   SELECT gender_preference, count(*) FROM public.profiles
--   WHERE gender_preference IN ('womens', 'mens', 'kids') GROUP BY 1;
-- Rollback: supabase/rollbacks/20261228180000_profiles_shopping_for_and_sizes.down.sql
-- Access: the own-row read and update policies of "profiles" cover the new columns, and
-- public_profile_for names its columns, so it does not return them.

ALTER TABLE public.profiles
  ADD COLUMN IF NOT EXISTS shopping_for text[],
  ADD COLUMN IF NOT EXISTS size_preferences jsonb;

COMMENT ON COLUMN public.profiles.shopping_for IS 'Sections: womens, mens, girls, boys, toddler, baby. Empty or null means show everything.';
COMMENT ON COLUMN public.profiles.size_preferences IS 'Private. {section: {ranges: [...], tops|bottoms|dresses|clothing|shoes: ["system:value"]}}.';

-- At most 50 values in a field, and each value is a known range or a short "system:value".
CREATE OR REPLACE FUNCTION public.valid_size_preferences(prefs jsonb)
RETURNS boolean
LANGUAGE sql
IMMUTABLE STRICT
SET search_path = ''
AS $$
  SELECT CASE WHEN jsonb_typeof(prefs) <> 'object' THEN false ELSE NOT EXISTS (
    SELECT 1
    FROM jsonb_each(prefs) AS s
    WHERE s.key NOT IN ('womens', 'mens', 'girls', 'boys', 'toddler', 'baby')
      OR jsonb_typeof(s.value) <> 'object'
      OR EXISTS (
        SELECT 1
        FROM jsonb_each(CASE WHEN jsonb_typeof(s.value) = 'object' THEN s.value ELSE '{}' END) AS f
        WHERE f.key NOT IN ('ranges', 'tops', 'bottoms', 'dresses', 'clothing', 'shoes')
          OR CASE
            WHEN jsonb_typeof(f.value) <> 'array' THEN true
            WHEN jsonb_array_length(f.value) > 50 THEN true
            ELSE EXISTS (
              SELECT 1
              FROM jsonb_array_elements(f.value) AS v
              WHERE jsonb_typeof(v.value) <> 'string'
                OR CASE WHEN f.key = 'ranges'
                  THEN v.value #>> '{}' NOT IN ('standard', 'plus', 'petite', 'tall', 'big-tall', 'maternity')
                  ELSE v.value #>> '{}' !~ '^(letter|numeric|waist|shoe-women|shoe-men|shoe-kids|kids|toddler|baby|one-size):[A-Za-z0-9.-]{1,12}$'
                END
            )
          END
      )
  ) END
$$;

-- The check constraint runs the function as the role that writes.
REVOKE EXECUTE ON FUNCTION public.valid_size_preferences(jsonb) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.valid_size_preferences(jsonb) TO authenticated, service_role;

ALTER TABLE public.profiles
  DROP CONSTRAINT IF EXISTS profiles_shopping_for_check,
  DROP CONSTRAINT IF EXISTS profiles_size_preferences_check;

ALTER TABLE public.profiles
  ADD CONSTRAINT profiles_shopping_for_check CHECK (
    cardinality(shopping_for) = 0
    OR (
      array_ndims(shopping_for) = 1
      AND cardinality(shopping_for) <= 6
      AND shopping_for <@ ARRAY['womens', 'mens', 'girls', 'boys', 'toddler', 'baby']
    )
  ),
  ADD CONSTRAINT profiles_size_preferences_check CHECK (public.valid_size_preferences(size_preferences));

GRANT UPDATE (shopping_for, size_preferences) ON public.profiles TO authenticated;

-- Installed app versions write only gender_preference. When one of them changes it, shopping_for
-- follows, so that the newer app does not show an old choice.
CREATE OR REPLACE FUNCTION public.sync_shopping_for_from_gender()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
  IF NEW.gender_preference IS DISTINCT FROM OLD.gender_preference
     AND NEW.shopping_for IS NOT DISTINCT FROM OLD.shopping_for THEN
    NEW.shopping_for := CASE NEW.gender_preference
      WHEN 'womens' THEN ARRAY['womens']
      WHEN 'mens' THEN ARRAY['mens']
      WHEN 'kids' THEN ARRAY['girls', 'boys', 'toddler', 'baby']
    END;
  END IF;
  RETURN NEW;
END;
$$;

REVOKE EXECUTE ON FUNCTION public.sync_shopping_for_from_gender() FROM PUBLIC, anon, authenticated;

DROP TRIGGER IF EXISTS profiles_shopping_for_from_gender ON public.profiles;
CREATE TRIGGER profiles_shopping_for_from_gender
  BEFORE UPDATE OF gender_preference ON public.profiles
  FOR EACH ROW EXECUTE FUNCTION public.sync_shopping_for_from_gender();

-- Existing users keep the saved gender.
UPDATE public.profiles
SET shopping_for = CASE gender_preference
  WHEN 'womens' THEN ARRAY['womens']
  WHEN 'mens' THEN ARRAY['mens']
  WHEN 'kids' THEN ARRAY['girls', 'boys', 'toddler', 'baby']
END
WHERE shopping_for IS NULL AND gender_preference IN ('womens', 'mens', 'kids');

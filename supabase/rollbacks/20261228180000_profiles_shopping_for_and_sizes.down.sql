-- Removes the sections and sizes of every user. gender_preference stays as it is.
-- Release an app version that does not read the two columns first: without them the profile load fails.
BEGIN;
DROP TRIGGER IF EXISTS profiles_shopping_for_from_gender ON public.profiles;
DROP FUNCTION IF EXISTS public.sync_shopping_for_from_gender();
ALTER TABLE public.profiles
  DROP COLUMN IF EXISTS shopping_for,
  DROP COLUMN IF EXISTS size_preferences;
DROP FUNCTION IF EXISTS public.valid_size_preferences(jsonb);
COMMIT;

-- Limits on profile fields, so they hold for every client and not only in the app.

ALTER TABLE public.profiles
  DROP CONSTRAINT IF EXISTS profiles_username_check,
  DROP CONSTRAINT IF EXISTS profiles_name_check,
  DROP CONSTRAINT IF EXISTS profiles_avatar_url_check,
  DROP CONSTRAINT IF EXISTS profiles_gender_preference_check,
  DROP CONSTRAINT IF EXISTS profiles_category_preferences_check,
  DROP CONSTRAINT IF EXISTS profiles_price_check;

ALTER TABLE public.profiles
  -- No control characters, invisible characters or unusual spaces.
  -- The same list is in handle_new_user() below and in src/lib/username.ts.
  ADD CONSTRAINT profiles_username_check CHECK (
    char_length(username) <= 50
    AND username !~ '[\u0001-\u001F\u007F-\u00A0\u00AD\u034F\u061C\u115F\u1160\u1680\u17B4\u17B5\u180B-\u180F\u2000-\u200F\u2028-\u202F\u205F-\u206F\u2800\u3000\u3164\uFE00-\uFE0F\uFEFF\uFFA0\uFFF0-\uFFFB\U0001D173-\U0001D17A\U000E0000-\U000E0FFF]'
  ),
  ADD CONSTRAINT profiles_name_check CHECK (
    char_length(first_name) <= 100 AND char_length(last_name) <= 100
  ),
  -- A file directly in the user's own avatar folder. The host is checked by the trigger below.
  ADD CONSTRAINT profiles_avatar_url_check CHECK (
    avatar_url ~ ('^https?://[^/?#@[:space:]]+/storage/v1/object/public/avatars/' || id::text
      || '/[A-Za-z0-9_][A-Za-z0-9._-]*([?]v=[0-9]+)?$')
  ),
  ADD CONSTRAINT profiles_gender_preference_check CHECK (char_length(gender_preference) <= 50),
  -- At most 50 values of at most 50 characters. The values are joined with U+0001, which no value may hold.
  ADD CONSTRAINT profiles_category_preferences_check CHECK (
    cardinality(category_preferences) = 0
    OR (
      array_ndims(category_preferences) = 1
      AND cardinality(category_preferences) <= 50
      AND array_position(category_preferences, NULL) IS NULL
      AND array_to_string(category_preferences, '') !~ '[\u0001-\u001F]'
      AND array_to_string(category_preferences, E'\x01') !~ '[^\u0001]{51}'
    )
  ),
  -- numeric also accepts NaN and Infinity; both sort above every number.
  ADD CONSTRAINT profiles_price_check CHECK (
    price_min >= 0 AND price_min < 'Infinity'
    AND price_max >= 0 AND price_max < 'Infinity'
    AND price_min <= price_max
  );

-- A signed-in user may only save an avatar on this project's own host. The host comes from the issuer of
-- the caller's token, so no environment has it written down. Other roles are trusted.
CREATE OR REPLACE FUNCTION public.check_avatar_url_origin()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = ''
AS $$
DECLARE
  origin text := substring(auth.jwt() ->> 'iss' from '^(https?://[^/]+)/auth/v1$');
BEGIN
  IF current_user = 'authenticated' AND new.avatar_url IS NOT NULL
     AND NOT coalesce(starts_with(new.avatar_url, origin || '/'), false) THEN
    RAISE EXCEPTION 'avatar_url must point to this project'
      USING errcode = 'check_violation', constraint = 'profiles_avatar_url_origin';
  END IF;
  RETURN new;
END;
$$;

REVOKE EXECUTE ON FUNCTION public.check_avatar_url_origin() FROM PUBLIC, anon, authenticated;

DROP TRIGGER IF EXISTS profiles_avatar_url_origin ON public.profiles;
CREATE TRIGGER profiles_avatar_url_origin
  BEFORE UPDATE OF avatar_url ON public.profiles
  FOR EACH ROW EXECUTE FUNCTION public.check_avatar_url_origin();

-- Only the columns the app writes. This leaves out id and created_at.
REVOKE UPDATE ON public.profiles FROM authenticated;
GRANT UPDATE (
  username, first_name, last_name, avatar_url, updated_at, onboarded_at,
  gender_preference, category_preferences, price_min, price_max
) ON public.profiles TO authenticated;

-- Sign-up metadata is whatever the client sends. Fix bad values here, so they never stop a sign-up:
-- names are cut to length, and a username that breaks a rule or is in use is left empty.
CREATE OR REPLACE FUNCTION public.handle_new_user()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $body$
DECLARE
  new_username text := btrim(coalesce(new.raw_user_meta_data ->> 'username', ''));
  new_first_name text := left(coalesce(new.raw_user_meta_data ->> 'first_name', ''), 100);
  new_last_name text := left(coalesce(new.raw_user_meta_data ->> 'last_name', ''), 100);
BEGIN
  IF char_length(new_username) > 50
     OR new_username ~ '[\u0001-\u001F\u007F-\u00A0\u00AD\u034F\u061C\u115F\u1160\u1680\u17B4\u17B5\u180B-\u180F\u2000-\u200F\u2028-\u202F\u205F-\u206F\u2800\u3000\u3164\uFE00-\uFE0F\uFEFF\uFFA0\uFFF0-\uFFFB\U0001D173-\U0001D17A\U000E0000-\U000E0FFF]' THEN
    new_username := '';
  END IF;

  BEGIN
    INSERT INTO public.profiles (id, username, first_name, last_name, updated_at)
    VALUES (new.id, new_username, new_first_name, new_last_name, now());
  EXCEPTION WHEN unique_violation THEN
    -- The username is taken. A second profile for the same id fails here again, as it should.
    INSERT INTO public.profiles (id, username, first_name, last_name, updated_at)
    VALUES (new.id, '', new_first_name, new_last_name, now());
  END;
  RETURN new;
END;
$body$;

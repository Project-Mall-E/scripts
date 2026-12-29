-- Run by shopping_for_and_sizes.sh after the migration. Any failed check stops psql.
CREATE FUNCTION expect_refused(statement text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  BEGIN
    EXECUTE statement;
  EXCEPTION WHEN check_violation THEN
    RETURN;
  END;
  RAISE EXCEPTION 'accepted: %', statement;
END $$;

DO $$
BEGIN
  ASSERT (SELECT shopping_for = '{womens}' FROM profiles WHERE username = 'ann'), 'backfill womens';
  ASSERT (SELECT shopping_for = '{mens}' FROM profiles WHERE username = 'bob'), 'backfill mens';
  ASSERT (SELECT shopping_for = '{girls,boys,toddler,baby}' FROM profiles WHERE username = 'cat'), 'backfill kids';
  ASSERT (SELECT shopping_for IS NULL AND gender_preference = 'unisex' FROM profiles WHERE username = 'dee'), 'backfill other';
END $$;

-- The owner of the row, as the app role.
SET ROLE authenticated;
SET request.uid = '00000000-0000-0000-0000-000000000001';

UPDATE profiles SET shopping_for = '{womens,girls}', gender_preference = NULL,
  size_preferences = '{"womens":{"ranges":["plus","big-tall"],"tops":["letter:1X"],"bottoms":["numeric:16W","waist:32x34"],"shoes":["shoe-women:8.5"]},"girls":{"tops":["kids:10"],"shoes":["shoe-kids:13"]}}';
UPDATE profiles SET size_preferences = '{"baby":{"clothing":["baby:3-6M"]},"toddler":{"clothing":["toddler:2T"]}}';
UPDATE profiles SET shopping_for = '{}', size_preferences = NULL;
UPDATE profiles SET size_preferences = '{}';

SELECT expect_refused(format('UPDATE profiles SET %s', bad)) FROM unnest(ARRAY[
  $q$shopping_for = '{kids}'$q$,
  $q$shopping_for = '{womens,NULL}'$q$,
  $q$shopping_for = '{womens,womens,womens,womens,womens,womens,womens}'$q$,
  $q$shopping_for = '{{womens,mens}}'$q$,
  $q$size_preferences = '[]'$q$,
  $q$size_preferences = '"M"'$q$,
  $q$size_preferences = '{"adults":{}}'$q$,
  $q$size_preferences = '{"womens":[]}'$q$,
  $q$size_preferences = '{"womens":{"weight":["letter:m"]}}'$q$,
  $q$size_preferences = '{"womens":{"tops":"letter:M"}}'$q$,
  $q$size_preferences = '{"womens":{"tops":[8]}}'$q$,
  $q$size_preferences = '{"womens":{"tops":["M"]}}'$q$,
  $q$size_preferences = '{"womens":{"tops":["cup:D"]}}'$q$,
  $q$size_preferences = '{"womens":{"tops":["letter:ABCDEFGHIJKLM"]}}'$q$,
  $q$size_preferences = '{"womens":{"ranges":["curvy"]}}'$q$,
  $q$size_preferences = jsonb_build_object('womens', jsonb_build_object('tops', (SELECT jsonb_agg('letter:M'::text) FROM generate_series(1, 51))))$q$
]) AS bad;

-- An older app version changes only the gender: the sections follow.
UPDATE profiles SET shopping_for = '{womens,girls}', gender_preference = NULL;
UPDATE profiles SET gender_preference = 'mens';
DO $$ BEGIN ASSERT (SELECT shopping_for = '{mens}' FROM profiles WHERE username = 'ann'), 'trigger set'; END $$;
-- A save with the same gender leaves the sections.
UPDATE profiles SET shopping_for = '{womens,girls}', gender_preference = NULL;
UPDATE profiles SET gender_preference = NULL, price_min = 5;
DO $$ BEGIN ASSERT (SELECT shopping_for = '{womens,girls}' FROM profiles WHERE username = 'ann'), 'trigger kept'; END $$;
UPDATE profiles SET gender_preference = 'womens';
UPDATE profiles SET gender_preference = NULL;
DO $$ BEGIN ASSERT (SELECT shopping_for IS NULL FROM profiles WHERE username = 'ann'), 'trigger clear'; END $$;
UPDATE profiles SET size_preferences = '{"womens":{"tops":["letter:M"]}}';

-- Another signed-in user can neither read nor change the row.
SET request.uid = '00000000-0000-0000-0000-000000000002';
DO $$
DECLARE n integer;
BEGIN
  ASSERT (SELECT count(*) = 1 AND min(username) = 'bob' FROM profiles), 'read by another user';
  UPDATE profiles SET size_preferences = NULL WHERE username = 'ann';
  GET DIAGNOSTICS n = ROW_COUNT;
  ASSERT n = 0, 'update by another user';
  ASSERT NOT (to_jsonb((SELECT p FROM public_profile_for('00000000-0000-0000-0000-000000000001') p))
    ?| ARRAY['shopping_for', 'size_preferences']), 'public profile';
END $$;
RESET ROLE;
SET ROLE anon;
DO $$ BEGIN
  BEGIN
    PERFORM size_preferences FROM profiles;
  EXCEPTION WHEN insufficient_privilege THEN
    RETURN;
  END;
  RAISE EXCEPTION 'anon can read';
END $$;
RESET ROLE;
DO $$ BEGIN
  ASSERT (SELECT size_preferences IS NOT NULL FROM profiles WHERE username = 'ann'), 'row kept';
END $$;

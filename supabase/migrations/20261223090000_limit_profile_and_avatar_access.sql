-- The app reads only the signed-in user's own profile and avatar files.

-- Supabase default privileges grant EXECUTE to each role directly, so name every role.
REVOKE EXECUTE ON FUNCTION public.public_profile_for(uuid) FROM PUBLIC, anon, authenticated;

-- New functions start closed to anon. Postgres also grants EXECUTE to PUBLIC by default,
-- and only a revoke without "IN SCHEMA" removes that grant.
ALTER DEFAULT PRIVILEGES FOR ROLE postgres REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public REVOKE EXECUTE ON FUNCTIONS FROM anon;
-- Keep the old behaviour for extensions installed later.
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA extensions GRANT EXECUTE ON FUNCTIONS TO PUBLIC;

-- Public URLs of a public bucket do not need a SELECT policy. Listing and upsert do.
DROP POLICY IF EXISTS avatars_public_read ON storage.objects;
DROP POLICY IF EXISTS avatars_select_own_folder ON storage.objects;
CREATE POLICY avatars_select_own_folder
ON storage.objects FOR SELECT TO authenticated
USING (
  bucket_id = 'avatars'
  AND (storage.foldername(name))[1] = auth.uid()::text
);

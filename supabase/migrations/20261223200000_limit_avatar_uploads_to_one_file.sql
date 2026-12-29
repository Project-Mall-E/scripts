-- A user stores one file: {auth.uid()}/avatar. No other name and no subfolder.
-- Reading and removing stay open for the whole folder, so older files can still be cleared.
ALTER POLICY avatars_insert_own_folder
ON storage.objects
WITH CHECK (
  bucket_id = 'avatars'
  AND name = auth.uid()::text || '/avatar'
);

ALTER POLICY avatars_update_own_folder
ON storage.objects
USING (
  bucket_id = 'avatars'
  AND name = auth.uid()::text || '/avatar'
)
WITH CHECK (
  bucket_id = 'avatars'
  AND name = auth.uid()::text || '/avatar'
);

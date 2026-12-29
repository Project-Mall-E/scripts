-- Allow public read of avatar objects (bucket is public; explicit SELECT for storage API / consistency).
create policy "avatars_public_read"
  on storage.objects
  for select
  to public
  using (bucket_id = 'avatars');

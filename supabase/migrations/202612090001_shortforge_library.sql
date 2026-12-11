-- Library revisions are allocated under a per-account lock so a reader can
-- advance its cursor even when two devices save changes concurrently.
begin;

create sequence if not exists public.shortforge_revision;
create table if not exists public.shortforge_clips (
  owner_id uuid not null references auth.users on delete cascade,
  clip_id uuid not null,
  data jsonb not null default '{}',
  deleted boolean not null default false,
  revision bigint not null,
  primary key (owner_id, clip_id)
);
create index if not exists shortforge_clips_cursor on public.shortforge_clips(owner_id, revision);
create table if not exists public.shortforge_receipts (
  owner_id uuid not null references auth.users on delete cascade,
  operation uuid not null,
  primary key (owner_id, operation)
);
alter table public.shortforge_clips enable row level security;
alter table public.shortforge_receipts enable row level security;
revoke all on public.shortforge_clips, public.shortforge_receipts from public, anon, authenticated;
revoke all on sequence public.shortforge_revision from public, anon, authenticated;
grant select on public.shortforge_clips to authenticated;
drop policy if exists "Read own ShortForge library" on public.shortforge_clips;
create policy "Read own ShortForge library" on public.shortforge_clips
  for select to authenticated using (owner_id = (select auth.uid()));

create or replace function public.shortforge_apply(changes jsonb) returns void
language plpgsql security definer set search_path = '' as $$
declare
  owner uuid := auth.uid();
  change jsonb;
  clip uuid;
  patch jsonb;
begin
  if owner is null or jsonb_typeof(changes) <> 'array' or jsonb_array_length(changes) > 100 then
    raise exception 'Invalid library batch';
  end if;
  perform pg_advisory_xact_lock(hashtextextended(owner::text, 0));
  for change in select value from jsonb_array_elements(changes) loop
    clip := (change->>'clip_id')::uuid;
    patch := change->'data';
    if clip is null or patch is null or jsonb_typeof(patch) <> 'object' or octet_length(patch::text) > 150000 then
      raise exception 'Invalid library entry';
    end if;
    insert into public.shortforge_receipts values (owner, (change->>'op')::uuid) on conflict do nothing;
    if not found then continue; end if;
    case change->>'kind'
      when 'add' then
        insert into public.shortforge_clips (owner_id,clip_id,data,revision)
          values (owner,clip,patch,nextval('public.shortforge_revision'))
          on conflict (owner_id,clip_id) do update set data=excluded.data, deleted=false, revision=excluded.revision
          where shortforge_clips.deleted;
      when 'edit', 'file' then
        update public.shortforge_clips set data=data || patch, revision=nextval('public.shortforge_revision')
          where owner_id=owner and clip_id=clip and not deleted;
      when 'delete' then
        update public.shortforge_clips set data='{}', deleted=true, revision=nextval('public.shortforge_revision')
          where owner_id=owner and clip_id=clip and not deleted;
      else raise exception 'Invalid library operation';
    end case;
  end loop;
end $$;
revoke all on function public.shortforge_apply(jsonb) from public, anon;
grant execute on function public.shortforge_apply(jsonb) to authenticated;

insert into storage.buckets (id, name, public, file_size_limit)
values ('shortforge-sources', 'shortforge-sources', false, 52428800)
on conflict (id) do update set public = false, file_size_limit = excluded.file_size_limit;
drop policy if exists "Read own ShortForge footage" on storage.objects;
create policy "Read own ShortForge footage" on storage.objects for select to authenticated
  using (bucket_id='shortforge-sources' and (storage.foldername(name))[1]=(select auth.uid())::text);
drop policy if exists "Upload own ShortForge footage" on storage.objects;
create policy "Upload own ShortForge footage" on storage.objects for insert to authenticated
  with check (bucket_id='shortforge-sources' and (storage.foldername(name))[1]=(select auth.uid())::text);
drop policy if exists "Replace own ShortForge footage" on storage.objects;
create policy "Replace own ShortForge footage" on storage.objects for update to authenticated
  using (bucket_id='shortforge-sources' and (storage.foldername(name))[1]=(select auth.uid())::text)
  with check (bucket_id='shortforge-sources' and (storage.foldername(name))[1]=(select auth.uid())::text);
drop policy if exists "Delete own ShortForge footage" on storage.objects;
create policy "Delete own ShortForge footage" on storage.objects for delete to authenticated
  using (bucket_id='shortforge-sources' and (storage.foldername(name))[1]=(select auth.uid())::text);

commit;

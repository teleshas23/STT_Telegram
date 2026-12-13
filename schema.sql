-- Smart Voice Notes: актуальная схема Supabase PostgreSQL (AES-256-GCM).
-- Для уже существующей старой (незашифрованной) таблицы используйте
-- migrations/001_encrypted_notes_schema.sql — он переименует её и создаст новую.
--
-- ВАЖНО: bucket `voice-notes` должен быть ПРИВАТНЫМ. Политики RLS ниже дают
-- доступ роли anon, потому что приложение использует publishable key. Для
-- продакшена перейдите на service_role ключ на сервере и удалите политики svn_*.

create extension if not exists pgcrypto;

create table if not exists public.notes (
  id uuid default gen_random_uuid() primary key,
  user_id bigint not null,
  title_enc text not null,
  raw_text_enc text not null,
  cleaned_text_enc text not null,
  summary_enc text not null,
  tags_enc text not null,
  storage_path text not null default '',
  duration_sec integer not null default 0,
  mode text not null default 'note',
  is_favorite boolean not null default false,
  created_at timestamp with time zone not null default timezone('utc'::text, now()),
  updated_at timestamp with time zone not null default timezone('utc'::text, now())
);

create index if not exists idx_notes_user_created
  on public.notes (user_id, created_at desc);

create index if not exists idx_notes_user_favorite
  on public.notes (user_id, is_favorite)
  where is_favorite = true;

create table if not exists public.user_settings (
  user_id bigint primary key,
  mode text not null default 'note',
  updated_at timestamp with time zone not null default timezone('utc'::text, now())
);

insert into storage.buckets (id, name, public)
values ('voice-notes', 'voice-notes', false)
on conflict (id) do update set public = false;

alter table public.notes enable row level security;
alter table public.user_settings enable row level security;

drop policy if exists "svn_notes_anon_all" on public.notes;
create policy "svn_notes_anon_all" on public.notes
  for all to anon, authenticated
  using (true) with check (true);

drop policy if exists "svn_settings_anon_all" on public.user_settings;
create policy "svn_settings_anon_all" on public.user_settings
  for all to anon, authenticated
  using (true) with check (true);

drop policy if exists "svn_storage_anon_all" on storage.objects;
create policy "svn_storage_anon_all" on storage.objects
  for all to anon, authenticated
  using (bucket_id = 'voice-notes') with check (bucket_id = 'voice-notes');

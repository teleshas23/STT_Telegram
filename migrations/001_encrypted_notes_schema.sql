-- ============================================================================
-- Smart Voice Notes: миграция к зашифрованной схеме (AES-256-GCM)
-- ============================================================================
-- Зачем: старая таблица `notes` хранила открытый текст (title, raw_text, ...),
-- из-за чего бот падал с ошибкой PGRST204 "Could not find the 'cleaned_text_enc'
-- column". Этот скрипт переименовывает старую таблицу и создаёт актуальную.
--
-- Как применить: Supabase Dashboard -> SQL Editor -> вставить этот файл -> Run.
-- Скрипт идемпотентен: повторный запуск ничего не сломает.
--
-- ВНИМАНИЕ: политики RLS ниже разрешают доступ роли anon (publishable key),
-- потому что приложение запускается с клиентским ключом Supabase. Для продакшена
-- используйте service_role ключ на сервере, удалите политики `svn_*_anon_all`
-- и никогда не отдавайте service_role во фронтенд.
-- ============================================================================

create extension if not exists pgcrypto;

-- 1. Старую незашифрованную таблицу сохраняем под другим именем (не удаляем).
do $$
begin
  if exists (
    select 1 from information_schema.tables
    where table_schema = 'public' and table_name = 'notes'
  ) and not exists (
    select 1 from information_schema.columns
    where table_schema = 'public' and table_name = 'notes' and column_name = 'title_enc'
  ) then
    execute format(
      'alter table public.notes rename to %I',
      'notes_legacy_plaintext_' || to_char(now(), 'YYYYMMDD_HH24MISS')
    );
  end if;
end $$;

-- 2. Актуальная зашифрованная таблица.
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

-- 3. Дозаполняем недостающие колонки, если таблица была создана частично.
alter table public.notes add column if not exists title_enc text;
alter table public.notes add column if not exists raw_text_enc text;
alter table public.notes add column if not exists cleaned_text_enc text;
alter table public.notes add column if not exists summary_enc text;
alter table public.notes add column if not exists tags_enc text;
alter table public.notes add column if not exists storage_path text not null default '';
alter table public.notes add column if not exists duration_sec integer not null default 0;
alter table public.notes add column if not exists mode text not null default 'note';
alter table public.notes add column if not exists is_favorite boolean not null default false;
alter table public.notes add column if not exists created_at timestamp with time zone not null default timezone('utc'::text, now());
alter table public.notes add column if not exists updated_at timestamp with time zone not null default timezone('utc'::text, now());

create index if not exists idx_notes_user_created
  on public.notes (user_id, created_at desc);

create index if not exists idx_notes_user_favorite
  on public.notes (user_id, is_favorite)
  where is_favorite = true;

-- 4. Настройки пользователя (режим обработки).
create table if not exists public.user_settings (
  user_id bigint primary key,
  mode text not null default 'note',
  updated_at timestamp with time zone not null default timezone('utc'::text, now())
);
alter table public.user_settings add column if not exists mode text not null default 'note';
alter table public.user_settings add column if not exists updated_at timestamp with time zone not null default timezone('utc'::text, now());

-- 5. Приватный bucket для зашифрованного аудио.
insert into storage.buckets (id, name, public)
values ('voice-notes', 'voice-notes', false)
on conflict (id) do update set public = false;

-- 6. RLS и политики (см. предупреждение в шапке файла).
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

-- Run this SQL in your Supabase Project -> SQL Editor
-- 1. Create the spool_drawings metadata table
create table if not exists public.spool_drawings (
    id text primary key,
    spool_name text not null,
    folder_id text not null,
    folder_label text not null,
    relative_path text not null,
    storage_path text not null,
    file_hash text not null,
    file_size bigint not null default 0,
    status text not null default 'Pending' check (status in ('Pending', 'Checked', 'Issue')),
    remarks text not null default '',
    checked_by text not null default '',
    checked_at timestamptz,
    updated_at timestamptz not null default now()
);

create index if not exists idx_spool_drawings_folder on public.spool_drawings (folder_label);
create index if not exists idx_spool_drawings_status on public.spool_drawings (status);
create index if not exists idx_spool_drawings_name on public.spool_drawings (spool_name);

-- 2. Enable Row Level Security (RLS)
alter table public.spool_drawings enable row level security;

-- Allow read/write for anon & authenticated clients (adjust if you add Supabase Auth later)
drop policy if exists "Allow public read spool_drawings" on public.spool_drawings;
create policy "Allow public read spool_drawings"
    on public.spool_drawings for select
    using (true);

drop policy if exists "Allow public insert spool_drawings" on public.spool_drawings;
create policy "Allow public insert spool_drawings"
    on public.spool_drawings for insert
    with check (true);

drop policy if exists "Allow public update spool_drawings" on public.spool_drawings;
create policy "Allow public update spool_drawings"
    on public.spool_drawings for update
    using (true)
    with check (true);

drop policy if exists "Allow public delete spool_drawings" on public.spool_drawings;
create policy "Allow public delete spool_drawings"
    on public.spool_drawings for delete
    using (true);

-- 3. Create Storage Bucket for PDF files
insert into storage.buckets (id, name, public)
values ('spool-pdfs', 'spool-pdfs', true)
on conflict (id) do update set public = true;

-- Storage policies for spool-pdfs bucket
drop policy if exists "Public read spool-pdfs" on storage.objects;
create policy "Public read spool-pdfs"
    on storage.objects for select
    using (bucket_id = 'spool-pdfs');

drop policy if exists "Public upload spool-pdfs" on storage.objects;
create policy "Public upload spool-pdfs"
    on storage.objects for insert
    with check (bucket_id = 'spool-pdfs');

drop policy if exists "Public update spool-pdfs" on storage.objects;
create policy "Public update spool-pdfs"
    on storage.objects for update
    using (bucket_id = 'spool-pdfs');

drop policy if exists "Public delete spool-pdfs" on storage.objects;
create policy "Public delete spool-pdfs"
    on storage.objects for delete
    using (bucket_id = 'spool-pdfs');

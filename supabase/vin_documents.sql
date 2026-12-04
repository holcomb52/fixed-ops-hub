-- VIN document vault.
-- Run once in the Supabase SQL Editor (project qpgvqntjmuybndfbojbu).
-- Safe to re-run.
--
-- This script creates a table, a private Storage bucket, and a purge function.
-- It does not insert files, delete files, or schedule a job.
-- The cron block at the bottom is commented out on purpose. Do not uncomment
-- it unless you want Postgres to delete expired rows every day.
--
-- The Streamlit app uses the service_role key, which bypasses row level
-- security. No policy is granted to anon or authenticated. Files are not
-- scoped to the person who uploaded them.

create table if not exists vin_documents (
    id uuid primary key default gen_random_uuid(),
    vin text not null,
    repair_order_date date not null,
    repair_order_number text,
    original_filename text not null,
    content_type text not null,
    storage_path text not null unique,
    byte_size bigint not null,
    uploaded_at timestamptz not null default now(),
    constraint vin_documents_vin_chars check (vin ~ '^[A-Z0-9]{1,32}$'),
    constraint vin_documents_filename_present check (length(btrim(original_filename)) > 0),
    constraint vin_documents_byte_size_nonnegative check (byte_size >= 0),
    constraint vin_documents_ro_number_length check (
        repair_order_number is null or char_length(repair_order_number) <= 64
    )
);

create index if not exists vin_documents_vin_idx
    on vin_documents (vin);

create index if not exists vin_documents_repair_order_date_idx
    on vin_documents (repair_order_date);

create index if not exists vin_documents_vin_uploaded_idx
    on vin_documents (vin, uploaded_at desc);

alter table vin_documents enable row level security;

revoke all on table vin_documents from anon, authenticated;

comment on table vin_documents is
    'Files stored under a VIN. Remove a row only once 24 months have passed since repair_order_date.';

insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values (
    'vin-documents',
    'vin-documents',
    false,
    52428800,
    array[
        'application/pdf',
        'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        'application/vnd.ms-excel.sheet.macroEnabled.12',
        'image/jpeg',
        'image/heic',
        'image/heif'
    ]::text[]
)
on conflict (id) do update
set
    public = false,
    file_size_limit = excluded.file_size_limit,
    allowed_mime_types = excluded.allowed_mime_types;

-- Private bucket: no anon/authenticated policies. service_role bypasses
-- storage RLS, which is how the Streamlit app reads and writes.

create or replace function purge_expired_vin_documents(as_of date default current_date)
returns integer
language plpgsql
set search_path = public, storage
as $$
declare
    removed integer := 0;
    rec record;
begin
    -- Eligible the day the repair order date is 24 months in the past.
    -- Month ends clamp the same way as Postgres date + interval (Jan 31 + 1 month
    -- lands on the last day of February).
    for rec in
        select id, storage_path
        from vin_documents
        where (repair_order_date + interval '24 months')::date <= as_of
    loop
        delete from storage.objects
        where bucket_id = 'vin-documents'
          and name = rec.storage_path;
        delete from vin_documents
        where id = rec.id;
        removed := removed + 1;
    end loop;
    return removed;
end;
$$;

revoke all on function purge_expired_vin_documents(date) from public;
revoke all on function purge_expired_vin_documents(date) from anon, authenticated;

-- Optional daily cleanup. Leave these lines commented.
-- Opening VIN Documents in the app also deletes expired files through the
-- Storage API, which removes the stored bytes. The function above deletes
-- storage.objects rows and the metadata. Enable pg_cron in the dashboard
-- before uncommenting.
-- create extension if not exists pg_cron;
-- select cron.schedule(
--     'purge-expired-vin-documents',
--     '15 7 * * *',
--     $$select public.purge_expired_vin_documents(current_date);$$
-- );

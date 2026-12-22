-- Extra technician names for the VIN Documents upload dropdown.
-- Run once in the Supabase SQL Editor. Safe to re-run.
--
-- These names are separate from the payroll technician roster. Adding a name
-- here does not add a payroll technician, pay plan, or team assignment.
-- The upload dropdown lists payroll roster names plus these names, A to Z.
--
-- The Streamlit app uses the service_role key, which bypasses row level
-- security. anon and authenticated are not granted access.
--
-- This script does not insert, update, or delete names.
-- If this SQL has not been run, VIN Documents still lists the payroll roster.
-- Adding a technician from the Admin tab needs this table.

create table if not exists public.vin_document_technicians (
    id uuid primary key default gen_random_uuid(),
    name text not null,
    created_at timestamptz not null default now(),
    constraint vin_document_technicians_name_present check (length(btrim(name)) > 0),
    constraint vin_document_technicians_name_length check (char_length(name) <= 120),
    constraint vin_document_technicians_name_collapsed check (
        name = regexp_replace(btrim(name), '\s+', ' ', 'g')
    )
);

create unique index if not exists vin_document_technicians_name_lower_idx
    on public.vin_document_technicians (lower(name));

alter table public.vin_document_technicians enable row level security;

revoke all on table public.vin_document_technicians from anon, authenticated;

grant select, insert on table public.vin_document_technicians to service_role;

comment on table public.vin_document_technicians is
    'Technician names added on the VIN Documents Admin tab. Separate from the payroll roster.';

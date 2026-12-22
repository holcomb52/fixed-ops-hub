-- Record which technician a VIN Documents upload belongs to.
-- Run once in the Supabase SQL Editor. Safe to re-run.
--
-- Existing files stay in place. The new column is nullable, so rows uploaded
-- before this change keep a blank technician name. The app still saves uploads
-- if this SQL has not been run yet; those uploads just cannot store the name
-- until the column exists.
--
-- This script does not insert, update, or delete files.

alter table public.vin_documents
    add column if not exists technician_name text;

do $$
begin
    if not exists (
        select 1
        from pg_constraint
        where conname = 'vin_documents_technician_name_length'
          and conrelid = 'public.vin_documents'::regclass
    ) then
        alter table public.vin_documents
            add constraint vin_documents_technician_name_length
            check (
                technician_name is null
                or char_length(btrim(technician_name)) between 1 and 120
            );
    end if;
end $$;

create index if not exists vin_documents_technician_name_idx
    on public.vin_documents (technician_name);

comment on column public.vin_documents.technician_name is
    'Technician selected on upload. Null for older files and for uploads that did not choose a technician.';

-- Run this in Supabase: SQL Editor → New query → paste → Run

create table if not exists employees (
    id uuid primary key default gen_random_uuid(),
    full_name text not null,
    role text default 'Technician',
    hourly_rate numeric(10, 2) default 0,
    status text default 'active' check (status in ('active', 'inactive')),
    created_at timestamptz default now()
);

create table if not exists pay_periods (
    id uuid primary key default gen_random_uuid(),
    start_date date not null,
    end_date date not null,
    frequency text not null check (frequency in ('Weekly', 'Bi-weekly', 'Semi-monthly', 'Monthly')),
    status text default 'open' check (status in ('open', 'closed', 'processing')),
    created_at timestamptz default now()
);

-- Completed technician payroll runs (Reports → Technician Payroll)
create table if not exists tech_payroll_runs (
    id uuid primary key default gen_random_uuid(),
    pay_period text not null,
    status text not null default 'completed' check (status in ('draft', 'completed')),
    snapshot jsonb not null,
    flag_pdf_filename text,
    flag_pdf_base64 text,
    grand_total numeric(12, 2),
    grand_hours numeric(10, 2),
    completed_at timestamptz,
    updated_at timestamptz default now(),
    created_at timestamptz default now()
);

create index if not exists idx_tech_payroll_runs_period on tech_payroll_runs (pay_period desc);
create index if not exists idx_tech_payroll_runs_completed on tech_payroll_runs (completed_at desc);

-- Completed service advisor payroll runs (Reports → Service Advisor Payroll)
create table if not exists advisor_payroll_runs (
    id uuid primary key default gen_random_uuid(),
    pay_period text not null,
    status text not null default 'completed' check (status in ('draft', 'completed')),
    snapshot jsonb not null,
    grand_total numeric(12, 2),
    advisor_count integer,
    completed_at timestamptz,
    updated_at timestamptz default now(),
    created_at timestamptz default now()
);

create index if not exists idx_advisor_payroll_runs_period on advisor_payroll_runs (pay_period desc);
create index if not exists idx_advisor_payroll_runs_completed on advisor_payroll_runs (completed_at desc);

-- Completed receptionist payroll runs (Reports → Receptionist Payroll)
create table if not exists receptionist_payroll_runs (
    id uuid primary key default gen_random_uuid(),
    pay_period text not null,
    status text not null default 'completed' check (status in ('draft', 'completed')),
    snapshot jsonb not null,
    grand_total numeric(12, 2),
    employee_count integer,
    completed_at timestamptz,
    updated_at timestamptz default now(),
    created_at timestamptz default now()
);

create index if not exists idx_receptionist_payroll_runs_period on receptionist_payroll_runs (pay_period desc);
create index if not exists idx_receptionist_payroll_runs_completed on receptionist_payroll_runs (completed_at desc);

-- Live payroll rosters (advisor / technician / receptionist team lists)
create table if not exists payroll_rosters (
    roster_key text primary key,
    data jsonb not null,
    updated_at timestamptz default now()
);

-- Saved warranty ELR analysis runs (Reports → Warranty ELR Analysis)
create table if not exists warranty_labor_runs (
    id uuid primary key default gen_random_uuid(),
    run_label text not null,
    source_name text not null,
    sheet_name text not null,
    status text not null default 'saved' check (status in ('draft', 'saved')),
    snapshot jsonb not null,
    effective_labor_rate numeric(12, 2),
    included_rows integer,
    total_rows integer,
    completed_at timestamptz,
    updated_at timestamptz default now(),
    created_at timestamptz default now()
);

create index if not exists idx_warranty_labor_runs_completed on warranty_labor_runs (completed_at desc);

-- Saved customer-pay labor rate grids (Reports → Labor Rate Grids)
create table if not exists labor_rate_runs (
    id uuid primary key,
    run_label text not null,
    status text not null default 'saved',
    snapshot jsonb not null,
    target_elr numeric,
    strong_avg_elr numeric,
    base_elr numeric,
    strong_lo numeric,
    strong_hi numeric,
    pct_above_target numeric,
    pct_below_target numeric,
    created_at timestamptz default now(),
    completed_at timestamptz,
    updated_at timestamptz default now()
);

create index if not exists labor_rate_runs_completed_at_idx
    on labor_rate_runs (completed_at desc);

-- Warranty Administrator monthly bonus (Reports → Warranty Admin Bonus)
create table if not exists warranty_admin_bonus_runs (
    id uuid primary key default gen_random_uuid(),
    pay_period text not null,
    status text not null default 'completed' check (status in ('draft', 'completed')),
    snapshot jsonb not null,
    grand_total numeric(12, 2),
    employee_name text,
    completed_at timestamptz,
    updated_at timestamptz default now(),
    created_at timestamptz default now()
);

create index if not exists idx_warranty_admin_bonus_runs_period
    on warranty_admin_bonus_runs (pay_period desc);
create index if not exists idx_warranty_admin_bonus_runs_completed
    on warranty_admin_bonus_runs (completed_at desc);

-- Fixed Ops end-of-month controller reports (Reports → EOM Report)
create table if not exists eom_report_runs (
    id uuid primary key default gen_random_uuid(),
    pay_period text not null,
    status text not null default 'completed' check (status in ('draft', 'completed')),
    snapshot jsonb not null,
    grand_total numeric(12, 2),
    tech_count numeric(10, 2),
    completed_at timestamptz,
    updated_at timestamptz default now(),
    created_at timestamptz default now()
);

create index if not exists idx_eom_report_runs_period
    on eom_report_runs (pay_period desc);
create index if not exists idx_eom_report_runs_completed
    on eom_report_runs (completed_at desc);

-- Parts return allowance plans (Reports → Parts Returns)
create table if not exists parts_return_runs (
    id uuid primary key default gen_random_uuid(),
    pay_period text not null,
    status text not null default 'completed' check (status in ('draft', 'completed')),
    snapshot jsonb not null,
    grand_total numeric(12, 2),
    tech_count numeric(10, 2),
    completed_at timestamptz,
    updated_at timestamptz default now(),
    created_at timestamptz default now()
);

create index if not exists idx_parts_return_runs_period
    on parts_return_runs (pay_period desc);
create index if not exists idx_parts_return_runs_completed
    on parts_return_runs (completed_at desc);

-- Parts stocking plans from 6MS reports (Reports → Parts Stocking)
create table if not exists parts_stocking_runs (
    id uuid primary key default gen_random_uuid(),
    pay_period text not null,
    status text not null default 'completed' check (status in ('draft', 'completed')),
    snapshot jsonb not null,
    grand_total numeric(12, 2),
    tech_count numeric(10, 2),
    completed_at timestamptz,
    updated_at timestamptz default now(),
    created_at timestamptz default now()
);

create index if not exists idx_parts_stocking_runs_period
    on parts_stocking_runs (pay_period desc);
create index if not exists idx_parts_stocking_runs_completed
    on parts_stocking_runs (completed_at desc);

-- CSI / NPS bonus runs (Reports → CSI Bonus)
create table if not exists csi_bonus_runs (
    id uuid primary key default gen_random_uuid(),
    pay_period text not null,
    status text not null default 'completed' check (status in ('draft', 'completed')),
    snapshot jsonb not null,
    grand_total numeric(12, 2),
    employee_name text,
    completed_at timestamptz,
    updated_at timestamptz default now(),
    created_at timestamptz default now()
);

create index if not exists idx_csi_bonus_runs_period
    on csi_bonus_runs (pay_period desc);
create index if not exists idx_csi_bonus_runs_completed
    on csi_bonus_runs (completed_at desc);

-- Service Advisor daily training logs (Reports → Advisor Training)
create table if not exists advisor_training_logs (
    id uuid primary key default gen_random_uuid(),
    pay_period text not null,
    status text not null default 'completed' check (status in ('draft', 'completed')),
    snapshot jsonb not null,
    grand_total numeric(12, 2),
    employee_name text,
    completed_at timestamptz,
    updated_at timestamptz default now(),
    created_at timestamptz default now()
);

create index if not exists idx_advisor_training_logs_period
    on advisor_training_logs (pay_period desc);
create index if not exists idx_advisor_training_logs_completed
    on advisor_training_logs (completed_at desc);
create index if not exists idx_advisor_training_logs_employee
    on advisor_training_logs (employee_name);

-- Stellantis warranty audit: one active warranty manual, one active audit guide,
-- and optional RO audit history.
-- Existing projects can run supabase/warranty_audit_tables.sql instead.
create table if not exists warranty_manuals (
    id uuid primary key,
    filename text not null,
    title text not null default '',
    page_count integer not null default 0,
    chunk_count integer not null default 0,
    text_characters integer not null default 0,
    is_active boolean not null default true,
    document_kind text not null default 'warranty_manual',
    warnings jsonb not null default '[]'::jsonb,
    chunks jsonb not null default '[]'::jsonb,
    uploaded_at timestamptz not null default now(),
    updated_at timestamptz default now()
);

create unique index if not exists warranty_manuals_one_active_per_kind_idx
    on warranty_manuals (document_kind)
    where is_active;

create index if not exists warranty_manuals_uploaded_idx
    on warranty_manuals (uploaded_at desc);

create table if not exists warranty_audit_runs (
    id uuid primary key,
    ro_number text,
    source_name text,
    status text not null default 'completed' check (status in ('completed')),
    snapshot jsonb not null,
    finding_count integer not null default 0,
    critical_count integer not null default 0,
    manual_id uuid,
    completed_at timestamptz,
    updated_at timestamptz default now(),
    created_at timestamptz default now()
);

create index if not exists idx_warranty_audit_runs_completed
    on warranty_audit_runs (completed_at desc);

create index if not exists idx_warranty_audit_runs_ro_number
    on warranty_audit_runs (ro_number);

create table if not exists warranty_claim_live_photos (
    sha text primary key,
    name text not null,
    position integer not null,
    jpeg_b64 text not null,
    created_at timestamptz not null default now()
);

create index if not exists idx_warranty_claim_live_photos_position
    on warranty_claim_live_photos (position);

-- Lock down the Data API. The Streamlit app uses the service_role key, which
-- bypasses RLS. No policies are granted to anon/authenticated, so a leaked
-- publishable/anon key cannot read payroll or saved reports.
-- Existing projects: also run supabase/enable_rls.sql.
alter table employees enable row level security;
alter table pay_periods enable row level security;
alter table tech_payroll_runs enable row level security;
alter table advisor_payroll_runs enable row level security;
alter table receptionist_payroll_runs enable row level security;
alter table payroll_rosters enable row level security;
alter table warranty_labor_runs enable row level security;
alter table labor_rate_runs enable row level security;
alter table warranty_admin_bonus_runs enable row level security;
alter table eom_report_runs enable row level security;
alter table parts_return_runs enable row level security;
alter table parts_stocking_runs enable row level security;
alter table csi_bonus_runs enable row level security;
alter table advisor_training_logs enable row level security;
alter table warranty_manuals enable row level security;
alter table warranty_audit_runs enable row level security;
alter table warranty_claim_live_photos enable row level security;

revoke all on table warranty_manuals from anon, authenticated;
revoke all on table warranty_audit_runs from anon, authenticated;
revoke all on table warranty_claim_live_photos from anon, authenticated;

-- VIN document vault. Same script as supabase/vin_documents.sql.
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

-- Document type and 200 MB bucket limit. Same statements as
-- supabase/vin_documents_document_type.sql.
alter table public.vin_documents add column if not exists document_type text not null default 'Misc Documents';
do $$ begin if not exists (select 1 from pg_constraint where conname = 'vin_documents_document_type_check') then alter table public.vin_documents add constraint vin_documents_document_type_check check (document_type in ('Scan Report','Before Repair Scan Report','After Repair Scan Report','Vehicle Configuration Report','Before Repair Vehicle Configuration Report','After Repair Vehicle Configuration Report','Pictures','Misc Documents')); end if; end $$;
update storage.buckets set file_size_limit = 209715200 where id = 'vin-documents';

-- Technician name on VIN uploads. Same statements as
-- supabase/vin_documents_technician_name.sql.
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

-- Extra VIN Documents technician names. Same statements as
-- supabase/vin_document_technicians.sql.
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

-- Diagnostic pods. Same statements as supabase/diagnostic_pods.sql.

-- Diagnostic pods: which scan-tool pods the shop has, and which technicians
-- and service advisors have them.
-- Run once in the Supabase SQL Editor. Safe to re-run.
--
-- The Streamlit app uses the service_role key, which bypasses row level
-- security. anon and authenticated are not granted access. A pod can be
-- assigned to more than one person, and a person can be on more than one pod.
-- Service advisors live in diagnostic_pod_techs with role = 'advisor'.
-- Existing rows stay technicians: role defaults to 'technician'.
--
-- Explicit grants are required so the Data API can see new tables. Grants
-- decide whether a role can reach a table. Row level security decides which
-- rows that role can see. service_role still needs the grant below.

create table if not exists public.diagnostic_pods (
    id uuid primary key default gen_random_uuid(),
    name text not null,
    serial_number text,
    notes text not null default '',
    status text not null default 'in_service',
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    constraint diagnostic_pods_name_present check (length(btrim(name)) > 0),
    constraint diagnostic_pods_name_length check (char_length(name) <= 120),
    constraint diagnostic_pods_serial_length check (
        serial_number is null or char_length(serial_number) <= 120
    ),
    constraint diagnostic_pods_notes_length check (char_length(notes) <= 2000),
    constraint diagnostic_pods_status_check check (
        status in ('in_service', 'spare', 'repair', 'retired')
    )
);

create unique index if not exists diagnostic_pods_name_lower_idx
    on public.diagnostic_pods (lower(btrim(name)));

create unique index if not exists diagnostic_pods_serial_lower_idx
    on public.diagnostic_pods (lower(btrim(serial_number)))
    where serial_number is not null and btrim(serial_number) <> '';

create table if not exists public.diagnostic_pod_techs (
    id uuid primary key default gen_random_uuid(),
    name text not null,
    role text not null default 'technician',
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    constraint diagnostic_pod_techs_name_present check (length(btrim(name)) > 0),
    constraint diagnostic_pod_techs_name_length check (char_length(name) <= 120)
);

-- Existing databases already have diagnostic_pod_techs without role.
-- ADD COLUMN ... DEFAULT does not rewrite the existing rows; they read
-- as technician. Safe to re-run.
alter table public.diagnostic_pod_techs
    add column if not exists role text not null default 'technician';

do $$
begin
    if not exists (
        select 1
        from pg_constraint
        where conname = 'diagnostic_pod_techs_role_check'
          and conrelid = 'public.diagnostic_pod_techs'::regclass
    ) then
        alter table public.diagnostic_pod_techs
            add constraint diagnostic_pod_techs_role_check
            check (role in ('technician', 'advisor'));
    end if;
end $$;

create unique index if not exists diagnostic_pod_techs_name_lower_idx
    on public.diagnostic_pod_techs (lower(btrim(name)));

create table if not exists public.diagnostic_pod_assignments (
    pod_id uuid not null references public.diagnostic_pods (id) on delete cascade,
    tech_id uuid not null references public.diagnostic_pod_techs (id) on delete cascade,
    position integer not null default 0,
    assigned_at timestamptz not null default now(),
    primary key (pod_id, tech_id),
    constraint diagnostic_pod_assignments_position_nonnegative check (position >= 0)
);

create index if not exists diagnostic_pod_assignments_tech_id_idx
    on public.diagnostic_pod_assignments (tech_id);

alter table public.diagnostic_pods enable row level security;
alter table public.diagnostic_pod_techs enable row level security;
alter table public.diagnostic_pod_assignments enable row level security;

revoke all on table public.diagnostic_pods from anon, authenticated;
revoke all on table public.diagnostic_pod_techs from anon, authenticated;
revoke all on table public.diagnostic_pod_assignments from anon, authenticated;

grant select, insert, update, delete on table public.diagnostic_pods to service_role;
grant select, insert, update, delete on table public.diagnostic_pod_techs to service_role;
grant select, insert, update, delete on table public.diagnostic_pod_assignments to service_role;

comment on table public.diagnostic_pods is
    'Shop diagnostic pods (scan tools). service_role only; no anon or authenticated policies.';

comment on table public.diagnostic_pod_techs is
    'Technicians and service advisors who can hold a diagnostic pod. Separate from the payroll roster. role is technician or advisor.';

comment on column public.diagnostic_pod_techs.role is
    'technician or advisor. Existing rows default to technician.';

comment on table public.diagnostic_pod_assignments is
    'Many-to-many: which technicians and service advisors currently have each diagnostic pod.';

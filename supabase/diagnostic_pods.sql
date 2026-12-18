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

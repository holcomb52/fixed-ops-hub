-- Add service advisors to diagnostic pods without touching existing rows.
-- Safe to re-run. Existing diagnostic_pod_techs rows stay technicians
-- because role defaults to 'technician'. Pods and assignments are unchanged.
--
-- Run this in the Supabase SQL Editor when the diagnostic pod tables
-- already exist. Re-running supabase/diagnostic_pods.sql is the same change.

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

comment on column public.diagnostic_pod_techs.role is
    'technician or advisor. Existing rows default to technician.';

-- Enforce the Free project entitlement for direct PostgREST/Supabase inserts
-- as well as the backend create-project endpoint.  auth.uid() is NULL for
-- the trusted server connection, which already performs the same serialized
-- check; authenticated browser writes are checked here.
create or replace function public.enforce_free_project_limit()
returns trigger
language plpgsql
security definer
set search_path = public
as $$
begin
  if auth.uid() is not null and new.user_id = auth.uid() then
    perform pg_advisory_xact_lock(hashtextextended(new.user_id::text, 0));
    if not exists (
      select 1 from public.user_profiles p
      where p.user_id = new.user_id
        and (coalesce(p.premium_unlocked, false) or coalesce(p.project_limit_unlocked, false))
    ) and (select count(*) from public.projects where user_id = new.user_id) >= 2 then
      raise exception 'Project limit reached. Each account can create up to 2 projects.'
        using errcode = 'P0001';
    end if;
  end if;
  return new;
end;
$$;

drop trigger if exists enforce_free_project_limit_before_insert on public.projects;
create trigger enforce_free_project_limit_before_insert
before insert on public.projects
for each row execute function public.enforce_free_project_limit();

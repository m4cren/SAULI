-- Durable claimant search reservation, quota, and concurrent duplicate guard.
-- Safe to rerun after a partial SQL Editor execution. Fail before changing
-- functions if an existing relation does not match the schema they require.
begin;
set local lock_timeout = '10s';

create table if not exists public.sauli_search_reservations (
  idempotency_key uuid primary key,
  user_id uuid not null,
  payload_hash text not null check (length(payload_hash) = 64),
  status text not null check (status in ('processing','completed','uncertain')),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

do $$
declare
  v_table oid := pg_catalog.to_regclass('public.sauli_search_reservations');
begin
  if (select relkind from pg_catalog.pg_class where oid = v_table) is distinct from 'r' then
    raise exception 'SAULI_SEARCH_RESERVATIONS_SCHEMA_MISMATCH: expected an ordinary table';
  end if;
  if (select count(*) from (values
      ('idempotency_key','uuid'), ('user_id','uuid'), ('payload_hash','text'),
      ('status','text'), ('created_at','timestamp with time zone'),
      ('updated_at','timestamp with time zone')
    ) as expected(name,type_name)
    join pg_catalog.pg_attribute a on a.attrelid = v_table and a.attname = expected.name
    where a.attnum > 0 and not a.attisdropped and a.attnotnull
      and pg_catalog.format_type(a.atttypid,a.atttypmod) = expected.type_name) <> 6 then
    raise exception 'SAULI_SEARCH_RESERVATIONS_SCHEMA_MISMATCH: column type or nullability';
  end if;
  if not exists (
    select 1 from pg_catalog.pg_constraint c
    join pg_catalog.pg_attribute a on a.attrelid = v_table and a.attname = 'idempotency_key'
    where c.conrelid = v_table and c.contype = 'p'
      and c.conkey = array[a.attnum]::smallint[]
  ) then
    raise exception 'SAULI_SEARCH_RESERVATIONS_SCHEMA_MISMATCH: primary key';
  end if;
  if not exists (
    select 1 from pg_catalog.pg_constraint c where c.conrelid = v_table
      and c.contype = 'c' and c.conname = 'sauli_search_reservations_payload_hash_check'
      and pg_catalog.pg_get_constraintdef(c.oid) like '%length(payload_hash) = 64%'
  ) or not exists (
    select 1 from pg_catalog.pg_constraint c where c.conrelid = v_table
      and c.contype = 'c' and c.conname = 'sauli_search_reservations_status_check'
      and pg_catalog.pg_get_constraintdef(c.oid) like '%processing%'
      and pg_catalog.pg_get_constraintdef(c.oid) like '%completed%'
      and pg_catalog.pg_get_constraintdef(c.oid) like '%uncertain%'
  ) then
    raise exception 'SAULI_SEARCH_RESERVATIONS_SCHEMA_MISMATCH: check constraints';
  end if;
  if (select count(*) from pg_catalog.pg_attribute a
    join pg_catalog.pg_attrdef d on d.adrelid = a.attrelid and d.adnum = a.attnum
    where a.attrelid = v_table and a.attname in ('created_at','updated_at')
      and pg_catalog.pg_get_expr(d.adbin,d.adrelid) = 'now()') <> 2 then
    raise exception 'SAULI_SEARCH_RESERVATIONS_SCHEMA_MISMATCH: timestamp defaults';
  end if;
end $$;

create index if not exists sauli_search_reservations_user_created_idx
  on public.sauli_search_reservations(user_id,created_at desc);
create index if not exists sauli_search_reservations_processing_idx
  on public.sauli_search_reservations(status,created_at) where status = 'processing';

do $$
declare v_table oid := pg_catalog.to_regclass('public.sauli_search_reservations');
begin
  if not exists (
    select 1 from pg_catalog.pg_index i
    where i.indexrelid = pg_catalog.to_regclass('public.sauli_search_reservations_user_created_idx')
      and i.indrelid = v_table and i.indisvalid and i.indisready and i.indpred is null
      and pg_catalog.pg_get_indexdef(i.indexrelid) like '%USING btree (user_id, created_at DESC)%'
  ) or not exists (
    select 1 from pg_catalog.pg_index i
    where i.indexrelid = pg_catalog.to_regclass('public.sauli_search_reservations_processing_idx')
      and i.indrelid = v_table and i.indisvalid and i.indisready and i.indpred is not null
      and pg_catalog.pg_get_indexdef(i.indexrelid) like '%USING btree (status, created_at)%'
      and pg_catalog.pg_get_expr(i.indpred,i.indrelid) like '%status = ''processing''%'
  ) then
    raise exception 'SAULI_SEARCH_RESERVATIONS_SCHEMA_MISMATCH: index definitions';
  end if;
end $$;

alter table public.sauli_search_reservations enable row level security;
revoke all on public.sauli_search_reservations from public,anon,authenticated;
grant select,insert,update,delete on public.sauli_search_reservations to service_role;

create or replace function public.sauli_reserve_search(p_key uuid,p_user uuid,p_hash text,p_hourly_limit integer,p_concurrency integer)
returns text language plpgsql security invoker set search_path = '' as $$
declare v_record public.sauli_search_reservations;
begin
  if p_key is null or p_user is null or p_hash !~ '^[0-9a-f]{64}$'
     or p_hourly_limit < 1 or p_hourly_limit > 1000 or p_concurrency < 1 or p_concurrency > 100 then
    raise exception 'INVALID_SEARCH_RESERVATION';
  end if;
  -- Serialize budget checks across all API processes. This operation never invokes AI.
  perform pg_catalog.pg_advisory_xact_lock(70462026);
  -- A crashed/abandoned request stays uncertain so the same key is never submitted twice.
  update public.sauli_search_reservations set status = 'uncertain',updated_at = now()
    where status = 'processing' and created_at < now() - interval '15 minutes';
  select * into v_record from public.sauli_search_reservations where idempotency_key = p_key;
  if found then
    if v_record.user_id <> p_user or v_record.payload_hash <> p_hash then return 'conflict'; end if;
    return v_record.status;
  end if;
  if (select count(*) from public.sauli_search_reservations
      where user_id = p_user and created_at >= now() - interval '1 hour') >= p_hourly_limit then
    return 'rate_limited';
  end if;
  if (select count(*) from public.sauli_search_reservations where status = 'processing') >= p_concurrency then
    return 'busy';
  end if;
  insert into public.sauli_search_reservations(idempotency_key,user_id,payload_hash,status)
    values(p_key,p_user,p_hash,'processing');
  return 'reserved';
end;
$$;

create or replace function public.sauli_finish_search_reservation(p_key uuid,p_user uuid,p_status text)
returns void language plpgsql security invoker set search_path = '' as $$
begin
  if p_status not in ('completed','uncertain') then raise exception 'INVALID_RESERVATION_STATUS'; end if;
  update public.sauli_search_reservations set status = p_status,updated_at = now()
    where idempotency_key = p_key and user_id = p_user and status in ('processing','uncertain');
end;
$$;

revoke all on function public.sauli_reserve_search(uuid,uuid,text,integer,integer),
  public.sauli_finish_search_reservation(uuid,uuid,text) from public,anon,authenticated;
grant execute on function public.sauli_reserve_search(uuid,uuid,text,integer,integer),
  public.sauli_finish_search_reservation(uuid,uuid,text) to service_role;

commit;

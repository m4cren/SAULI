-- Keep the four physically disconnected bench positions unavailable to
-- assignment and satisfy the existing local-completion isolation check.
-- Existing items and in-progress workflows are never moved or modified.
begin;
set local lock_timeout = '10s';

do $$
declare
  v_unit uuid;
begin
  select id into v_unit from public.sauli_units
    where unit_code = 'SAULI-LSPUSPCC-001' for update;
  if v_unit is null then
    raise exception 'SAULI_BENCH_UNIT_NOT_FOUND';
  end if;

  perform 1 from public.storage_slots
    where unit_id = v_unit and code in ('P-06','P-08','M-02','M-04')
    order by code for update;
  if (select count(*) from public.storage_slots
      where unit_id = v_unit and is_active
        and code in ('P-06','P-08','M-02','M-04')) <> 4 then
    raise exception 'SAULI_BENCH_SLOT_LAYOUT_MISMATCH';
  end if;
  if exists(select 1 from public.sauli_hardware_transactions
      where unit_id = v_unit and phase <> 'completed') then
    raise exception 'SAULI_BENCH_WORKFLOW_NOT_IDLE';
  end if;
  if exists(select 1 from public.storage_slots
      where unit_id = v_unit and code in ('P-06','P-08','M-02','M-04')
        and (current_found_item_id is not null
          or status in ('reserved','occupied')
          or reserved_at is not null or occupied_at is not null)) then
    raise exception 'SAULI_BENCH_DISCONNECTED_SLOTS_ARE_NOT_EMPTY';
  end if;

  update public.storage_slots set status = 'out_of_service'
    where unit_id = v_unit and code in ('P-06','P-08','M-02','M-04')
      and status = 'available';
  if (select count(*) from public.storage_slots
      where unit_id = v_unit and code in ('P-06','P-08','M-02','M-04')
        and is_active and status = 'out_of_service'
        and current_found_item_id is null and reserved_at is null
        and occupied_at is null) <> 4 then
    raise exception 'SAULI_BENCH_SLOTS_NOT_ISOLATED';
  end if;
end $$;

commit;

-- SAULI: 8-sensor HX711 reduced-capacity bench finalization. Not a production sensor bypass.
-- Requires physical isolation of empty P-06, P-08, M-02 and M-04 in the SAULI-LSPUSPCC-001 unit.
-- The remaining eight connected channels must be healthy and must match
-- database occupancy; authorized door, signed Pi proof, incident and time
-- checks from 202611220004 remain unchanged.
begin;
set local lock_timeout = '10s';

-- Serialize against authorization and lock the selected rows against reservation; apply only while idle.
do $$
begin
  perform 1 from public.sauli_units where unit_code='SAULI-LSPUSPCC-001' for update;
  perform 1 from public.storage_slots s join public.sauli_units u on u.id=s.unit_id
    where u.unit_code='SAULI-LSPUSPCC-001' and s.code in ('M-02','M-04','P-06','P-08')
    order by s.code for update of s;
  if (select count(*) from public.storage_slots s join public.sauli_units u on u.id=s.unit_id
      where u.unit_code='SAULI-LSPUSPCC-001' and s.is_active
        and s.code in ('M-02','M-04','P-06','P-08')) <> 4 then
    raise exception 'SAULI_BENCH_SLOT_LAYOUT_MISMATCH';
  end if;
  if exists(select 1 from public.sauli_hardware_transactions t join public.sauli_units u on u.id=t.unit_id
      where u.unit_code='SAULI-LSPUSPCC-001' and t.phase <> 'completed') then
    raise exception 'SAULI_BENCH_WORKFLOW_NOT_IDLE';
  end if;
end $$;

-- Refuse to isolate positions containing/reserving an item.
do $$
begin
  if exists(
    select 1 from public.storage_slots s
    join public.sauli_units u on u.id=s.unit_id
    where u.unit_code='SAULI-LSPUSPCC-001'
      and s.code in ('M-02','M-04','P-06','P-08')
      and (s.current_found_item_id is not null
           or s.status in ('reserved','occupied')
           or s.reserved_at is not null or s.occupied_at is not null)
  ) then
    raise exception 'SAULI_BENCH_DISCONNECTED_SLOTS_ARE_NOT_EMPTY';
  end if;
end $$;

update public.storage_slots s
set status='out_of_service'
from public.sauli_units u
where u.id=s.unit_id and u.unit_code='SAULI-LSPUSPCC-001'
  and s.code in ('M-02','M-04','P-06','P-08') and s.status='available';

create or replace function public.sauli_reconcile_local_hardware_completion(
  p_device_id uuid, p_snapshot jsonb)
returns jsonb language plpgsql security invoker set search_path = '' as $$
declare
  v_device public.kiosk_devices;
  v_tx public.sauli_hardware_transactions;
  v_slot public.storage_slots;
  v_observed public.storage_slots;
  v_item public.found_items;
  v_session public.retrieval_sessions;
  v_completion jsonb := p_snapshot->'local_completion';
  v_partial_bench boolean := coalesce((p_snapshot #>> '{local_completion,sensor_source}') = 'esp32_hx711_bench_partial', false);
  v_telemetry jsonb := p_snapshot #> '{esp,telemetry}';
  v_reading jsonb;
  v_present boolean;
  v_expected boolean;
  v_activated_at timestamptz;
  v_opened_at timestamptz;
  v_closed_at timestamptz;
  v_verified_at timestamptz;
  v_deactivated_at timestamptz;
  v_completed_at timestamptz;
  v_telemetry_at timestamptz;
  v_completed_business_at timestamptz;
begin
  select d.* into v_device from public.kiosk_devices d
    join public.sauli_units u on u.id=d.unit_id
    where d.id=p_device_id and d.status='active' and d.revoked_at is null
      and d.is_primary and u.status='active';
  if v_device.id is null then
    return jsonb_build_object('error','DEVICE_ACCESS_DENIED');
  end if;
  perform 1 from public.sauli_units where id=v_device.unit_id for update;
  select * into v_tx from public.sauli_hardware_transactions
    where unit_id=v_device.unit_id for update;
  if v_tx.unit_id is null then
    return jsonb_build_object('phase','idle','finalized',false,
      'reason','TRANSACTION_NOT_FOUND');
  end if;
  if v_tx.phase='completed' then
    return jsonb_build_object('phase','completed','finalized',true);
  end if;
  if v_tx.phase='requires_review' then
    return jsonb_build_object('phase','requires_review','finalized',false,
      'reason','REVIEW_REQUIRED');
  end if;

  select * into v_slot from public.storage_slots
    where id=v_tx.assigned_slot_id and unit_id=v_device.unit_id and is_active for update;
  if v_slot.id is null or v_tx.command_id is null
     or jsonb_typeof(v_completion) is distinct from 'object'
     or v_completion->>'verified' is distinct from 'true'
     or v_completion->>'command_id' is distinct from v_tx.command_id
     or v_completion->>'assigned_slot' is distinct from v_slot.code
     or v_completion->>'door' is distinct from v_slot.size_class
     or p_snapshot #>> '{last_unlock,command_id}' is distinct from v_tx.command_id
     or p_snapshot #>> '{last_unlock,target_group}' is distinct from v_slot.size_class
     or p_snapshot #>> '{last_unlock,status}' is distinct from 'completed'
     or p_snapshot #>> '{door_workflow,command_id}' is distinct from v_tx.command_id
     or p_snapshot #>> '{door_workflow,door}' is distinct from v_slot.size_class
     or p_snapshot #>> '{door_workflow,phase}' is distinct from 'completed'
     or p_snapshot #>> array['pi','doors',v_slot.size_class,'door'] is distinct from 'closed'
     or p_snapshot #> array['pi','doors',v_slot.size_class,'raw_level'] is null
     or p_snapshot #> array['pi','doors',v_slot.size_class,'raw_level'] = 'null'::jsonb
     or p_snapshot #>> '{pi,outputs,pocket_solenoid}' is distinct from 'false'
     or p_snapshot #>> '{pi,outputs,medium_solenoid}' is distinct from 'false'
     or p_snapshot #>> '{local_warning,locally_completed}' is distinct from 'true'
     or p_snapshot #>> '{local_warning,sync_pending}' is distinct from 'true'
     or p_snapshot #>> '{local_warning,command_id}' is distinct from v_tx.command_id then
    return jsonb_build_object('phase','requires_review','finalized',false,
      'reason','LOCAL_COMPLETION_IDENTITY_INVALID');
  end if;
  if jsonb_typeof(p_snapshot #> '{local_warning,violations}') is distinct from 'array' then
    return jsonb_build_object('phase','warning_active','finalized',false,
      'reason','LOCAL_VIOLATIONS_UNRESOLVED');
  end if;
  if jsonb_array_length(p_snapshot #> '{local_warning,violations}') <> 0 then
    return jsonb_build_object('phase','warning_active','finalized',false,
      'reason','LOCAL_VIOLATIONS_UNRESOLVED');
  end if;

  if v_tx.found_item_id is not null and v_tx.retrieval_session_id is null then
    select * into v_item from public.found_items
      where id=v_tx.found_item_id and unit_id=v_device.unit_id for update;
    if v_item.id is null or v_item.placement_status <> 'reserved'
       or v_slot.status <> 'reserved'
       or v_slot.current_found_item_id is distinct from v_item.id
       or v_completion->>'operation' is distinct from 'deposit'
       or v_completion->>'workflow_id' is distinct from v_item.id::text then
      return jsonb_build_object('phase','requires_review','finalized',false,
        'reason','DEPOSIT_TRANSACTION_INVALID');
    end if;
  elsif v_tx.retrieval_session_id is not null and v_tx.found_item_id is null then
    select * into v_session from public.retrieval_sessions
      where id=v_tx.retrieval_session_id for update;
    if v_session.id is not null then
      select * into v_item from public.found_items
        where id=v_session.found_item_id and unit_id=v_device.unit_id for update;
    end if;
    if v_session.id is null or v_session.status <> 'validated'
       or v_item.id is null or v_item.status <> 'claimed'
       or v_item.placement_status <> 'placed'
       or v_slot.status <> 'occupied'
       or v_slot.current_found_item_id is distinct from v_item.id
       or v_completion->>'operation' is distinct from 'retrieval'
       or v_completion->>'workflow_id' is distinct from v_session.id::text then
      return jsonb_build_object('phase','requires_review','finalized',false,
        'reason','RETRIEVAL_TRANSACTION_INVALID');
    end if;
  else
    return jsonb_build_object('phase','requires_review','finalized',false,
      'reason','TRANSACTION_IDENTITY_INVALID');
  end if;

  begin
    v_activated_at := (p_snapshot #>> '{last_unlock,activated_at}')::timestamptz;
    v_deactivated_at := (p_snapshot #>> '{last_unlock,deactivated_at}')::timestamptz;
    v_opened_at := (v_completion->>'opened_at')::timestamptz;
    v_closed_at := (v_completion->>'closed_at')::timestamptz;
    v_verified_at := (v_completion->>'verified_at')::timestamptz;
    v_completed_at := (v_completion->>'completed_at')::timestamptz;
    v_telemetry_at := (p_snapshot #>> '{esp,telemetry_at}')::timestamptz;
  exception when others then
    return jsonb_build_object('phase','requires_review','finalized',false,
      'reason','LOCAL_COMPLETION_TIME_INVALID');
  end;
  if v_activated_at > v_opened_at or v_opened_at >= v_closed_at
     or v_closed_at > v_verified_at or v_verified_at > v_deactivated_at
     or v_deactivated_at > v_completed_at or v_telemetry_at < v_closed_at
     or v_completed_at > now()+interval '5 minutes' then
    return jsonb_build_object('phase','requires_review','finalized',false,
      'reason','LOCAL_COMPLETION_ORDER_INVALID');
  end if;
  if p_snapshot #>> '{esp,connection}' is distinct from 'online'
     or nullif(p_snapshot #>> '{esp,boot_id}','') is null
     or p_snapshot #>> '{esp,boot_id}' is distinct from v_completion->>'esp_boot_id'
     or p_snapshot #>> '{esp,telemetry,seq}' is distinct from
          v_completion->>'telemetry_sequence' then
    return jsonb_build_object('phase','awaiting_door_close','finalized',false,
      'reason','LOCAL_COMPLETION_TELEMETRY_INVALID');
  end if;
  if jsonb_typeof(v_telemetry->'slots') is distinct from 'array' then
    return jsonb_build_object('phase','awaiting_door_close','finalized',false,
      'reason','LOCAL_COMPLETION_TELEMETRY_INVALID');
  end if;
  if jsonb_array_length(v_telemetry->'slots') <> 12
     or (select count(*) from public.storage_slots
          where unit_id=v_device.unit_id and is_active) <> 12 then
    return jsonb_build_object('phase','awaiting_door_close','finalized',false,
      'reason','LOCAL_COMPLETION_TELEMETRY_INVALID');
  end if;

  -- The signed Pi completion may omit exactly four physically isolated
  -- HX711 channels during supervised bench testing. These slots must be
  -- out of service, empty and unassigned; all other 8 MUST be verified.
  if v_partial_bench then
    if v_telemetry->>'sensor_mode' is distinct from 'hx711'
       or v_completion->'unmonitored_slots' is distinct from '["M-02","M-04","P-06","P-08"]'::jsonb
       or (select unit_code from public.sauli_units where id=v_device.unit_id)
           is distinct from 'SAULI-LSPUSPCC-001'
       or v_slot.code in ('M-02','M-04','P-06','P-08')
       or (select count(*) from public.storage_slots s
           where s.unit_id=v_device.unit_id and s.code in ('M-02','M-04','P-06','P-08')
             and s.is_active and s.status='out_of_service' and s.current_found_item_id is null
             and s.reserved_at is null and s.occupied_at is null) <> 4 then
      return jsonb_build_object('phase','awaiting_door_close','finalized',false,
        'reason','BENCH_MISSING_SLOTS_NOT_ISOLATED');
    end if;
  elsif coalesce(v_completion->'unmonitored_slots','[]'::jsonb) <> '[]'::jsonb then
    return jsonb_build_object('phase','awaiting_door_close','finalized',false,
      'reason','UNVERIFIED_SLOTS_NOT_ALLOWED');
  end if;

  for v_observed in select * from public.storage_slots
      where unit_id=v_device.unit_id and is_active order by code for update loop
    select reading.value into v_reading from jsonb_array_elements(v_telemetry->'slots')
      reading(value) where reading.value->>'code'=v_observed.code limit 1;
    if v_partial_bench and v_observed.code in ('M-02','M-04','P-06','P-08') then
      if v_reading is null or v_reading->>'ready' is distinct from 'false'
         or v_reading->>'fault' is distinct from 'disabled'
         or v_reading->>'present' is not null then
        return jsonb_build_object('phase','awaiting_door_close','finalized',false,
          'reason','BENCH_DISABLED_SLOT_REPORTED_AS_VERIFIED');
      end if;
      continue;
    end if;
    if v_reading is null or v_reading->>'ready' is distinct from 'true'
       or nullif(v_reading->>'fault','') is not null
       or coalesce(v_reading->>'present','') not in ('true','false') then
      return jsonb_build_object('phase','awaiting_door_close','finalized',false,
        'reason','SENSOR_DATA_INCOMPLETE');
    end if;
    v_present := (v_reading->>'present')::boolean;
    v_expected := case
      when v_observed.id=v_slot.id and v_tx.found_item_id is not null then true
      when v_observed.id=v_slot.id and v_tx.retrieval_session_id is not null then false
      else v_observed.status='occupied' end;
    if v_present is distinct from v_expected then
      return jsonb_build_object('phase','requires_review','finalized',false,
        'reason','LOCAL_COMPLETION_SENSOR_MISMATCH','slot',v_observed.code);
    end if;
  end loop;
  if exists(select 1 from public.sauli_hardware_incidents
      where unit_id=v_device.unit_id and active) then
    return jsonb_build_object('phase','warning_active','finalized',false,
      'reason','UNRESOLVED_HARDWARE_INCIDENT');
  end if;

  v_completed_business_at := now();
  if v_tx.found_item_id is not null then
    update public.storage_slots set status='occupied',occupied_at=v_completed_business_at
      where id=v_slot.id and status='reserved';
    update public.found_items set placement_status='placed',placed_at=v_completed_business_at
      where id=v_item.id and placement_status='reserved';
    insert into public.storage_slot_events(slot_id,found_item_id,event_type,event_source)
      values(v_slot.id,v_item.id,'hardware_item_placed','esp32_switch');
    insert into public.matching_jobs(kind,found_item_id)
      values('item_placed',v_item.id) on conflict do nothing;
  else
    update public.found_items set status='retrieved'
      where id=v_item.id and status='claimed';
    update public.storage_slots set status='available',current_found_item_id=null,
      reserved_at=null,occupied_at=null where id=v_slot.id and status='occupied';
    update public.retrieval_sessions set status='completed',completed_at=v_completed_business_at,
      wrong_item_out=false where id=v_session.id and status='validated';
    insert into public.retrieval_logs(retrieval_session_id,found_item_id,claimant_user_id,
      storage_slot_id,slot_code,item_summary,retriever,retrieved_at,completion_source)
      values(v_session.id,v_item.id,v_session.claimant_user_id,v_slot.id,v_slot.code,
        v_item.object_name,v_session.claimant_display_name,v_completed_business_at,'esp32_switch')
      on conflict (retrieval_session_id) do nothing;
    insert into public.retrieval_events(
      retrieval_session_id,found_item_id,storage_slot_id,event_type,event_source)
      values(v_session.id,v_item.id,v_slot.id,'retrieval_completed','esp32_switch');
  end if;
  update public.sauli_hardware_transactions set phase='completed',last_door='closed',
    opened_at=v_opened_at,closed_at=v_closed_at,
    close_telemetry_seq=(v_completion->>'telemetry_sequence')::bigint,
    close_boot_id=v_completion->>'esp_boot_id',updated_at=now()
    where unit_id=v_device.unit_id;
  return jsonb_build_object('phase','completed','finalized',true,
    'assigned_slot',v_slot.code,'local_completion',true);
end $$;


revoke all on function public.sauli_reconcile_local_hardware_completion(uuid,jsonb)
  from public,anon,authenticated;
grant execute on function public.sauli_reconcile_local_hardware_completion(uuid,jsonb)
  to service_role;
commit;

-- HX711-only live completion; keep historical migrations and audit rows intact.
-- No application rows are modified by installing this migration.
begin;
set local lock_timeout = '10s';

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
  if v_telemetry->>'sensor_mode' is distinct from 'hx711'
     or coalesce(v_completion->>'sensor_source','') not in
        ('esp32_hx711','esp32_hx711_bench_partial','operator_simulation') then
    return jsonb_build_object('phase','awaiting_door_close','finalized',false,
      'reason','HX711_EVIDENCE_REQUIRED');
  end if;
  if v_partial_bench then
    -- Keep the exact four-slot allowlist. Compare as a set, not by array order.
    -- Distinct reasons make a live policy mismatch diagnosable at the kiosk.
    if (select unit_code from public.sauli_units where id=v_device.unit_id)
          is distinct from 'SAULI-LSPUSPCC-001' then
      return jsonb_build_object('phase','awaiting_door_close','finalized',false,
        'reason','BENCH_UNIT_MISMATCH');
    end if;
    if v_slot.code in ('M-02','M-04','P-06','P-08') then
      return jsonb_build_object('phase','awaiting_door_close','finalized',false,
        'reason','BENCH_ASSIGNED_SLOT_DISABLED');
    end if;
    if jsonb_typeof(v_completion->'unmonitored_slots') is distinct from 'array' then
      return jsonb_build_object('phase','awaiting_door_close','finalized',false,
        'reason','BENCH_UNMONITORED_SET_MISMATCH');
    end if;
    if jsonb_array_length(v_completion->'unmonitored_slots') <> 4
       or not ((v_completion->'unmonitored_slots') @> '["M-02","M-04","P-06","P-08"]'::jsonb) then
      return jsonb_build_object('phase','awaiting_door_close','finalized',false,
        'reason','BENCH_UNMONITORED_SET_MISMATCH');
    end if;
    if (select count(*) from public.storage_slots s
           where s.unit_id=v_device.unit_id and s.code in ('M-02','M-04','P-06','P-08')
             and s.is_active and s.status='out_of_service' and s.current_found_item_id is null
             and s.reserved_at is null and s.occupied_at is null) <> 4 then
      return jsonb_build_object('phase','awaiting_door_close','finalized',false,
        'reason','BENCH_DISABLED_SLOT_RECORD_MISMATCH');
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
      values(v_slot.id,v_item.id,'hardware_item_placed',v_completion->>'sensor_source');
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
        v_item.object_name,v_session.claimant_display_name,v_completed_business_at,v_completion->>'sensor_source')
      on conflict (retrieval_session_id) do nothing;
    insert into public.retrieval_events(
      retrieval_session_id,found_item_id,storage_slot_id,event_type,event_source)
      values(v_session.id,v_item.id,v_slot.id,'retrieval_completed',v_completion->>'sensor_source');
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

create or replace function public.sauli_reconcile_direct_hardware_workflow(
  p_device_id uuid, p_snapshot jsonb)
returns jsonb language plpgsql security invoker set search_path = '' as $$
declare
  v_unit uuid;
  v_tx public.sauli_hardware_transactions;
  v_slot public.storage_slots;
  v_item public.found_items;
  v_session public.retrieval_sessions;
  v_telemetry jsonb := p_snapshot #> '{esp,telemetry}';
  v_boot text := p_snapshot #>> '{esp,boot_id}';
  v_group text;
  v_door text;
  v_workflow_phase text := p_snapshot #>> '{door_workflow,phase}';
  v_snapshot_at timestamptz;
  v_seq bigint;
  v_open_event_at timestamptz;
  v_close_event_at timestamptz;
  v_activated_at timestamptz;
  v_command_ok boolean := false;
  v_active_incident boolean := false;
  v_phase text;
begin
  select d.unit_id into v_unit from public.kiosk_devices d
    join public.sauli_units u on u.id=d.unit_id
    where d.id=p_device_id and d.status='active' and d.revoked_at is null
      and d.is_primary and u.status='active'
    for share of d;
  if v_unit is null then
    return jsonb_build_object('error','DEVICE_ACCESS_DENIED');
  end if;

  perform 1 from public.sauli_units where id=v_unit for update;
  select * into v_tx from public.sauli_hardware_transactions
    where unit_id=v_unit for update;
  if v_tx.unit_id is null then
    return jsonb_build_object('phase','idle','finalized',false);
  end if;
  if v_tx.phase='completed' then
    return jsonb_build_object('phase','completed','finalized',true);
  end if;
  if v_tx.phase='requires_review' then
    return jsonb_build_object('phase','requires_review','finalized',false,
      'reason','REVIEW_REQUIRED');
  end if;

  -- A definitive pre-activation rejection clears command_id. A queued
  -- closed-door snapshot must not turn that retryable reservation into review.
  if v_tx.phase='awaiting_door_open' and v_tx.command_id is null
     and v_tx.opened_at is null and v_tx.closed_at is null
     and v_tx.last_door='closed'
     and p_snapshot #>> '{pi,doors,pocket,door}' = 'closed'
     and p_snapshot #>> '{pi,doors,medium,door}' = 'closed'
     and p_snapshot #>> '{pi,outputs,pocket_solenoid}' = 'false'
     and p_snapshot #>> '{pi,outputs,medium_solenoid}' = 'false' then
    return jsonb_build_object('phase','awaiting_door_open','finalized',false,
      'reason','AWAITING_UNLOCK_AUTHORIZATION');
  end if;

  select * into v_slot from public.storage_slots
    where id=v_tx.assigned_slot_id and unit_id=v_unit and is_active for update;
  if v_slot.id is null or v_tx.command_id is null then
    update public.sauli_hardware_transactions set phase='requires_review',updated_at=now()
      where unit_id=v_unit;
    return jsonb_build_object('phase','requires_review','finalized',false,
      'reason','TRANSACTION_IDENTITY_INVALID');
  end if;

  if v_tx.found_item_id is not null and v_tx.retrieval_session_id is null then
    select * into v_item from public.found_items
      where id=v_tx.found_item_id and unit_id=v_unit for update;
    if v_item.id is null or v_item.placement_status <> 'reserved'
       or v_slot.status <> 'reserved'
       or v_slot.current_found_item_id is distinct from v_item.id then
      update public.sauli_hardware_transactions set phase='requires_review',updated_at=now()
        where unit_id=v_unit;
      return jsonb_build_object('phase','requires_review','finalized',false,
        'reason','DEPOSIT_TRANSACTION_INVALID');
    end if;
  elsif v_tx.retrieval_session_id is not null and v_tx.found_item_id is null then
    select * into v_session from public.retrieval_sessions
      where id=v_tx.retrieval_session_id for update;
    if v_session.id is not null then
      select * into v_item from public.found_items
        where id=v_session.found_item_id and unit_id=v_unit for update;
    end if;
    if v_session.id is null or v_session.status <> 'validated'
       or v_item.id is null or v_item.status <> 'claimed'
       or v_item.placement_status <> 'placed'
       or v_slot.status <> 'occupied'
       or v_slot.current_found_item_id is distinct from v_item.id then
      update public.sauli_hardware_transactions set phase='requires_review',updated_at=now()
        where unit_id=v_unit;
      return jsonb_build_object('phase','requires_review','finalized',false,
        'reason','RETRIEVAL_TRANSACTION_INVALID');
    end if;
  else
    update public.sauli_hardware_transactions set phase='requires_review',updated_at=now()
      where unit_id=v_unit;
    return jsonb_build_object('phase','requires_review','finalized',false,
      'reason','TRANSACTION_IDENTITY_INVALID');
  end if;

  v_group := v_slot.size_class;
  v_door := p_snapshot #>> array['pi','doors',v_group,'door'];
  if v_door not in ('open','closed')
     or p_snapshot #> array['pi','doors',v_group,'raw_level'] is null
     or p_snapshot #> array['pi','doors',v_group,'raw_level'] = 'null'::jsonb then
    v_door := 'unknown';
  end if;

  begin
    v_snapshot_at := coalesce(
      nullif(p_snapshot->>'observed_at','')::timestamptz,
      nullif(p_snapshot->>'recorded_at','')::timestamptz);
    v_seq := nullif(v_telemetry->>'seq','')::bigint;
    v_activated_at := nullif(p_snapshot #>> '{last_unlock,activated_at}','')::timestamptz;
    select max((event->>'at')::timestamptz) into v_open_event_at
      from jsonb_array_elements(coalesce(p_snapshot->'events','[]'::jsonb)) event
      where event->>'kind'='workflow_door_opened'
        and event->>'command_id'=v_tx.command_id::text;
    select max((event->>'at')::timestamptz) into v_close_event_at
      from jsonb_array_elements(coalesce(p_snapshot->'events','[]'::jsonb)) event
      where event->>'kind'='workflow_door_closed'
        and event->>'command_id'=v_tx.command_id::text;
  exception when invalid_text_representation or datetime_field_overflow then
    return jsonb_build_object('phase',v_tx.phase,'finalized',false,
      'reason','INVALID_SNAPSHOT','needs_fresh_snapshot',true);
  end;

  v_command_ok :=
    p_snapshot #>> '{last_unlock,command_id}' = v_tx.command_id::text
    and p_snapshot #>> '{last_unlock,target_group}' = v_group
    and p_snapshot #>> '{last_unlock,status}' = 'completed'
    and v_activated_at is not null
    and p_snapshot #>> '{last_unlock,last_output_error}' is null
    and p_snapshot #>> '{door_workflow,command_id}' = v_tx.command_id::text
    and p_snapshot #>> '{door_workflow,door}' = v_group
    and v_workflow_phase in ('awaiting_open','awaiting_close','completed')
    and p_snapshot #>> array['pi','outputs',v_group || '_solenoid'] = 'true';

  -- Door edges are accepted only while accompanied by this transaction's
  -- completed direct command evidence. Once recorded, they survive a later Pi
  -- restart so a post-close ESP snapshot can still finalize safely.
  if v_tx.opened_at is null and v_open_event_at is not null then
    if v_command_ok is distinct from true or v_open_event_at < v_tx.updated_at
       or v_door not in ('open','closed')
       or v_workflow_phase not in ('awaiting_close','completed') then
      update public.sauli_hardware_transactions set phase='requires_review',updated_at=now()
        where unit_id=v_unit;
      return jsonb_build_object('phase','requires_review','finalized',false,
        'reason','UNAUTHENTICATED_DOOR_OPEN');
    end if;
    update public.sauli_hardware_transactions
      set opened_at=v_open_event_at,last_door=v_door,phase='door_open',updated_at=now()
      where unit_id=v_unit;
    select * into v_tx from public.sauli_hardware_transactions
      where unit_id=v_unit for update;
  elsif v_tx.opened_at is null and v_door='open' then
    update public.sauli_hardware_transactions set phase='requires_review',updated_at=now()
      where unit_id=v_unit;
    return jsonb_build_object('phase','requires_review','finalized',false,
      'reason','UNAUTHENTICATED_DOOR_OPEN');
  end if;

  if v_tx.opened_at is not null and v_tx.closed_at is null
     and v_close_event_at is not null and v_close_event_at >= v_tx.opened_at then
    if v_command_ok is distinct from true or v_door <> 'closed'
       or v_workflow_phase <> 'completed' then
      update public.sauli_hardware_transactions set phase='requires_review',updated_at=now()
        where unit_id=v_unit;
      return jsonb_build_object('phase','requires_review','finalized',false,
        'reason','UNAUTHENTICATED_DOOR_CLOSE');
    end if;
    update public.sauli_hardware_transactions
      set closed_at=v_close_event_at,last_door='closed',phase='awaiting_door_close',
        close_telemetry_seq=v_seq,close_boot_id=v_boot,updated_at=now()
      where unit_id=v_unit;
    return jsonb_build_object('phase','awaiting_door_close','finalized',false,
      'reason','FRESH_POST_CLOSE_SENSOR_REQUIRED','needs_fresh_snapshot',true);
  elsif v_tx.opened_at is not null and v_tx.closed_at is null
        and v_tx.last_door='open' and v_door='closed' then
    if v_snapshot_at is null then
      return jsonb_build_object('phase',v_tx.phase,'finalized',false,
        'reason','SNAPSHOT_TIME_REQUIRED','needs_fresh_snapshot',true);
    elsif v_snapshot_at >= v_tx.opened_at then
      update public.sauli_hardware_transactions set phase='requires_review',updated_at=now()
        where unit_id=v_unit;
      return jsonb_build_object('phase','requires_review','finalized',false,
        'reason','UNAUTHENTICATED_DOOR_CLOSE');
    else
      return jsonb_build_object('phase',v_tx.phase,'finalized',false,
        'reason','STALE_EVENT_IGNORED');
    end if;
  end if;

  -- Only the Pi's durable, authoritative movement events update incidents.
  select exists(select 1 from public.sauli_hardware_incidents
    where unit_id=v_unit and active) into v_active_incident;

  if v_tx.closed_at is null then
    v_phase := case when v_tx.opened_at is null then 'awaiting_door_open'
                    when v_active_incident then 'warning_active'
                    else 'door_open' end;
    update public.sauli_hardware_transactions set phase=v_phase,last_door=v_door,
      updated_at=now() where unit_id=v_unit;
    return jsonb_build_object('phase',v_phase,'finalized',false);
  end if;

  -- No raw boolean or polling snapshot can finalize an HX711 transaction.
  -- The verified local completion RPC is the sole writer of business completion.
  return jsonb_build_object('phase','awaiting_door_close','finalized',false,
    'reason','LOCAL_HX711_COMPLETION_REQUIRED','needs_fresh_snapshot',true);
end $$;

revoke all on function public.sauli_reconcile_direct_hardware_workflow(uuid,jsonb)
  from public,anon,authenticated;
grant execute on function public.sauli_reconcile_direct_hardware_workflow(uuid,jsonb)
  to service_role;

-- Retire legacy switch-based RPC entry points without dropping history or tables.
create or replace function public.sauli_apply_hardware_presence(
  p_device_id uuid,p_event_id text,p_boot_id text,p_sequence bigint,
  p_slot_code text,p_kind text,p_present boolean)
returns jsonb language sql security invoker set search_path = '' as $$
  select jsonb_build_object('error','LEGACY_HARDWARE_TRANSPORT_DISABLED');
$$;
create or replace function public.sauli_reconcile_hardware_workflow(
  p_device_id uuid,p_snapshot jsonb)
returns jsonb language sql security invoker set search_path = '' as $$
  select jsonb_build_object('error','LEGACY_HARDWARE_TRANSPORT_DISABLED');
$$;
revoke execute on function public.sauli_apply_hardware_presence(uuid,text,text,bigint,text,text,boolean)
  from public,anon,authenticated,service_role;
revoke execute on function public.sauli_reconcile_hardware_workflow(uuid,jsonb)
  from public,anon,authenticated,service_role;
commit;

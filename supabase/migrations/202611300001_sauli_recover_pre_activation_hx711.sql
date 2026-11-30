begin;

-- Recover only historical HX711 calibration rejections proven by the
-- authenticated Raspberry Pi's persisted command replay result. No weight
-- sensor is involved in deciding whether an authorized door may open.
-- This never recovers a door that opened, an uncertain delivery, or an
-- unresolved incident. It does not energize the solenoid.
create function public.sauli_recover_direct_preactivation_hx711(
  p_device_id uuid, p_item_id uuid default null, p_session_id uuid default null,
  p_snapshot jsonb default '{}'::jsonb)
returns jsonb language plpgsql security invoker set search_path = '' as $$
declare
  v_device public.kiosk_devices;
  v_tx public.sauli_hardware_transactions;
  v_slot public.storage_slots;
  v_recorded_at timestamptz;
begin
  if (p_item_id is null) = (p_session_id is null) then
    return jsonb_build_object('error','INVALID_WORKFLOW');
  end if;

  select d.* into v_device from public.kiosk_devices d
    join public.sauli_units u on u.id=d.unit_id
    where d.id=p_device_id and d.is_primary and d.status='active'
      and d.revoked_at is null and u.status='active';
  if v_device.id is null then
    return jsonb_build_object('error','DEVICE_ACCESS_DENIED');
  end if;

  perform 1 from public.sauli_units where id=v_device.unit_id for update;
  select * into v_tx from public.sauli_hardware_transactions
    where unit_id=v_device.unit_id for update;
  if v_tx.unit_id is null
     or v_tx.phase <> 'requires_review'
     or v_tx.found_item_id is distinct from p_item_id
     or v_tx.retrieval_session_id is distinct from p_session_id
     or v_tx.command_id is null
     or v_tx.opened_at is not null or v_tx.closed_at is not null
     or v_tx.last_door is distinct from 'closed' then
    return jsonb_build_object('error','RECOVERY_NOT_ELIGIBLE');
  end if;

  select * into v_slot from public.storage_slots
    where id=v_tx.assigned_slot_id and unit_id=v_device.unit_id and is_active
    for update;
  if v_slot.id is null then
    return jsonb_build_object('error','SLOT_UNAVAILABLE');
  end if;
  if p_item_id is not null then
    if v_slot.status <> 'reserved'
       or v_slot.current_found_item_id is distinct from p_item_id
       or not exists (select 1 from public.found_items fi
           where fi.id=p_item_id and fi.unit_id=v_device.unit_id
             and fi.placement_status='reserved') then
      return jsonb_build_object('error','WORKFLOW_CHANGED');
    end if;
  else
    if v_slot.status <> 'occupied'
       or not exists (select 1 from public.retrieval_sessions rs
           join public.found_items fi on fi.id=rs.found_item_id
           where rs.id=p_session_id and rs.status='validated'
             and fi.unit_id=v_device.unit_id
             and fi.id=v_slot.current_found_item_id) then
      return jsonb_build_object('error','WORKFLOW_CHANGED');
    end if;
  end if;

  begin
    v_recorded_at := (p_snapshot->>'recorded_at')::timestamptz;
  exception when others then
    return jsonb_build_object('error','STALE_HARDWARE_STATE');
  end;
  if v_recorded_at not between clock_timestamp()-interval '10 seconds'
                               and clock_timestamp()+interval '5 seconds'
     or p_snapshot #>> '{pi,mode}' is distinct from 'real'
     or p_snapshot #>> '{pi,doors,pocket,door}' is distinct from 'closed'
     or p_snapshot #>> '{pi,doors,medium,door}' is distinct from 'closed'
     or p_snapshot #> '{pi,doors,pocket,raw_level}' is null
     or p_snapshot #> '{pi,doors,pocket,raw_level}' = 'null'::jsonb
     or p_snapshot #> '{pi,doors,medium,raw_level}' is null
     or p_snapshot #> '{pi,doors,medium,raw_level}' = 'null'::jsonb
     or p_snapshot #>> '{pi,outputs,pocket_solenoid}' is distinct from 'false'
     or p_snapshot #>> '{pi,outputs,medium_solenoid}' is distinct from 'false'
     or p_snapshot #>> '{local_warning,active}' is distinct from 'false'
     or p_snapshot #>> '{local_warning,monitoring}' is distinct from 'false'
     or p_snapshot #>> '{local_warning,sync_pending}' is distinct from 'false'
     or p_snapshot #>> '{local_warning,locally_completed}' is distinct from 'false'
     or jsonb_typeof(p_snapshot->'pre_activation_hx711_rejections') is distinct from 'array'
     or not exists (select 1 from jsonb_array_elements(
          p_snapshot->'pre_activation_hx711_rejections') entry
          where entry->>'id'=v_tx.command_id
            and entry->>'code'='hx711_sensor_not_ready') then
    return jsonb_build_object('error','HARDWARE_NOT_SAFE');
  end if;
  if exists (select 1 from public.sauli_hardware_incidents
      where unit_id=v_device.unit_id and active) then
    return jsonb_build_object('error','HARDWARE_NOT_SAFE');
  end if;
  if exists (select 1 from jsonb_array_elements(
      case when jsonb_typeof(p_snapshot->'events')='array'
           then p_snapshot->'events' else '[]'::jsonb end) e
      where e->>'command_id'=v_tx.command_id
        and e->>'kind' in ('workflow_door_opened','pocket_door_open','medium_door_open')) then
    return jsonb_build_object('error','HARDWARE_NOT_SAFE');
  end if;
  if p_snapshot #>> '{last_unlock,command_id}' = v_tx.command_id
     or p_snapshot #>> '{door_workflow,command_id}' = v_tx.command_id then
    return jsonb_build_object('error','HARDWARE_NOT_SAFE');
  end if;

  insert into public.sauli_hardware_review_resolutions
    (unit_id,assigned_slot_id,actor_id,reason,previous_phase,previous_command_id)
    values (v_device.unit_id,v_tx.assigned_slot_id,v_device.id,
      'Authenticated HX711 rejection before door activation',
      v_tx.phase,v_tx.command_id);
  update public.sauli_hardware_transactions set
    phase='awaiting_door_open', command_id=null, opened_at=null,
    closed_at=null, close_telemetry_seq=null, close_boot_id=null, updated_at=now()
    where unit_id=v_device.unit_id;
  return jsonb_build_object('status','recovered');
end $$;

revoke all on function public.sauli_recover_direct_preactivation_hx711(
  uuid,uuid,uuid,jsonb) from public,anon,authenticated;
grant execute on function public.sauli_recover_direct_preactivation_hx711(
  uuid,uuid,uuid,jsonb) to service_role;

commit;

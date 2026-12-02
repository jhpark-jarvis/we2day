begin;

-- Chromium Web Push uses both FCM paths and may include a colon in its token.
create or replace function public.manage_push_subscription(
  p_action text, p_endpoint text default '', p_p256dh text default '',
  p_auth text default '', p_vapid_key text default ''
) returns jsonb language plpgsql security definer set search_path = '' as $$
declare
  actor uuid := we2day_private.actor();
  row public.push_subscriptions;
begin
  perform 1 from auth.users where id = actor for update;
  if p_action = 'remove_all' then
    delete from public.push_subscriptions where owner_id = actor;
    return jsonb_build_object('enabled',false);
  end if;
  if p_action is null or p_action not in
    ('register','status','remove','claim','automatic_on','automatic_off')
    or p_endpoint is null or char_length(p_endpoint) > 2048
    or p_endpoint !~ '^https://(web[.]push[.]apple[.]com/[A-Za-z0-9_/-]+|fcm[.]googleapis[.]com/(fcm/send|wp)/[A-Za-z0-9_-]+(:[A-Za-z0-9_-]+)?|updates[.]push[.]services[.]mozilla[.]com/wpush/v2/[A-Za-z0-9_-]+)$'
  then raise sqlstate 'PT422' using message = 'invalid_push_subscription'; end if;
  if p_action = 'remove' then
    delete from public.push_subscriptions where owner_id = actor and endpoint = p_endpoint;
    return jsonb_build_object('enabled',false);
  end if;
  select * into row from public.push_subscriptions where owner_id = actor and endpoint = p_endpoint;
  if p_action = 'automatic_off' then
    update public.push_subscriptions set automatic_enabled=false, automatic_since=null,
      generation=gen_random_uuid() where owner_id=actor and endpoint=p_endpoint;
    return jsonb_build_object('automatic_enabled',false);
  end if;
  if p_action = 'status' then
    return jsonb_build_object(
      'enabled',coalesce(row.expires_at>now() and row.vapid_key=p_vapid_key,false),
      'automatic_enabled',coalesce(row.automatic_enabled and row.expires_at>now()
        and row.vapid_key=p_vapid_key and we2day_private.my_couple() is not null,false));
  end if;
  if we2day_private.my_couple() is null then
    raise sqlstate 'PT409' using message = 'couple_required';
  end if;
  if p_action = 'register' then
    if p_p256dh is null or p_p256dh !~ '^[A-Za-z0-9_-]{87}$'
      or p_auth is null or p_auth !~ '^[A-Za-z0-9_-]{22}$'
      or p_vapid_key is null or p_vapid_key !~ '^[A-Za-z0-9_-]{87}$'
    then raise sqlstate 'PT422' using message = 'invalid_push_subscription'; end if;
    delete from public.push_subscriptions where owner_id=actor and expires_at<=now();
    if not exists(select 1 from public.push_subscriptions where owner_id=actor and endpoint=p_endpoint)
      and (select count(*) from public.push_subscriptions where owner_id=actor)>=5 then
      raise sqlstate 'PT409' using message = 'push_device_limit';
    end if;
    insert into public.push_subscriptions(owner_id,endpoint,p256dh,auth_key,vapid_key,expires_at)
    values(actor,p_endpoint,p_p256dh,p_auth,p_vapid_key,now()+interval '30 days')
    on conflict(owner_id,endpoint) do update set
      p256dh=excluded.p256dh,auth_key=excluded.auth_key,vapid_key=excluded.vapid_key,
      expires_at=excluded.expires_at,
      automatic_enabled=case when push_subscriptions.p256dh=excluded.p256dh
        and push_subscriptions.auth_key=excluded.auth_key
        and push_subscriptions.vapid_key=excluded.vapid_key
        then push_subscriptions.automatic_enabled else false end,
      automatic_since=case when push_subscriptions.p256dh=excluded.p256dh
        and push_subscriptions.auth_key=excluded.auth_key
        and push_subscriptions.vapid_key=excluded.vapid_key
        then push_subscriptions.automatic_since else null end,
      generation=case when push_subscriptions.p256dh=excluded.p256dh
        and push_subscriptions.auth_key=excluded.auth_key
        and push_subscriptions.vapid_key=excluded.vapid_key
        then push_subscriptions.generation else gen_random_uuid() end;
    return jsonb_build_object('enabled',true);
  end if;
  if row.owner_id is null or row.expires_at<=now() or row.vapid_key<>p_vapid_key then
    raise sqlstate 'PT409' using message = 'push_registration_required';
  end if;
  if p_action = 'automatic_on' then
    update public.push_subscriptions set automatic_enabled=true,
      automatic_since=coalesce(automatic_since,now()),
      generation=case when automatic_enabled then generation else gen_random_uuid() end
      where owner_id=actor and endpoint=p_endpoint;
    return jsonb_build_object('automatic_enabled',true);
  end if;
  if row.last_test_at > now()-interval '60 seconds' then
    raise sqlstate 'PT409' using message = 'push_test_limited';
  end if;
  update public.push_subscriptions set last_test_at=now()
    where owner_id=actor and endpoint=p_endpoint;
  return jsonb_build_object('endpoint',row.endpoint,'keys',
    jsonb_build_object('p256dh',row.p256dh,'auth',row.auth_key));
end;
$$;

commit;

-- What a public address needs: a bound on what one visitor can use up, and a mark on what did not
-- come from a live call.

-- A shop that is not live still works. Its assistant answers from recordings only.
alter table shop.workspaces add column live boolean not null default true;
alter table shop.messages add column recorded boolean not null default false;

alter table shop.counters drop constraint counters_name_check;
alter table shop.counters add constraint counters_name_check
  check (name in ('action', 'booking', 'sale', 'message', 'conversation', 'answer'));

-- How many shops each visitor opened today. "code" is a keyed hash that changes every day, and
-- yesterday's rows go as soon as somebody opens a shop. Nobody reads this table directly.
create table spend.visitors (
  day date not null,
  code text not null,
  shops int not null,
  primary key (day, code)
);
alter table spend.visitors owner to counter_owner;

-- A copy of the shop for one visitor. Past their first few of the day, it is not a live one.
create function shop.open_copy(new_id uuid, ttl interval, visitor text, live_shops int, room int)
  returns void language plpgsql security definer set search_path = '' as $$
declare
  today constant date := (now() at time zone 'UTC')::date;
  opened int;
begin
  -- The template is one of the rows, so this leaves space for exactly "room" copies.
  if (select count(*) from shop.workspaces) > room then
    raise exception 'no room for another shop' using errcode = 'configuration_limit_exceeded';
  end if;
  perform shop.clone_workspace(new_id, ttl);
  if visitor is null then
    return;
  end if;
  delete from spend.visitors where day < today;
  insert into spend.visitors as v (day, code, shops) values (today, visitor, 1)
    on conflict (day, code) do update set shops = v.shops + 1
    returning shops into opened;
  update shop.workspaces set live = false where id = new_id and opened > live_shops;
end $$;

create function spend.fits(workspace uuid, micros bigint, day_cap bigint, month_cap bigint)
  returns boolean language sql stable security definer set search_path = '' as $$
  select not exists (select from shop.workspaces where id = workspace and not live)
    and spend.since(date_trunc('day', now(), 'UTC')) + micros <= day_cap
    and spend.since(date_trunc('month', now(), 'UTC')) + micros <= month_cap
$$;

create or replace function spend.reserve(call uuid, workspace uuid, conversation uuid,
    model_id text, micros bigint, day_cap bigint, month_cap bigint) returns boolean
  language plpgsql volatile security definer set search_path = '' as $$
begin
  perform pg_advisory_xact_lock(4213078);
  if not spend.fits(workspace, micros, day_cap, month_cap) then
    return false;
  end if;
  insert into spend.calls (id, workspace_id, conversation_id, model, reserved_micros)
    values (call, workspace, conversation, model_id, micros);
  return true;
end $$;

do $$
declare f regprocedure;
begin
  foreach f in array array[
    'shop.open_copy(uuid, interval, text, int, int)',
    'spend.fits(uuid, bigint, bigint, bigint)']::regprocedure[]
  loop
    execute format('alter function %s owner to counter_owner', f);
    execute format('revoke execute on function %s from public', f);
    execute format('grant execute on function %s to counter_app', f);
  end loop;
end $$;

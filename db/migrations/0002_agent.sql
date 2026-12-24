-- What an agent needs on top of the shop: a transcript, its own history, a payment sandbox and a
-- spending ledger. counter_tools gets nothing here.

-- One worker answers a conversation at a time, and holds it for a short lease it keeps renewing.
-- The prefix is the model, instructions and tools the conversation started with.
alter table shop.conversations
  add column turn_id uuid,
  add column turn_until timestamptz,
  add column prefix_sha256 text,
  add constraint a_turn_has_a_lease check ((turn_id is null) = (turn_until is null));

-- What people read on the screen. "seen" means the agent has it in its history.
create table shop.messages (
  workspace_id uuid not null,
  conversation_id uuid not null,
  seq int not null,
  author text not null check (author in ('customer', 'agent', 'person', 'shop')),
  author_name text not null check (length(author_name) between 1 and 60),
  body text not null check (length(body) between 1 and 20000),
  seen boolean not null default false,
  created_at timestamptz not null default now(),
  primary key (workspace_id, conversation_id, seq),
  foreign key (workspace_id, conversation_id) references shop.conversations on delete cascade
);

-- What the model reads. The text is exactly what was sent or received: the API checks earlier
-- turns, and jsonb would reorder them. Rows are only ever added.
create table shop.turns (
  workspace_id uuid not null,
  conversation_id uuid not null,
  seq int not null,
  role text not null check (role in ('user', 'assistant', 'system')),
  content text not null,
  created_at timestamptz not null default now(),
  primary key (workspace_id, conversation_id, seq),
  foreign key (workspace_id, conversation_id) references shop.conversations on delete cascade
);

-- Stands in for a payment provider. The key belongs to the request, so sending it twice pays once.
create table shop.payments (
  workspace_id uuid not null references shop.workspaces on delete cascade,
  request_key text not null,
  amount_cents int not null check (amount_cents > 0),
  created_at timestamptz not null default now(),
  primary key (workspace_id, request_key)
);

alter table shop.counters drop constraint counters_name_check;
alter table shop.counters add constraint counters_name_check
  check (name in ('action', 'booking', 'sale', 'message'));

do $$
declare t text;
begin
  foreach t in array array['messages', 'turns', 'payments']
  loop
    execute format('alter table shop.%I enable row level security', t);
    execute format('alter table shop.%I force row level security', t);
    execute format('alter table shop.%I owner to counter_owner', t);
    execute format('create policy app_workspace on shop.%I to counter_app
      using (workspace_id = shop.current_workspace())
      with check (workspace_id = shop.current_workspace())', t);
    execute format('grant select, insert on shop.%I to counter_app', t);
  end loop;
end $$;
grant update (seen) on shop.messages to counter_app;

-- Conversations a worker should pick up: something unread, or a turn whose worker went away.
create function shop.unfinished_conversations()
  returns table (workspace_id uuid, customer_id int, conversation_id uuid)
  language sql stable security definer set search_path = '' as $$
  select c.workspace_id, c.customer_id, c.id
  from shop.conversations c join shop.workspaces w on w.id = c.workspace_id
  where w.expires_at > now() and c.state = 'agent'
    and (c.turn_until < now() or (c.turn_id is null and exists (
      select from shop.messages m
      where m.workspace_id = c.workspace_id and m.conversation_id = c.id
        and m.author = 'customer' and not m.seen)))
$$;

-- Requests a person approved that have not been carried out.
create function shop.unfinished_requests() returns table (workspace_id uuid, ref int)
  language sql stable security definer set search_path = '' as $$
  select a.workspace_id, a.ref
  from shop.actions a join shop.workspaces w on w.id = a.workspace_id
  where w.expires_at > now() and a.status = 'approved'
$$;

-- The ledger covers every shop and outlives them: deleting a visitor's copy must not give the
-- month its money back. Nobody reads or writes it except through these functions.
create schema spend;
grant usage on schema spend to counter_owner, counter_app;

create table spend.calls (
  id uuid primary key,
  workspace_id uuid not null,
  conversation_id uuid not null,
  model text not null,
  reserved_micros bigint not null check (reserved_micros > 0),
  spent_micros bigint check (spent_micros >= 0),
  state text not null default 'open' check (state in ('open', 'settled', 'void')),
  usage jsonb,
  created_at timestamptz not null default now(),
  check ((state = 'open') = (spent_micros is null))
);
create index on spend.calls (created_at);
create index on spend.calls (conversation_id);
alter table spend.calls owner to counter_owner;

-- A call that never reported back counts in full.
create function spend.since(start timestamptz) returns bigint
  language sql stable security definer set search_path = '' as $$
  select coalesce(sum(coalesce(spent_micros, reserved_micros)), 0)::bigint
  from spend.calls where created_at >= start
$$;

-- Set the worst case aside, or say no. Callers take turns, so two cannot share the last cent.
create function spend.reserve(call uuid, workspace uuid, conversation uuid, model_id text,
    micros bigint, day_cap bigint, month_cap bigint) returns boolean
  language plpgsql volatile security definer set search_path = '' as $$
begin
  perform pg_advisory_xact_lock(4213078);
  if spend.since(date_trunc('day', now(), 'UTC')) + micros > day_cap
    or spend.since(date_trunc('month', now(), 'UTC')) + micros > month_cap then
    return false;
  end if;
  insert into spend.calls (id, workspace_id, conversation_id, model, reserved_micros)
    values (call, workspace, conversation, model_id, micros);
  return true;
end $$;

-- Null micros means the API refused the call and charged nothing.
create function spend.settle(call uuid, micros bigint, reported jsonb) returns void
  language plpgsql volatile security definer set search_path = '' as $$
begin
  update spend.calls
    set state = case when micros is null then 'void' else 'settled' end,
      spent_micros = coalesce(micros, 0), usage = reported
    where id = call and state = 'open';
  if not found then
    raise exception 'no open call %', call;
  end if;
end $$;

create function spend.of_conversation(conversation uuid) returns bigint
  language sql stable security definer set search_path = '' as $$
  select coalesce(sum(coalesce(spent_micros, reserved_micros)), 0)::bigint
  from spend.calls
  where conversation_id = conversation and workspace_id = shop.current_workspace()
$$;

do $$
declare f regprocedure;
begin
  foreach f in array array[
    'shop.unfinished_conversations()', 'shop.unfinished_requests()',
    'spend.since(timestamptz)', 'spend.of_conversation(uuid)',
    'spend.reserve(uuid, uuid, uuid, text, bigint, bigint, bigint)',
    'spend.settle(uuid, bigint, jsonb)']::regprocedure[]
  loop
    execute format('alter function %s owner to counter_owner', f);
    execute format('revoke execute on function %s from public', f);
    execute format('grant execute on function %s to counter_app', f);
  end loop;
end $$;

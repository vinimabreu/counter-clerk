-- Three roles. counter_app is the API. counter_tools is the only role the agent can reach, through
-- the MCP server. counter_owner owns the tables and the two functions that cross workspaces, and
-- cannot log in.
do $$
begin
  if not exists (select from pg_roles where rolname = 'counter_owner') then
    create role counter_owner nologin bypassrls;
  end if;
  if not exists (select from pg_roles where rolname = 'counter_app') then
    create role counter_app login;
  end if;
  if not exists (select from pg_roles where rolname = 'counter_tools') then
    create role counter_tools login;
  end if;
end $$;

create schema shop;
grant usage on schema shop to counter_owner, counter_app, counter_tools;

-- The seeded shop every visitor's copy is cloned from. No session can select it as its own.
create function shop.template_workspace() returns uuid
  language sql immutable parallel safe
  return '00000000-0000-0000-0000-000000000000'::uuid;

-- Unset context reads as null, and a null matches no row.
create function shop.current_workspace() returns uuid
  language sql stable parallel safe
  return nullif(nullif(current_setting('app.workspace_id', true), '')::uuid, shop.template_workspace());

create function shop.current_customer() returns int
  language sql stable parallel safe
  return nullif(current_setting('app.customer_id', true), '')::int;

create function shop.current_conversation() returns uuid
  language sql stable parallel safe
  return nullif(current_setting('app.conversation_id', true), '')::uuid;

-- Every table below hangs off a workspace and goes with it. The cascades exist for that one delete:
-- no role that logs in may delete anything.
--
-- business_date is the shop's own "today". It is part of the seed, so a recorded conversation
-- means the same thing on any day it is replayed.
create table shop.workspaces (
  id uuid primary key,
  business_date date not null,
  created_at timestamptz not null default now(),
  expires_at timestamptz not null
);

create table shop.customers (
  workspace_id uuid not null references shop.workspaces on delete cascade,
  id int not null,
  name text not null,
  email text not null,
  city text not null,
  primary key (workspace_id, id),
  unique (workspace_id, email)
);

create table shop.products (
  workspace_id uuid not null references shop.workspaces on delete cascade,
  sku text not null check (sku ~ '^[A-Z0-9-]{3,16}$'),
  name text not null,
  kind text not null check (kind in ('machine', 'accessory', 'part')),
  price_cents int not null check (price_cents > 0),
  stock int not null check (stock >= 0),
  final_sale boolean not null default false,
  primary key (workspace_id, sku)
);

create table shop.orders (
  workspace_id uuid not null,
  id int not null,
  customer_id int not null,
  status text not null check (status in ('processing', 'shipped', 'delivered', 'cancelled')),
  placed_on date not null,
  delivered_on date,
  carrier text,
  tracking text,
  primary key (workspace_id, id),
  unique (workspace_id, id, customer_id),
  foreign key (workspace_id, customer_id) references shop.customers on delete cascade,
  check ((status = 'delivered') = (delivered_on is not null)),
  check (delivered_on >= placed_on)
);

create table shop.order_lines (
  workspace_id uuid not null,
  order_id int not null,
  line_no int not null,
  customer_id int not null,
  sku text not null,
  qty int not null check (qty > 0),
  unit_cents int not null check (unit_cents > 0),
  total_cents int not null generated always as (qty * unit_cents) stored,
  primary key (workspace_id, order_id, line_no),
  unique (workspace_id, order_id, sku),
  unique (workspace_id, order_id, line_no, customer_id, total_cents),
  foreign key (workspace_id, order_id, customer_id)
    references shop.orders (workspace_id, id, customer_id) on delete cascade,
  foreign key (workspace_id, sku) references shop.products on delete cascade
);

create table shop.conversations (
  workspace_id uuid not null,
  id uuid not null,
  customer_id int not null,
  channel text not null check (channel in ('chat', 'email', 'n8n')),
  state text not null default 'agent' check (state in ('agent', 'needs_person', 'person', 'closed')),
  handoff_summary text,
  created_at timestamptz not null default now(),
  primary key (workspace_id, id),
  unique (workspace_id, id, customer_id),
  foreign key (workspace_id, customer_id) references shop.customers on delete cascade
);

create table shop.service_slots (
  workspace_id uuid not null references shop.workspaces on delete cascade,
  id int not null,
  day date not null,
  start_time time not null,
  taken boolean not null default false,
  primary key (workspace_id, id)
);

create table shop.bookings (
  workspace_id uuid not null,
  ref int not null,
  slot_id int not null,
  customer_id int not null,
  conversation_id uuid not null,
  machine text not null check (length(machine) between 2 and 80),
  problem text not null check (length(problem) between 3 and 300),
  status text not null default 'booked' check (status in ('booked', 'cancelled')),
  created_at timestamptz not null default now(),
  primary key (workspace_id, ref),
  foreign key (workspace_id, slot_id) references shop.service_slots on delete cascade,
  foreign key (workspace_id, conversation_id, customer_id)
    references shop.conversations (workspace_id, id, customer_id) on delete cascade
);
create unique index one_booking_per_slot on shop.bookings (workspace_id, slot_id)
  where status = 'booked';
create unique index one_booking_per_machine on shop.bookings (workspace_id, customer_id, lower(machine))
  where status = 'booked';

-- What waits for a person. The foreign key on total_cents means an amount that is not the
-- line's own total cannot be stored.
create table shop.actions (
  workspace_id uuid not null,
  ref int not null,
  conversation_id uuid not null,
  customer_id int not null,
  kind text not null check (kind in ('refund', 'exchange')),
  order_id int not null,
  line_no int not null,
  amount_cents int not null,
  replacement_sku text,
  reason text not null check (length(reason) between 3 and 300),
  status text not null default 'pending'
    check (status in ('pending', 'approved', 'rejected', 'executed', 'failed')),
  decided_by text,
  decision_note text,
  decided_at timestamptz,
  executed_at timestamptz,
  created_at timestamptz not null default now(),
  primary key (workspace_id, ref),
  foreign key (workspace_id, conversation_id, customer_id)
    references shop.conversations (workspace_id, id, customer_id) on delete cascade,
  foreign key (workspace_id, order_id, line_no, customer_id, amount_cents)
    references shop.order_lines (workspace_id, order_id, line_no, customer_id, total_cents)
    on delete cascade,
  foreign key (workspace_id, replacement_sku) references shop.products on delete cascade,
  check ((kind = 'exchange') = (replacement_sku is not null)),
  check ((status = 'pending') = (decided_by is null))
);
-- One live request per order line, refund or exchange, whatever the code above it does.
create unique index one_request_per_line on shop.actions (workspace_id, order_id, line_no)
  where status <> 'rejected';

create table shop.sales (
  workspace_id uuid not null,
  ref int not null,
  conversation_id uuid not null,
  customer_id int not null,
  intended_use text not null check (length(intended_use) between 3 and 300),
  budget_cents int check (budget_cents > 0),
  sku text,
  created_at timestamptz not null default now(),
  primary key (workspace_id, ref),
  unique (workspace_id, conversation_id),
  foreign key (workspace_id, conversation_id, customer_id)
    references shop.conversations (workspace_id, id, customer_id) on delete cascade,
  foreign key (workspace_id, sku) references shop.products on delete cascade
);

-- Short references per shop, so the same conversation gets the same numbers every time.
create table shop.counters (
  workspace_id uuid not null references shop.workspaces on delete cascade,
  name text not null check (name in ('action', 'booking', 'sale')),
  value int not null,
  primary key (workspace_id, name)
);

do $$
declare t text;
begin
  foreach t in array array['workspaces', 'customers', 'products', 'orders', 'order_lines',
    'conversations', 'service_slots', 'bookings', 'actions', 'sales', 'counters']
  loop
    execute format('alter table shop.%I enable row level security', t);
    execute format('alter table shop.%I force row level security', t);
    execute format('alter table shop.%I owner to counter_owner', t);
  end loop;

  -- The API sees one shop at a time.
  foreach t in array array['customers', 'products', 'orders', 'order_lines', 'conversations',
    'service_slots', 'bookings', 'actions', 'sales', 'counters']
  loop
    execute format('create policy app_workspace on shop.%I to counter_app
      using (workspace_id = shop.current_workspace())
      with check (workspace_id = shop.current_workspace())', t);
  end loop;

  -- The tools see the shop's shelves and bench...
  foreach t in array array['products', 'counters']
  loop
    execute format('create policy tools_workspace on shop.%I to counter_tools
      using (workspace_id = shop.current_workspace())
      with check (workspace_id = shop.current_workspace())', t);
  end loop;

  -- ...and, of everything that belongs to a person, only the customer in this conversation.
  foreach t in array array['orders', 'order_lines', 'bookings', 'actions', 'sales']
  loop
    execute format('create policy tools_customer on shop.%I for select to counter_tools
      using (workspace_id = shop.current_workspace() and customer_id = shop.current_customer())', t);
  end loop;
end $$;

-- A tool can take a free slot. It cannot free one somebody else has.
create policy tools_workspace on shop.service_slots for select to counter_tools
  using (workspace_id = shop.current_workspace());
create policy tools_take on shop.service_slots for update to counter_tools
  using (workspace_id = shop.current_workspace() and not taken)
  with check (workspace_id = shop.current_workspace() and taken);

create policy app_workspace on shop.workspaces for select to counter_app
  using (id = shop.current_workspace());
create policy tools_workspace on shop.workspaces for select to counter_tools
  using (id = shop.current_workspace());
create policy tools_customer on shop.customers for select to counter_tools
  using (workspace_id = shop.current_workspace() and id = shop.current_customer());

-- True while the agent still has this conversation. Every write below depends on it.
create function shop.agent_has_conversation() returns boolean
  language sql stable
  return exists (
    select from shop.conversations c
    where c.workspace_id = shop.current_workspace() and c.id = shop.current_conversation()
      and c.customer_id = shop.current_customer() and c.state = 'agent');

-- A tool can ask. Only the API, acting for a person, can decide.
create policy tools_ask on shop.actions for insert to counter_tools with check (
  workspace_id = shop.current_workspace() and customer_id = shop.current_customer()
  and conversation_id = shop.current_conversation() and status = 'pending'
  and shop.agent_has_conversation());
create policy tools_book on shop.bookings for insert to counter_tools with check (
  workspace_id = shop.current_workspace() and customer_id = shop.current_customer()
  and conversation_id = shop.current_conversation() and status = 'booked'
  and shop.agent_has_conversation());
create policy tools_sale on shop.sales for insert to counter_tools with check (
  workspace_id = shop.current_workspace() and customer_id = shop.current_customer()
  and conversation_id = shop.current_conversation() and shop.agent_has_conversation());
create policy tools_sale_update on shop.sales for update to counter_tools using (
  workspace_id = shop.current_workspace() and conversation_id = shop.current_conversation()
  and shop.agent_has_conversation());

-- A tool can move its own conversation from the agent to the queue, and never back. Once a person
-- has it the row no longer matches, so locking it for a write finds nothing.
create policy tools_conversation on shop.conversations for select to counter_tools using (
  workspace_id = shop.current_workspace() and id = shop.current_conversation()
  and customer_id = shop.current_customer());
create policy tools_hand_over on shop.conversations for update to counter_tools using (
  workspace_id = shop.current_workspace() and id = shop.current_conversation()
  and customer_id = shop.current_customer() and state = 'agent')
  with check (state = 'needs_person');

grant select on all tables in schema shop to counter_app, counter_tools;
grant insert, update on shop.conversations, shop.bookings, shop.actions, shop.sales to counter_app;
grant update on shop.products, shop.service_slots, shop.counters to counter_app;

grant insert on shop.actions, shop.bookings, shop.sales to counter_tools;
grant update (intended_use, budget_cents, sku) on shop.sales to counter_tools;
grant update (taken) on shop.service_slots to counter_tools;
grant update (value) on shop.counters to counter_tools;
grant update (state, handoff_summary) on shop.conversations to counter_tools;

-- Copy the seeded shop for one visitor.
create function shop.clone_workspace(new_id uuid, ttl interval) returns void
  language plpgsql security definer set search_path = '' as $$
declare src constant uuid := shop.template_workspace();
begin
  if new_id = src then
    raise exception 'the template is not a copy';
  end if;
  if ttl is null or ttl <= interval '0' or ttl > interval '24 hours' then
    raise exception 'a copy lives between 0 and 24 hours';
  end if;
  insert into shop.workspaces (id, business_date, expires_at)
    select new_id, business_date, now() + ttl from shop.workspaces where id = src;
  if not found then
    raise exception 'the shop has not been seeded';
  end if;
  insert into shop.customers select new_id, id, name, email, city
    from shop.customers where workspace_id = src;
  insert into shop.products select new_id, sku, name, kind, price_cents, stock, final_sale
    from shop.products where workspace_id = src;
  insert into shop.orders
    select new_id, id, customer_id, status, placed_on, delivered_on, carrier, tracking
    from shop.orders where workspace_id = src;
  insert into shop.order_lines (workspace_id, order_id, line_no, customer_id, sku, qty, unit_cents)
    select new_id, order_id, line_no, customer_id, sku, qty, unit_cents
    from shop.order_lines where workspace_id = src;
  insert into shop.service_slots select new_id, id, day, start_time, taken
    from shop.service_slots where workspace_id = src;
  insert into shop.counters select new_id, name, value
    from shop.counters where workspace_id = src;
end $$;

create function shop.purge_expired_workspaces() returns int
  language plpgsql security definer set search_path = '' as $$
declare gone int;
begin
  delete from shop.workspaces where expires_at < now() and id <> shop.template_workspace();
  get diagnostics gone = row_count;
  return gone;
end $$;

alter function shop.clone_workspace(uuid, interval) owner to counter_owner;
alter function shop.purge_expired_workspaces() owner to counter_owner;
revoke execute on function shop.clone_workspace(uuid, interval) from public;
revoke execute on function shop.purge_expired_workspaces() from public;
grant execute on function shop.clone_workspace(uuid, interval) to counter_app;
grant execute on function shop.purge_expired_workspaces() to counter_app;

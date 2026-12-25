-- Two ways out of the shop. HubSpot gets the people who wrote and the sales they asked about. And a
-- workflow somewhere else can bring an enquiry in, and is told what the shop says to it.

-- What the CRM should have, made from what the shop has. A sale that changes while it is being sent
-- is still different afterwards, so it goes again.
create view shop.crm_wanted with (security_invoker = true) as
  select k.workspace_id, 'contact' as kind, k.id,
    jsonb_build_object('email', k.email, 'name', k.name, 'city', k.city) as wanted
  from shop.customers k
  where exists (
    select from shop.conversations c join shop.messages m
      on m.workspace_id = c.workspace_id and m.conversation_id = c.id
    where c.workspace_id = k.workspace_id and c.customer_id = k.id and m.author = 'customer')
  union all
  select s.workspace_id, 'deal', s.ref,
    jsonb_build_object('contact', s.customer_id, 'name', k.name, 'use', s.intended_use,
      'budget_cents', s.budget_cents, 'item', p.name)
  from shop.sales s
  join shop.customers k on k.workspace_id = s.workspace_id and k.id = s.customer_id
  left join shop.products p on p.workspace_id = s.workspace_id and p.sku = s.sku;
alter view shop.crm_wanted owner to counter_owner;
grant select on shop.crm_wanted to counter_app;

-- "sent" is what the CRM last took. "tried" is what it last did not, for which "problem" says why.
-- That is left alone until "again_at", unless the shop has something else to say by then.
create table shop.crm_records (
  workspace_id uuid not null references shop.workspaces on delete cascade,
  kind text not null check (kind in ('contact', 'deal')),
  id int not null,
  crm_id text,
  sent jsonb,
  tried jsonb,
  again_at timestamptz,
  refused boolean not null default false,
  problem text,
  primary key (workspace_id, kind, id)
);
alter table shop.crm_records enable row level security;
alter table shop.crm_records force row level security;
alter table shop.crm_records owner to counter_owner;
create policy app_workspace on shop.crm_records to counter_app
  using (workspace_id = shop.current_workspace())
  with check (workspace_id = shop.current_workspace());
grant select, insert, update on shop.crm_records to counter_app;

-- Contacts first: a deal hangs on one, and waits until it is there.
create function shop.crm_due() returns table (workspace_id uuid, kind text, id int)
  language sql stable security definer set search_path = '' as $$
  select w.workspace_id, w.kind, w.id
  from shop.crm_wanted w
  join shop.workspaces s on s.id = w.workspace_id
  left join shop.crm_records r
    on r.workspace_id = w.workspace_id and r.kind = w.kind and r.id = w.id
  where s.expires_at > now() and r.sent is distinct from w.wanted
    and (r.tried is distinct from w.wanted or r.again_at <= now())
    and (w.kind = 'contact' or exists (
      select from shop.crm_records c
      where c.workspace_id = w.workspace_id and c.kind = 'contact'
        and c.id = (w.wanted ->> 'contact')::int and c.crm_id is not null))
  order by w.kind, w.workspace_id, w.id
$$;
alter function shop.crm_due() owner to counter_owner;
revoke execute on function shop.crm_due() from public;
grant execute on function shop.crm_due() to counter_app;

-- Somebody who filled in a form chose this name. It is what they say, like the rest of the form.
alter table shop.customers add column self_named boolean not null default false;
grant insert on shop.customers to counter_app;

-- The names the workflow gave: to the enquiry, and to each message in it. The same one again is the
-- same thing again.
alter table shop.conversations
  add column enquiry text check (length(enquiry) between 1 and 200),
  add unique (workspace_id, enquiry),
  add constraint only_from_outside check (enquiry is null or channel = 'n8n');
alter table shop.messages
  add column outside_id text check (length(outside_id) between 1 and 200),
  add unique (workspace_id, conversation_id, outside_id),
  add column told text check (told in ('sent', 'refused'));
grant update (outside_id, told) on shop.messages to counter_app;

-- Conversations with something the workflow has not been told, in every shop.
create function shop.untold_enquiries() returns table (workspace_id uuid, conversation_id uuid)
  language sql stable security definer set search_path = '' as $$
  select c.workspace_id, c.id
  from shop.conversations c join shop.workspaces w on w.id = c.workspace_id
  where c.enquiry is not null and w.expires_at > now() and exists (
    select from shop.messages m
    where m.workspace_id = c.workspace_id and m.conversation_id = c.id
      and m.author <> 'customer' and m.told is null)
$$;
alter function shop.untold_enquiries() owner to counter_owner;
revoke execute on function shop.untold_enquiries() from public;
grant execute on function shop.untold_enquiries() to counter_app;

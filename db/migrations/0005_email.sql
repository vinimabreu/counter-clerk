-- Email as a second way in and out. A conversation started by email is answered by email.

-- The subject is the customer's words.
alter table shop.conversations add column subject text check (length(subject) between 1 and 200);

-- One row per email in either direction. Its Message-ID is what a reply points at, and what tells
-- an email that comes in twice from a new one. An "unproven" one came in with nothing that shows who
-- sent it.
create table shop.emails (
  workspace_id uuid not null,
  message_id text not null check (length(message_id) between 3 and 500),
  conversation_id uuid not null,
  state text not null check (state in ('received', 'unproven', 'ready', 'sent', 'refused')),
  created_at timestamptz not null default clock_timestamp(),
  primary key (workspace_id, message_id),
  foreign key (workspace_id, conversation_id) references shop.conversations on delete cascade
);
create index on shop.emails (workspace_id, conversation_id);

-- Null on what the shop said in an email conversation means that no email carries it yet.
alter table shop.messages
  add column email_id text,
  add foreign key (workspace_id, email_id) references shop.emails;

alter table shop.emails enable row level security;
alter table shop.emails force row level security;
alter table shop.emails owner to counter_owner;
create policy app_workspace on shop.emails to counter_app
  using (workspace_id = shop.current_workspace())
  with check (workspace_id = shop.current_workspace());
grant select, insert on shop.emails to counter_app;
grant update (state) on shop.emails to counter_app;
grant update (email_id) on shop.messages to counter_app;

-- Conversations with something to send, in every shop. The messages are the queue.
create function shop.unsent_emails() returns table (workspace_id uuid, conversation_id uuid)
  language sql stable security definer set search_path = '' as $$
  select c.workspace_id, c.id
  from shop.conversations c join shop.workspaces w on w.id = c.workspace_id
  where c.channel = 'email' and w.expires_at > now() and (
    exists (select from shop.messages m
      where m.workspace_id = c.workspace_id and m.conversation_id = c.id
        and m.author <> 'customer' and m.email_id is null)
    or exists (select from shop.emails e
      where e.workspace_id = c.workspace_id and e.conversation_id = c.id and e.state = 'ready'))
$$;
alter function shop.unsent_emails() owner to counter_owner;
revoke execute on function shop.unsent_emails() from public;
grant execute on function shop.unsent_emails() to counter_app;

-- How far each mailbox was read. It belongs to no shop: one mailbox serves them all.
create schema mail;
grant usage on schema mail to counter_app;
create table mail.mailboxes (
  address text primary key,
  since timestamptz not null default date_trunc('second', now()),
  uidvalidity bigint not null default 0,
  last_uid bigint not null default 0
);
grant select, insert, update on mail.mailboxes to counter_app;

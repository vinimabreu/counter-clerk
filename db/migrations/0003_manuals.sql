-- The machine manuals. They are the shop's, not a visitor's: the same for every copy, so they are
-- not cloned, and there is nobody's data here for row-level security to keep apart.
create extension if not exists vector;

create schema manuals;
grant usage on schema manuals to counter_owner, counter_tools;

create table manuals.pages (
  machine text not null,
  page int not null check (page > 0),
  heading text not null,
  body text not null,
  embedding vector(384) not null,
  primary key (machine, page)
);
alter table manuals.pages owner to counter_owner;
grant select on manuals.pages to counter_tools;

-- The manual pages an answer rests on, as they were when it was sent.
alter table shop.messages add column sources jsonb not null default '[]'
  check (jsonb_typeof(sources) = 'array');

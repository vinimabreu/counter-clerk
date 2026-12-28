-- What the shop tells a customer comes with the lookups that show it. The agent's loop makes them
-- before the model answers, because a model that is only told goes on trusting its older lookup.
-- An empty list is the writer saying that there is nothing to look up. Leaving it out is refused.
alter table shop.messages add column look jsonb;

-- Until now the loop worked it out itself: every order with a decision in the conversation.
update shop.messages m set look = coalesce(
  (select jsonb_agg(distinct jsonb_build_object(
      'name', 'find_order', 'input', jsonb_build_object('order_number', a.order_id)))
    from shop.actions a
    where a.workspace_id = m.workspace_id and a.conversation_id = m.conversation_id
      and a.status <> 'pending'),
  '[]')
where m.author = 'shop';

alter table shop.messages
  add constraint shop_news_says_where_to_look check ((author = 'shop') = (look is not null)),
  add constraint look_is_a_list check (jsonb_typeof(look) = 'array');

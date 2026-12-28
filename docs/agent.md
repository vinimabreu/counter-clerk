# The agent

`agent.py` is the whole loop: ask Claude, run the tools it asks for, send what it wrote.

- **A person can step in at any moment.** The answer is checked against the conversation's state in
  the same transaction that saves it, so one that was already on its way is dropped.
- **It survives a restart.** The model's history is in Postgres and only grows. A worker holds a
  conversation on a short lease; if it dies, the next one continues from the last saved step.
- **News from the shop wins over an answer being written.** If a refund is approved while the model
  is still saying it is in the queue, that answer is dropped, and the model is asked again with the
  news.
- **A decision is looked up, and then answered.** Only told in the middle of a conversation that a
  refund went through, Haiku 5.5 trusted its older lookup: in 13 of 30 calls it still said pending,
  and in the other 17 it asked to look again. Now the loop opens the order again before the model
  speaks, and none of 42 answers said pending. `scripts/measure_decisions.py` asks both ways.
- **News from the shop says where to look.** Whatever writes it also names the lookup that shows it,
  or says that there is none. The function has no default for that, and the database refuses the
  message without it, so a new kind of news cannot forget it. Naming the wrong lookup is still
  possible.
- **When it cannot finish, a person gets it.** A refusal, an answer cut short, a timeout, no budget
  or an error all end the same way: the conversation goes to the queue with the reason, and the
  customer reads a line this code wrote.
- **An approved refund is paid once.** The payment carries the request's own key, so carrying it out
  again after a crash does not pay again. The provider here is a sandbox: a table.

## What it can spend

Before each call, `spend.py` sets aside the most it could cost: every byte sent counted as a token
at the dearest input price, plus an answer of the maximum length. If that does not fit under the day
or month cap, the call is not made. Afterwards the ledger keeps the real cost. A call that never
came back stays charged in full, because it may have been. The caps live in Postgres behind a lock,
so parallel conversations cannot spend the same last cent, and deleting a visitor's shop does not
give the money back.

## Against the real API

The first real round was 20 calls on 2026-12-25 (UTC): the same three conversations (an order that
belongs to someone else, a refund, a repair booking) on Haiku 5.5 and on Sonnet 5.6. Haiku looked an
order up once more than Sonnet did, so the round's own limit cut its last sentence, after the repair
was booked. By the usage the API reported, it all cost US$0.0229, and no call cost more than was set
aside for it. That is a check that the pieces fit the real API, not a measure of how good the
answers are.

Rounds 2 and 3, the same day, were 27 calls and US$0.0601, with the questions and what should come
back written down first:

- The four manual questions came out right on both models: E6 from its page, skipped stitches from
  theirs, and "the shop has no manual for that one" and "the manual does not say" for the two that
  have no answer. A second question about the same machine cited its page too.
- One of those answers went past what the shop knows. Asked how to oil the machine with no manual,
  Haiku said so, then added that a label or the paperwork "may have oiling points". The prompt tells
  it not to.
- On Haiku, a refund was approved while the answer about it was on its way. That answer was dropped,
  and the new one said the money was coming.
- One expectation was wrong: that every call after a conversation's first would read the cache. The
  first call that carried manual pages read nothing from it, on both models. The next ones read
  3,880 tokens, against 3,083 for calls without pages, so the two kinds are cached apart.

`scripts/live_round.py` runs each round, with that round's own limits.

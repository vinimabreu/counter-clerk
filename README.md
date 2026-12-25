# counter-clerk

An AI agent that works a shop counter: it looks up orders, books repairs and queues refunds for a
person to approve.

**In progress.** The shop, the tools, the agent and the panel work. Next come the machine manuals,
email and a CRM.

The shop, Pennywhistle Sewing, is fictional, and so is every customer, brand and order in it.

## What the tools can and cannot do

| Tool | What it does | Who decides |
|---|---|---|
| `find_order` | One of this customer's orders, by number | the agent |
| `check_stock` | Items by name or code, with price and stock | the agent |
| `list_service_slots`, `book_service` | Free times at the repair bench, and a booking | the agent |
| `open_sale` | A note for the sales team: use, budget, item | the agent |
| `hand_to_person` | Hands the conversation over, with a summary | the agent |
| `request_refund`, `request_exchange` | Puts a request in the approval queue | **a person** |

Three things hold without trusting the model, or the Python above the database:

- **Whose data it is.** No tool takes a customer as an argument. The API signs a ten-minute token
  for one conversation, and Postgres row-level security shows the tools that customer and nobody
  else. An order that belongs to someone else gets the same answer as one that does not exist.
- **Who decides.** The tools connect with a database role that can insert a pending request and has
  no permission to approve, change or delete one. The amount has to be the order line's own total.
- **One request per item.** Asking twice, from two conversations or at the same instant, finds the
  first request. A unique index stands behind the check.

Once a person takes a conversation over, the tools stop writing in it. A takeover waits for a write
that is already in progress, and a write that arrives during a takeover waits and then gives up.

## The agent

`agent.py` is the whole loop: ask Claude, run the tools it asks for, send what it wrote.

- **A person can step in at any moment.** The answer is checked against the conversation's state in
  the same transaction that saves it, so one that was already on its way is dropped.
- **It survives a restart.** The model's history is in Postgres and only grows. A worker holds a
  conversation on a short lease; if it dies, the next one continues from the last saved step.
- **News from the shop wins over an answer being written.** If a refund is approved while the model
  is still saying it is in the queue, that answer is dropped, and the model is asked again with the
  news.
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

The first real round was 20 calls on 2026-12-25 (UTC): the same three conversations (an order that
belongs to someone else, a refund, a repair booking) on Haiku 5.5 and on Sonnet 5.6. Haiku looked an
order up once more than Sonnet did, so the round's own limit cut its last sentence, after the repair
was booked. By the usage the API reported, it all cost US$0.0229, and no call cost more than was set
aside for it. That is a check that the pieces fit the real API, not a measure of how good the
answers are. `scripts/live_round.py` runs it, with its own limits.

## The panel

One page shows both sides of the counter: the queue and the case on the left, the customer's chat
on the right. A visitor plays both. Yellow marks what waits for a person, and nothing else.

- **A case has what a decision needs:** the amount, the order's dates, the reason, what the
  assistant looked up and the conversation itself. Approving keeps the case on the page, so its
  result is seen.
- **The numbers are counted from stored facts,** in this visitor's shop only. "Without a person"
  means the assistant answered, nobody took the conversation over and there was nothing to approve.
  It does not claim that the customer's problem is solved.
- **The types come from the API.** `scripts/web_types.py` writes `web/src/types.ts` from the schema,
  and a test fails when the file is out of date.

React and TypeScript, one stylesheet, no component library. The font is Inter, served from here
under its own licence (`web/public/LICENSE-Inter.txt`). It was checked in Chromium at 1440, 1024 and
390 pixels wide, with the keyboard alone, and for text contrast of at least 4.5 to 1. It has not
been tried with a screen reader.

## Run it

With Docker, a filled `.env` and an Anthropic API key:

```sh
cp .env.example .env    # then set ANTHROPIC_API_KEY and the two secrets
docker compose up --build
```

Open http://localhost:8000. Only that port is published, and only on this machine. The database, the
tools and the API run as separate containers. The two that run this code have no write access to
their own disk, and each gets only the passwords it uses. The model key goes to the API alone.

Every message a visitor sends calls the model, which costs money, up to the caps in `.env`.

### Without Docker

Python 3.14, Node 26 and a Postgres 17 you can throw away:

```sh
docker run -d --name counter-clerk-db -e POSTGRES_PASSWORD=local-only \
  -p 127.0.0.1:55432:5432 pgvector/pgvector:0.8.7-pg17
python3.14 -m venv .venv
.venv/bin/pip install --require-hashes -r requirements/runtime.txt -r requirements/dev.txt
(cd web && npm ci && npm run build)

set -a; . ./.env; set +a; export PYTHONPATH=src
.venv/bin/python -m counterclerk.migrate
.venv/bin/uvicorn --factory counterclerk.tools_server:from_env --port 8001 &
.venv/bin/uvicorn --factory counterclerk.api:from_env --port 8000
```

To change the panel, leave those two running and start `npm run dev` in `web/`.

To watch the tools answer over HTTP with no model and no key, run `scripts/walkthrough.py` with the
same environment.

## Test it

```sh
COUNTER_TEST_ADMIN_URL=postgresql://postgres:local-only@127.0.0.1:55432/postgres .venv/bin/pytest
(cd web && npm test)
```

Without that variable the database tests are skipped, except in CI, where they fail. The suite
creates its own database and drops it afterwards, but it also resets the passwords of the two
roles, so do not point it at a server something else is using. No test calls the model: a scripted
one takes its place, and the test session refuses to look up any address outside this machine.

MIT licensed.

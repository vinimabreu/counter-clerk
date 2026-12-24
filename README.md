# counter-clerk

An AI agent that works a shop counter: it looks up orders, books repairs and queues refunds for a
person to approve.

**In progress.** What is here now is the shop without the AI: the database, the house rules and the
MCP server with the tools an agent will use. There is no model call in this repository yet.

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

## Run it

Python 3.14 and a Postgres 17 you can throw away:

```sh
docker run -d --name counter-clerk-db -e POSTGRES_PASSWORD=local-only \
  -p 127.0.0.1:55432:5432 pgvector/pgvector:0.8.7-pg17
python3.14 -m venv .venv
.venv/bin/pip install --require-hashes -r requirements/runtime.txt -r requirements/dev.txt

COUNTER_TEST_ADMIN_URL=postgresql://postgres:local-only@127.0.0.1:55432/postgres .venv/bin/pytest
```

Without that variable the database tests are skipped, except in CI, where they fail. The suite
creates its own database and drops it afterwards, but it also resets the passwords of the two
roles, so do not point it at a server something else is using. To watch the tools answer over HTTP:

```sh
export PYTHONPATH=src COUNTER_APP_PASSWORD=app COUNTER_TOOLS_PASSWORD=tools
export ADMIN_DATABASE_URL=postgresql://postgres:local-only@127.0.0.1:55432/postgres
export APP_DATABASE_URL=postgresql://counter_app:app@127.0.0.1:55432/postgres
export TOOLS_DATABASE_URL=postgresql://counter_tools:tools@127.0.0.1:55432/postgres
.venv/bin/python -m counterclerk.migrate
.venv/bin/python scripts/walkthrough.py
```

MIT licensed.

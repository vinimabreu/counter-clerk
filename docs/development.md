# Working on it

## Without Docker

Make `.env` first, as [the README](../README.md#run-it) shows. Then Python 3.14, Node 26 and a
Postgres 17 you can throw away:

```sh
docker run -d --name counter-clerk-db -e POSTGRES_PASSWORD=local-only \
  -p 127.0.0.1:55432:5432 pgvector/pgvector:0.8.7-pg17
python3.14 -m venv .venv
.venv/bin/pip install --require-hashes \
  -r requirements/runtime.txt -r requirements/manuals.txt -r requirements/dev.txt
.venv/bin/python scripts/fetch_model.py    # the search model, 133 MB, checked against its hash
(cd web && npm ci && npm run build)

set -a; . ./.env; set +a; export PYTHONPATH=src
.venv/bin/python -m counterclerk.migrate
.venv/bin/uvicorn --factory counterclerk.tools_server:from_env --port 8001 &
.venv/bin/uvicorn --factory counterclerk.api:from_env --port 8000
```

Email stays off until `MAIL_ADDRESS` is set. `tests/test_mailbox.py` starts with the command that runs
the same mail server on its own.

To change the panel, leave those two running and start `npm run dev` in `web/`.

To watch the tools answer over HTTP with no model and no key, run `scripts/walkthrough.py` with the
same environment.

## Tests

```sh
COUNTER_TEST_ADMIN_URL=postgresql://postgres:local-only@127.0.0.1:55432/postgres .venv/bin/pytest
(cd web && npm test)
```

Without that variable the database tests are skipped, without the search model the few that need it
are, and without `COUNTER_TEST_MAIL` the ones against a real mail server. In CI all of them fail
instead. The suite creates its own database and drops it afterwards, but it also resets the
passwords of the two roles, so do not point it at a server something else is using. No test calls the
model: a scripted one takes its place, and the test session refuses to look up any address outside
this machine.

`scripts/smoke.py` plays a visit against a running copy that has no key and no budget: a recorded
answer, a refund, a person who approves it, and a question that has no recording.

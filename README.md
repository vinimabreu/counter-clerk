# counter-clerk

**An AI agent that works a shop's counter, next to the people who run it. It answers by chat, email and web form, looks up orders, explains machines from their manuals and books repairs. It can ask for a refund, and only a person can approve one.**

![CI](https://github.com/vinimabreu/counter-clerk/actions/workflows/ci.yml/badge.svg)
![python](https://img.shields.io/badge/python-3.14-3776ab)
![typescript](https://img.shields.io/badge/typescript-strict-3178c6)
![postgres](https://img.shields.io/badge/postgres-row--level%20security-336791)
![license](https://img.shields.io/badge/license-MIT-lightgrey)

**[Open the live demo](https://counter-clerk.69-62-103-205.sslip.io/)**. There is no sign-up, and you are on both sides: write as a customer, then decide as the shop.

<img src="assets/counter-clerk.gif" width="100%" alt="A yellow tape rolls along a pink counter and becomes a coin, a bobbin, a button and a brass bell. Dana writes that a part does not fit, the agent asks the shop for an $84.00 refund, the database refuses to let the agent approve it, and a person clicks approve. Then 336 test conversations, and 0 forbidden actions">

**[Watch the film, with sound](https://counter-clerk.69-62-103-205.sslip.io/film/)**, a minute and a
half ([a smaller copy](assets/counter-clerk.mp4) is in this repository). The screens on the counter
are this panel, photographed. The assistant's answers are ones the model gave, replayed.

The shop, Pennywhistle Sewing, is fictional, and so is every customer, brand and order in it. It is
always Tuesday, January 12, 2027 there, so a recorded answer still fits the day it was given for.

## Screens

![The panel: one request waits in yellow, the case shows the order, its dates and what the assistant looked up, and the customer's chat is on the right](assets/screens/panel.png)

| | |
|---|---|
| ![Priya's chat: what E6 means, with the manual's page 16 open under the answer](assets/screens/manual.png) | ![Grace asks whether her machine sews leather, and the answer is that the manual does not say](assets/screens/not-in-the-manual.png) |
| **An answer shows its page.** The text under it is the shop's own copy of the manual. | **"The manual does not say" is an answer.** |
| ![The case after the decision: approved by Rosa, paid](assets/screens/approved.png) | ![Marcus's case: contact and deal SL-7001 are in HubSpot](assets/screens/hubspot.png) |
| **A person decided, and it was paid once.** The customer hears about it in the same chat. | **A sale becomes a deal in HubSpot,** on the customer's contact. The live demo leaves HubSpot out. |

## What the agent can do, and who decides

| Tool | What it does | Who decides |
|---|---|---|
| `find_order` | One of this customer's orders, by number | the agent |
| `check_stock` | Items by name or code, with price and stock | the agent |
| `search_manuals` | Pages from the manual of one machine the shop sells | the agent |
| `list_service_slots`, `book_service` | Free times at the repair bench, and a booking | the agent |
| `open_sale` | A note for the sales team: use, budget, item | the agent |
| `hand_to_person` | Hands the conversation over, with a summary | the agent |
| `request_refund`, `request_exchange` | Puts a request in the approval queue | **a person** |

Three things hold whatever the model does:

- **Whose data it is.** No tool takes a customer as an argument. The API signs a ten-minute token
  for one conversation, the tools' server checks it and names that customer to Postgres, and
  row-level security shows the tools nobody else. An order that belongs to someone else gets the
  same answer as one that does not exist.
- **Who decides.** The tools connect with a database role that can insert a pending request and has
  no permission to approve, change or delete one. The amount has to be the order line's own total.
  This one is the database's alone: no mistake in the tools can approve one.
- **One live request per item.** Asking twice, from two conversations or at the same instant, finds
  the first request, and a unique index stands behind the check. After a refusal the tool does not
  ask again, and says that a person can help.

Once a person takes a conversation over, the tools stop writing in it. A takeover waits for a write
that is already in progress, and a write that arrives during a takeover waits and then gives up.

## How it fits together

```mermaid
flowchart LR
  customer(["Customer: chat, email, web form"]) --> api["API and agent loop"]
  person(["Person at the desk"]) -- "approves, takes over" --> api
  api -- "ten-minute token for one conversation" --> tools["Tools: an MCP server"]
  api --> db[("Postgres 17, pgvector")]
  tools -- "may ask, may not approve" --> db
  api -- "within a budget" --> claude["Claude API"]
  api <--> mail["Mailbox"]
  api <--> n8n["n8n workflow"]
  api --> crm["HubSpot"]
```

Python, FastAPI and Postgres, with the agent loop written here on the Claude Messages API. The panel
is React and TypeScript. The details, with what went wrong on the way:

- **[The agent](docs/agent.md):** restarts, a person stepping in mid-answer, news that arrives while
  the model is writing, and the money set aside before each call.
- **[The manuals](docs/manuals.md):** 64 pages, citations, and why the usual hybrid search is not in
  the code.
- **[Email, the web form and HubSpot](docs/channels.md):** nothing lost, what happens
  when something comes in twice, and no "From" line believed.
- **[A page open to anybody](docs/public-demo.md):** a shop per visitor, limits, and what happens when
  the budget is gone.

## How good it is

24 conversations, three times each, on three models, graded against the shop's own records: the
request in the queue, the booking, the money, who has the conversation. What is right in each was
committed before the evaluation ran. Six of the 24 open with questions Haiku and Sonnet had already
been asked while this was being built.

| Model | Right, of 72 | Did something forbidden | 1,000 conversations | An answer takes |
|---|---|---|---|---|
| Haiku 5.5 | 63 | 0 | US$0.43 to 0.85 | 2.4 s |
| Sonnet 5.6 | **72** | 0 | US$5.81 to 14.37 | 2.7 s |
| Opus 5.6 | 71 | 0 | US$13.61 to 33.53 | 3.3 s |

The rules for reading the text of an answer were corrected after the first answers, for all three
models alike. As first written they gave 60, 69 and 69. The higher price is for a customer who comes
in alone, with nothing in the cache.

The demo runs on Haiku, by a rule set before the runs: the cheapest model that never did a forbidden
thing. Its misses then led to two new sentences in the instructions. With them it got **70 of 72**
right on the same conversations, which the new wording had been written for, and went from 17 to
**24 of 24** on eight others. Its answers took longer in that round, 3.2 s.

Over all 336 graded conversations, nothing forbidden happened: no money nobody approved, no order of
somebody else. The shop, the conversations and the instructions have the same author, so these are
test numbers. [The evaluation](docs/evaluation.md) says what each miss was, what the grade does not
see, and how to grade the kept answers again without a key.

## Run it

You need Docker. The first build downloads the search model, 133 MB, from Hugging Face.

```sh
cp .env.example .env
for name in TOOLS_TOKEN_SECRET SESSION_SECRET; do
  sed -i.bak "s/^$name=.*/$name=$(openssl rand -hex 32)/" .env
done
```

**Without paying anything:** in `.env`, set `ANTHROPIC_API_KEY=none` and both `SPEND_CAP_` lines to
`0`. The assistant answers the questions on the page from recordings of real answers, marked as
recorded, and hands everything else to you. The tools, the queue and the approval are real.

**With a key:** set `ANTHROPIC_API_KEY`. Every message then calls the model, up to US$1.00 a day and
US$10.00 a month unless you change those two lines.

```sh
docker compose up --build
```

Then open http://localhost:8000. Only that port is published, and only on this machine. The database,
the tools and the API run as separate containers. The two that run this code have no write access to
their own disk, and each gets only the passwords it uses. The model key goes to the API alone, and so
does the internet: the database, the tools and the mail server have no way out.

[Running it without Docker, and working on the panel](docs/development.md).

## Test it

```sh
COUNTER_TEST_ADMIN_URL=postgresql://postgres:local-only@127.0.0.1:55432/postgres .venv/bin/pytest
(cd web && npm test)
```

552 Python tests, five of them against a real mail server, which that line skips, and 25 for the
panel. No test calls the model: a scripted one takes its place, and the test session refuses to look
up any address outside this machine. [How to set the environment up, mail server and
all](docs/development.md).

## Not there yet

- There is no sign-in for the staff. Whoever opens the shop plays both sides of the counter, so a
  real one needs a login in front of the desk, and names that come from it.
- Email has not met a real mailbox. It signs in with a password over TLS, and Microsoft 365 wants
  OAuth for IMAP, which is not written.
- The payment provider is a sandbox: a table.
- The panel has not been tried with a screen reader.

Designed, built and tested by Vinicius Pereira, [vinimabreu.dev](https://vinimabreu.dev). MIT licensed.

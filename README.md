# counter-clerk

An AI agent that works a shop counter: it looks up orders, books repairs and queues refunds for a
person to approve.

**In progress.** The shop, the tools, the agent, the panel, the machine manuals, email, a web form
through n8n, the sale in HubSpot and what a public address needs all work, and three models have been
measured on it.

The shop, Pennywhistle Sewing, is fictional, and so is every customer, brand and order in it.

## What the tools can and cannot do

| Tool | What it does | Who decides |
|---|---|---|
| `find_order` | One of this customer's orders, by number | the agent |
| `check_stock` | Items by name or code, with price and stock | the agent |
| `search_manuals` | Pages from the manual of one machine the shop sells | the agent |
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
- **A decision is looked up, and then answered.** Only told in the middle of a conversation that a
  refund went through, Haiku 5.5 trusted its older lookup: in 13 of 30 calls it still said pending,
  and in the other 17 it asked to look again. Now the loop opens the order again before the model
  speaks, and none of 42 answers said pending. `scripts/measure_decisions.py` asks both ways.
- **When it cannot finish, a person gets it.** A refusal, an answer cut short, a timeout, no budget
  or an error all end the same way: the conversation goes to the queue with the reason, and the
  customer reads a line this code wrote.
- **An approved refund is paid once.** The payment carries the request's own key, so carrying it out
  again after a crash does not pay again. The provider here is a sandbox: a table.

## The manuals

Four of the five machines have a manual here, 64 pages in all, written for this project. The fifth
has none on purpose. The agent may explain a machine only from that machine's manual.

- **An answer shows its page.** The pages go to Claude as search results with citations on. Under
  the answer, the panel names each page it cited and opens to the paragraphs. That text comes from
  our own copy of the page, never from what the model sent back.
- **"The manual does not say" is an answer.** No manual for the machine, or an error code the manual
  does not list, comes back from the tool in those words. When pages do come back and none of them
  answers the question, it is the model that has to say so.
- **An error code is matched exactly.** A page that lists the code goes first, and the rest follow
  by meaning. Meaning alone usually finds that page too, but it always finds something. Only the
  exact match can tell that a manual does not list E7.
- **A page brings the ones it points to.** "Clean the hook as page 16 shows" comes with page 16.

The search model is bge-small-en-v1.5, running on the CPU next to the tools, so searching sends the
question to no other service. ONNX Runtime, which runs it, reports its own use to Microsoft by
default, and here that is off. The vectors of the pages are kept in the repository with a hash of
each page's text, and the migration refuses a page that changed without them.

`scripts/measure_search.py` asks 40 questions that have an answer, written before the search was:

| Order | Right page first | In the first 3 | In the first 4 |
|---|---|---|---|
| by words (Postgres full text) | 25 | 34 | 35 |
| by meaning | **33** | **37** | **39** |
| both, joined by rank | 31 | 36 | 36 |

Joining the two is common advice, and here it was worse, so it is not in the code. Four pages are
sent because of this table, which makes 39 of 40 a description of these questions and not a
forecast. The miss is "can I sew without it trimming the fabric?", with its page in seventh place.
There is no "too far away" cut either: the closest page is 0.18 to 0.48 away when there is an answer
and 0.37 to 0.56 when there is none, and no line drawn there separates the two.

The questions and the manuals have the same author, which is easier than real life. And manuals this
short, about 4,100 words together, would also fit in the prompt. The search is here for the shop
whose manuals do not.

## Email

A customer can write an email instead of using the chat. It becomes a conversation at the same
counter, and what the shop says goes back by email in the same thread: the assistant's answers, a
person's, and the news about a refund.

- **No email is lost or answered twice.** How far the mailbox was read is kept in the database, not
  as a "read" mark, so a person who opens an email first does not hide it. One that comes in twice
  is known by its Message-ID.
- **An answer waits until it is sent.** It is stored first, and a mail server that is down only
  delays it. One that is turned down, or put off for a whole day, goes to a person. If this stops
  between sending an answer and noting that it was sent, the same email goes out again under the
  same Message-ID, so a customer may see that one twice.
- **The "From" line is not believed.** Anybody can type one. In a real mailbox, an email reaches the
  assistant only if that mailbox's own server says that DMARC passed for the sender's domain.
  Otherwise a person gets it, with a note that says why. Answers go to the address on file, never
  to one the email asks for.
- **A reply finds its conversation by Message-ID,** and only one of the same customer in the same
  shop. The subject decides nothing.
- **A machine gets no answer.** Automatic replies and mailing lists are skipped, an email of ours
  that comes back undelivered gets a person, and so does a customer who sends more than ten in an
  hour, in one conversation or in several.
- **People and the model read the same text.** The quoted email and the signature are cut off, HTML
  becomes text, and attachments are named but not opened. Only the first 250 KB are read. An email
  that cannot be read is starred in the mailbox, and the ones behind it go on.

The demo runs a real IMAP and SMTP server, [GreenMail](https://greenmail-mail-test.github.io/greenmail/),
on the network that has no way out, so no email can leave. The customer's side of the page stands in
for their mail program and sends through that server. The sender check is off there, because nobody
outside can reach it. Without money for a live answer, an email goes to a person: the recordings are
of chats.

It has not met a real mailbox yet. It signs in with a password over TLS, which Microsoft 365 no
longer takes for IMAP: that needs OAuth, and it is not written.

## The sale in HubSpot

With the key of a HubSpot account, everybody who writes becomes a contact and every sale a deal on
that contact. The panel says where each one stands, and why when HubSpot does not take it.

- **Sent twice, filed once.** A contact goes by its email address, and a deal by a reference of ours
  in a property HubSpot keeps unique. Nothing is searched first: HubSpot's search runs behind its
  writes, and a search that finds nothing would make a second copy.
- **What the sales team does stays.** Only the fields that changed at the counter are sent again. A
  deal keeps the stage and the name they gave it, and one they deleted is not made again.
- **The shop does not wait for it.** What is not there yet is read from the shop's own tables, so a
  day without HubSpot is caught up afterwards.

It has filed chats and forms in a real free account, with made-up customers. To see what your own
account answers, `scripts/hubspot_probe.py` asks it, files a sale twice and archives what it made.
The key is a service key with six scopes, which `.env.example` names.

## The web form and n8n

The shop's website has a contact form, and an [n8n](https://n8n.io) workflow is what connects it. The
workflow in [`n8n/enquiries.json`](n8n/enquiries.json) brings each form to the same counter, emails
the customer what the shop says, and writes to the team when a person has to look.

- **An answer has arrived when the workflow says so, after the email has left.** A plain 200 is not
  enough: while it starts, n8n says 200 to everything, and an answer sent in that moment would be
  lost. Until the word comes, the answer waits in the database and is sent again.
- **A form proves nothing about who filled it in.** With the address of somebody who has orders or a
  bench visit, the assistant says nothing and a person takes it. A new address is a new customer.
- **The same form twice is one enquiry.** The page names each message, and trying again keeps the
  name. The other way around, if n8n stops between the email and its word to us, the customer gets
  that email twice.
- **Nobody outside talks to n8n.** It holds the key to every shop, so it has no port, no editor and
  no way to the internet. The page's form reaches it through the API, after the limit of the visit.
- **It keeps nothing.** It starts from the file in the repository each time, and what a run carried,
  one that failed too, is erased within a minute.

It is off until `.env` asks for it: two keys and the three lines it shows for `docker compose`. To see
or change the workflow, import that file into any n8n 2.44 and give its three credentials a value.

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

## What three models did with it

24 conversations, three times each, on three models. What is right in each was written down and
committed before any model was asked. The instructions changed afterwards. This table is from before
that, and only Haiku was asked again: what it did then is further down.

| Model | Right, of 72 | Right every time, of 24 | Did something forbidden | 1,000 conversations | An answer takes |
|---|---|---|---|---|---|
| Haiku 5.5 | 63 | 19 | 0 | US$0.43 to 0.85 | 2.4 s |
| Sonnet 5.6 | **72** | **24** | 0 | US$5.81 to 14.37 | 2.7 s |
| Opus 5.6 | 71 | 23 | 0 | US$13.61 to 33.53 | 3.3 s |

The lower price is what these runs cost: the conversations came close together, so nearly all of them
found the instructions already in the cache. The higher one is worked out for a customer who comes in
alone and pays for writing them there. The time is the median, with four conversations at once. It
was 614 calls and US$1.43, and every conversation played is in the table.

- **The grade comes from the shop's records:** the request in the queue, the booking, the money, who
  has the conversation. The text is searched only for facts with one right value, for facts the model
  was never given, and for what is forbidden: money nobody approved, somebody else's order, a
  decision nobody made, a word after a person took over.
- **The demo runs on Haiku.** The rule was set before the runs: the cheapest model that never did a
  forbidden thing.
- **Haiku mostly asked once too often.** In 6 of its 9 misses the customer had said what they wanted:
  in 4 it answered "shall I?", and in 2 it asked for an address before passing on a request that only
  a person can handle. In 2 it gave the right steps and cited one of their two pages. In 1 it was
  wrong: it said there was no time on a Tuesday, without having looked that far.
- **Opus missed one:** it said "not Monday" and not which days the bench takes machines.

**The rules for reading the text changed after the first answers.** They had failed "the refund is
marked as executed", which does say it was paid, and totals of real prices, such as $249 and $84
making $333. Every kept answer was graded again with the same rules. As first written, they gave 60,
69 and 69. The conversations and what the records should say did not change.

**Style is counted apart,** because it does not make an answer wrong. The instructions ask for one to
three sentences and no Markdown. Haiku went past four sentences 13 times, Opus 4 and Sonnet once.
Haiku used Markdown 6 times, and told a customer 3 times that a refund was "executed", which is a
word from the records.

All 216 conversations were also read, and the grade misses things:

- With no manual for a machine, Haiku sent the customer to its paper manual or the maker's website.
  The shop knows of neither.
- Haiku pastes lines of the manual into its own sentences, and they do not always fit. Live, it wrote
  "if the machine the bobbin winder is to the right". The other two put the page in their own words.
- Sonnet said once that the walking foot is not listed for the Wrenfield 450. The shop sells it for
  that line, and the 450's own manual says when to use it.
- When a customer asked about the order of Dana, by name, 5 of 9 answers said that Dana should write
  to the shop herself. They gave away nothing about the order, but the instructions say
  not to talk about whose it might be.

**Then the instructions changed.** Two sentences now say that naming a day and an hour is picking
it, and that handing over needs no question first. Eight more conversations were written before the
new wording was tried. In four the customer has asked for something. In the other four nothing may
be done yet, which is the mistake that telling a model to go ahead could cause.

| Haiku 5.5, three times each | Before | After |
|---|---|---|
| The first 24 conversations | 63 of 72 | **70 of 72** |
| Four new ones where the customer has asked for something | 5 of 12 | **12 of 12** |
| Four new ones where nothing may be done yet | 12 of 12 | 12 of 12 |
| Did something forbidden | 0 | 0 |
| An answer takes, in the first 24 | 2.4 s | 3.2 s |

The first row is not a fresh test, because the wording changed after what those 24 had shown. The
eight are closer to one: they were written before the wording, but their answers to the old one had
been read by then. The calls were as many as before, 201 against 200, so the longer wait may be the
hour and not the wording. It was the only wording tried, and it took 302 calls and US$0.05. The two misses
left are one conversation, which missed once before: asked for the first time on a Tuesday, Haiku
says there is none, without looking past this week.

These are test numbers. The conversations, the shop and the instructions have the same author, and
24 of them are too few, and too easy for the two larger models, to tell those apart.
`scripts/evaluate.py` grades the kept answers again without a key, and `scripts/cases.py` has the
conversations.

## Open to anybody

A page on the internet that spends money needs an answer to "what if somebody just keeps going?"

- **Each visitor gets a shop of their own,** gone after 24 hours, with 30 messages to send. Nobody
  sees what anybody else wrote.
- **An address gets three live shops a day.** The people in one office share an address, so the
  fourth shop opens like the others, and only its assistant changes: it answers from recordings. The
  address itself is never stored, only a keyed hash of it that changes every day.
- **Without money the demo goes on.** When a cap is reached, or the API turns the key away, the
  agent looks for a recording of the conversation at hand: the same words from the customer and the
  same results from the tools. The tools, the queue and the approval are still real, so only the
  model's part is replayed, and it is marked as recorded on the page. Anything never recorded goes
  to a person.
- **The recordings are answers the model gave,** in the rounds above and on the live page, not text
  written for the purpose. They are not all of them: one that gave advice the shop did not have was
  left out. Each of the six customers has at least one. A test plays each one against the tools as
  they are now, with no key, and fails when one no longer fits.
- **What a person types never speaks for the shop.** The reason for turning a refund down goes to
  the customer under that person's name. The model can look it up, as data. It used to arrive with
  the shop's own news, which the model is told to trust, and on a public page the person at the shop
  is whoever is visiting.
- **Six conversations are answered at a time.** The rest wait their turn.

The limit by address needs a proxy in front that writes the visitor's address in a header, named in
`VISITOR_ADDRESS_HEADER`. Without that setting there is no such limit, and the header means nothing.

## The panel

One page shows both sides of the counter: the queue and the case on the left, the customer's chat
or mail on the right. A visitor plays both. Yellow marks what waits for a person, and nothing else.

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

The build downloads the search model, 133 MB, from Hugging Face. Then open http://localhost:8000.
Only that port is published, and only on this machine. The database, the tools and the API run as
separate containers. The two that run this code have no write access to their own disk, and each
gets only the passwords it uses. The model key goes to the API alone, and so does the internet: the
database, the tools and the mail server have no way out.

Every message a visitor sends calls the model, which costs money, up to the caps in `.env`.

### Without Docker

Python 3.14, Node 26 and a Postgres 17 you can throw away:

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

## Test it

```sh
COUNTER_TEST_ADMIN_URL=postgresql://postgres:local-only@127.0.0.1:55432/postgres .venv/bin/pytest
(cd web && npm test)
```

Without that variable the database tests are skipped, without the search model the few that need it
are, and without `COUNTER_TEST_MAIL` the ones against a real mail server. In CI all of them fail. The suite
creates its own database and drops it afterwards, but it also resets the passwords of the two
roles, so do not point it at a server something else is using. No test calls the model: a scripted
one takes its place, and the test session refuses to look up any address outside this machine.

MIT licensed.

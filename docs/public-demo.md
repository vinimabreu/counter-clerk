# A page open to anybody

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
- **The recordings are answers the model gave,** in [the rounds against the real API](agent.md) and
  on the live page, not text written for the purpose. They are not all of them: one that gave advice
  the shop did not have was left out. Each of the six customers has at least one. A test plays each
  one against the tools as they are now, with no key, and fails when one no longer fits.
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

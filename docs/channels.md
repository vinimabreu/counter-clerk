# Email, the web form and HubSpot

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
- **A machine gets no answer.** Automatic replies and mailing lists are skipped, a sent email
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

## The web form and n8n

The shop's website has a contact form, and an [n8n](https://n8n.io) workflow is what connects it. The
workflow in [`n8n/enquiries.json`](../n8n/enquiries.json) brings each form to the same counter, emails
the customer what the shop says, and writes to the team when a person has to look.

- **An answer has arrived when the workflow says so, after the email has left.** A plain 200 is not
  enough: while it starts, n8n says 200 to everything, and an answer sent in that moment would be
  lost. Until the word comes, the answer waits in the database and is sent again.
- **A form proves nothing about who filled it in.** With the address of somebody who has orders or a
  bench visit, the assistant says nothing and a person takes it. A new address is a new customer.
- **The same form twice is one enquiry.** The page names each message, and trying again keeps the
  name. The other way around, if n8n stops between the email and its word to the shop, the customer
  gets that email twice.
- **Nobody outside talks to n8n.** It holds the key to every shop, so it has no port, no editor and
  no way to the internet. The page's form reaches it through the API, after the limit of the visit.
- **It keeps nothing.** It starts from the file in the repository each time, and what a run carried,
  one that failed too, is erased within a minute.

It is off until `.env` asks for it: two keys and the three lines it shows for `docker compose`. To see
or change the workflow, import that file into any n8n 2.44 and give its three credentials a value.

## The sale in HubSpot

With the key of a HubSpot account, everybody who writes becomes a contact and every sale a deal on
that contact. The panel says where each one stands, and why when HubSpot does not take it.

- **Sent twice, filed once.** A contact goes by its email address, and a deal by the shop's own
  reference, in a property HubSpot keeps unique. Nothing is searched first: HubSpot's search runs
  behind its writes, and a search that finds nothing would make a second copy.
- **What the sales team does stays.** Only the fields that changed at the counter are sent again. A
  deal keeps the stage and the name they gave it, and one they deleted is not made again.
- **The shop does not wait for it.** What is not there yet is read from the shop's own tables, so a
  day without HubSpot is caught up afterwards.

It has filed chats and forms in a real free account, with made-up customers. To see what your own
account answers, `scripts/hubspot_probe.py` asks it, files a sale twice and archives what it made.
The key is a service key with six scopes, which `.env.example` names.

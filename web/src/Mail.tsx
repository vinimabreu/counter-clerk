import { useEffect, useRef, useState } from "react";
import { CustomerSide } from "./CustomerSide";
import { AboutThisDemo, Sources } from "./parts";
import { arrived, clock, draft, unbroken } from "./story";
import type { Shop } from "./useShop";

/** The customer's own mail program. It shows an answer once the shop's email has been sent. */
export function Mail({ shop }: { shop: Shop }) {
  const talk = shop.mine;
  const lines = arrived(talk?.messages ?? []);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    box.current?.scrollTo({ top: box.current.scrollHeight });
  }, [talk?.id, lines.length]);
  return (
    <CustomerSide shop={shop} title="Mail">
      <div className="chat" ref={box}>
        {talk ? (
          <>
            <h3>{talk.subject}</h3>
            <div role="log" aria-label="Your emails with the shop">
              {lines.map((line) => (
                <article key={line.seq} className="letter">
                  <p>
                    <b>{line.author === "customer" ? "You" : "Pennywhistle Sewing"}</b>
                    <time>{clock(line.at)}</time>
                  </p>
                  <div>{unbroken(line.body)}</div>
                  <Sources sources={line.sources} />
                </article>
              ))}
            </div>
            {lines.at(-1)?.author === "customer" && (
              <p className="aside" role="status">
                Sent. The answer will come as an email.
              </p>
            )}
          </>
        ) : (
          <>
            <p className="aside">
              {shop.desk.recorded
                ? "The assistant has no live answers left for today, so an email goes to a person, which is you."
                : "This goes through a real mail server that reaches nobody outside this demo. The assistant reads it and answers by email."}
            </p>
            {!shop.desk.conversations.length && <AboutThisDemo />}
          </>
        )}
      </div>
      <Compose key={`${shop.me.id} ${talk?.id}`} shop={shop} />
    </CustomerSide>
  );
}

/** A new email starts with a draft, so that a visitor only has to send it. */
function Compose({ shop }: { shop: Shop }) {
  const start = shop.mine ? { subject: "", text: "" } : draft(shop.me);
  const [subject, setSubject] = useState(start.subject);
  const [text, setText] = useState(start.text);
  const [busy, setBusy] = useState(false);
  const ready = text.trim() !== "" && (shop.mine !== null || subject.trim() !== "");
  const send = async () => {
    if (!ready || busy) return;
    setBusy(true);
    if (await shop.mail(text, shop.mine ? undefined : subject)) setText("");
    setBusy(false);
  };
  return (
    <form
      className="compose"
      onSubmit={(event) => {
        event.preventDefault();
        void send();
      }}
    >
      {!shop.mine && (
        <>
          <p>
            <span>To</span> Pennywhistle Sewing
          </p>
          <label>
            <span>Subject</span>
            <input
              value={subject}
              maxLength={120}
              readOnly={busy}
              onChange={(event) => setSubject(event.target.value)}
            />
          </label>
        </>
      )}
      <textarea
        aria-label={shop.mine ? "Your reply" : "Your email"}
        placeholder={shop.mine ? "Reply to the shop" : "Write to the shop"}
        rows={shop.mine ? 3 : 7}
        maxLength={4000}
        value={text}
        readOnly={busy}
        onChange={(event) => setText(event.target.value)}
      />
      <button className="yes" disabled={!ready || busy}>
        {shop.mine ? "Send reply" : "Send email"}
      </button>
    </form>
  );
}

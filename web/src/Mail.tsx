import { useEffect, useRef, useState } from "react";
import { CustomerSide } from "./CustomerSide";
import { AboutThisDemo, Letters } from "./parts";
import { arrived, draft } from "./story";
import type { Shop } from "./useShop";

/** The customer's own mail program. It shows an answer once the shop's email has been sent. */
export function Mail({ shop }: { shop: Shop }) {
  const talk = shop.mine;
  const letters = arrived(talk?.messages ?? []).length;
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    box.current?.scrollTo({ top: box.current.scrollHeight });
  }, [talk?.id, letters]);
  return (
    <CustomerSide shop={shop} title="Mail">
      <div className="chat" ref={box}>
        {talk ? (
          <>
            <h3>{talk.subject}</h3>
            <Letters label="Your emails with the shop" lines={talk.messages} />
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

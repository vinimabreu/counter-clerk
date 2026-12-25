import { useEffect, useRef, useState } from "react";
import { CustomerSide } from "./CustomerSide";
import { AboutThisDemo, Letters } from "./parts";
import { arrived, STRANGER } from "./story";
import type { Shop } from "./useShop";

/** The contact form on the shop's website, and what comes back to the address given in it. */
export function Form({ shop }: { shop: Shop }) {
  const talk = shop.mine;
  const letters = arrived(talk?.messages ?? []).length;
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    box.current?.scrollTo({ top: box.current.scrollHeight });
  }, [talk?.id, letters]);
  return (
    <CustomerSide shop={shop} title="Contact us">
      <div className="chat" ref={box}>
        {talk ? (
          <>
            <h3>{talk.customer.email}</h3>
            <Letters label="The form and its answers" lines={talk.messages} />
            <button type="button" className="again" onClick={shop.anotherForm}>
              Fill in another form
            </button>
          </>
        ) : (
          <>
            <p className="aside">
              The form goes to an n8n workflow, which brings it to the shop and emails the answer
              back. No email leaves this demo, so any address will do.
            </p>
            <p className="aside">
              {shop.desk.recorded
                ? "The assistant has no live answers left for today, so a person has to answer, which is you."
                : "With the address of a customer, such as dana@whitlock.example.com, a person has to answer: a form does not prove who filled it in."}
            </p>
            {!shop.desk.conversations.length && <AboutThisDemo />}
          </>
        )}
      </div>
      <Fields key={talk?.id} shop={shop} />
    </CustomerSide>
  );
}

function Fields({ shop }: { shop: Shop }) {
  const talk = shop.mine;
  const [name, setName] = useState(STRANGER.name);
  const [email, setEmail] = useState(STRANGER.email);
  const [text, setText] = useState(talk ? "" : STRANGER.text);
  const [busy, setBusy] = useState(false);
  const [enquiry] = useState(() => talk?.enquiry ?? crypto.randomUUID());
  // The same words sent again are the same message. Other words are another one.
  const message = useRef(crypto.randomUUID());
  const change = (set: (value: string) => void) => (event: { target: { value: string } }) => {
    message.current = crypto.randomUUID();
    set(event.target.value);
  };
  const who = talk ? talk.customer : { name, email };
  const ready = [who.name, who.email, text].every((value) => value.trim());
  const send = async () => {
    if (!ready || busy) return;
    setBusy(true);
    const form = { enquiry, message: message.current, name: who.name, email: who.email, text };
    if (await shop.fillIn(form)) {
      message.current = crypto.randomUUID();
      setText("");
    }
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
      {!talk && (
        <>
          <label>
            <span>Name</span>
            <input
              value={name}
              autoComplete="off"
              maxLength={60}
              readOnly={busy}
              onChange={change(setName)}
            />
          </label>
          <label>
            <span>Email</span>
            <input
              type="email"
              value={email}
              autoComplete="off"
              maxLength={200}
              readOnly={busy}
              onChange={change(setEmail)}
            />
          </label>
        </>
      )}
      <textarea
        aria-label={talk ? "Your reply" : "Your question"}
        placeholder={talk ? "Reply to the shop" : "What can we do for you?"}
        rows={talk ? 3 : 6}
        maxLength={4000}
        value={text}
        readOnly={busy}
        onChange={change(setText)}
      />
      <button className="yes" disabled={!ready || busy}>
        {talk ? "Send reply" : "Send form"}
      </button>
    </form>
  );
}

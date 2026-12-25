import { useEffect, useRef } from "react";
import { Act, Sources, Write } from "./parts";
import { openers, unbroken } from "./story";
import type { Shop } from "./useShop";

/** The chat on the shop's own site: the customer sees what was said, never how. */
export function Chat({ shop }: { shop: Shop }) {
  const lines = shop.mine?.messages ?? [];
  const working = shop.mine?.working ?? false;
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    box.current?.scrollTo({ top: box.current.scrollHeight });
  }, [shop.me.id, lines.length, working]);
  const first = shop.me.name.split(" ")[0];
  return (
    <section className="site" aria-label="The customer's side">
      <header>
        <h2>Pennywhistle Sewing</h2>
        <label className="who">
          You are{" "}
          <select value={shop.me.id} onChange={(event) => shop.become(Number(event.target.value))}>
            {shop.customers.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </select>
        </label>
      </header>
      <div className="chat" ref={box}>
        <div role="log" aria-label="Your conversation with the shop">
          {lines.map((line) => (
            <div key={line.seq} className={`said ${line.author === "customer" ? "me" : "them"}`}>
              {line.author === "person" && <b>{line.name}</b>}
              {line.author === "shop" && <b>Update from the shop</b>}
              {line.recorded && <b>Recorded answer</b>}
              <p>{unbroken(line.body)}</p>
              <Sources sources={line.sources} />
            </div>
          ))}
          {working && (
            <div className="said them typing">
              <span className="unseen">The shop is writing</span>
              <i />
              <i />
              <i />
            </div>
          )}
        </div>
        {lines.length === 0 && (
          <div className="openers">
            <p>Hi {first}. What can we do for you?</p>
            {shop.desk.recorded && (
              <p className="aside">
                The assistant has no live answers left for today. It still has recorded ones for some
                questions, and anything else goes to a person, which is you.
              </p>
            )}
            {openers(shop.me.id, shop.desk.recorded).map((text) => (
              <Act key={text} run={() => shop.say(text)}>
                {text}
              </Act>
            ))}
            {!shop.desk.conversations.length && (
              <p className="aside narrow">
                This is a demo, and the shop is fictional. You are the customer here, and the shop
                on the other tab. Claude writes the answers, so what you type goes to Anthropic:
                leave personal details out. Your copy is erased after a day.
              </p>
            )}
          </div>
        )}
      </div>
      <Write key={shop.me.id} label="Write to the shop" button="Send" send={shop.say} />
    </section>
  );
}

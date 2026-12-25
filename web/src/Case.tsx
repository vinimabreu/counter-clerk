import { useEffect, useRef, type ReactNode } from "react";
import { Act, Sources, Write } from "./parts";
import {
  clock,
  day,
  daysBetween,
  decided,
  delivery,
  inHubSpot,
  money,
  title,
  unbroken,
  words,
} from "./story";
import type { Conversation, Request } from "./types";
import type { Shop } from "./useShop";

/** Everything somebody at the shop needs to decide or take over one conversation. */
export function Case(props: { shop: Shop; talk: Conversation; opened: boolean; back(): void }) {
  const { shop, talk, opened } = props;
  const heading = useRef<HTMLHeadingElement>(null);
  const end = useRef<HTMLDivElement>(null);
  const pending = talk.requests.find((r) => r.status === "pending");
  const request = pending ?? talk.requests.at(-1);
  const first = talk.customer.name.split(" ")[0];

  // Opening a case on a phone hides the list that had the focus.
  useEffect(() => {
    const now = document.activeElement;
    if (opened && (now === document.body || (now as HTMLElement | null)?.offsetParent === null)) {
      heading.current?.focus({ preventScroll: true });
    }
  }, [opened]);

  useEffect(() => {
    if (talk.state === "person") {
      end.current?.scrollIntoView({ block: "nearest" });
    }
  }, [talk.state, talk.messages.length]);

  /** The button that was pressed goes away, so the focus moves to what the case is now. */
  const then = async (action: Promise<boolean>) => {
    if (await action) heading.current?.focus({ preventScroll: true });
  };

  return (
    <article className="case" aria-labelledby="case">
      <div className="paper">
        <div className="top">
          <button type="button" className="back" onClick={props.back}>
            All conversations
          </button>
          {talk.state === "agent" && (
            <Act className="no" run={() => then(shop.take(talk.id))}>
              Take over
            </Act>
          )}
        </div>
        <h2 id="case" ref={heading} tabIndex={-1}>
          {title(talk, pending)}
        </h2>
        <p className="lead">
          {pending?.item ?? talk.summary ?? talk.messages.at(-1)?.body ?? "Nothing said yet."}
        </p>
        <dl className="facts">
          <Row name="Customer">
            {[talk.customer.name, talk.customer.city].filter(Boolean).join(", ")}
          </Row>
          {talk.subject && <Row name="By email">{talk.subject}</Row>}
          {talk.channel === "n8n" && <Row name="By web form">{talk.customer.email}</Row>}
          {request ? (
            <Facts request={request} today={shop.desk.today} />
          ) : (
            talk.customer.orders.map((o) => (
              <Row key={o.number} name={`Order ${o.number}`}>
                {o.items}, {o.total}, {o.status}
              </Row>
            ))
          )}
          {talk.crm.length > 0 && <Row name="In HubSpot">{inHubSpot(talk.crm)}</Row>}
          <Row name="Assistant cost">{money(talk.cost_usd)}</Row>
        </dl>
        <h3>What the assistant did</h3>
        <ol>
          {talk.steps.map((step, place) => (
            <li key={place}>
              <time>{clock(step.at)}</time>
              {unbroken(words(step))}
            </li>
          ))}
          {!talk.steps.length && <li className="nothing">It has not looked anything up.</li>}
        </ol>
        <h3>The conversation</h3>
        <div className="lines">
          {talk.messages.map((m) => (
            <div key={m.seq}>
              <p>
                {m.name}
                {m.recorded && ", recorded"} <time>{clock(m.at)}</time>
                {delivery(m) && <strong>{delivery(m)}</strong>}
              </p>
              <div>
                <blockquote>{unbroken(m.body)}</blockquote>
                <Sources sources={m.sources} />
              </div>
            </div>
          ))}
        </div>
        <div ref={end} />
      </div>
      <div className="foot">
        {pending && (
          <footer className="band">
            <p>Nothing is {pending.kind === "refund" ? "paid" : "sent"} until you decide.</p>
            <Act className="no" run={() => then(shop.decide(talk.id, pending.ref, "reject"))}>
              Turn down
            </Act>
            <Act className="yes" run={() => then(shop.decide(talk.id, pending.ref, "approve"))}>
              {pending.kind === "refund" ? `Approve ${pending.amount}` : "Approve the exchange"}
            </Act>
          </footer>
        )}
        {talk.state === "needs_person" && (
          <footer className="band">
            <p>The assistant has stopped. The next word is yours.</p>
            <Act className="yes" run={() => then(shop.take(talk.id))}>
              Take over
            </Act>
          </footer>
        )}
        {talk.state === "person" && (
          <footer>
            <Write
              label={talk.channel === "email" ? `Email ${first}` : `Write to ${first}`}
              button="Send"
              send={(text) => shop.reply(talk.id, text)}
            />
            <Act className="no" run={() => then(shop.close(talk.id))}>
              Close
            </Act>
          </footer>
        )}
      </div>
    </article>
  );
}

function Facts({ request: r, today }: { request: Request; today: string }) {
  return (
    <>
      <Row name="Order">{r.order_number}</Row>
      {r.status !== "pending" && (
        <Row name={r.kind === "refund" ? "Refund" : "Exchange"}>
          {r.item}, {r.amount}
        </Row>
      )}
      {r.replacement && <Row name="Swap for">{r.replacement}</Row>}
      {r.delivered_on && (
        <Row name="Delivered">
          {day(r.delivered_on)}, {daysBetween(r.delivered_on, today)} days ago
        </Row>
      )}
      {r.return_by && <Row name="Returns until">{day(r.return_by)}</Row>}
      <Row name="Reason">{r.reason}</Row>
      <Row name={unbroken(`RF-${r.ref}`)}>{decided(r)}</Row>
    </>
  );
}

export function Row({ name, children }: { name: string; children: ReactNode }) {
  return (
    <div>
      <dt>{name}</dt>
      <dd>{children}</dd>
    </div>
  );
}

import { WAY, clock, grouped, money } from "./story";
import type { Shop } from "./useShop";

export function Queue({ shop, open }: { shop: Shop; open(conversation: string): void }) {
  const groups = grouped(shop.desk);
  return (
    <nav className="queue" aria-label="Conversations">
      <h1>Counter</h1>
      <div className="talks">
        {!groups.length && <p className="empty">Nobody has written yet.</p>}
        {groups.map(({ name, waits, talks }) => (
          <section key={name} className={waits ? "waits" : ""}>
            <h2>
              {name} <span>{talks.length}</span>
            </h2>
            {talks.map(({ talk: t, request }) => (
              <button
                key={t.conversation}
                type="button"
                aria-current={t.conversation === shop.selected?.id}
                onClick={() => open(t.conversation)}
              >
                <span>
                  <b>{t.customer}</b>
                  {WAY[t.channel] && <small> {WAY[t.channel]}</small>}
                </span>
                <span className="amount">{request?.amount ?? clock(t.at)}</span>
                <span className="last">
                  {t.working ? "Writing..." : (t.summary ?? t.last ?? "Nothing said yet")}
                </span>
              </button>
            ))}
          </section>
        ))}
      </div>
      <Numbers shop={shop} />
      <p className="by">
        A demo by <a href="https://vinimabreu.dev">Vinicius Pereira</a>
      </p>
    </nav>
  );
}

function Numbers({ shop }: { shop: Shop }) {
  const n = shop.desk.numbers;
  return (
    <dl className="numbers" aria-label="So far">
      <Number value={String(n.conversations)} of={n.conversations === 1 ? "conversation" : "conversations"} />
      <Number value={String(n.assistant_alone)} of="without a person" />
      <Number value={n.refunded} of="refunded" />
      <Number value={money(n.model_usd)} of="in model calls" />
    </dl>
  );
}

function Number({ value, of }: { value: string; of: string }) {
  return (
    <div>
      <dt>{of}</dt>
      <dd>{value}</dd>
    </div>
  );
}

import type { ReactNode } from "react";
import type { Shop, Way } from "./useShop";

const WAYS: Record<Way, string> = { chat: "Chat", email: "Email", form: "Form" };

/** What stays the same however the customer writes: who they are, and the choice itself. */
export function CustomerSide(props: { shop: Shop; title: string; children: ReactNode }) {
  const { shop, title, children } = props;
  return (
    <section className={`site by-${shop.way}`} aria-label="The customer's side">
      <header>
        <h2>{title}</h2>
        <div className="who">
          {shop.way === "form" ? (
            <span>You are whoever you say</span>
          ) : (
            <label>
              You are{" "}
              <select value={shop.me.id} onChange={(event) => shop.become(Number(event.target.value))}>
                {shop.customers.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
              </select>
            </label>
          )}
          {shop.ways.length > 1 && (
            <div className="ways" role="group" aria-label="How to write to the shop">
              {shop.ways.map((way) => (
                <button
                  key={way}
                  type="button"
                  aria-pressed={shop.way === way}
                  onClick={() => shop.by(way)}
                >
                  {WAYS[way]}
                </button>
              ))}
            </div>
          )}
        </div>
      </header>
      {children}
    </section>
  );
}

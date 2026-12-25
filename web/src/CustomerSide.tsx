import type { ReactNode } from "react";
import type { Shop } from "./useShop";

/** What stays the same however the customer writes: who they are, and the choice itself. */
export function CustomerSide(props: { shop: Shop; title: string; children: ReactNode }) {
  const { shop, title, children } = props;
  return (
    <section className={`site by-${shop.way}`} aria-label="The customer's side">
      <header>
        <h2>{title}</h2>
        <div className="who">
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
          {shop.desk.mail && (
            <div className="ways" role="group" aria-label="How to write to the shop">
              <button type="button" aria-pressed={shop.way === "chat"} onClick={() => shop.by("chat")}>
                Chat
              </button>
              <button type="button" aria-pressed={shop.way === "email"} onClick={() => shop.by("email")}>
                Email
              </button>
            </div>
          )}
        </div>
      </header>
      {children}
    </section>
  );
}

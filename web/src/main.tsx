import { StrictMode, useState } from "react";
import { createRoot } from "react-dom/client";
import { Case } from "./Case";
import { Chat } from "./Chat";
import { Form } from "./Form";
import { Mail } from "./Mail";
import { Queue } from "./Queue";
import "./style.css";
import { waiting } from "./story";
import { useShop, type Shop } from "./useShop";
import { Welcome } from "./Welcome";

function App() {
  const shop = useShop();
  if (shop === "closed") {
    return (
      <main className="alone">
        <h1>This shop has closed</h1>
        <p>Every visitor gets a copy of their own, and it lasts a day.</p>
        <button type="button" className="yes" onClick={() => location.reload()}>
          Open a new one
        </button>
      </main>
    );
  }
  if (typeof shop === "string") {
    return (
      <main className="alone" role="status">
        <p>{shop === "opening" ? "Opening the shop..." : "The shop is not answering. Trying again..."}</p>
      </main>
    );
  }
  return <Panel shop={shop} />;
}

/** Both sides of the counter. Where they do not fit next to each other, tabs choose. */
function Panel({ shop }: { shop: Shop }) {
  const [side, setSide] = useState<"customer" | "counter">("customer");
  const [opened, setOpened] = useState(false);
  const queued = waiting(shop.desk);
  const back = () => {
    setOpened(false);
    requestAnimationFrame(() =>
      document.querySelector<HTMLElement>(".queue [aria-current=true]")?.focus(),
    );
  };
  return (
    <main className={`shop at-${side} ${opened ? "opened" : ""}`}>
      <Queue
        shop={shop}
        open={(id) => {
          shop.select(id);
          setOpened(true);
        }}
      />
      {shop.selected ? (
        <Case key={shop.selected.id} shop={shop} talk={shop.selected} opened={opened} back={back} />
      ) : (
        <Welcome live={!shop.desk.recorded} mail={shop.desk.mail !== null} form={shop.desk.form} />
      )}
      {shop.way === "chat" && <Chat shop={shop} />}
      {shop.way === "email" && <Mail shop={shop} />}
      {shop.way === "form" && <Form shop={shop} />}
      <div className="tabs">
        <button type="button" aria-pressed={side === "customer"} onClick={() => setSide("customer")}>
          Customer
        </button>
        <button type="button" aria-pressed={side === "counter"} onClick={() => setSide("counter")}>
          Counter {queued > 0 && <span className="count">{queued}</span>}
        </button>
      </div>
      <p className="unseen" role="status">
        {queued > 0 && `${queued} waiting for a person`}
      </p>
      {shop.problem ? (
        <div className="notice" role="alert">
          <p>{shop.problem}</p>
          <button type="button" onClick={shop.dismiss}>
            OK
          </button>
        </div>
      ) : (
        shop.silent && (
          <div className="notice" role="status">
            <p>The shop is not answering. Trying again...</p>
          </div>
        )
      )}
    </main>
  );
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);

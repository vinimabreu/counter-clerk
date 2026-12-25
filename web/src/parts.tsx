import { useRef, useState, type ReactNode } from "react";
import { arrived, clock, unbroken } from "./story";
import type { Line, Source } from "./types";

/** A field that keeps its text until it was really sent. */
export function Write(props: {
  label: string;
  button: string;
  send(text: string): Promise<boolean>;
}) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    if (!text.trim() || busy) return;
    setBusy(true);
    if (await props.send(text)) setText("");
    setBusy(false);
  };
  return (
    <form
      className="write"
      onSubmit={(event) => {
        event.preventDefault();
        void submit();
      }}
    >
      <input
        aria-label={props.label}
        placeholder={props.label}
        maxLength={1000}
        value={text}
        readOnly={busy}
        onChange={(event) => setText(event.target.value)}
      />
      <button disabled={!text.trim() || busy}>{props.button}</button>
    </form>
  );
}

/** A button that does one thing at a time, so a double click asks once. */
export function Act(props: {
  className?: string;
  run(): Promise<unknown>;
  children: ReactNode;
}) {
  const busy = useRef(false);
  return (
    <button
      type="button"
      className={props.className}
      onClick={async () => {
        if (busy.current) return;
        busy.current = true;
        await props.run();
        busy.current = false;
      }}
    >
      {props.children}
    </button>
  );
}

/** The manual pages an answer rests on. Each opens to the paragraphs themselves. */
export function Sources({ sources }: { sources: Source[] }) {
  return sources.map((source) => (
    <details key={source.page} className="source">
      <summary>{source.page}</summary>
      <b>{source.heading}</b>
      {source.quotes.map((quote) => (
        <p key={quote}>{quote}</p>
      ))}
    </details>
  ));
}

/** A conversation by email, as the customer has it: an answer is there once it was sent. */
export function Letters({ label, lines }: { label: string; lines: Line[] }) {
  const letters = arrived(lines);
  return (
    <>
      <div role="log" aria-label={label}>
        {letters.map((line) => (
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
      {letters.at(-1)?.author === "customer" && (
        <p className="aside" role="status">
          Sent. The answer will come as an email.
        </p>
      )}
    </>
  );
}

/** On a narrow screen the welcome page is on the other tab, and this has to be read before typing. */
export function AboutThisDemo() {
  return (
    <p className="aside narrow">
      This is a demo, and the shop is fictional. You are the customer here, and the shop on the
      other tab. Claude writes the answers, so what you type goes to Anthropic: leave personal
      details out. Your copy is erased after a day.
    </p>
  );
}

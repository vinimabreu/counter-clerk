import { useRef, useState, type ReactNode } from "react";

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

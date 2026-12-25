import { useCallback, useEffect, useRef, useState } from "react";
import type { Channel, Conversation, Opened, Queue, ShopCustomer, Talk } from "./types";

const EVERY_MS = 1000;
const PATIENCE_MS = 15_000;
const SILENCE = "The shop is not answering. Try again in a moment.";

class Refused extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }

  /** The visit's cookie is missing, or its copy of the shop has expired. */
  get closed(): boolean {
    return this.status === 401 || this.status === 410;
  }
}

async function api<T>(path: string, body?: object): Promise<T> {
  let answer: Response;
  try {
    answer = await fetch(`/api/${path}`, {
      method: body ? "POST" : "GET",
      signal: AbortSignal.timeout(PATIENCE_MS),
      ...(body && { headers: { "content-type": "application/json" }, body: JSON.stringify(body) }),
    });
  } catch {
    throw new Refused(0, SILENCE);
  }
  const data = await answer.json().catch(() => null);
  if (answer.ok && data !== null) return data as T;
  if (typeof data?.detail === "string") throw new Refused(answer.status, data.detail);
  throw new Refused(answer.status, answer.status === 422 ? "That was not accepted." : SILENCE);
}

async function enter(): Promise<ShopCustomer[]> {
  try {
    return await api("shop");
  } catch (error) {
    if (!(error instanceof Refused && error.closed)) throw error;
    await api("visits", {});
    return api("shop");
  }
}

export interface Shop {
  customers: ShopCustomer[];
  desk: Queue;
  me: ShopCustomer;
  /** How this customer writes to the shop at the moment, and how else they could. */
  way: Way;
  ways: Way[];
  mine: Conversation | null;
  selected: Conversation | null;
  /** Why the last thing somebody tried was refused, until they try something else. */
  problem: string | null;
  silent: boolean;
  dismiss(): void;
  become(customer: number): void;
  by(way: Way): void;
  select(conversation: string): void;
  say(text: string): Promise<boolean>;
  mail(text: string, subject?: string): Promise<boolean>;
  fillIn(form: Enquiry): Promise<boolean>;
  /** Put an empty form in front of the visitor, with the last one still at the shop. */
  anotherForm(): void;
  decide(conversation: string, ref: number, decision: "approve" | "reject"): Promise<boolean>;
  take(conversation: string): Promise<boolean>;
  reply(conversation: string, text: string): Promise<boolean>;
  close(conversation: string): Promise<boolean>;
}

export type Way = "chat" | "email" | "form";

export interface Enquiry {
  enquiry: string;
  message: string;
  name: string;
  email: string;
  text: string;
}

const STAFF = "Rosa";

interface Writer {
  me: number | null;
  way: Way;
  /** The enquiries that are behind a fresh form. */
  done: string[];
}

function openTalk(desk: Queue, { me, way, done }: Writer): Talk | undefined {
  const channel: Channel = way === "form" ? "n8n" : way;
  return desk.conversations.find(
    (t) =>
      t.channel === channel &&
      t.state !== "closed" &&
      (way === "form" ? !done.includes(t.conversation) : t.customer_id === me),
  );
}

/** What the desk shows before anybody picks: whatever needs a person most. */
function mostUrgent(desk: Queue): string | undefined {
  return (
    desk.requests[0]?.conversation ??
    (desk.conversations.find((t) => t.state === "needs_person") ?? desk.conversations[0])
      ?.conversation
  );
}

export function useShop(): Shop | "opening" | "silent" | "closed" {
  const [customers, setCustomers] = useState<ShopCustomer[] | null>(null);
  const [desk, setDesk] = useState<Queue | null>(null);
  const [read, setRead] = useState<Record<string, Conversation>>({});
  const [me, setMe] = useState<number | null>(null);
  const [way, setWay] = useState<Way>("chat");
  const [done, setDone] = useState<string[]>([]);
  const [picked, setPicked] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [trouble, setTrouble] = useState<"silent" | "closed" | null>(null);
  // What the next look at the shop should bring, readable before React draws again.
  const wanted = useRef<Writer & { picked: string | null }>({
    me: null,
    way: "chat",
    done: [],
    picked: null,
  });
  const looks = useRef({ started: 0, shown: 0 });

  /** Read the shop again. False once it has closed for good. */
  const look = useCallback(async () => {
    const turn = ++looks.current.started;
    try {
      const now = await api<Queue>("desk");
      const ids = new Set([
        openTalk(now, wanted.current)?.conversation,
        wanted.current.picked ?? mostUrgent(now),
      ]);
      const found = await Promise.all(
        [...ids].filter((id) => id !== undefined).map((id) => api<Conversation>(`conversations/${id}`)),
      );
      // An answer that comes in after a newer one is old news.
      if (turn > looks.current.shown) {
        looks.current.shown = turn;
        setDesk(now);
        setRead(Object.fromEntries(found.map((c) => [c.id, c])));
        setTrouble(null);
      }
      return true;
    } catch (error) {
      const closed = error instanceof Refused && error.closed;
      setTrouble(closed ? "closed" : "silent");
      return !closed;
    }
  }, []);

  const attempt = useCallback(
    async (action: () => Promise<unknown>) => {
      setProblem(null);
      try {
        await action();
      } catch (error) {
        setProblem(error instanceof Error ? error.message : String(error));
        return false;
      }
      await look();
      return true;
    },
    [look],
  );

  useEffect(() => {
    let timer = 0;
    let over = false;
    const later = (next: () => void, ms: number) => {
      if (!over) timer = window.setTimeout(next, ms);
    };
    const watch = async () => {
      if (document.hidden || (await look())) later(watch, EVERY_MS);
    };
    const open = async () => {
      try {
        const found = await enter();
        if (over) return;
        const first = found[0]?.id ?? null;
        wanted.current.me = first;
        setMe(first);
        setCustomers(found);
        void watch();
      } catch {
        setTrouble("silent");
        later(open, 3 * EVERY_MS);
      }
    };
    void open();
    return () => {
      over = true;
      window.clearTimeout(timer);
    };
  }, [look]);

  const select = (id: string) => {
    wanted.current.picked = id;
    setPicked(id);
  };
  /** Acting on a conversation keeps it on the page, so its result is seen. */
  const at = (id: string, action: () => Promise<unknown>) => {
    select(id);
    return attempt(action);
  };

  if (trouble === "closed") return "closed";
  const person = customers?.find((c) => c.id === me);
  if (!customers || !desk || !person) return trouble ?? "opening";
  const mine = openTalk(desk, { me, way, done })?.conversation;
  const shown = picked ?? mostUrgent(desk);
  return {
    customers,
    desk,
    me: person,
    way,
    ways: ["chat", ...(desk.mail ? ["email" as const] : []), ...(desk.form ? ["form" as const] : [])],
    mine: (mine && read[mine]) || null,
    selected: (shown && read[shown]) || null,
    problem,
    silent: trouble === "silent",
    dismiss: () => setProblem(null),
    become: (id) => {
      wanted.current.me = id;
      setMe(id);
      void look();
    },
    by: (next) => {
      wanted.current.way = next;
      setWay(next);
      void look();
    },
    select: (id) => {
      select(id);
      void look();
    },
    say: (text) =>
      attempt(async () => {
        const id = mine ?? (await api<Opened>("conversations", { customer_id: me })).id;
        await api(`conversations/${id}/messages`, { text });
      }),
    mail: (text, subject) =>
      attempt(() => api("mail", { customer_id: me, text, subject, answering: mine })),
    fillIn: (form) => attempt(() => api("form", form)),
    anotherForm: () => {
      wanted.current.done = desk.conversations.map((t) => t.conversation);
      setDone(wanted.current.done);
      void look();
    },
    decide: (id, ref, decision) =>
      at(id, () => api(`desk/requests/${ref}`, { decision, by: STAFF })),
    take: (id) => at(id, () => api(`desk/conversations/${id}/take`, {})),
    reply: (id, text) =>
      at(id, () => api(`desk/conversations/${id}/messages`, { name: STAFF, text })),
    close: (id) => at(id, () => api(`desk/conversations/${id}/close`, {})),
  };
}

import type {
  Channel,
  Conversation,
  Filed,
  Line,
  Queue,
  Request,
  ShopCustomer,
  Step,
  Talk,
} from "./types";

export interface Group {
  name: string;
  /** Only these are yellow: they stand still until somebody acts. */
  waits: boolean;
  talks: { talk: Talk; request?: Request }[];
}

const STANDING = {
  agent: "With the assistant",
  needs_person: "Need a person",
  person: "With you",
  closed: "Closed",
};

/** The queue in the order of who is waiting for whom. */
export function grouped(desk: Queue): Group[] {
  const groups: Group[] = [
    { name: "To decide", waits: true, talks: [] },
    { name: STANDING.needs_person, waits: true, talks: [] },
    { name: STANDING.person, waits: false, talks: [] },
    { name: STANDING.agent, waits: false, talks: [] },
    { name: STANDING.closed, waits: false, talks: [] },
  ];
  for (const talk of desk.conversations) {
    const request = desk.requests.find((r) => r.conversation === talk.conversation);
    const name = request ? "To decide" : STANDING[talk.state];
    groups.find((g) => g.name === name)?.talks.push({ talk, request });
  }
  return groups.filter((g) => g.talks.length);
}

export function waiting(desk: Queue): number {
  return grouped(desk).reduce((sum, g) => sum + (g.waits ? g.talks.length : 0), 0);
}

export function title(talk: Conversation, pending?: Request): string {
  if (pending) return `${pending.kind === "refund" ? "Refund" : "Exchange"} of ${pending.amount}`;
  const first = talk.customer.name.split(" ")[0];
  if (talk.state === "needs_person") return `${first} needs a person`;
  if (talk.state === "person") return `You are with ${first}`;
  return talk.customer.name;
}

/** Where a request stands, and who decided it. */
export function decided(r: Request): string {
  switch (r.status) {
    case "pending":
      return "Waiting for you";
    case "rejected":
      return `Turned down by ${r.decided_by}`;
    case "approved":
      return `Approved by ${r.decided_by}, being carried out`;
    case "executed":
      return `Approved by ${r.decided_by}, ${r.kind === "refund" ? "paid" : "on its way"}`;
    case "failed":
      return `Approved by ${r.decided_by}, but it did not go through`;
  }
}

/** One step in the words of somebody who works there. */
export function words({ tool, arguments: a, code, message }: Step): string {
  const order = `order ${a.order_number}`;
  switch (tool) {
    case "find_order":
      return code === "found" ? `Opened ${order}` : `Looked for ${order}: not one of theirs`;
    case "check_stock":
      return `Checked the shelf for "${a.query ?? "everything"}"`;
    case "search_manuals":
      return code === "found"
        ? `Searched the ${a.machine} manual for "${a.question}"`
        : `Searched for "${a.question}": ${message}`;
    case "list_service_slots":
      return code === "found" ? "Checked the bench's free times" : (message ?? "Checked the bench");
    case "book_service":
      return code === "booked" ? (message ?? "Booked the bench") : `Tried to book: ${message}`;
    case "request_refund":
    case "request_exchange": {
      const kind = tool === "request_refund" ? "a refund" : "an exchange";
      return code === "waiting_for_approval"
        ? `Asked the shop for ${kind} on ${order}`
        : `Tried ${kind} on ${order}: ${message}`;
    }
    case "open_sale":
      return "Left a note for the sales team";
    case "hand_to_person":
      return "Handed the conversation to a person";
    default:
      return message ?? tool;
  }
}

/** Keeps a reference such as RF-5001 on one line. */
export function unbroken(text: string): string {
  return text.replace(/\b(RF|SL|WS)-(?=\d)/g, "$1\u2011");
}

export function clock(at: string): string {
  return new Date(at).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" });
}

/** Shop dates have no time zone, so none may move them to the day before. */
export function day(date: string): string {
  return new Date(`${date}T00:00:00Z`).toLocaleDateString("en-US", {
    weekday: "short",
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  });
}

export function daysBetween(from: string, to: string): number {
  return Math.round((Date.parse(to) - Date.parse(from)) / 86_400_000);
}

/** Model calls cost fractions of a cent, which two decimals would call nothing. */
export function money(usd: number): string {
  return `$${usd.toFixed(usd > 0 && usd < 0.1 ? 4 : 2)}`;
}

/** What to offer a visitor who is this customer and has said nothing yet. */
export function openers(customer: number, recorded: string[] | null): string[] {
  const all = OPENERS[customer] ?? [];
  return recorded ? all.filter((question) => recorded.includes(question)) : all;
}

/** What is in the customer's mailbox: what they wrote, and the answers that were sent. */
export function arrived(lines: Line[]): Line[] {
  return lines.filter((line) => line.delivery === "received" || line.delivery === "sent");
}

/** How a conversation came in, when it was not at the counter itself. */
export const WAY: Record<Channel, string> = { chat: "", email: "by email", n8n: "by web form" };

/** Which records the CRM has, which are on their way, and what it had against the others. */
export function inHubSpot(records: Filed[]): string {
  const name = (r: Filed) => (r.kind === "deal" ? `deal ${unbroken(r.reference ?? "")}` : "contact");
  // Those that share a state and a reason are said in one breath.
  const said = Object.values(Object.groupBy(records, (r) => `${r.state} ${r.problem}`))
    .map((alike = []) => {
      const { state, problem } = alike[0]!;
      const names = alike.map(name).join(" and ");
      if (state === "sent") return names;
      const how = state === "refused" ? "not taken" : "on the way";
      return `${names} ${how}${problem ? `: ${problem}` : ""}`;
    })
    .join("; ");
  return said.charAt(0).toUpperCase() + said.slice(1);
}

/** What the desk should know about a message that did not simply arrive. */
export function delivery(line: Line): string | null {
  switch (line.delivery) {
    case "waiting":
      return "Not sent yet";
    case "refused":
      return "Not delivered";
    case "unproven":
      return "Sender not proven";
    default:
      return null;
  }
}

export function draft(customer: ShopCustomer): { subject: string; text: string } {
  const question = OPENERS[customer.id]?.[0];
  return {
    subject: SUBJECTS[customer.id] ?? "",
    text: question ? `Hello,\n\n${question}\n\nThanks,\n${customer.name.split(" ")[0]}` : "",
  };
}

/** Somebody the shop has never heard of, so the form is not empty. */
export const STRANGER = {
  name: "Sam Okafor",
  email: "sam@okafor.example.com",
  text: "Hello, I want to start quilting and can spend about $700. Which machine would you pick?",
};

const SUBJECTS: Record<number, string> = {
  1: "Walking foot from order 1042",
  2: "E6 on my Wrenfield 450",
  3: "The pedal from order 1017",
  4: "A different buttonhole foot",
  5: "Quillon Q7 skipping stitches",
  6: "A machine for quilting",
};

/** Something each customer has a reason to ask, for a visitor who has just walked in. */
export const OPENERS: Record<number, string[]> = {
  1: ["The walking foot from order 1042 doesn't fit my machine. Can I get a refund?", "Where is order 1043?"],
  2: ["My Wrenfield 450 shows E6 and beeps. What do I do?", "I'd like to send back the machine from order 1039.", "Can you tell me where order 1042 is?"],
  3: ["Can I still return the pedal from order 1017?", "The hem foot set from 1018 is the wrong size."],
  4: ["Can I swap the buttonhole foot from order 1035 for the four step one?", "How do I oil a Wrenfield 90?"],
  5: ["My Quillon Q7 keeps skipping stitches. When could the bench take a look?", "I'd like to return the belts from order 1040."],
  6: ["I want a machine for quilting and have about $2,000.", "Can my Wrenfield 210 sew leather?", "Where is order 1044?"],
};

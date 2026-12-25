import { beforeAll, describe, expect, test, vi } from "vitest";
import {
  arrived,
  clock,
  day,
  daysBetween,
  decided,
  delivery,
  draft,
  grouped,
  inHubSpot,
  money,
  openers,
  OPENERS,
  title,
  unbroken,
  waiting,
  words,
} from "./story";
import type { Conversation, Filed, Line, Queue, Request, State, Step, Talk } from "./types";

beforeAll(() => vi.stubEnv("TZ", "America/New_York"));

const request = (conversation: string, about: Partial<Request> = {}): Request => ({
  ref: 5001,
  kind: "refund",
  status: "pending",
  amount: "$84.00",
  item: "Walking foot",
  replacement: null,
  order_number: 1042,
  delivered_on: "2026-12-29",
  return_by: "2027-01-28",
  customer: "Dana Whitlock",
  reason: "Does not fit",
  conversation,
  asked_at: "2026-12-25T14:51:00Z",
  decided_by: null,
  decision_note: null,
  ...about,
});

const talk = (conversation: string, state: State): Talk => ({
  conversation,
  customer_id: 1,
  customer: "Dana Whitlock",
  channel: "chat",
  subject: null,
  state,
  working: false,
  summary: null,
  last_by: "agent",
  last: "Hello.",
  at: "2026-12-25T14:51:00Z",
});

const desk = (conversations: Talk[], requests: Request[] = []): Queue => ({
  today: "2027-01-12",
  recorded: null,
  mail: null, form: false,
  numbers: { conversations: 0, assistant_alone: 0, refunded: "$0.00", model_usd: 0 },
  requests,
  conversations,
});

const step = (tool: string, about: Partial<Step> = {}): Step => ({
  at: "2026-12-25T14:51:00Z",
  tool,
  arguments: { order_number: 1042 },
  code: null,
  message: null,
  ...about,
});

test("a search in a manual says which machine, and why when there is nothing", () => {
  const asked = { arguments: { machine: "Wrenfield 450", question: "it says E7" } };
  expect(words(step("search_manuals", { ...asked, code: "found", message: "..." }))).toBe(
    'Searched the Wrenfield 450 manual for "it says E7"',
  );
  const message = "The Wrenfield 450 manual does not list E7.";
  expect(words(step("search_manuals", { ...asked, code: "code_not_in_manual", message }))).toBe(
    `Searched for "it says E7": ${message}`,
  );
});

describe("the queue", () => {
  test("puts what waits for a person first and leaves empty groups out", () => {
    const all = desk(
      [talk("closed", "closed"), talk("agent", "agent"), talk("needs", "needs_person"), talk("asked", "agent")],
      [request("asked")],
    );
    expect(grouped(all).map((g) => [g.name, g.waits, g.talks.map((t) => t.talk.conversation)])).toEqual([
      ["To decide", true, ["asked"]],
      ["Need a person", true, ["needs"]],
      ["With the assistant", false, ["agent"]],
      ["Closed", false, ["closed"]],
    ]);
    expect(waiting(all)).toBe(2);
    expect(waiting(desk([]))).toBe(0);
  });

  test("shows the oldest of two open requests, which is the one the case asks about", () => {
    const all = desk([talk("a", "person")], [request("a"), request("a", { ref: 5002, amount: "$15.00" })]);
    expect(grouped(all)[0]?.talks[0]?.request?.ref).toBe(5001);
    expect(waiting(all)).toBe(1);
  });
});

describe("a case", () => {
  const about = (state: State) => ({ state, customer: { name: "Dana Whitlock" } }) as Conversation;

  test("is named after what it asks of whoever opens it", () => {
    expect(title(about("agent"), request("a"))).toBe("Refund of $84.00");
    expect(title(about("agent"), request("a", { kind: "exchange" }))).toBe("Exchange of $84.00");
    expect(title(about("needs_person"))).toBe("Dana needs a person");
    expect(title(about("person"))).toBe("You are with Dana");
    expect(title(about("closed"))).toBe("Dana Whitlock");
  });

  test.each([
    [{}, "Waiting for you"],
    [{ status: "rejected" }, "Turned down by Rosa"],
    [{ status: "approved" }, "Approved by Rosa, being carried out"],
    [{ status: "executed" }, "Approved by Rosa, paid"],
    [{ status: "executed", kind: "exchange" }, "Approved by Rosa, on its way"],
    [{ status: "failed" }, "Approved by Rosa, but it did not go through"],
  ] as [Partial<Request>, string][])("%o reads %s", (what, expected) => {
    expect(decided(request("a", { decided_by: "Rosa", ...what }))).toBe(expected);
  });
});

describe("a step", () => {
  test.each([
    [step("find_order", { code: "found" }), "Opened order 1042"],
    [step("find_order", { code: "not_found" }), "Looked for order 1042: not one of theirs"],
    [step("request_refund", { code: "waiting_for_approval" }), "Asked the shop for a refund on order 1042"],
    [
      step("request_exchange", { code: "too_late", message: "The return window closed." }),
      "Tried an exchange on order 1042: The return window closed.",
    ],
    [step("check_stock", { arguments: {} }), 'Checked the shelf for "everything"'],
    [step("something_new"), "something_new"],
  ])("%o reads %s", (what, expected) => {
    expect(words(what)).toBe(expected);
  });
});

describe("numbers and dates", () => {
  test("a shop date does not move with the reader's time zone", () => {
    expect(day("2026-12-29")).toBe("Tue, Dec 29");
    expect(daysBetween("2026-12-29", "2027-01-12")).toBe(14);
  });

  test("a moment does", () => {
    expect(clock("2026-12-25T14:51:00Z")).toMatch(/^9:51\sAM$/);
  });

  test("money keeps the digits that say something", () => {
    expect([0, 0.0007, 0.0999, 0.1, 84].map(money)).toEqual(["$0.00", "$0.0007", "$0.0999", "$0.10", "$84.00"]);
  });

  test("a reference stays on one line", () => {
    expect(unbroken("RF-5001 and WS-3001, a follow-up")).toBe("RF\u20115001 and WS\u20113001, a follow-up");
  });
});

test("with no live answers left, only questions with a recording are suggested", () => {
  const live = openers(1, null);
  expect(live).toHaveLength(2);
  expect(openers(1, [live[1]!, "Something another customer asks"])).toEqual([live[1]]);
  expect(openers(1, [])).toEqual([]);
  expect(openers(99, null)).toEqual([]);
});

describe("what is in HubSpot", () => {
  const filed = (state: Filed["state"], kind: Filed["kind"], problem: string | null = null) => ({
    kind,
    reference: kind === "deal" ? "SL-7001" : null,
    state,
    problem,
  });

  test("is said in one line, with what is still missing", () => {
    // The reference must not break in two, so its hyphen is not the plain one.
    const deal = unbroken("SL-7001");
    expect(inHubSpot([filed("sent", "contact"), filed("sent", "deal")])).toBe(
      `Contact and deal ${deal}`,
    );
    expect(inHubSpot([filed("sent", "contact"), filed("waiting", "deal")])).toBe(
      `Contact; deal ${deal} on the way`,
    );
    expect(inHubSpot([filed("waiting", "contact"), filed("waiting", "deal")])).toBe(
      `Contact and deal ${deal} on the way`,
    );
    const refused = filed("refused", "contact", "Email is invalid");
    expect(inHubSpot([refused, filed("waiting", "deal", "needs the contact")])).toBe(
      `Contact not taken: Email is invalid; deal ${deal} on the way: needs the contact`,
    );
    const out = (kind: Filed["kind"]) => filed("waiting", kind, "HubSpot: 401, no such key");
    expect(inHubSpot([out("contact"), out("deal")])).toBe(
      `Contact and deal ${deal} on the way: HubSpot: 401, no such key`,
    );
  });
});

describe("the customer's mailbox", () => {
  const line = (author: Line["author"], delivery: Line["delivery"]): Line => ({
    seq: 1,
    author,
    name: "",
    body: "",
    sources: [],
    recorded: false,
    delivery,
    at: "2026-12-25T14:51:00Z",
  });

  test("has an answer once it was sent, and never before", () => {
    const lines = [
      line("customer", "received"),
      line("agent", "sent"),
      line("person", "waiting"),
      line("shop", "refused"),
    ];
    expect(arrived(lines)).toEqual(lines.slice(0, 2));
  });

  test("the counter is told about what did not arrive, and only about that", () => {
    expect(delivery(line("agent", "waiting"))).toBe("Not sent yet");
    expect(delivery(line("agent", "refused"))).toBe("Not delivered");
    expect(delivery(line("customer", "unproven"))).toBe("Sender not proven");
    expect(delivery(line("agent", "sent"))).toBeNull();
    expect(delivery(line("customer", "received"))).toBeNull();
    expect(delivery(line("agent", null))).toBeNull();
  });

  test("a draft is ready for every customer", () => {
    for (const id of Object.keys(OPENERS).map(Number)) {
      const { subject, text } = draft({
        id,
        name: "Dana Whitlock",
        email: "",
        city: "",
        orders: [],
      });
      expect(subject.length).toBeGreaterThan(5);
      expect(text).toContain(OPENERS[id]?.[0]);
      expect(text.endsWith("Thanks,\nDana")).toBe(true);
    }
  });
});

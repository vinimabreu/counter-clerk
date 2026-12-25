// Written by scripts/web_types.py from the API's schema. Do not edit.

export type Author = "customer" | "agent" | "person" | "shop";

export type Channel = "chat" | "email" | "n8n";

export interface Conversation {
  id: string;
  customer: ShopCustomer;
  channel: Channel;
  subject: string | null;
  enquiry: string | null;
  state: State;
  summary: string | null;
  working: boolean;
  messages: Line[];
  steps: Step[];
  requests: Request[];
  crm: Filed[];
  cost_usd: number;
}

export interface Filed {
  kind: "contact" | "deal";
  reference: string | null;
  state: "waiting" | "sent" | "refused";
  problem: string | null;
}

export interface Line {
  seq: number;
  author: Author;
  name: string;
  body: string;
  sources: Source[];
  recorded: boolean;
  delivery: "received" | "unproven" | "waiting" | "sent" | "refused" | null;
  at: string;
}

export interface Numbers {
  conversations: number;
  assistant_alone: number;
  refunded: string;
  model_usd: number;
}

export interface Opened {
  id: string;
}

export interface Queue {
  today: string;
  recorded: string[] | null;
  mail: string | null;
  form: boolean;
  numbers: Numbers;
  requests: Request[];
  conversations: Talk[];
}

export interface Request {
  ref: number;
  kind: "refund" | "exchange";
  status: "pending" | "approved" | "rejected" | "executed" | "failed";
  amount: string;
  item: string;
  replacement: string | null;
  order_number: number;
  delivered_on: string | null;
  return_by: string | null;
  customer: string;
  reason: string;
  conversation: string;
  asked_at: string;
  decided_by: string | null;
  decision_note: string | null;
}

export interface ShopCustomer {
  id: number;
  name: string;
  email: string;
  city: string;
  orders: ShopOrder[];
}

export interface ShopOrder {
  number: number;
  status: string;
  items: string;
  total: string;
}

export interface Source {
  page: string;
  heading: string;
  quotes: string[];
}

export type State = "agent" | "needs_person" | "person" | "closed";

export interface Step {
  at: string;
  tool: string;
  arguments: Record<string, unknown>;
  code: string | null;
  message: string | null;
}

export interface Talk {
  conversation: string;
  customer_id: number;
  customer: string;
  channel: Channel;
  subject: string | null;
  state: State;
  working: boolean;
  summary: string | null;
  last_by: Author | null;
  last: string | null;
  at: string;
}

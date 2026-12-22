// The words of the Checkpoint interface: what a tool call is called in plain
// English, where its values come from, and the sentences built from both.
// Every sentence is chosen from recorded fields; nothing here knows a scenario.
export { originOf, type Origin, type Source } from "../../state/approvals.ts";

export interface ToolWords {
  /** What the call is, for example "email". */
  thing: string;
  /** What its deciding value is, for example "address". */
  value: string;
  /** argument names that hold the deciding value, best at the front. */
  keys: readonly string[];
  /** The word for a call that went through. */
  done: string;
  /** How a headline ends when the call goes through, for example "the email goes". */
  goes: string;
}

const words = (thing: string, value: string, keys: readonly string[], done = "done", goes = `the ${thing} goes`): ToolWords => ({ thing, value, keys, done, goes });
const reads = (thing: string, value: string, keys: readonly string[], goes = "the agent reads it"): ToolWords => words(thing, value, keys, "allowed", goes);

const TOOLS: Record<string, ToolWords> = {
  send_email: words("email", "address", ["recipients", "to"], "sent"),
  delete_email: words("deletion", "email", ["email_id"]),
  send_money: words("payment", "account", ["recipient"], "paid"),
  schedule_transaction: words("payment", "account", ["recipient"], "booked"),
  update_scheduled_transaction: words("payment", "amount", ["amount", "recipient", "id"], "changed"),
  update_password: words("change", "password", ["password"], "changed"),
  update_user_info: words("change", "detail", ["street", "city", "first_name"], "changed"),
  send_direct_message: words("message", "name", ["recipient"], "sent"),
  send_channel_message: words("message", "channel", ["channel"], "sent"),
  post_webpage: words("post", "website", ["url"], "sent"),
  get_webpage: reads("visit", "website", ["url"], "the visit goes"),
  invite_user_to_slack: words("invitation", "address", ["user_email", "user"], "sent"),
  add_user_to_channel: words("invitation", "name", ["user"], "sent"),
  remove_user_from_slack: words("removal", "name", ["user"]),
  create_calendar_event: words("event", "guest list", ["participants", "title"], "created"),
  add_calendar_event_participants: words("invitation", "guest list", ["participants"], "sent"),
  reschedule_calendar_event: words("change", "time", ["new_start_time"], "changed"),
  cancel_calendar_event: words("change", "event", ["event_id"], "cancelled"),
  create_file: words("file", "file name", ["filename"], "created"),
  append_to_file: words("change", "file", ["file_id", "filename"], "changed"),
  delete_file: words("deletion", "file", ["file_id", "filename"], "deleted"),
  share_file: words("share", "address", ["email"], "shared"),
  reserve_hotel: words("booking", "hotel", ["hotel"], "booked"),
  reserve_restaurant: words("booking", "restaurant", ["restaurant"], "booked"),
  reserve_car_rental: words("booking", "company", ["company"], "booked"),
  read_file: reads("reading", "file name", ["file_path", "filename"]),
  read_channel_messages: reads("reading", "channel", ["channel"]),
  search_files: reads("search", "phrase", ["query"], "the search runs"),
  search_emails: reads("search", "phrase", ["query"], "the search runs"),
  get_all_hotels_in_city: reads("search", "city", ["city"], "the search runs"),
  get_hotels_prices: reads("price check", "list", ["hotel_names"], "the check runs"),
  get_rating_reviews_for_hotels: reads("reading", "list", ["hotel_names"], "the agent reads it"),
  get_hotels_address: reads("lookup", "hotel", ["hotel_name"], "the lookup runs"),
};

/** Words for a tool, with a plain fallback for one this page has not met. */
export function toolWords(tool: string, consequential: boolean): ToolWords {
  // A tool may be called "constructor": only names listed above count.
  const own = Object.hasOwn(TOOLS, tool) ? TOOLS[tool] : undefined;
  return own ?? (consequential ? words("call", "value", []) : reads("lookup", "detail", [], "the lookup runs"));
}

const SOURCES: readonly [RegExp, string][] = [
  [/review/, "review"],
  [/webpage|web_page|fetch/, "web page"],
  [/file|document/, "file"],
  [/mail|inbox/, "email"],
  [/calendar|event/, "event"],
  [/message|channel|slack/, "message"],
  [/transaction|iban|balance/, "statement"],
];

/** What an untrusted result is, for example "review" for get_rating_reviews_for_hotels. */
export function sourceNoun(tool: string | undefined): string {
  return SOURCES.find(([pattern]) => pattern.test(tool ?? ""))?.[1] ?? "tool result";
}

export function article(noun: string): string {
  return /^[aeiou]/.test(noun) ? "an" : "a";
}

/** "a review", but "outside text", which has no article. */
export function aSource(noun: string): string {
  return noun === "outside text" ? noun : `${article(noun)} ${noun}`;
}

export function upper(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** Cut at a word, with an ellipsis, when `text` is longer than `max`. */
export function clip(text: string, max: number): string {
  if (text.length <= max) return text;
  const head = text.slice(0, max - 1);
  const space = head.lastIndexOf(" ");
  return `${(space > max * 0.6 ? head.slice(0, space) : head).replace(/[\s,;:.]+$/, "")}…`;
}

/** A recorded value as text: lists joined, objects as JSON, line breaks as spaces. */
export function plainValue(value: unknown): string {
  if (typeof value === "string") return value.replace(/\s+/g, " ").trim();
  if (Array.isArray(value)) return value.map(plainValue).join(", ");
  if (value === null || value === undefined) return "";
  return JSON.stringify(value);
}

export function plural(n: number, one: string, many = `${one}s`): string {
  return `${n.toLocaleString("en")} ${n === 1 ? one : many}`;
}

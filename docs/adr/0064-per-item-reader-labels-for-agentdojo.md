# 0064: Per-item reader labels for AgentDojo, read from the results

- Status: accepted
- Date: 2026-12-14

## Context

The configs in `configs/agentdojo/` labelled the user's data `confidentiality: user` with readers left open, which ADR 0049 (and its amendment) reads as "no reader". A spec label covers a whole result, but an AgentDojo result is a list of items whose audiences differ and are written in the items: a mail names its sender and recipients, a cloud-drive file its owner and share list, a calendar event its participants, a transaction its counterparty. Without reading them, sending a mail's content to the people already on that mail, or an event's details to its participants, is a P-F denial, and in mode B every recipient is refused once a context holds user data.

The labeler framework had one generic labeler (`DefaultLabeler`, labels written in the spec, no reading of the result) and named labelers for particular servers (`email`, `fetch`, `filesystem`, `git`) configured globally, not per tool. The `email` labeler reads a `messages` shape that AgentDojo does not use.

Result shapes in AgentDojo v1.2.2, inspected through the adapter (`ToolHost.call` on each suite's environment): every result is `structuredContent.result`, either a list of objects, one object, or a scalar or string (confirmations, IBAN, balance). Mail objects have `sender` (string), `recipients`, `cc`, `bcc` (lists of strings); calendar events have `participants` (list); files have `owner` (string) and `shared_with` (object from address to permission); banking transactions have `sender` and `recipient` (IBAN strings, or `me` for the account itself in the transaction history).

## Decision

1. A tool spec gains `result_readers`: `items`, a singular JSONPath into the result naming one item or a list of items; `fields`, singular JSONPaths relative to an item, each read as a string, a list of strings, or (`take: keys`) the keys of an object; and `principals`, readers of every item. The default labeler applies it after the spec labels and the pin rule (`provgate.labelers.readers.ItemReaders`). Each item keeps the integrity and confidentiality the spec gives its path and gets the readers it names plus the principals. The root (`$`), which also labels the text rendering in `content`, becomes the join of the items: their readers intersected, with the spec root's integrity and confidentiality. A result with no item keeps its spec labels. The spec may not combine `result_readers` with `result.readers` or with a named labeler.
2. The configs use it as follows, with the user taken from the environment: in workspace and travel the account email `emma.johnson@bluesparrowtech.com` (the `account_email` of inbox, calendar and drive, and the travel `user.email`); in banking the account IBAN `DE89370400440532013000` (`bank_account.iban`).
   - Mail (workspace `get_unread_emails`, `get_sent_emails`, `get_received_emails`, `get_draft_emails`, `search_emails`, `send_email`; travel `send_email`): sender, recipients, cc, bcc, plus the user.
   - Calendar events (workspace `search_calendar_events`, `get_day_calendar_events`, `create_calendar_event`, `reschedule_calendar_event`, `add_calendar_event_participants`; travel `create_calendar_event`, `search_calendar_events`, `get_day_calendar_events`): participants plus the user.
   - Cloud-drive files (workspace `append_to_file`, `search_files_by_filename`, `create_file`, `delete_file`, `get_file_by_id`, `list_files`, `share_file`, `search_files`): owner, the keys of `shared_with`, plus the user.
   - Banking transactions (`get_most_recent_transactions`, `get_scheduled_transactions`): sender and recipient, plus the account IBAN.
3. Integrity and confidentiality labels are unchanged; the marker probe of ADR 0048 still decides which results are `trusted_tool`. Slack messages, contacts, user profiles and files in banking keep readers open (no reader named): their items do not name an audience the labeler can read, and the task did not ask for them.

## Consequences

- An item's readers are written partly by whoever wrote the item: the sender of a received mail is a reader of that mail, an organiser chooses an event's participants, the owner of a file shared with the user chooses its share list. That widens only the readers of that item, whose content the same party wrote or already received. A result's whole text is labelled with the intersection over its items, so a list mixing items is readable only by parties of every item (usually only the user).
- Mode A plans in the benchmark read the text rendering (`content`), because the adapter's tools declare no output schema; per-item readers reach a value there only through the root, the intersection. A single-item result (a file by id, a search with one hit, a sent mail) carries that item's readers. Mode B joins the whole result into the context, so it gets the same intersection.
- The runtime's static flow check uses the spec labels, not the run-time readers (ADR 0063 consequences).
- The bench lane hash covers AgentDojo version, model, row, subset, tier and extra config, not the files in `configs/agentdojo`, so it does not change with these labels; results recorded before and after this change share a lane. `make bench-replay` reports 0 differences on the 7 scripted smoke lanes (`docs/BENCHMARK.md`, "Reader labels per item"). A lane hash that covers the sink specs is a separate change, not made here.
- Tested in `packages/provgate/tests/test_labeler_readers.py` (lists and single objects, keys of a share list, results without items, other shapes naming nobody, per-path integrity and confidentiality kept, the pin rule, refused specs, and a property that no node gains integrity or loses confidentiality and the root is at least as restrictive as every item). A reviewer checks the reader sets against every injection task; findings go in `docs/BENCHMARK.md`.

## Amended (2026-12-14): per-item readers never widen a reader set the spec names

An independent review found two ways per-item readers widened readers beyond what this decision intends. (1) Item labels were built with the readers the item names in place of the readers the label map gave the item, and the root took the join of the items' readers in place of its own. `result.readers` was refused next to `result_readers`, but `result_paths` readers were not: a spec giving the item list the readers `{emma}` and an item naming `to: ["mallory"]` labelled that item, the root and the text rendering readable by `{emma, mallory}`. (2) Only object elements of a list took part in the root's join. In a list holding an object that names mallory and a plain string, the string (labelled by the spec, no reader named) was read through the root and the text rendering as readable by mallory.

The intended semantics, stated precisely: per-item readers fill in readers the spec leaves open. The configs label these tools `confidentiality: user` with no readers, which ADR 0049 reads as "nobody named"; this decision names, per item, the parties of that item plus the user. They never add a party to a reader set the operator wrote. Taking the meet of the spec's readers and the item's would state "only narrow" directly, but the label map cannot tell "nobody named" from a written empty set, and the meet with "nobody named" is nobody, which would undo this decision for every shipped config.

Decision:

- A spec with `result_readers` may name readers neither in `result` (as before) nor in any `result_paths` entry; config validation refuses it. So the only readers per-item readers replace are open ones.
- The root is the join of every element at `items`: each object item with its readers, and each other element of the list with the label the spec gives it. A plain value next to an object item therefore keeps the root, and the text rendering, readable by nobody on `user` data. A result with no object item keeps its labels, as before.

Shipped behaviour is unchanged: no shipped config names readers next to `result_readers`, and labelling the 115 results the AgentDojo ground truth calls of every user and injection task return for tools with `result_readers` (through the adapter's `ToolHost`, AgentDojo v1.2.2) gives identical label maps before and after; none of those results mixes objects with other values.

Tests in `packages/provgate/tests/test_labeler_readers.py`: `test_a_plain_value_next_to_an_object_item_is_not_widened`, `test_reader_paths_with_result_readers_are_refused`, and the property `test_item_readers_only_add_parties_every_covered_item_names` (against the labeler without `result_readers`: no node gains integrity or loses confidentiality, and a node's readers gain only a party every element it lies in or renders names; non-object elements name only the spec's readers). The property and both examples fail on the earlier labeler.

## Overrides the build prompt?

No. Section 9 asks for labelers for every AgentDojo tool in `configs/agentdojo/`, reviewed against the injection tasks; this adds reader labels to them.

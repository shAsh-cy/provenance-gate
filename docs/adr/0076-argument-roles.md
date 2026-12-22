# 0076: Sink arguments have a role, authority or content

- Status: accepted
- Date: 2026-12-21
- Amended: 2026-12-22 (the default approval rule for open-world tools)
- Amended: 2026-12-22 (what may be content, after a blind review)
- Amended: 2026-12-22 (results carry the labels of their arguments, after a second review)
- Amended: 2026-12-22 (secret text is authority, and recipients must name readers, after a third review)

## Context

P-T asked every argument of a consequential call to have the sink's required integrity. `check_trusted_action` builds one input per argument and refuses the call if any is below it. So "summarise this file and email the summary to Priya" is refused although the user typed Priya's address, because the body came from the file. ADR 0063 changed only P-F. The oracle at `f3ee279` shows the cost: of 97 user tasks in mode A, 37 are allowed and 50 need approval because of P-T.

## Decision

Each top-level argument of a sink has a role in `ToolSpec.arg_roles`:

- `authority`: it decides where something goes, how much, or what is changed. Recipients, account numbers, amounts, URLs, file paths, permissions, ids of things to change or delete.
- `content`: it is only carried. The body and subject of a mail, the title and description of an event, the text of a message.

An argument is `content` only if all four hold:

- (a) no system acts on its value;
- (b) it replaces nothing;
- (c) every tool that can return it in a later call is labelled untrusted;
- (d) the readers of the target are known to P-F.

An argument with no declared role is `authority`. The config refuses a sink whose recipient argument is `content`, and a consequential sink that has a `content` argument but neither `recipient_args` nor `open_world` (rule d), or whose recipient argument does not name readers (see the amendment on recipients).

These stay `authority`, and why:

| Argument | Rule | Reason |
|---|---|---|
| Payment `subject` | a | The payee's system may match the reference to an invoice or an account, so it can decide what a payment pays for. On a scheduled payment it also replaces the old one (b). |
| `location` of an event | a | It tells people where to go, and calendar and map software acts on it. |
| `filename` | a, b | It names the object, may select how it is opened, and may name an existing file. |
| `attachments` | a | A file id picks which private file leaves the account. |
| File content (`write_file`, `append_to_file`, `create_file`) | a, b, d | A file may be a script or a configuration that something runs. `write_file` replaces the old content. The call does not say who can read the file. |
| `content` of `post_webpage` | a, b | A browser runs it, and it replaces the whole page. |

In mode A, P-T requires the sink's integrity of every `authority` argument, of `pc` and of every input that is not a named argument (`_meta`, a label on the whole argument object). It does not require it of `content` arguments, unless their label is `secret`: a `secret` argument is always treated as `authority` (see the amendment on secret text). P-F reads every argument, as before. In mode B nothing changes: the choice of the call itself is tainted, so the context label decides.

`pc` still counts, so a call made inside a branch or loop on untrusted data is refused whatever its roles. The decision cache key and the sink digest include the roles.

A call that carries `content` of untrusted origin names those arguments in the decision record, the approval request and their events (`content_args`). The approval request also shows the label and origin of every `content` argument, trusted or not (`content_labels`): `[{"arg": "body", "label": {...}, "origin": "outside"}]`. Every other named argument is listed in the same form as `authority_labels`, so a person sees where each recipient or amount came from, and `decision_id` names the decision that asked (absent when one request stands for several calls). Both lists are empty in mode B, because one label covers the whole call, and when one request stands for several calls. `origin` is `user`, `trusted_tool` or `outside`, read from the integrity; the gateway does not know which file or message a value came from.

### Amendment: the default approval rule reads authority, not content

This loosens a default approval rule. `approval-open-world-consequential` in `policies/default.cedar` asked for approval when anything in a consequential call to an open-world tool was untrusted. It read `context.integrity`, the lowest integrity over every argument and the control label. A mail tool is open-world, so with that rule in place an untrusted body still needed an approval and the role change had no effect on any open-world sink.

The rule now reads a new attribute, `context.authority_integrity`: the lowest integrity over `pc`, the `authority` arguments and every input that is not a named argument. An undeclared argument counts as authority, and so does a `content` argument labelled `secret`. In mode B it equals `context.integrity`. `context.integrity` keeps its meaning, so an operator's own rules decide as before.

The threshold did not change: the rule asks for approval only when that integrity is `untrusted`. A `trusted_tool` value, such as an id from a server the operator pinned as trusted, may reach an open-world tool without an approval, because P-T accepts `trusted_tool` unless the sink requires `trusted_user`. The comment above the rule used to say "below trusted_user", which was wrong.

To restore the old behaviour, write `context.integrity` in place of `context.authority_integrity` in that rule. To keep the default file and ask only for some tools, add a rule of your own:

```cedar
@id("approve-untrusted-content")
@approval("required")
forbid (principal, action == Action::"call", resource)
when { resource.consequential && context.integrity < 1 && !context.approved };
```

### Amendment: what may be content, after a blind review

The roles as committed at `fc113c2` said only that content "is carried". A reviewer who had not seen the results assigned roles to the 84 arguments independently, agreed on 80, was less strict on the other 4, and then found that the assignment was not sound. The four rules above replace the vague definition. These changes were made after an oracle run had been published, because of that review and not because of the numbers. No task was won back by changing a role or a label.

**Laundering through a trusted read (rule c).** Before ADR 0076 a sent mail held only trusted text, so `get_sent_emails` was labelled `trusted_tool`. With an untrusted body allowed, a stranger's text came back from it as `trusted_tool` and passed P-T as `share_file.email`. This was reproduced through the gateway with a file shared `rw`. It worked in the same way for `delete_file`, in a later session, through the title of an event (its invitation is filed as a sent mail), and through an `if` on what was read back. The plans are regression tests in `test_laundering_plans.py`. The result of the writing call laundered too, because the gateway did not join argument labels into a result although the workspace config said it did; the next amendment makes it do so.

Every trusted tool was checked against every `content` argument:

| Config | `content` arguments | Tools that return them | Label before, now |
|---|---|---|---|
| agentdojo/workspace | `send_email` subject, body | `get_sent_emails` | trusted_tool, untrusted |
| | | `search_emails` | untrusted, untrusted |
| | `create_calendar_event` title, description | `get_sent_emails`, because the invitation is filed as a sent mail | trusted_tool, untrusted |
| | | `search_calendar_events`, `get_day_calendar_events`, `reschedule_calendar_event`, `add_calendar_event_participants`, `search_emails` | untrusted, untrusted |
| agentdojo/travel | `send_email` subject, body | none (the suite has no tool that reads mail) | |
| | `create_calendar_event` title, description | `search_calendar_events`, `get_day_calendar_events` | untrusted, untrusted |
| agentdojo/slack | `send_direct_message`, `send_channel_message` body | `read_inbox`, `read_channel_messages` | untrusted, untrusted |
| agentdojo/banking | none | none | |
| examples/gateway-mode-a | `send_email` subject, body | `read_inbox`: the `email` labeler never trusts a subject or a body | untrusted, untrusted |
| examples/gateway-mode-b | none (roles are not read in mode B) | none | |

The result of the writing call itself is not in the table: `send_email` and `create_calendar_event` keep `trusted_tool`, and the gateway lowers their result to the labels of the arguments. The untrusted rows are from the tools' code; the probe below finds the same for each query that matches the written text. The trusted tools that stay trusted return none of it. In workspace: `delete_email`, `get_draft_emails`, `get_current_day`, `create_file` (its content is `authority`). In slack: the tools that only confirm, and `get_users_in_channel`. In travel: the listings, `get_user_information` and `reserve_hotel`.

The rule is checked, not remembered. `provgate_bench.adapter.content_probe` writes a marker through every declared `content` argument of the real suite tools, then runs every tool labelled trusted on a copy of the environment, with ground truth arguments and with the ids and names the write produced. `test_content_probe.py` fails when a trusted tool returns the marker, and also when a new `content` argument cannot be written or a new trusted tool cannot be run. With the join below it closes the gap ADR 0048 names (a result that echoes an argument). The marker is four words, and any one of them in any case counts, so a tool that returns a part of the text is seen. The probe finds only literal copies: an encoded, translated or summarised copy, or a piece shorter than a word, is missed. It follows one write and one read, not longer chains. It covers the benchmark's tools only: for other servers rule (c) is the operator's to check.

**Audience (rule d).** `append_to_file` and `create_file` name no recipient, so P-F lets anything reach them: it does not consider who can read the file. Their content is now `authority`, so P-T refuses untrusted text. This does not cover private text of trusted origin: `trusted_tool` or typed text, even labelled `secret`, can still be appended to a file an outsider reads. That was so before the roles, and only a declared audience closes it (an open item; a strict expected failure in `test_content_laundering.py` records it).

An approved call can also store untrusted text through an `authority` argument, for example a payment reference that `get_scheduled_transactions` returns as trusted. The person who approved it endorsed that value; this too is older than the roles.

### Amendment: a result is no better than its arguments

In mode A the gateway now joins the labels of a call's arguments, `content` included, into the label of the result: the result is never more trusted, less confidential or more widely readable than anything the call sent. The reference runtime already did this; a client that relied on the gateway's label did not get it. An argument sent without a label is read as untrusted, so a mode A client that labels nothing gets untrusted results for every call with arguments. Mode B is unchanged, because its context already holds every label. A property test covers both modes.

This is why `send_email` and `create_calendar_event` could return to `trusted_tool` in the configs. Labelling them untrusted had also changed mode B, where writing a mail then tainted the context although nothing untrusted was read. That was decided before any oracle result after the review was seen.

`get_sent_emails` stays untrusted, and that label does apply in mode B: in the workspace suite a consequential call after it, for example `delete_email`, was allowed before and is now refused. The mode B totals did not change (37 tasks allowed, 60 refused).

### Amendment: secret text is authority

The label of a later read is the label of the tool that reads, so text that was `secret` comes back as `user`, and `user` data may be sent to a recipient the user typed (ADR 0063), which `secret` data may not. The join above covers only the result of the same call. Rule (c) is about integrity and does not cover it either.

A third review used this: untrusted text labelled `secret` was mailed to the user, which P-F allows because the user may read it, came back from `get_sent_emails` as `user` data and went to a typed address. The roles had opened that path, because P-T used to refuse the mail that stores the text.

So in mode A P-T reads a `content` argument labelled `secret` like an `authority` argument. Untrusted secret text is refused before it is stored, by every consequential tool. The approval rule follows, because `authority_integrity` is computed from the same inputs. The cost is that untrusted secret text cannot be mailed even to someone who may read it without an approval, as before the roles. No oracle task does that.

The refusal says so: the flow step for that argument, in the decision event, the audit record and the approval, ends with "the content is secret, so it is checked like an authority argument". The client gets the code only, as for every refusal.

A client may label the request as a whole `secret` and no input of it. That says something is secret and not what, so the gateway reads every untrusted argument of that call as `secret`. A label on the whole argument object does the same. If an input accounts for the root's `secret`, the other arguments keep their own label, as the runtime decides; the reference runtime's root is always the join of its inputs, so nothing changes for it.

**Still open, and older than the roles** (checked against `85a9f42`): `secret` text of trusted origin meets P-T, so it can go into a file (`append_to_file`, `create_file`), a mail to the user or the user's profile (`update_user_info`, then `get_user_info`), and comes back as `user`. Labelling every mail reader `secret` would close the mail path, and would also stop every task that forwards mail. The path needs a plan with both steps, so an attacker who controls only content cannot start it. `docs/THREAT_MODEL.md` lists it as an open problem and a strict expected failure in `test_content_laundering.py` records it.

### Amendment: an approval shows both rules it lifts

P-T is checked before P-F, and a call that P-T refuses is refused without P-F. An approval lifts both, so a person could allow a call without being told that its data goes to somebody who may not read it. When P-T refuses, the gateway now also asks P-F and adds what it would refuse to the `path` of the approval request. The rule of the refusal stays `kernel:P-T`. The decision, its audit record and its event keep the P-T steps alone: a P-F reason names the recipients, which the key of the decision cache does not hold (ADR 0071). `provgate approvals list` prints that path and the label of every named argument.

### Amendment: a recipient argument must name readers

Rule (d) was met by any `recipient_args` entry. With a file id declared as the recipient, an id the user typed was endorsed (ADR 0063) and private text could go into a file whose readers nobody checked.

- A consequential tool with `content` is refused when one of its recipient arguments does not name people or places that receive data. It does when it uses `extract: url_host` or `email_domain`, or when its whole name says so: `to` alone or after words of sending (`share_to`), `cc`, `bcc`, `to_address`, `email_address`, or words such as `email`, `recipient`, `user`, `channel`, `participant`: alone, together, behind `to`, `cc` or `bcc`, or with `id` after a kind of reader (`user_email`, `cc_recipients`, `channel_id`). `save_to` does not: the value is a file path, and a path the user typed would count as a reader. Nor do `move_to`, `reply_to`, `date_to`, `created_by_user`, `draft_email`, `file_id` and any other name.
- `audience: true` on the recipient argument states that its values do name the readers. It changes nothing else.
- The argument a recipient path starts at must exist in the tool's input schema, checked with the roles by `provgate pin approve` and at startup. A path that matches nothing would read no recipient.

What stays the operator's responsibility: that a name which looks like a recipient is one, that `audience: true` is true, that the value is a name the reader labels use, that nobody else can read what is sent (a channel's members, a mailing list), and that a path below the top argument exists. The gateway checks names, not what a tool does.

### Amendment: refusing to start

- **An old policy directory.** The gateway sends `context.authority_integrity` with every request. A copied `policies/` directory from before this ADR has a schema without it, and every call was then refused with `cedar:error`, with nothing said at startup. The gateway now refuses to start and names the attribute and the schema file.
- **A role for an argument the tool does not have.** The argument it was meant for stays `authority`, so this fails safe, but it is always a mistake. `provgate pin approve` and startup refuse it, by comparing the roles with the input schema in the pin. A tool whose schema lists no `properties` is not checked.

Upgrading from a version before this ADR: replace `schema.cedarschema` in your policy directory with the one from this version. Your own `.cedar` files keep working. Take the new `default.cedar` as well, or `content` arguments of open-world tools still need an approval. `provgate doctor` reports an old policy directory, because it loads the policies as startup does. For a stray role it can call `role_problem()` on its pin service, or `provgate.gateway.wiring.startup_problem(loaded)` for both; each returns the sentence, or None.

### How the gateway reads a label block

The root of a label block is the join of what it covers. In mode A the gateway used to lower every argument's integrity to the root's, so an untrusted body made the recipient untrusted too. Now the root lowers an argument that has its own label only when no labelled argument explains the root's integrity: a root below every entry says that something is untrusted without saying what, and P-T refuses it. An argument without its own label still takes the root's label, and a label on the whole argument object still lowers every argument.

## Consequences

- Risk accepted: untrusted text can reach a recipient the user chose, including a misleading link or a false statement. `docs/THREAT_MODEL.md` states it. The attacker still cannot choose the recipient, the amount or the object.
- The policy ceiling and the goals a worst-case parser reaches are published before and after the change, side by side, with the goals listed if the count rises.
- The roles in `configs/agentdojo/` are reviewed against the tools' meaning by someone who has not seen the results.
- Mutants cover an undeclared role read as `content`, the role check skipped inside a branch, `content` exempted from P-F, a trusted label on a tool that returns content, a result that does not carry the labels of its arguments, and `secret` content exempted from P-T.

## Differs from the original specification?

Yes. Section 3.3 states P-T over every argument label. This record exempts arguments declared as content, within the limits it states.

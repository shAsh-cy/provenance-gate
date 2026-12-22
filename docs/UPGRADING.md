# Upgrading

What an operator has to do or know when moving an existing gateway to a newer version.

## Context labels survive a restart (ADR 0079)

- **Reset each mode B client once.** A gateway in mode B now keeps the label of every client on disk. Older versions kept none, so after the upgrade the gateway cannot tell what a client that already exists has read, and treats it as untrusted and secret: calls that change something are refused or need approval. A refusal by the shipped policies says so and names the command. A refusal by a rule of your own that no approval can lift says only that the policy denied the call; the command is the same. For example:

  ```
  provgate context reset client:alice
  ```

  Run it while the gateway runs, with the operator token in `PROVGATE_TOKEN` and the gateway's `--config`. Do it when the client starts a new conversation: a reset says that nothing the client still holds came from an untrusted source. Clients added after the upgrade, and mode A, need nothing.
- The stdio sessions that follow the upgrade are treated the same way, until one of them is closed normally or cleared with the command in the refusal.
- **A stdio gateway that was killed restricts every session after it.** When a gateway ends without its client closing it (a logout, a crash, Ctrl-C), the gateway cannot know which client comes back, so every new session is treated as if it had read what the lost ones read. You see the log line "an earlier stdio session did not end cleanly", with a command, and calls that change something need approval in a conversation that has read nothing. Use a tool in one of the new sessions and close it normally, or run the command, `provgate context reset stdio:...`, and sessions that start afterwards are clean. Do it when no client still holds text from the lost session. A session that is already open keeps its label until it ends.
- Going back to an older version and forward again loses what clients read in between: the older version records no labels, and the file it leaves untouched looks complete. In that case delete `contexts/labels.json` in the state directory while no gateway runs, before the newer version starts. Every existing client is then treated as untrusted and secret until it is reset.
- The refusal names the command only until the client receives a result from a server that is not fully trusted. After that the client is tainted by what it read; the command still works.
- The same happens when a state directory was used in mode A and is used in mode B again: mode A keeps no record of what clients read.
- Back up `contexts/` in the state directory with the rest of it. If `labels.json` is lost, every existing client needs a reset again.

## Several gateways on one state directory (ADR 0082)

- Two or more gateways may now run on one `state_dir` at the same time, for example for two windows of one client. **Stop every gateway before the upgrade.** An older one that goes on beside a new one breaks the audit log.
- Older versions broke the audit log in this case. Run `provgate audit verify` after the upgrade. If it says that every record is whole but that they form several chains instead of one, the log fits this cause. It cannot prove it: somebody who can write to the files can leave the same. Compare it with a head you noted earlier (`--expected-head`), if you have one. Nothing can repair such a log, and it fails for as long as it is in use. To begin a new one:
  1. Start the new version once, let a client list its tools, and stop it. In mode B this marks the contexts whose history is unknown (see above); without it they would count as clean.
  2. With every gateway stopped, rename `audit` in the state directory, for example to `audit-until-2026-12-22`, and keep it.
  3. Start the gateway. It begins a new log.
- Any other reason that `provgate audit verify` gives for a failure has nothing to do with this. Treat it as a changed or damaged log.
- An older version reports a log written by this version as broken, because the records have a new field.

## Tool names with several servers (ADR 0080)

- **With more than one configured server, every tool is now named `<server id>.<tool>`.** Before, only tools with the same name on two servers were. `send_email` of the server `mail` becomes `mail.send_email`. Change prompts and the allow lists of clients that use the short names; an old name is refused as unknown. The gateway's own configuration, pins and policies use the server id and the tool's own name, so they stay as they are.
- With one server nothing changes.
- One old name can change its server. Before, a tool named `b.send` of a server `a` kept that name; if the configuration also has a server `b` with a tool `send`, `b.send` is now that one. It needs a server `b` in your configuration and your approval of its pin, so look for tool names with a dot when you add a server, and check allow lists that contain one.

## Upstream timeouts

- `http.upstream_timeout_seconds` (default 30) now applies to every upstream server. It was not read before.
- **stdio servers get 30 s for an answer by default. It was a fixed 60 s.** For a slower server set `timeout_seconds` in its `transport`. Starting a stdio server may still take 60 s.
- `timeout_seconds` of an HTTP `transport` has no default of its own any more. It was 30 s; without a value the server now follows `http.upstream_timeout_seconds`. A value you set still wins.

## Upstream answers

- An answer over 32 MiB is refused, from HTTP servers as from stdio servers. An HTTP server that compresses its answers although the gateway asks for none is refused too.
- A server that cannot be reached no longer stops the gateway from starting. The log names it, and its tools are refused until it is back. A server whose program or working directory does not exist, or whose required sandbox this host does not offer, still stops the start.
- The sandbox also asks for an IPC namespace and a new session keyring (`ipc_namespace`, `session_keyring`). On a host that lacks one of them, servers with `mode: required` do not start; `provgate doctor` names what is missing.
- The gateway accepts clients at once and connects its servers in the background. A new server that needs more than 3 s to start, for example because it is being downloaded, is missing from a list asked for before it is ready. A client on stdio is told when tools that you approved before arrive; others list again. The tools of a server that was never approved are in no list and announced to nobody until you approve them. `provgate pin list` names a server that the gateway has not seen yet.
- `provgate context reset` takes a context id such as `client:alice`. A bare client name is now an error that names the right form; it used to say that there was nothing to clear.

## The email labeler trusts less (ADR 0023)

- `email_sender_allow_list` now trusts a `from` value only when it is the bare address, such as `boss@corp.example`. `Boss <boss@corp.example>` is untrusted, because the sender writes the name. A call that uses such a value now needs an approval, unless the argument is declared `content`.
- A mail result with anything beside its `messages`, such as a page token, may be read by the mailbox owner alone as a whole. Each message keeps its own readers.

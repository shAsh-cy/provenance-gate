# 0080: The public name of a tool follows from the configuration

- Status: accepted
- Date: 2026-12-22

## Context

A tool kept its own name while it was unique among the servers and got `<server>.<tool>` when another server had the same one. So the name depended on what every server had listed. When a server was slow, down or not yet seen, the names of the others changed: `web.hang` became unknown and `hang` appeared, a name that had meant another server. An agent that knew `send_email` from one server could send its mail through another. A server can cause this by not answering.

Keeping names that were handed out, in memory or on disk, was considered. It needs state that can be lost, and the name a tool starts with would still depend on which servers were up at that moment.

## Decision

- With one configured server a tool keeps its own name. With more than one, every tool is `<server id>.<tool>`, whether another server has the same one or not. Nothing else decides the name.
- A server id has no dot, so the part up to the leftmost dot names the server. No two servers can have the same name, nothing is withheld for a collision, and a call is routed without looking at any other server.
- Every server is listed by a task of its own. A client's listing waits for a server at most 3 s after that server's listing began; listings that follow do not wait for it again. The server then appears with its last list that passed the pin gate, and the log says that it is not refreshed. A server not seen since the start appears with its approved tools, without those that were blocked when it was last seen; one whose latest list was refused shows none.
- A call waits only for the server its name belongs to. What a client sees in an old list is no permission: a call still passes the pin gate, and on a new connection only after the tools have been checked again.
- The gateway serves at once and connects its servers in the background. A server that has nothing to show yet, because nobody approved its tools, holds a listing no longer than any other. It once held it for up to 15 s after the start, so that a client that lists only once would see it, but a client that gives up after 5 s then got no list at all.
- When a server answers after the client got its list, and its tools differ from what the client was shown, a client on stdio is sent `notifications/tools/list_changed`. A client over HTTP has no connection that this could be sent on, and one that speaks the protocol of 2026-07-28 takes it only on a subscription, which the gateway does not serve: both must list again.
- All pages of one server's list share one deadline, the server's answer timeout.

## Consequences

- A gateway with several servers shows other names after the upgrade: `send_email` becomes `mail.send_email`. Prompts, allow lists and approvals in clients that use the short names need the new ones (`docs/UPGRADING.md`). An old name is refused as unknown and never reaches a server.
- Adding a second server to a configuration of one renames the tools of the one already there. That is a change of the configuration, not of what is running.
- Some model APIs accept no dot in a tool name. Prefixed names had one before, but now every tool of a gateway with several servers has it, so a client that passes names on unchanged must map them.
- A server without approved tools that needs more than 3 s to start is missing from a list asked for just then, and a client that lists only once and ignores the notification does not see it. The log names the server, and `provgate pin list` says that it has not been seen yet.
- A server that this host cannot start at all (no such program or working directory, a required sandbox the kernel does not offer) is a fault of the configuration and still stops `provgate serve`, before it serves.

`packages/mcp-relay/tests/test_names.py` replays random orders of servers going up, hanging, going down, changing their tools, tools being blocked and allowed again by the gate, and the gateway restarting, and checks that no name ever changes its server; and it measures the other server's calls while one process is stuck.

## Differs from the original specification?

No.

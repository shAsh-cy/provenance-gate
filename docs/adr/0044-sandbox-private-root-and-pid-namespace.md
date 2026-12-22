# 0044: A private root and a PID namespace for sandboxed servers

- Status: accepted
- Date: 2026-12-05

## Context

The security review found that a sandboxed stdio server with `network: none` could connect to a Unix socket with a filesystem path outside every listed directory, for example the user's session bus or a container engine socket. A network namespace scopes abstract sockets and IP, not path sockets, and Landlock up to ABI 6 does not mediate `connect()` on them. Through the session bus a server can ask the user's service manager to start a process outside the sandbox. The review also found that the server could signal any process of the same user, the gateway included, because it shared the host PID namespace.

## Decision

The launcher adds two protections, requested whenever the sandbox is not `off`, whatever the network setting:

- `private_root`: in a new mount namespace the server gets a tmpfs root that holds only the spec's `read_only` and `read_write` paths, bind mounted at the same place, plus the symlinks on the way to them and to the command, recreated so paths resolve as on the host (`mcp_relay.sandbox.rootfs`). The old root is detached and the new root is remounted read-only. Anything not listed, sockets included, does not exist for the server. Landlock still decides access within what is visible.
- `pid_namespace`: the launcher forks into a new PID namespace. The server is process 1 there and sees only its own processes; a `/proc` listed in the spec is a fresh proc mount for that namespace, not a bind of the host's, whose `/proc/<pid>/root` would lead back to the host root. The launcher's parent half only waits and exits with the server's status. The server dies with it (`PR_SET_PDEATHSIG`), which the relay relies on: as process 1 the server ignores a SIGTERM it has no handler for.

Amended on 2026-12-22, after a review read and wrote a host shared memory segment and read a host key from inside. Two more protections are requested in the same way:

- `ipc_namespace`: System V shared memory, semaphores and message queues, and POSIX message queues, are the server's own.
- `session_keyring`: before the exec the launcher joins a new session keyring that is empty and has no name (`keyctl(KEYCTL_JOIN_SESSION_KEYRING)`). A kernel built without keys, or a container whose seccomp filter refuses `keyctl`, does not offer it, and it is then reported missing even where there is no key to reach.

Like every other protection, each is applied or reported missing, and `required` mode refuses to start without it. On a kernel without unprivileged user namespaces, `required` mode therefore refuses even with `network: host`, where before it started with Landlock alone.

The end-to-end test starts the probe server with both network settings and checks that a Unix socket outside the listed paths is absent, that signalling a process of the same user fails with `ESRCH`, that the server is process 1 with no visible parent, and that a write into a listed read-only path is still refused by Landlock. An unsandboxed control shows the same probes succeed.

## Consequences

- A socket inside a listed path is still reachable. Operators should not list directories such as `/run` or `/tmp` as a whole.
- Writes inside listed read-only paths are refused by Landlock, not by the mounts; with Landlock missing in `best_effort` mode they are writable.
- Starting a server costs a fork and a few mounts; the measured start time did not change beyond noise.
- The network namespace is what scopes abstract Unix sockets. With `network: host` the server can connect to those of the host.
- Keys in the user keyring of the host stay readable for a server that knows or guesses the serial number of that keyring, because the user id is the same inside. Closing this needs a seccomp filter on the key system calls, which the launcher does not have.
- Hosts that disable unprivileged user namespaces need `best_effort` or `off`, stated by `provgate doctor` through the capability table.

## Differs from the original specification?

No. The specification asks for Landlock, namespaces and rlimits with a refusal when a protection is missing; this adds two namespaces under the same rule.

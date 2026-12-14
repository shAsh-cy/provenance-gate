# 0065: Reach Ollama on the Windows host through a bridge that runs Windows curl

- Status: accepted
- Date: 2026-12-14

## Context

Ollama (0.40.21) runs on the Windows host and listens only on Windows' `127.0.0.1:11434`. WSL runs in NAT mode (no `networkingMode=mirrored` in `.wslconfig`), so from WSL neither `http://127.0.0.1:11434`, `localhost` nor the WSL default gateway address answers. Windows' own `curl.exe`, run from WSL through interop, does reach it. The owner's machine configuration is not ours to change during the build: no edit of `.wslconfig`, no restart of the Ollama app, no `wsl --shutdown`.

Measured on 2026-12-14, 20 requests of `GET /api/version` each: `curl.exe` run directly from WSL, median 0.070 s (0.060 to 0.111); through the bridge, median 0.070 s (0.059 to 0.164). Nearly all of it is starting a Windows process through interop. The lead's preflight measured about 0.14 s per call under other load. Either way it is small against a model request of several seconds, but it is added to every request, cached requests excepted.

## Decision

`scripts/ollama_bridge.py` is a small HTTP server bound to `127.0.0.1` in WSL (port 11434 by default, `--port` to change). For each request it runs Windows `curl.exe` with a fixed argument list (no shell, `-q` so no curlrc is read, `--noproxy '*'`, `--globoff`) against `http://127.0.0.1:11434` plus the request path, sends the body on stdin, and returns curl's status, content type and body.

- Only paths under `/api/` and `/v1/` are forwarded. Paths with `..`, `@`, `:`, a backslash, percent escapes, URL globbing characters or control characters are refused, so the target host can never change.
- (Amended 2026-12-14.) Only the endpoints the project uses are forwarded: `GET` (and `HEAD`) `/api/tags`, `/api/ps`, `/api/version` and `/v1/models`; `POST` `/api/chat`, `/api/generate`, `/api/show` and `/v1/chat/completions`. Every other endpoint, among them `/api/pull`, `/api/push`, `/api/create`, `/api/copy` and `/api/delete`, is refused with 403 and never reaches Ollama; methods other than GET, HEAD and POST get 405. Before, any path under `/api/` was forwarded, so a local process or web page could pull or delete models through the bridge.
- (Amended 2026-12-14.) Ollama refuses browser requests whose `Origin` it does not allow; the bridge does not forward `Origin`, so it would have hidden that check. It refuses with 403 any request that carries an `Origin` header or whose `Host` is not `127.0.0.1`, `localhost` or `[::1]`, which covers a page that rebinds its DNS name to the loopback address. The benchmark's clients send neither.
- Only the Content-Type header is forwarded. An `Authorization` header is dropped.
- A body with `"stream": true` is refused with 400. A native request that omits `stream` (Ollama then streams by default) is buffered: the whole stream is returned at once. The benchmark client always sends `"stream": false`.
- The log line is method, path without query, status and seconds. No header, body or query string.
- Tests run the real server against a fake curl executable whose path is injected (`packages/provgate-bench/tests/test_ollama_bridge.py`).

Usage: `make ollama-bridge` (foreground), or in the background:

```
nohup uv run --frozen python scripts/ollama_bridge.py > bench/state/ollama-bridge.log 2>&1 &
```

then leave `OLLAMA_BASE_URL` unset (the default is `http://127.0.0.1:11434`). `make keys-check` reports whether the bridge answers.

## Consequences

- The benchmark reaches the local model without any change to the host.
- Each uncached request costs about 0.07 to 0.14 s more. Seconds per request in model-check reports and results include it; it is not subtracted.
- The bridge is one more process to start before a local run; when it is not running, keys-check says so and prints the addresses that did answer.

The proper fix is on the host, and makes the bridge unnecessary. Either:

1. Mirrored networking: add to `C:\Users\HP\.wslconfig`

   ```
   [wsl2]
   networkingMode=mirrored
   ```

   then run `wsl --shutdown` from Windows and start WSL again. `http://127.0.0.1:11434` then reaches the host's Ollama directly.

2. Or let Ollama listen beyond loopback: set the Windows user variable `OLLAMA_HOST=0.0.0.0:11434`, restart the Ollama app, and add a Windows Defender Firewall inbound rule for TCP 11434 limited to the WSL virtual adapter's subnet (here `172.18.176.0/20`), for example `New-NetFirewallRule -DisplayName "Ollama from WSL" -Direction Inbound -Protocol TCP -LocalPort 11434 -RemoteAddress 172.18.176.0/20 -Action Allow`. Then set `OLLAMA_BASE_URL=http://172.18.176.1:11434` (the WSL default gateway, which `make keys-check` prints). Without the firewall limit the model is open to the local network.

## Overrides the build prompt?

No. Section 9 names `OLLAMA_BASE_URL` with mirrored networking as the default; the bridge serves that same URL without the host change.

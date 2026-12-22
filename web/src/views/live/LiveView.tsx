// Live: decisions streamed from a local gateway's GET /events. The token is
// read from the form on submit and kept only in the store's memory; the port
// may be remembered. Every connection state has its own screen. The commands
// it suggests come from commands.json, which an end-to-end test runs as
// written (packages/provgate/tests/test_e2e_live_commands.py).
import type { ReactNode } from "react";
import { Badge, Button, EmptyState, ErrorState, LabelChip } from "../../components/index.ts";
import type { AppStore } from "../../state/appStore.ts";
import { eventCountText, type ApprovalItem, type DecisionEvent, type LiveState } from "../../state/live.ts";
import { useStore } from "../../store.ts";
import COMMANDS from "./commands.json";
import "./live.css";

export function formatTime(ts: number): string {
  return new Date(ts < 1e12 ? ts * 1000 : ts).toISOString().slice(11, 19);
}

function Command({ text }: { text: string }) {
  return (
    <pre className="command">
      <code>{text}</code>
    </pre>
  );
}

function ConnectForm({ store, live }: { store: AppStore; live: LiveState }) {
  return (
    <div className="live-setup">
      <div className="live-setup__intro">
        <h1>Watch a local gateway</h1>
        <p>
          This page can show decisions from a Provenance Gate running on this machine. It connects to <code>127.0.0.1</code> only and sends your
          token in a request header, never in the address.
        </p>
      </div>
      <ol className="live-setup__steps">
        <li>
          <h2>Start a gateway</h2>
          <Command text={COMMANDS.serve} />
        </li>
        <li>
          <h2>Create an operator token</h2>
          <Command text={COMMANDS.addToken} />
        </li>
        <li>
          <h2>Connect</h2>
          <form
            className="live-form"
            aria-label="Gateway connection"
            onSubmit={(event) => {
              event.preventDefault();
              const token = new FormData(event.currentTarget).get("token");
              void store.connect(typeof token === "string" ? token : "");
            }}
          >
            <label className="field">
              <span className="field__label">Port</span>
              <input
                className="field__input field__input--port"
                name="port"
                inputMode="numeric"
                autoComplete="off"
                value={live.port}
                placeholder="8787"
                onChange={(event) => {
                  store.setPort(event.currentTarget.value.trim());
                }}
              />
            </label>
            <label className="field field--grow">
              <span className="field__label">Operator token</span>
              <input className="field__input" name="token" type="password" autoComplete="off" spellCheck={false} />
            </label>
            <Button type="submit" variant="primary">
              Connect
            </Button>
            <label className="check">
              <input
                type="checkbox"
                checked={live.rememberPort}
                onChange={(event) => {
                  store.setRememberPort(event.currentTarget.checked);
                }}
              />
              Remember the port on this device
            </label>
          </form>
          {live.detail === null ? null : (
            <p className="field__error" role="alert">
              {live.detail}
            </p>
          )}
          <p className="muted live-setup__note">The token stays in this tab's memory and is gone when you close it.</p>
        </li>
      </ol>
    </div>
  );
}

function StatusBar({ store, live }: { store: AppStore; live: LiveState }) {
  const hello = live.hello;
  return (
    <div className="live-status">
      <span className="live-status__dot" aria-hidden="true" />
      <p>
        <strong>Connected</strong> to 127.0.0.1:{live.port}
        {hello === null ? null : (
          <span className="muted">
            {" "}
            gateway {hello.gateway_version}, mode {hello.mode}
            {hello.servers === undefined || hello.servers.length === 0 ? "" : `, servers ${hello.servers.join(", ")}`}
          </span>
        )}
      </p>
      <span className="muted live-status__count">{eventCountText(live)}</span>
      <Button
        size="sm"
        onClick={() => {
          store.disconnect();
        }}
      >
        Disconnect
      </Button>
    </div>
  );
}

function Decision({ event }: { event: DecisionEvent }) {
  const args = Object.entries(event.arg_labels ?? {});
  return (
    <li className="decision">
      <span className="decision__time">{formatTime(event.ts)}</span>
      <span className="decision__call">
        <code>
          {event.server}.{event.tool}
        </code>
        {event.allowed ? <Badge tone="ok">allowed</Badge> : <Badge tone="danger">blocked</Badge>}
      </span>
      <span className="decision__rule">
        <code>{event.rule}</code>
        {event.code === undefined || event.code === null ? null : <span className="muted">{event.code}</span>}
      </span>
      <span className="decision__labels">
        {event.control_label === undefined ? null : (
          <span className="decision__label">
            <span className="muted">control</span> <LabelChip compact label={event.control_label} />
          </span>
        )}
        {args.map(([name, label]) => (
          <span key={name} className="decision__label">
            <span className="muted">{name}</span> <LabelChip compact label={label} />
          </span>
        ))}
      </span>
    </li>
  );
}

function Approval({ store, item }: { store: AppStore; item: ApprovalItem }) {
  const r = item.request;
  const args = Object.entries(r.arguments ?? {});
  const open = item.status === "pending" || item.status === "failed";
  return (
    <article className={open || item.status === "sending" ? "approval" : "approval approval--resolved"} aria-label={`Approval for ${r.server}.${r.tool}`}>
      <header className="approval__head">
        <h2>
          Approve <code>{r.server}.{r.tool}</code>?
        </h2>
        <Badge tone="warn">{r.rule}</Badge>
      </header>
      <p className="muted">
        The gateway is holding this exact call. Approving lets these arguments through once; it expires at {formatTime(r.expires_at)}
        {r.batched === undefined || r.batched === 0 ? "." : `, and covers ${r.batched} more like it.`}
      </p>
      {args.length === 0 ? null : (
        <dl className="approval__args">
          {args.map(([k, v]) => (
            <div key={k}>
              <dt>{k}</dt>
              <dd>{typeof v === "string" ? v : JSON.stringify(v)}</dd>
            </div>
          ))}
        </dl>
      )}
      {r.path === undefined || r.path.length === 0 ? null : (
        <ul className="approval__path" aria-label="Where the arguments came from">
          {r.path.map((p, i) => (
            <li key={`${p.source}-${i}`}>
              <LabelChip label={p.label} /> <span>{p.source}</span> <span className="muted">{p.reason}</span>
            </li>
          ))}
        </ul>
      )}
      <div className="approval__actions">
        {open ? (
          <>
            <Button
              variant="danger"
              onClick={() => {
                void store.resolveApproval(r.approval_id, "deny");
              }}
            >
              Deny
            </Button>
            <Button
              onClick={() => {
                void store.resolveApproval(r.approval_id, "approve");
              }}
            >
              Approve
            </Button>
            {item.status === "failed" ? (
              <span className="field__error" role="alert">
                The gateway did not accept the answer. Try again.
              </span>
            ) : null}
          </>
        ) : (
          <p role="status">{item.status === "sending" ? "Sending your answer" : `Resolved: ${item.status}`}</p>
        )}
      </div>
    </article>
  );
}

function Connected({ store, live }: { store: AppStore; live: LiveState }) {
  // Open requests lead; answered ones stay below them as a record of this session.
  const isOpen = (a: ApprovalItem) => a.status === "pending" || a.status === "sending" || a.status === "failed";
  const approvals = [...live.approvals.filter(isOpen), ...live.approvals.filter((a) => !isOpen(a))];
  return (
    <div className="live">
      <StatusBar store={store} live={live} />
      {approvals.length === 0 ? null : (
        <section className="approvals" aria-label="Approvals">
          {approvals.map((item) => (
            <Approval key={item.request.approval_id} store={store} item={item} />
          ))}
        </section>
      )}
      {live.decisions.length === 0 ? (
        <EmptyState title="Connected and waiting" body="No decisions yet. They appear here as soon as a client calls a tool through the gateway." />
      ) : (
        <section aria-label="Decisions">
          <h1 className="live__title">Decisions</h1>
          <ol className="decisions">
            {live.decisions.map((d) => (
              <Decision key={d.decision_id} event={d} />
            ))}
          </ol>
        </section>
      )}
    </div>
  );
}

function Problem({ store, title, body, retry }: { store: AppStore; title: string; body: ReactNode; retry: boolean }) {
  return (
    <ErrorState
      title={title}
      body={body}
      action={
        <div className="live__actions">
          {retry ? (
            <Button variant="primary" onClick={() => void store.retry()}>
              Try again
            </Button>
          ) : null}
          <Button
            onClick={() => {
              store.disconnect();
            }}
          >
            Change connection
          </Button>
        </div>
      }
    />
  );
}

export default function LiveView({ store }: { store: AppStore }) {
  const live = useStore(store, (s) => s.live);
  switch (live.phase) {
    case "unconfigured":
      return <ConnectForm store={store} live={live} />;
    case "connecting":
      return (
        <div className="busy live__connecting" aria-busy="true" role="status">
          <p className="state__title">Connecting to 127.0.0.1:{live.port}</p>
          <span className="live__progress" aria-hidden="true" />
          <p className="muted">Waiting for the gateway to answer.</p>
          <Button
            onClick={() => {
              store.disconnect();
            }}
          >
            Cancel
          </Button>
        </div>
      );
    case "connected":
      return <Connected store={store} live={live} />;
    case "unauthorized":
    case "wrong_scope":
      return (
        <Problem
          store={store}
          retry={false}
          title={live.phase === "unauthorized" ? "The gateway rejected the token (HTTP 401)" : "This is a client token (HTTP 403)"}
          body={
            <>
              This page needs an operator token. Revoke the old one with <code>{COMMANDS.removeToken}</code>, create a new one with{" "}
              <code>{COMMANDS.addToken}</code> and connect again.
            </>
          }
        />
      );
    case "unreachable":
      return (
        <Problem
          store={store}
          retry
          title={`No gateway answered on 127.0.0.1:${live.port}`}
          body={
            <>
              {live.detail ?? "The connection failed."} Check that <code>{COMMANDS.serve.replace("8787", live.port)}</code> is running and allows requests from
              this page.
            </>
          }
        />
      );
    case "version_mismatch":
      return (
        <Problem
          store={store}
          retry={false}
          title="This gateway speaks a different event format"
          body={`It sends event schema version ${String(live.foreignVersion)}; this page reads version 1. Gateway version ${live.hello?.gateway_version ?? "unknown"}. Use a matching release of the web page or the gateway.`}
        />
      );
  }
}

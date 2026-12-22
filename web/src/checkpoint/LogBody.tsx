// The log's records: a sample of the gate's audit chain, hashed again in the
// browser. The reader can alter one record and see the exact line where the
// check breaks. The count on the button is the number of records hashed.
import { Fragment, useState } from "react";
import { Bar, OriginMenu, ProgressButton, SearchExpand, SkeletonHandoff, type ProgressState } from "../controls/index.ts";
import { TAMPER_INDEX, tamper } from "../data/audit.ts";
import type { AuditRecordJson, AuditSampleFile } from "../data/types.ts";
import type { AppStore, LogCheck } from "../state/appStore.ts";
import { useStore } from "../store.ts";
import { Missing } from "./Missing.tsx";
import { plural } from "./model/words.ts";

const ROWS = 8;

const text = (v: unknown) => (typeof v === "string" ? v : "");

/** What a record says, in words: the outcome and what it was about. */
export function recordWords(record: AuditRecordJson): { word: string; stopped: boolean; about: string; literal: string } {
  const { body, kind } = record;
  const altered = body.tampered === true ? " (altered)" : "";
  switch (kind) {
    case "decision": {
      const allowed = body.allowed === true;
      return { word: allowed ? "allowed" : "stopped", stopped: !allowed, about: `${text(body.tool)}${altered}`, literal: text(body.rule) };
    }
    case "outcome":
      // Written when the gate stopped after it had passed the call on and before the tool answered.
      return { word: "unclear", stopped: false, about: `whether ${text(body.tool) || "a call"} was carried out${altered}`, literal: text(body.code) };
    case "approval":
      return { word: body.status === "denied" ? "refused" : text(body.status) || "asked", stopped: body.status === "denied", about: "a person answered", literal: text(body.approval_id) };
    case "pin":
      return { word: "checked", stopped: false, about: "tool descriptions of a server", literal: text(body.server) };
    case "context_reset":
      return { word: "cleared", stopped: false, about: "what the agent had read", literal: text(body.context) };
    case "config_load":
      return { word: "started", stopped: false, about: "the gate read its settings", literal: "" };
    case "declassify":
      return { word: "released", stopped: false, about: "one value, for one receiver", literal: text(body.tool) };
    case "checkpoint":
      return { word: "sealed", stopped: false, about: "everything up to here", literal: "" };
  }
}

export function progress(check: LogCheck): ProgressState {
  switch (check.phase) {
    case "good":
      return { phase: "good", result: `All ${check.total.toLocaleString("en")} match` };
    case "bad":
      return { phase: "bad", result: `Breaks at record ${check.brokenSeq.toLocaleString("en")}` };
    default:
      return check;
  }
}

/** The records in view: matches of a search, or a window that shows the break when there is one. */
export function visibleRecords(records: readonly AuditRecordJson[], query: string, around: number, all: boolean): AuditRecordJson[] {
  const q = query.trim().toLowerCase();
  if (q !== "") {
    return records.filter((r) => {
      const w = recordWords(r);
      return `${r.seq} ${w.word} ${w.about} ${w.literal} ${r.kind}`.toLowerCase().includes(q);
    });
  }
  if (all) return [...records];
  const start = Math.max(0, Math.min(records.length - ROWS, around - 3));
  return records.slice(start, start + ROWS);
}

/** The line where the check breaks comes into view when it is found. */
function bringIntoView(row: HTMLElement | null): void {
  if (row !== null && "scrollIntoView" in row) row.scrollIntoView({ block: "nearest" });
}

/** The names the code uses for a record, for a reader who wants them. */
export function RecordCard({ record, literal }: { record: AuditRecordJson; literal: string }) {
  const facts = [
    ["Kind in the code", record.kind],
    [record.kind === "decision" ? "Rule id" : "Name in the code", literal],
    ["Fingerprint", record.hash],
  ].filter(([, value]) => value !== "");
  return (
    <>
      <h3>{`Record ${record.seq}`}</h3>
      <dl className="gate-facts">
        {facts.map(([name, value]) => (
          <Fragment key={name}>
            <dt>{name}</dt>
            <dd>
              <code>{value}</code>
            </dd>
          </Fragment>
        ))}
      </dl>
    </>
  );
}

function Records({ file, tampered, check, query, all }: { file: AuditSampleFile; tampered: boolean; check: LogCheck; query: string; all: boolean }) {
  const records = tampered ? tamper(file.records, TAMPER_INDEX) : file.records;
  const broken = check.phase === "bad" ? check.brokenSeq : Infinity;
  const rows = visibleRecords(records, query, TAMPER_INDEX, all);
  if (rows.length === 0) {
    return (
      <p className="cp-log__none" role="status">
        No record matches. Try a tool name such as <code>send_email</code>.
      </p>
    );
  }
  return (
    <ol className="cp-log">
      {rows.map((r) => {
        const w = recordWords(r);
        const bad = r.seq >= broken;
        return (
          <li key={r.seq} ref={r.seq === broken ? bringIntoView : undefined} className="cp-log__row" data-broken={bad ? "" : undefined}>
            <span>{r.seq}</span>
            <span data-stopped={w.stopped ? "" : undefined}>{w.word}</span>
            <span className="cp-log__about">
              <OriginMenu label={`Record ${r.seq}`} triggerClass="cp-link" trigger={w.about}>
                {() => <RecordCard record={r} literal={w.literal} />}
              </OriginMenu>
            </span>
            <code className="cp-log__hash">{bad ? (r.seq === broken ? "does not match" : "follows a break") : r.hash.slice(0, 16)}</code>
          </li>
        );
      })}
    </ol>
  );
}

function LogSkeleton() {
  return (
    <div className="cp-log">
      {Array.from({ length: ROWS }, (_, i) => (
        <div className="cp-log__row" key={i}>
          <Bar width={24} />
          <Bar width={64} />
          <Bar width={`${40 + ((i * 17) % 40)}%`} />
          <Bar width={150} />
        </div>
      ))}
    </div>
  );
}

export default function LogBody({ store, search = false }: { store: AppStore; search?: boolean }) {
  const resource = useStore(store, (s) => s.data.audit);
  const { tampered } = useStore(store, (s) => s.audit);
  const check = useStore(store, (s) => s.logCheck);
  const [query, setQuery] = useState("");
  const [all, setAll] = useState(false);
  const file = resource.data;
  const total = file?.records.length ?? 0;
  const loading = resource.status === "idle" || resource.status === "loading";
  return (
    <>
      {file === null && !loading ? (
        <Missing what="The sample log" resource={resource} command="make bench-regen" onRetry={() => void store.reload("audit")} />
      ) : (
        <>
          <div className="cp-logbar">
            <ProgressButton label={loading ? "Check the records" : `Check ${plural(total, "record")}`} state={progress(check)} magnetic onStart={() => void store.checkLog()} />
            <button
              type="button"
              className="pgx-button"
              aria-pressed={tampered}
              disabled={loading}
              onClick={() => {
                store.setTampered(!tampered);
              }}
            >
              {tampered ? `Put record ${TAMPER_INDEX} back` : `Alter record ${TAMPER_INDEX}`}
            </button>
            <SearchExpand label="Search the log" placeholder="Tool, decision or number" value={query} onChange={setQuery} asked={search} />
          </div>
          <div className="cp-log-frame">
            <SkeletonHandoff loading={loading} skeleton={<LogSkeleton />} label="Loading the log">
              {file === null ? null : <Records file={file} tampered={tampered} check={check} query={query} all={all} />}
            </SkeletonHandoff>
          </div>
          {file !== null && query === "" ? (
            <button
              type="button"
              className="cp-link"
              aria-expanded={all}
              onClick={() => {
                setAll(!all);
              }}
            >
              {all ? `Show ${ROWS} records` : `Show all ${total} records`}
            </button>
          ) : null}
        </>
      )}
    </>
  );
}

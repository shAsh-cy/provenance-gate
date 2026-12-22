// Audit: a sample of the gate's log, whose records are chained by hashes. The
// browser works every hash out again; the reader can alter one record in
// memory and see the exact line where the check breaks. The count on the
// button is the number of records done. Nothing leaves the page.
import { useState } from "react";
import { RecordCard, progress, recordWords, visibleRecords } from "../../checkpoint/LogBody.tsx";
import { Sign } from "../../checkpoint/marks.tsx";
import { plural } from "../../checkpoint/model/words.ts";
import { Button, EmptyState } from "../../components/index.ts";
import { Bar, OriginMenu, ProgressButton, SearchExpand } from "../../controls/index.ts";
import { TAMPER_INDEX, tamper, type RecordCheck } from "../../data/audit.ts";
import type { AuditRecordJson, AuditSampleFile } from "../../data/types.ts";
import type { AppStore, LogCheck } from "../../state/appStore.ts";
import { useStore } from "../../store.ts";
import { DataGate } from "../common.tsx";
import "./audit.css";

const short = (hash: string) => `${hash.slice(0, 10)}…`;

function changedFields(before: AuditRecordJson, after: AuditRecordJson): string {
  const keys = new Set([...Object.keys(before.body), ...Object.keys(after.body)]);
  return [...keys]
    .filter((k) => JSON.stringify(before.body[k]) !== JSON.stringify(after.body[k]))
    .map((k) => `${k}: ${JSON.stringify(before.body[k] ?? null)} to ${JSON.stringify(after.body[k])}`)
    .join(", ");
}

/** What the check found, in one sentence. Before a check it says that nothing was checked. */
function Result({ check, total }: { check: LogCheck; total: number }) {
  switch (check.phase) {
    case "idle":
      return <>Not checked yet. Your browser works out the hash of every record again and compares it with the stored one.</>;
    case "running":
      return <>Checking {plural(check.total, "record")}.</>;
    case "good":
      return <>Every hash matches its record and links to the record before it, back to the start of the log.</>;
    case "bad": {
      const later = total - check.brokenSeq - 1;
      return (
        <>
          The stored hash of record {check.brokenSeq} does not match what the record says.{" "}
          {later <= 0 ? "It is the last record." : `The ${plural(later, "record")} after it ${later === 1 ? "hangs" : "hang"} on a record that cannot be trusted.`}
        </>
      );
    }
  }
}

const STATUS = {
  verified: { sign: "good", text: "matches" },
  hash_mismatch: { sign: "bad", text: "does not match" },
  unchained: { sign: "open", text: "follows a break" },
} as const;

/** The reason beside a line that failed. */
function noteFor(record: AuditRecordJson, check: RecordCheck): string | null {
  return check.status === "hash_mismatch" ? `Stored ${short(record.hash)}, worked out ${short(check.computed)}` : null;
}

function Row({ record, check }: { record: AuditRecordJson; check: RecordCheck | undefined }) {
  const words = recordWords(record);
  const status = check === undefined ? null : STATUS[check.status];
  const note = check === undefined ? null : noteFor(record, check);
  return (
    <li className="chain__row" data-status={check?.status}>
      <span className="chain__seq">{record.seq}</span>
      <span className="chain__word">{words.word}</span>
      <OriginMenu label={`Record ${String(record.seq)}`} triggerClass="link chain__about" trigger={words.about}>
        {() => <RecordCard record={record} literal={words.literal} />}
      </OriginMenu>
      <code className="chain__hash">{short(record.hash)}</code>
      <span className="chain__status">
        {status === null ? (
          "not checked"
        ) : (
          <>
            <Sign kind={status.sign} /> {status.text}
          </>
        )}
      </span>
      {note === null ? null : <span className="chain__note">{note}</span>}
    </li>
  );
}

/** What the button shows: its count while it works. What it found stands below it, as words. */
const working = (check: LogCheck): ReturnType<typeof progress> => (check.phase === "running" ? progress(check) : { phase: "idle" });

/** The result in a few words with its sign. It is no button and does not look like one. */
function Found({ check }: { check: LogCheck }) {
  const state = progress(check);
  return (
    <p className="audit__found" role="status" data-phase={state.phase}>
      {state.phase === "good" || state.phase === "bad" ? (
        <>
          <Sign kind={state.phase} /> {state.result}
        </>
      ) : null}
    </p>
  );
}

function Audit({ store, file }: { store: AppStore; file: AuditSampleFile }) {
  const audit = useStore(store, (s) => s.audit);
  const check = useStore(store, (s) => s.logCheck);
  const [query, setQuery] = useState("");
  const records = audit.tampered ? tamper(file.records, TAMPER_INDEX) : file.records;
  const canTamper = file.records.length > TAMPER_INDEX;
  const original = file.records[TAMPER_INDEX];
  const changed = records[TAMPER_INDEX];
  if (file.records.length === 0) return <EmptyState title="The log sample has no records" body="The file loaded, but its list is empty." />;
  // The lines say what the check found only once the reader has run it.
  const done = check.phase === "good" || check.phase === "bad";
  const status = new Map(done ? (audit.checks ?? []).map((c) => [c.seq, c]) : []);
  const shown = visibleRecords(records, query, 0, true);
  return (
    <div className="audit">
      <h1>Change one record and the log gives you away</h1>
      <p className="lead">
        The gate writes one record for each decision. Each carries a hash of the one before it: a short fingerprint that changes when any letter of that
        record changes. This is a sample that comes with the project. Nothing you do here leaves the page.
      </p>
      <div className="audit__controls">
        <ProgressButton label={`Check ${plural(records.length, "record")}${done ? " again" : ""}`} state={working(check)} onStart={() => void store.checkLog()} />
        <Button
          disabled={!canTamper}
          aria-pressed={audit.tampered}
          onClick={() => {
            store.setTampered(!audit.tampered);
          }}
        >
          {audit.tampered ? `Put record ${String(TAMPER_INDEX)} back` : `Alter record ${String(TAMPER_INDEX)}`}
        </Button>
        <SearchExpand label="Search the log" placeholder="Tool, decision or number" value={query} onChange={setQuery} />
      </div>
      <div className="audit__said">
        <Found check={check} />
        <p>
          <Result check={check} total={records.length} />
        </p>
        <p className="muted" aria-live="polite">
          {audit.tampered && original !== undefined && changed !== undefined
            ? `Record ${String(TAMPER_INDEX)} is altered on this page (${changedFields(original, changed)}). Its stored hash was left as it was.`
            : canTamper
              ? "The records are as the file holds them."
              : `This sample is too short to have a record ${String(TAMPER_INDEX)} to alter.`}
        </p>
      </div>
      {shown.length === 0 ? (
        <p role="status">
          No record matches. Try a tool name such as <code>send_email</code>.
        </p>
      ) : (
        <ol className="chain" aria-label="Records of the log">
          {shown.map((record) => (
            <Row key={record.seq} record={record} check={status.get(record.seq)} />
          ))}
        </ol>
      )}
      <details className="more">
        <summary>How the hashes are worked out</summary>
        <p>
          For each record: <code>hash = SHA-256(canonical_json(record without hash) || prev_hash)</code>. Canonical JSON sorts the names of the fields, uses{" "}
          <code>,</code> and <code>:</code> without spaces, and keeps every letter as UTF-8. Each <code>prev_hash</code> must equal the hash worked out for
          the record before it. Record 0 links to the start of the log, <code>{short(file.anchor)}</code>.
        </p>
      </details>
    </div>
  );
}

/** Stands in for the page at the same heights. */
function AuditSkeleton() {
  return (
    <div className="audit">
      <Bar width="60%" height={39} />
      <Bar width="80%" height={48} />
      <Bar width={420} height={44} />
      <div className="audit__said" />
      <div className="chain">
        {Array.from({ length: 10 }, (_, i) => (
          <div className="chain__row" key={i}>
            <Bar width={24} />
            <Bar width={64} />
            <Bar width={`${String(40 + ((i * 17) % 40))}%`} />
          </div>
        ))}
      </div>
    </div>
  );
}

export default function AuditView({ store }: { store: AppStore }) {
  const resource = useStore(store, (s) => s.data.audit);
  return (
    <DataGate
      resource={resource}
      name="Log sample"
      file="/data/audit-sample.json"
      hint={<>Run <code>make bench-regen</code> in the repository to make it.</>}
      onRetry={() => void store.reload("audit")}
      skeleton={<AuditSkeleton />}
    >
      {(file) => <Audit store={store} file={file} />}
    </DataGate>
  );
}

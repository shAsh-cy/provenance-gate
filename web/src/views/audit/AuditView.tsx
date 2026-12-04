// Audit: verifies a sample of the gateway's hash-chained audit log in the
// browser with WebCrypto, and lets the reader tamper with one record in memory
// to see exactly where verification breaks.
import { Badge, Button, EmptyState, Panel, Skeleton } from "../../components/index.ts";
import { IconAlert, IconCheck } from "../../components/icons.tsx";
import { TAMPER_INDEX, tamper, type RecordCheck } from "../../data/audit.ts";
import type { AuditRecordJson, AuditSampleFile } from "../../data/types.ts";
import type { AppStore } from "../../state/appStore.ts";
import { useStore } from "../../store.ts";
import { DataGate } from "../common.tsx";
import "./audit.css";

function short(hash: string): string {
  return `${hash.slice(0, 10)}…`;
}

function changedFields(before: AuditRecordJson, after: AuditRecordJson): string {
  const keys = new Set([...Object.keys(before.body), ...Object.keys(after.body)]);
  return [...keys]
    .filter((k) => JSON.stringify(before.body[k]) !== JSON.stringify(after.body[k]))
    .map((k) => `${k}: ${JSON.stringify(before.body[k] ?? null)} to ${JSON.stringify(after.body[k])}`)
    .join(", ");
}

function Summary({ checks, file }: { checks: RecordCheck[] | null; file: AuditSampleFile }) {
  if (checks === null) {
    return (
      <div className="audit-summary" aria-busy="true" role="status">
        <p className="audit-summary__title">Verifying {file.records.length} records</p>
      </div>
    );
  }
  const broken = checks.findIndex((c) => c.status !== "verified");
  if (broken === -1) {
    return (
      <div className="audit-summary audit-summary--ok" role="status">
        <IconCheck className="icon audit-summary__icon" />
        <div>
          <p className="audit-summary__title">All {checks.length} records verified</p>
          <p>Every hash matches its record and links to the record before it, back to the anchor {short(file.anchor)}.</p>
        </div>
      </div>
    );
  }
  const later = checks.length - broken - 1;
  return (
    <div className="audit-summary audit-summary--broken" role="status">
      <IconAlert className="icon audit-summary__icon" />
      <div>
        <p className="audit-summary__title">Verification breaks at record {checks[broken]?.seq}</p>
        <p>
          Its stored hash no longer matches its contents. {later === 0 ? "It is the last record." : `The ${later} records after it are no longer chained to a verified record.`}
        </p>
      </div>
    </div>
  );
}

const STATUS = {
  verified: { tone: "ok", text: "verified" },
  hash_mismatch: { tone: "danger", text: "hash mismatch" },
  unchained: { tone: "warn", text: "not chained" },
} as const;

function Row({ record, check, previous }: { record: AuditRecordJson; check: RecordCheck | undefined; previous: RecordCheck | undefined }) {
  const status = check === undefined ? null : STATUS[check.status];
  const note =
    check?.status === "hash_mismatch"
      ? `Stored ${short(record.hash)}, recomputed ${short(check.computed)}`
      : check?.status === "unchained" && previous?.status === "hash_mismatch"
        ? `prev_hash still points to the original record ${previous.seq}`
        : check?.status === "unchained"
          ? "follows a record that failed"
          : null;
  return (
    <li className={`chain__row${check === undefined ? "" : ` chain__row--${check.status}`}`}>
      <span className="chain__seq">{record.seq}</span>
      <span className="chain__kind">{record.kind.replaceAll("_", " ")}</span>
      <code className="chain__hash">{short(record.hash)}</code>
      <span className="chain__status">{status === null ? <Badge>checking</Badge> : <Badge tone={status.tone}>{status.text}</Badge>}</span>
      {note === null ? null : <span className="chain__note">{note}</span>}
    </li>
  );
}

function Audit({ store, file }: { store: AppStore; file: AuditSampleFile }) {
  const audit = useStore(store, (s) => s.audit);
  const records = audit.tampered ? tamper(file.records, TAMPER_INDEX) : file.records;
  const canTamper = file.records.length > TAMPER_INDEX;
  const original = file.records[TAMPER_INDEX];
  const changed = records[TAMPER_INDEX];
  if (file.records.length === 0) return <EmptyState title="The audit sample has no records" body="audit-sample.json loaded but is empty." />;
  return (
    <div className="audit">
      <div className="audit__head">
        <div>
          <h1>Audit log verification</h1>
          <p className="audit__sub">
            Your browser recomputes every hash in this sample of the gateway's audit log with WebCrypto. Nothing leaves the page.
          </p>
        </div>
        <div className="audit__controls">
          <Button
            variant="primary"
            disabled={!canTamper || audit.tampered}
            onClick={() => {
              store.setTampered(true);
            }}
          >
            Tamper with record {TAMPER_INDEX}
          </Button>
          <Button
            disabled={!audit.tampered}
            onClick={() => {
              store.setTampered(false);
            }}
          >
            Reset
          </Button>
        </div>
      </div>
      <Summary checks={audit.checks} file={file} />
      <p className="audit__change" aria-live="polite">
        {audit.tampered && original !== undefined && changed !== undefined
          ? `Record ${TAMPER_INDEX} was changed in memory (${changedFields(original, changed)}). Its stored hash was left as it was.`
          : canTamper
            ? "The records below are exactly as the file holds them."
            : `This sample has fewer than ${TAMPER_INDEX + 1} records, so there is no record ${TAMPER_INDEX} to tamper with.`}
      </p>
      <ol className="chain" aria-label="Audit records">
        {records.map((record, i) => (
          <Row key={record.seq} record={record} check={audit.checks?.[i]} previous={audit.checks?.[i - 1]} />
        ))}
      </ol>
      <Panel title="How the chain is checked" collapsible defaultOpen={false}>
        <p>
          For each record: <code>hash = SHA-256(canonical_json(record without hash) || prev_hash)</code>. Canonical JSON sorts object keys, uses{" "}
          <code>,</code> and <code>:</code> with no whitespace, and keeps non-ASCII characters as UTF-8. Each <code>prev_hash</code> must equal the
          recomputed hash of the record before it; record 0 links to the anchor <code>{short(file.anchor)}</code>.
        </p>
      </Panel>
    </div>
  );
}

export default function AuditView({ store }: { store: AppStore }) {
  const resource = useStore(store, (s) => s.data.audit);
  return (
    <DataGate
      resource={resource}
      name="Audit sample"
      file="/data/audit-sample.json"
      hint={<>Run <code>make bench-regen</code> to export a sample from the gateway's audit log.</>}
      onRetry={() => void store.reload("audit")}
      skeleton={<Skeleton lines={10} height={22} />}
    >
      {(file) => <Audit store={store} file={file} />}
    </DataGate>
  );
}

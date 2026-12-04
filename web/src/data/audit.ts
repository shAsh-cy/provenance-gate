// Audit chain verification in the browser. Each record's hash is
// SHA-256(canonical_json(record without hash) || prev_hash), and its prev_hash
// must equal the recomputed hash of the record before it (the anchor for
// record 0). Once a record fails, every later record is reported as no
// longer chained to a verified record.
import type { AuditRecordJson } from "./types.ts";
import { canonicalJson, sha256Hex, webCryptoDigest, type Digest } from "./canonical.ts";

export type CheckStatus = "verified" | "hash_mismatch" | "unchained";

export interface RecordCheck {
  seq: number;
  status: CheckStatus;
  computed: string;
}

export async function recordHash(record: AuditRecordJson, digest: Digest = webCryptoDigest): Promise<string> {
  const unsealed: Partial<AuditRecordJson> = { ...record };
  delete unsealed.hash;
  return sha256Hex(canonicalJson(unsealed) + record.prev_hash, digest);
}

export async function verifyChain(anchor: string, records: readonly AuditRecordJson[], digest: Digest = webCryptoDigest): Promise<RecordCheck[]> {
  const checks: RecordCheck[] = [];
  let expectedPrev = anchor;
  let chainIntact = true;
  for (const record of records) {
    const computed = await recordHash(record, digest);
    const linked: boolean = chainIntact && record.prev_hash === expectedPrev;
    const status: CheckStatus = computed !== record.hash ? "hash_mismatch" : linked ? "verified" : "unchained";
    checks.push({ seq: record.seq, status, computed });
    chainIntact = status === "verified";
    expectedPrev = computed;
  }
  return checks;
}

/** The record index the Audit view tampers with. */
export const TAMPER_INDEX = 12;

/** A copy of `records` with one record's body changed and its stored hash kept. */
export function tamper(records: readonly AuditRecordJson[], index: number): AuditRecordJson[] {
  return records.map((record, i) => {
    if (i !== index) return record;
    const body = record.body;
    const changed = body.status === "denied" ? { ...body, status: "approved" } : { ...body, tampered: true };
    return { ...record, body: changed };
  });
}

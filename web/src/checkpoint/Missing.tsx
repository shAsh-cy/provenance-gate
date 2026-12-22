// What a section says when its data file is not there or could not be read:
// what is missing, why, and the exact command or button that helps.
import type { Resource } from "../data/load.ts";

export interface MissingProps {
  /** Starts the sentence, for example "The sample log". */
  what: string;
  resource: Resource<unknown>;
  command: string;
  onRetry: () => void;
}

export function Missing({ what, resource, command, onRetry }: MissingProps) {
  const absent = resource.status === "missing";
  return (
    <div className="cp-missing" role={absent ? "status" : "alert"}>
      <p>
        {what} {absent ? "has not been generated yet." : `could not be read. ${resource.error ?? ""}`}
      </p>
      {absent ? (
        <p>
          Run <code>{command}</code> in the repository, then load this page again.
        </p>
      ) : null}
      <button type="button" className="pgx-button" onClick={onRetry}>
        Try again
      </button>
    </div>
  );
}

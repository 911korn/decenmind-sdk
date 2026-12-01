// Every failure of the SDK is one DecenMindError with a stable `code`. Codes the API answers with are passed through
// as they are (README "Errors"); the SDK adds its own, all beginning with E_ as well.

/** Codes the SDK itself raises (the API's are passed through unchanged). */
export const SDK_CODES = {
  /** The call's deadline passed (or its signal aborted) before it finished. The job, if one was submitted, goes on. */
  DEADLINE: "E_DEADLINE",
  /** The API could not be reached, or its answer was cut, after every retry the deadline allowed. */
  NETWORK: "E_NETWORK",
  /** The API's answer was not what its API says (not JSON, a missing field, a receipt for another job). */
  PROTOCOL: "E_PROTOCOL",
  /** The output's bytes do not hash to what the job's receipt names: never returned. */
  BAD_OUTPUT: "E_BADOUTPUT",
  /** The job's receipt says its audit failed: the output was wrong, and it is never returned. */
  AUDIT_FAILED: "E_AUDITFAILED",
  /** The job has not settled yet (result() on a job still running). */
  NOT_SETTLED: "E_NOTSETTLED",
  /** A check the SDK makes before anything is sent (an unlisted model, wrong units, an input too large). */
  INVALID: "E_INVALID",
} as const;

export class DecenMindError extends Error {
  /** A stable code: the API's (E_RATE, E_MODEL, E_DECLINED, E_EXPIRED, E_WITHDRAWN, ...) or one of SDK_CODES. */
  readonly code: string;
  /** The HTTP status of the API's answer, or null when there was none. */
  readonly status: number | null;
  /** True when the same call may succeed if tried again later (the SDK already retried within the deadline). */
  readonly retryable: boolean;
  /** The job the failure is about, when there is one. */
  readonly job: string | undefined;

  constructor(code: string, message: string, o: { status?: number | null; retryable?: boolean; job?: string; cause?: unknown } = {}) {
    super(`${code}: ${message}`, o.cause === undefined ? undefined : { cause: o.cause });
    this.name = "DecenMindError";
    this.code = code;
    this.status = o.status ?? null;
    this.retryable = o.retryable ?? false;
    this.job = o.job;
  }
}

/** An API answer status the SDK retries: too many requests, or the API busy for a moment. */
export function retryableStatus(status: number): boolean {
  return status === 429 || status === 503 || status === 502 || status === 504 || status === 500;
}

/** The code at the head of a job's `error` text ("E_DECLINED: ..." -> "E_DECLINED"), else E_FAILED. */
export function codeOf(error: string | undefined): string {
  const m = /^(E_[A-Z0-9_]+)\b/.exec(error ?? "");
  return m ? m[1]! : "E_FAILED";
}

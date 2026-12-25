// Post-conditions for a GUI step. Pure: the observation and the file check come in as parameters.
// Non-vision evidence decides ok. A vision hint is accepted for the caller's logs and never counts.

export type Expect = {
  windowTitleIncludes?: string;
  url?: string;
  fileExists?: string;
  textIncludes?: string;
};

export type Observation = {
  title: string;
  url?: string;
  treeText: string;
};

export type FileCheck = { exists(path: string): boolean };

/** A yes or no from a local vision model. Recorded only, it cannot satisfy a post-condition. */
export type VisionHint = { vision: boolean };

export type Verdict = { ok: boolean; missing: string[] };

/** Checks every field of `e` against the observation and the file system. All must hold. */
export function verify(e: Expect, obs: Observation, fs: FileCheck, _hint?: VisionHint): Verdict {
  const checks: Array<{ name: string; met: boolean }> = [];
  if (e.windowTitleIncludes !== undefined) {
    checks.push({ name: "windowTitleIncludes", met: obs.title.includes(e.windowTitleIncludes) });
  }
  if (e.url !== undefined) {
    checks.push({ name: "url", met: obs.url === e.url });
  }
  if (e.fileExists !== undefined) {
    checks.push({ name: "fileExists", met: fs.exists(e.fileExists) });
  }
  if (e.textIncludes !== undefined) {
    checks.push({ name: "textIncludes", met: obs.treeText.includes(e.textIncludes) });
  }

  if (checks.length === 0) return { ok: false, missing: ["no expectation given"] };
  const missing = checks.filter((c) => !c.met).map((c) => c.name);
  return { ok: missing.length === 0, missing };
}

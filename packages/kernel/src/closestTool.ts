// A model sometimes calls a tool by a name from another program, or misspells one. This finds the real tool it most
// likely meant, among the ones it may use here. The answer is only ever a name to show it: nothing is run on a guess.

/** Names other programs use, with the Faraday tools that do that job, best first. */
const KNOWN_AS: Array<[string[], string[]]> = [
  [["bash", "shell", "sh", "terminal", "exec", "execute command", "run shell command", "run terminal cmd", "run shell"], ["run_command"]],
  [["ls", "list dir", "list directory"], ["fs_list"]],
  [["cat", "open file", "view file"], ["fs_read"]],
  [["grep", "find in fs"], ["fs_search"]],
  [["create fs", "save fs"], ["fs_write"]],
  [["edit fs", "replace in fs", "str replace", "str replace editor", "apply patch"], ["fs_edit_lines", "fs_patch"]],
  [["google", "google search", "internet search", "search internet", "search"], ["web_search"]],
  [["fetch", "fetch url", "open url", "browse", "read url"], ["web_fetch"]],
  [["remember", "save memory", "memory write", "memory save"], ["memory_add"]],
  [["ask user", "ask human", "ask question"], ["ask_owner"]],
  [["send mail", "send email", "draft email", "email draft"], ["mail_draft"]],
  [["todo write", "write todos"], ["update_plan"]],
];

/** "readFile", "read-file" and "read_files" all become ["read", "fs"]. */
function words(name: string): string[] {
  return name
    .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
    .toLowerCase()
    .split(/[^a-z0-9]+/)
    .filter(Boolean)
    .map((word) => (word === "file" || word === "files" ? "fs" : word));
}

const sameWords = (a: string, b: string): boolean => words(a).sort().join(" ") === words(b).sort().join(" ");

/** Letters to add, drop or change, with two neighbors swapped counting as one. */
function distance(a: string, b: string): number {
  const rows = [Array.from({ length: b.length + 1 }, (_, j) => j)];
  for (let i = 1; i <= a.length; i++) {
    const row = [i];
    for (let j = 1; j <= b.length; j++) {
      const changed = rows[i - 1][j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1);
      let best = Math.min(changed, rows[i - 1][j] + 1, row[j - 1] + 1);
      if (i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1]) best = Math.min(best, rows[i - 2][j - 2] + 1);
      row.push(best);
    }
    rows.push(row);
  }
  return rows[a.length][b.length];
}

/** The tool among `usable` that `asked` most likely meant, or null when that is not clear. */
export function closestTool(asked: string, usable: string[]): string | null {
  if (words(asked).length === 0) return null;
  const reordered = usable.filter((name) => sameWords(name, asked));
  if (reordered.length === 1) return reordered[0];
  const known = KNOWN_AS.find(([names]) => names.some((name) => sameWords(name, asked)));
  // A name whose meaning is known gets that tool or none: a lookalike would do a different job.
  if (known) return known[1].find((name) => usable.includes(name)) ?? null;
  const typed = words(asked).join("");
  const near = usable
    .map((name) => ({ name, off: distance(typed, words(name).join("")) }))
    .filter((entry) => entry.off <= (typed.length >= 6 ? 2 : typed.length >= 4 ? 1 : 0))
    .sort((a, b) => a.off - b.off);
  return near.length > 0 && near[0].off !== near[1]?.off ? near[0].name : null;
}

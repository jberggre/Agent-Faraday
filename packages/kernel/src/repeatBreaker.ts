export type RepeatCall = { name: string; args: string; result: string };
export type RepeatVerdict =
  | { action: "continue" }
  | { action: "switch_tool"; count: number; changed: boolean; message: string };

export function createRepeatBreaker(options?: { limit?: number }): {
  observe(call: RepeatCall): RepeatVerdict;
  reset(): void;
} {
  const limit = options?.limit ?? 3;
  let lastKey: string | null = null;
  let count = 0;
  let lastResult: string | null = null;

  function observe(call: RepeatCall): RepeatVerdict {
    const key = call.name + "\x00" + call.args;
    if (key === lastKey) {
      count++;
    } else {
      count = 1;
    }
    const previousResult = lastResult;
    lastKey = key;
    lastResult = call.result;

    if (count >= limit) {
      const changed = count > 1 && previousResult !== null && call.result !== previousResult;
      let message =
        `Tool "${call.name}" was called ${count} times in a row with the same arguments. ` +
        "Use a different tool or different arguments; do not repeat this call." +
        " You already have that answer. Do the next step now: if the job needs a new or changed file, write it with fs_write; if not, answer in words. The run stops if you keep repeating it.";
      if (changed) {
        message += " The result changed since the last try.";
      }
      return { action: "switch_tool", count, changed, message };
    }
    return { action: "continue" };
  }

  function reset(): void {
    lastKey = null;
    count = 0;
    lastResult = null;
  }

  return { observe, reset };
}
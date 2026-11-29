/**
 * Put a finished turn's files back. Asks before anything is written and asks again before
 * overwriting a file that changed after the turn. Returns {message, reverted}; never throws.
 */
export async function revertTurnFlow({ api, runId, confirm, describe = String }) {
  const path = `/workbench/runs/${encodeURIComponent(runId)}/rollback`;
  try {
    const preview = await api.get(path);
    if (!preview.can_revert) return { message: "There is nothing left to revert for that turn.", reverted: false };
    const files = Array.isArray(preview.files) ? preview.files : [];
    if (!confirm?.(`Put these ${files.length} file(s) back as they were before this turn?\n\n${files.join("\n")}`)) {
      return { message: "", reverted: false };
    }
    let result = await api.post(path, {});
    if (Array.isArray(result.refused) && result.refused.length) {
      const list = result.refused.map((item) => `${item.path} (${item.reason})`).join("\n");
      if (confirm?.(`These files changed after the turn, so they were left alone:\n\n${list}\n\nOverwrite them with the earlier version too?`)) {
        result = await api.post(path, { force: true });
      }
    }
    const restored = Array.isArray(result.restored) ? result.restored : [];
    const refused = Array.isArray(result.refused) ? result.refused : [];
    const message = restored.length
      ? `Reverted ${restored.length} file${restored.length === 1 ? "" : "s"}.${refused.length ? ` ${refused.length} left as you changed them.` : ""}`
      : "Nothing was reverted.";
    return { message, reverted: restored.length > 0 && refused.length === 0 };
  } catch (error) {
    return { message: `Could not revert: ${describe(error)}`, reverted: false };
  }
}

// "Open Faraday" in the Linux apps menu. It is added only when the owner says yes, and `faraday menu remove` takes it
// away. It runs `faraday app`, which starts Faraday if need be and opens a browser that is already let in.
import { existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";

const MARK = "X-Faraday-Entry=launcher";

const entryPath = (env) => join(env.XDG_DATA_HOME || join(env.HOME || ".", ".local", "share"), "applications", "faraday-open.desktop");
const ours = (file) => readFileSync(file, "utf8").split("\n").includes(MARK);
const foreign = (file) => ({ ok: false, message: `There is already another "Open Faraday" entry at ${file}. It was left as it is.` });

export function addMenuEntry({ env = process.env, platform = process.platform, root, node = process.execPath }) {
  if (platform !== "linux") return { ok: false, message: "The apps menu entry is for Linux only." };
  const file = entryPath(env);
  if (existsSync(file) && !ours(file)) return foreign(file);
  const words = [node, join(root, "bin", "faraday.mjs")];
  if (env.FARADAY_HOME) words.unshift("env", `FARADAY_HOME=${env.FARADAY_HOME}`);
  // These characters have their own meaning in a menu entry. Refusing them is safer than escaping them.
  if (words.some((word) => /["`$\\%\r\n]/.test(word))) return { ok: false, message: "The apps menu entry can't be made: a folder name has a character it can't hold." };
  const exec = `${words.map((word) => (word === "env" ? word : `"${word}"`)).join(" ")} app`;
  mkdirSync(dirname(file), { recursive: true });
  writeFileSync(file, ["[Desktop Entry]", "Type=Application", "Name=Open Faraday", "Comment=Start Faraday and open it in your browser", `Exec=${exec}`, "Terminal=false", "Categories=Utility;", MARK, ""].join("\n"));
  return { ok: true, message: `Added "Open Faraday" to your apps menu. To remove it: node bin/faraday.mjs menu remove` };
}

export function removeMenuEntry({ env = process.env }) {
  const file = entryPath(env);
  if (!existsSync(file)) return { ok: true, message: "There is no apps menu entry to remove." };
  if (!ours(file)) return foreign(file);
  rmSync(file);
  return { ok: true, message: `Removed "Open Faraday" from your apps menu.` };
}

/** Asks once, at the first start from a terminal. Anything but yes means no. */
export async function offerMenuEntry({ interactive, ask, say = console.log, dataDir, ...options }) {
  const { env = process.env, platform = process.platform } = options;
  const answered = join(dataDir, "menu-asked");
  if (!interactive || platform !== "linux" || existsSync(answered) || existsSync(entryPath(env))) return;
  const answer = await ask('Add "Open Faraday" to your apps menu? [y/N] ');
  mkdirSync(dataDir, { recursive: true });
  writeFileSync(answered, "");
  if (/^y(es)?$/i.test(answer.trim())) say(addMenuEntry(options).message);
  else say("Not added. You can add it later: node bin/faraday.mjs menu add");
}

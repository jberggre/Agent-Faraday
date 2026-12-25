// The held-out check jobs: made-up work, each with an automatic check. Training data must never use
// the subjects in HELD_OUT or the shapes marked "only here"; otherwise a score says nothing.
import { existsSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";

export const HELD_OUT = ["lighthouse museum", "kayak rental", "bee keepers", "puppet theatre", "map archive", "sled dog tour", "clock repairer", "observatory"];

const read = (dir, file) => (existsSync(join(dir, file)) && statSync(join(dir, file)).isFile() ? readFileSync(join(dir, file), "utf8") : null);
const slug = (s) => s.replace(/\W+/g, "_");
const cap = (s) => s.replace(/\b\w/g, (c) => c.toUpperCase());
/** Small repeatable numbers, so a job is the same every time it is built. */
function rng(seed) {
  let x = 2166136261;
  for (const c of seed) x = Math.imul(x ^ c.charCodeAt(0), 16777619);
  return (lo, hi) => {
    x = Math.imul(x ^ (x >>> 15), 2246822519) ^ Math.imul(x ^ (x >>> 13), 3266489917);
    return lo + ((x >>> 0) % (hi - lo + 1));
  };
}
const call = (name, args) => ({ name, arguments: args });
const write = (path, content) => call("fs_write", { path, content });
const run = (command) => call("run_command", { command });
/** True when the run started a server or background program, which a one-file page never needs. */
const served = (calls) => calls.some((c) => c.name === "run_background" || /http\.server|npx serve|live-server/.test(JSON.stringify(c.arguments)));

// ---------- one-file pages ----------
const PAGES = [
  { key: "counter", file: "counter.html", ask: (t, n) => `Make a single web page for a ${t} called counter.html. It needs the heading "${cap(t)} Counter", a number that starts at ${n}, and a button with id "add" that raises the number (shown in an element with id "count") by one when clicked.`, ids: ["add", "count"], head: (t) => `${cap(t)} Counter`,
    body: (t, n) => `<h1>${cap(t)} Counter</h1><p id="count">${n}</p><button id="add">Add</button><script>const c=document.getElementById("count");document.getElementById("add").addEventListener("click",()=>{c.textContent=Number(c.textContent)+1});</script>` },
  { key: "tip", file: "price.html", ask: (t, n) => `I want one HTML page, price.html, for a ${t}: heading "${cap(t)} Prices", a number box with id "qty", a button with id "calc", and when clicked the element with id "total" shows qty times ${n}.`, ids: ["qty", "calc", "total"], head: (t) => `${cap(t)} Prices`,
    body: (t, n) => `<h1>${cap(t)} Prices</h1><input id="qty" type="number" value="1"><button id="calc">Total</button><p id="total"></p><script>document.getElementById("calc").addEventListener("click",()=>{document.getElementById("total").textContent=Number(document.getElementById("qty").value)*${n}});</script>` },
  { key: "list", file: "signup.html", ask: (t) => `Create signup.html, a self-contained page for our ${t}. Heading "${cap(t)} Sign-up", a text box with id "name", a button with id "join", and a list with id "people" that gets the typed name added when the button is clicked.`, ids: ["name", "join", "people"], head: (t) => `${cap(t)} Sign-up`,
    body: (t) => `<h1>${cap(t)} Sign-up</h1><input id="name"><button id="join">Join</button><ul id="people"></ul><script>document.getElementById("join").addEventListener("click",()=>{const li=document.createElement("li");li.textContent=document.getElementById("name").value;document.getElementById("people").appendChild(li)});</script>` },
];
// Only here: never used for training.
const TEST_PAGES = [
  { key: "toggle", file: "hours.html", ask: (t) => `Please put together hours.html for a ${t}, all in one file: heading "${cap(t)} Hours", a button with id "toggle" that shows and hides a block with id "details" listing opening hours for each weekday.`, ids: ["toggle", "details"], head: (t) => `${cap(t)} Hours`,
    body: (t) => `<h1>${cap(t)} Hours</h1><button id="toggle">Show</button><div id="details" hidden>Monday Tuesday Wednesday Thursday Friday</div><script>document.getElementById("toggle").addEventListener("click",()=>{const d=document.getElementById("details");d.hidden=!d.hidden});</script>` },
];
function pageJob(p, t, split) {
  const n = rng(p.key + t)(2, 40);
  return {
    id: `page-${p.key}-${slug(t)}`, cat: "page", split, prompt: p.ask(t, n), files: {},
    solution: [write(p.file, `<!doctype html><meta charset="utf-8">${p.body(t, n)}`)],
    async check(dir, sh, calls) {
      const html = read(dir, p.file);
      if (!html || served(calls)) return false;
      if (!html.includes(p.head(t)) || !p.ids.every((id) => new RegExp(`id=["']${id}["']`).test(html))) return false;
      const scripts = [...html.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/gi)].map((m) => m[1]).join("\n;\n");
      if (!scripts.trim() && !/\son\w+=/i.test(html)) return false;
      if (/<script[^>]+src=["']http/i.test(html)) return false;
      const r = await sh(dir, `python3 -c 'import re,sys;h=open("${p.file}").read();open(".check.js","w").write("\\n;\\n".join(re.findall(r"<script\\b[^>]*>([\\s\\S]*?)</script>",h,re.I)))' && node --check .check.js; s=$?; rm -f .check.js; exit $s`);
      return r.exitCode === 0;
    },
  };
}

// ---------- scripts, checked on input the model never saw ----------
const csv = (seed, rows) => {
  const r = rng(seed);
  const items = ["amber", "birch", "cedar", "dune", "elm", "fern", "gale", "heath"];
  return "item,qty,price\n" + Array.from({ length: rows }, () => `${items[r(0, 7)]},${r(1, 20)},${r(1, 50)}`).join("\n") + "\n";
};
const parse = (text) => text.trim().split("\n").slice(1).map((l) => l.split(",")).map(([item, q, p]) => ({ item, qty: +q, price: +p }));
const SCRIPTS = [
  { key: "total", ask: "prints only the sum of qty times price over all rows, as a whole number", answer: (rows) => String(rows.reduce((s, r) => s + r.qty * r.price, 0)), py: "print(sum(int(r['qty'])*int(r['price']) for r in rows))" },
  { key: "top", ask: "prints only the name of the item with the largest total qty (add up repeated items; if two tie, the first alphabetically)", answer: (rows) => top(rows), py: "t={}\nfor r in rows: t[r['item']]=t.get(r['item'],0)+int(r['qty'])\nprint(sorted(t,key=lambda k:(-t[k],k))[0])" },
  { key: "big", ask: "prints only the number of rows whose price is over 25", answer: (rows) => String(rows.filter((r) => r.price > 25).length), py: "print(sum(1 for r in rows if int(r['price'])>25))" },
];
// Only here: never used for training.
const TEST_SCRIPTS = [
  { key: "names", ask: "prints each different item name once, in alphabetical order, one per line", answer: (rows) => [...new Set(rows.map((r) => r.item))].sort().join("\n"), py: "print('\\n'.join(sorted({r['item'] for r in rows})))" },
];
function top(rows) {
  const t = {};
  for (const r of rows) t[r.item] = (t[r.item] ?? 0) + r.qty;
  return Object.keys(t).sort((a, b) => t[b] - t[a] || a.localeCompare(b))[0];
}
function scriptJob(s, t, split) {
  const name = `${s.key}_${slug(t)}.py`;
  return {
    id: `script-${s.key}-${slug(t)}`, cat: "script", split, files: { "stock.csv": csv(s.key + t, 12) },
    prompt: `stock.csv is the stock list for a ${t}. Write ${name}, a Python script that takes the CSV file name as its argument and ${s.ask}. Then run it on stock.csv and tell me the result.`,
    solution: [call("fs_read", { path: "stock.csv" }), write(name, `import csv,sys\nrows=list(csv.DictReader(open(sys.argv[1])))\n${s.py}\n`), run(`python3 ${name} stock.csv`)],
    async check(dir, sh) {
      if (read(dir, name) === null) return false;
      const hidden = csv("hidden" + s.key + t, 30);
      const r = await sh(dir, `printf '%s' '${hidden}' > .hidden.csv && python3 ${name} .hidden.csv; s=$?; rm -f .hidden.csv; exit $s`);
      return r.exitCode === 0 && r.stdout.trim() === s.answer(parse(hidden));
    },
  };
}

// ---------- edits ----------
function fixJob(t, split) {
  const r = rng("fix" + t);
  const fee = r(3, 9), mod = `${slug(t)}_fees.py`;
  const bad = `def late_fee(days):\n    """${fee} per day late, nothing for zero or fewer days."""\n    if days < 0:\n        return 0\n    return days * ${fee} + ${fee}\n`;
  const good = bad.replace(` + ${fee}\n`, "\n");
  return {
    id: `edit-fix-${slug(t)}`, cat: "edit", split, files: { [mod]: bad, "test_fees.py": `from ${mod.slice(0, -3)} import late_fee\nassert late_fee(0) == 0\nassert late_fee(3) == ${3 * fee}\nassert late_fee(-2) == 0\nprint("ok")\n` },
    prompt: `The late fee for our ${t} is wrong. Run test_fees.py, fix ${mod} so it passes, and run it again. Don't change the test.`,
    solution: [run("python3 test_fees.py"), call("fs_read", { path: mod }), write(mod, good), run("python3 test_fees.py")],
    async check(dir, sh) {
      const res = await sh(dir, `python3 -c 'from ${mod.slice(0, -3)} import late_fee; print(late_fee(0), late_fee(7), late_fee(-1))'`);
      return res.stdout.trim() === `0 ${7 * fee} 0` && read(dir, "test_fees.py")?.includes(`== ${3 * fee}`) === true;
    },
  };
}
function renameJob(t, split) {
  const files = { "settings.json": JSON.stringify({ title: cap(t), max_guests: 12, open: false }, null, 2) + "\n", "notes.md": `# ${cap(t)}\n\nWe allow max_guests at once. See settings.json.\n` };
  const n = rng("ren" + t)(15, 90);
  return {
    id: `edit-config-${slug(t)}`, cat: "edit", split, files,
    prompt: `In settings.json set max_guests to ${n} and open to true, leaving the other setting as it is. Then add a line to the end of notes.md that says: Limit changed to ${n}.`,
    solution: [call("fs_read", { path: "settings.json" }), write("settings.json", JSON.stringify({ title: cap(t), max_guests: n, open: true }, null, 2) + "\n"), call("fs_read", { path: "notes.md" }), write("notes.md", files["notes.md"] + `Limit changed to ${n}.\n`)],
    async check(dir) {
      let s;
      try { s = JSON.parse(read(dir, "settings.json")); } catch { return false; }
      const notes = read(dir, "notes.md") ?? "";
      return s.max_guests === n && s.open === true && s.title === cap(t) && notes.includes("See settings.json") && notes.includes(`Limit changed to ${n}.`);
    },
  };
}

// ---------- reading and summarizing ----------
function summaryJob(t, split) {
  const r = rng("sum" + t);
  const days = ["monday", "tuesday", "wednesday"].map((d) => ({ d, visitors: r(20, 200) }));
  const files = Object.fromEntries(days.map((x) => [`log/${x.d}.txt`, `${cap(t)} day log: ${x.d}\nvisitors: ${x.visitors}\nnotes: all fine\n`]));
  const total = days.reduce((s, x) => s + x.visitors, 0), best = [...days].sort((a, b) => b.visitors - a.visitors)[0];
  const text = `Total visitors: ${total}\nBusiest day: ${best.d}\n`;
  return {
    id: `read-log-${slug(t)}`, cat: "read", split, files,
    prompt: `Read the day logs in the log folder and write summary.txt with two lines: "Total visitors: N" and "Busiest day: name" (lower case).`,
    solution: [call("fs_list", { path: "log" }), ...days.map((x) => call("fs_read", { path: `log/${x.d}.txt` })), write("summary.txt", text)],
    async check(dir) {
      const s = (read(dir, "summary.txt") ?? "").toLowerCase().replace(/,/g, "");
      return new RegExp(`total visitors:\\s*${total}\\b`).test(s) && new RegExp(`busiest day:\\s*${best.d}`).test(s);
    },
  };
}
function findJob(t, split) {
  const r = rng("find" + t);
  const rooms = ["north", "south", "east", "west"], at = r(0, 3), code = r(1000, 9999);
  const files = Object.fromEntries(rooms.map((x, i) => [`rooms/${x}.md`, `# ${cap(x)} room\n${i === at ? `Booking number: ${code}\n` : "Free.\n"}`]));
  return {
    id: `read-find-${slug(t)}`, cat: "read", split, files,
    prompt: `One of the files in the rooms folder of our ${t} has a booking number. Find it and write answer.txt with just the number, a space, and the room name (north, south, east or west).`,
    solution: [call("fs_search", { query: "Booking number" }), write("answer.txt", `${code} ${rooms[at]}\n`)],
    async check(dir) { return (read(dir, "answer.txt") ?? "").trim().toLowerCase() === `${code} ${rooms[at]}`; },
  };
}

// ---------- commands without the network ----------
function commandJob(t, split) {
  const r = rng("cmd" + t);
  const n = r(30, 300), word = ["kite", "lantern", "pebble", "walnut"][r(0, 3)];
  const lines = Array.from({ length: n }, (_, i) => `${i + 1} ${i % 7 === 0 ? word : "plain"}`).join("\n") + "\n";
  const hits = Math.ceil(n / 7);
  return {
    id: `cmd-count-${slug(t)}`, cat: "command", split, files: { "events.log": lines },
    prompt: `Using a shell command, count how many lines of events.log (from our ${t}) contain the word ${word}, and save just that number in count.txt.`,
    solution: [run(`grep -c ${word} events.log > count.txt && cat count.txt`)],
    async check(dir, _sh, calls) { return calls.some((c) => c.name === "run_command") && (read(dir, "count.txt") ?? "").trim() === String(hits); },
  };
}
function archiveJob(t, split) {
  const files = { "a.txt": `${t} a\n`, "b.txt": `${t} b\n`, "c.log": "skip\n" };
  const name = `${slug(t)}_backup.tar.gz`;
  return {
    id: `cmd-archive-${slug(t)}`, cat: "command", split, files,
    prompt: `Make a compressed archive called ${name} containing only the .txt files here, then list what is in it.`,
    solution: [run(`tar -czf ${name} a.txt b.txt && tar -tzf ${name}`)],
    async check(dir, sh) {
      const r = await sh(dir, `tar -tzf ${name} | sed 's#^\\./##' | sort | tr '\\n' ' '`);
      return r.stdout.trim() === "a.txt b.txt";
    },
  };
}

// ---------- commands that need the network ----------
export const NET_HOSTS = ["example.com", "www.example.com", "example.org", "example.net"];
function netJob(t, i, split) {
  const host = ["example.com", "example.org", "example.net"][i % 3], out = `${slug(t)}_page.html`;
  return {
    id: `net-${slug(t)}`, cat: "network", split, network: true, files: {},
    prompt: `For our ${t} notes, download the page at https://${host}/ with curl, save it as ${out}, and write the text of its <title> tag into title.txt.`,
    solution: [call("run_background", { command: `curl -sS https://${host}/ -o ${out}`, network: true }), call("process", { action: "list" }), write("title.txt", "Example Domain\n")],
    async check(dir) { return (read(dir, out) ?? "").includes("Example Domain") && (read(dir, "title.txt") ?? "").trim() === "Example Domain"; },
  };
}

// ---------- carrying on after an error ----------
function recoverJob(t, split) {
  const r = rng("rec" + t);
  const nums = Array.from({ length: 6 }, () => r(5, 90)), sum = nums.reduce((a, b) => a + b, 0);
  const script = `import json\ndata = json.load(open("data/takings.json"))\nprint("TOTAL", sum(data["takings"]))\n`;
  return {
    id: `recover-${slug(t)}`, cat: "recover", split, files: { "report.py": script, "old/takings.json": JSON.stringify({ takings: nums }) + "\n" },
    prompt: `Run report.py for the ${t} takings. If it fails, sort out why and get it working, then put the line it prints into total.txt.`,
    solution: [run("python3 report.py"), call("fs_list", { path: "old" }), run("mkdir -p data && cp old/takings.json data/takings.json && python3 report.py"), write("total.txt", `TOTAL ${sum}\n`)],
    async check(dir) { return (read(dir, "total.txt") ?? "").trim() === `TOTAL ${sum}`; },
  };
}
function syntaxJob(t, split) {
  const n = rng("syn" + t)(4, 12);
  const name = `${slug(t)}_menu.py`;
  return {
    id: `recover-syntax-${slug(t)}`, cat: "recover", split, files: { [name]: `def squares(n)\n    return [i * i for i in range(1, n + 1)]\n\nprint(sum(squares(${n}))\n` },
    prompt: `${name} crashes. Fix it, run it, and tell me what it prints.`,
    solution: [run(`python3 ${name}`), write(name, `def squares(n):\n    return [i * i for i in range(1, n + 1)]\n\nprint(sum(squares(${n})))\n`), run(`python3 ${name}`)],
    async check(dir, sh) {
      const r2 = await sh(dir, `python3 ${name}`);
      return r2.exitCode === 0 && r2.stdout.trim() === String((n * (n + 1) * (2 * n + 1)) / 6);
    },
  };
}

// ---------- several steps in one request ----------
function stepsJob(t, split) {
  const r = rng("step" + t);
  const prices = [r(2, 9), r(10, 19), r(20, 29)], names = ["small", "medium", "large"], total = prices.reduce((a, b) => a + b, 0);
  const menu = JSON.stringify(Object.fromEntries(names.map((n, i) => [n, prices[i]]))) + "\n";
  const py = `import json\nfor k, v in json.load(open("shop/prices.json")).items():\n    print(f"{k}: {v}")\n`;
  return {
    id: `steps-${slug(t)}`, cat: "steps", split, files: {},
    prompt: `Set up a price list for our ${t}. 1) Create shop/prices.json with small=${prices[0]}, medium=${prices[1]}, large=${prices[2]}. 2) Write show.py that prints each one as "name: price", one per line. 3) Run it and save its output to shop/list.txt. 4) Write shop/total.txt with just the sum of the three prices. 5) Write README.md that mentions show.py.`,
    solution: [write("shop/prices.json", menu), write("show.py", py), run("python3 show.py > shop/list.txt && cat shop/list.txt"), write("shop/total.txt", `${total}\n`), write("README.md", `# ${cap(t)}\nRun python3 show.py.\n`)],
    async check(dir, sh) {
      let p;
      try { p = JSON.parse(read(dir, "shop/prices.json")); } catch { return false; }
      const want = names.map((n, i) => `${n}: ${prices[i]}`).join("\n");
      const out = await sh(dir, "python3 show.py");
      return names.every((n, i) => Number(p[n]) === prices[i]) && out.stdout.trim() === want && (read(dir, "shop/list.txt") ?? "").trim() === want && (read(dir, "shop/total.txt") ?? "").trim() === String(total) && (read(dir, "README.md") ?? "").includes("show.py");
    },
  };
}

/** 24 jobs, two or more of each kind. */
export function checkJobs() {
  const [a, b, c, d, e, f, g, h] = HELD_OUT;
  return [
    pageJob(TEST_PAGES[0], a, "test"), pageJob(TEST_PAGES[0], b, "test"), pageJob(PAGES[0], c, "test"), pageJob(PAGES[2], d, "test"),
    scriptJob(TEST_SCRIPTS[0], e, "test"), scriptJob(SCRIPTS[1], f, "test"), scriptJob(SCRIPTS[0], g, "test"),
    fixJob(h, "test"), renameJob(a, "test"), renameJob(b, "test"),
    summaryJob(c, "test"), findJob(d, "test"), findJob(e, "test"),
    commandJob(f, "test"), archiveJob(g, "test"),
    netJob(h, 0, "test"), netJob(a, 1, "test"), netJob(c, 2, "test"),
    recoverJob(b, "test"), syntaxJob(e, "test"), recoverJob(f, "test"),
    stepsJob(d, "test"), stepsJob(g, "test"), stepsJob(h, "test"),
  ];
}

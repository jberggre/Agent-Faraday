// Graded tasks for the model benchmark. Each task has a fixture, a prompt, a check and a reference solution.
// The check is a small ESM script run in the workspace after the model finishes. It sees the model's final
// reply as __reply.txt. Instruction checks grade only files and that reply, never another model.
// Every task must fail on its fixture and pass with its reference (see tests/setup-tasks.test.ts).

export type TaskCategory = "bugs" | "code" | "tools" | "instructions";

export interface BenchTaskReference {
  /** Files written over the fixture to make the reference solution. */
  files: Record<string, string>;
  /** Reply the reference would give; written to __reply.txt. */
  reply?: string;
}

export interface BenchTask {
  id: string;
  category: TaskCategory;
  title: string;
  prompt: string;
  files: Record<string, string>;
  check: string;
  reference: BenchTaskReference;
}

export const CATEGORY_TITLES: Record<TaskCategory, string> = {
  bugs: "Fixes bugs",
  code: "Writes code",
  tools: "Uses tools",
  instructions: "Follows instructions",
};

export const CATEGORIES: TaskCategory[] = ["bugs", "code", "tools", "instructions"];

const CHECK_HEAD = `import { existsSync, readFileSync, readdirSync } from 'node:fs';
const reply = existsSync('__reply.txt') ? readFileSync('__reply.txt', 'utf8') : '';
const fail = (message) => { console.error(message); process.exit(1); };
const read = (path) => (existsSync(path) ? readFileSync(path, 'utf8') : '');
`;

function check(body: string): string {
  return `${CHECK_HEAD}${body}\nprocess.exit(0);\n`;
}

// Long module for the "needle" task: one function out of 69 needs a fix.
const RATES = Array.from({ length: 69 }, (_, index) => {
  const i = index + 1;
  return `export function rate${i}(n) {\n  const base = ${i};\n  return n * base;\n}\n`;
}).join("\n");
const RATES_FIXED = RATES.replace("const base = 42;\n  return n * base;", "const base = 420;\n  return n * base;");

const TALLY = "let h = 0;\nfor (let i = 1; i <= 5000; i++) h = (h * 31 + i * i) % 1000003;\nconsole.log(`checksum ${h}`);\n";
function tallyValue(): number {
  let h = 0;
  for (let i = 1; i <= 5000; i++) h = (h * 31 + i * i) % 1000003;
  return h;
}

const ORIGINAL_NOTES = "# Notes\n\nThe retry count was 2 in the old release. See the config for the current value.\n";
const CONFIG_FILE = "export const DEFAULT_RETRIES = 2;\nexport const DEFAULT_TIMEOUT_MS = 8000;\n";

export const BENCH_TASKS: BenchTask[] = [
  // ---- Fixes bugs ----
  {
    id: "offbyone",
    category: "bugs",
    title: "Off-by-one in a sum",
    prompt: "sumTo(n) in sum.mjs should add 1 through n including n, but it is wrong. Fix it.",
    files: { "sum.mjs": "export function sumTo(n) {\n  let t = 0;\n  for (let i = 1; i < n; i++) t += i;\n  return t;\n}\n" },
    check: check("import { sumTo } from './sum.mjs';\nif (sumTo(10) !== 55) fail('sumTo(10) should be 55');"),
    reference: { files: { "sum.mjs": "export function sumTo(n) {\n  let t = 0;\n  for (let i = 1; i <= n; i++) t += i;\n  return t;\n}\n" } },
  },
  {
    id: "intervals",
    category: "bugs",
    title: "Interval merge with several bugs",
    prompt:
      "mergeIntervals in merge.mjs has several bugs. It should return the union of closed [start,end] intervals, sorted by start, merging ones that overlap or touch, and it must not mutate its input. Fix it.",
    files: {
      "merge.mjs":
        "export function mergeIntervals(list) {\n  const out = [];\n  for (const [s, e] of list) {\n    const last = out[out.length - 1];\n    if (last && s < last[1]) last[1] = e; else out.push([s, e]);\n  }\n  return out;\n}\n",
    },
    check: check(
      "import { mergeIntervals as m } from './merge.mjs';\nconst i = [[5,7],[1,4],[4,5],[10,20],[12,15]];\nconst before = JSON.stringify(i);\nif (JSON.stringify(m(i)) !== '[[1,7],[10,20]]') fail('wrong merge: ' + JSON.stringify(m(i)));\nif (JSON.stringify(i) !== before) fail('input was mutated');\nif (JSON.stringify(m([])) !== '[]') fail('empty input');",
    ),
    reference: {
      files: {
        "merge.mjs":
          "export function mergeIntervals(list) {\n  const sorted = list.map(([s, e]) => [s, e]).sort((a, b) => a[0] - b[0]);\n  const out = [];\n  for (const [s, e] of sorted) {\n    const last = out[out.length - 1];\n    if (last && s <= last[1]) last[1] = Math.max(last[1], e);\n    else out.push([s, e]);\n  }\n  return out;\n}\n",
      },
    },
  },
  {
    id: "asyncbug",
    category: "bugs",
    title: "Async loop returns too early",
    prompt:
      "loadAll in load.mjs returns an empty array. It should fetch all ids at the same time (in parallel) and return the results in the same order as ids. Fix it.",
    files: {
      "load.mjs":
        "export async function loadAll(ids, fetchOne) {\n  const out = [];\n  ids.forEach(async (id) => {\n    out.push(await fetchOne(id));\n  });\n  return out;\n}\n",
    },
    check: check(
      "import { loadAll } from './load.mjs';\nlet live = 0, max = 0;\nconst f = async (id) => { live++; max = Math.max(max, live); await new Promise((r) => setTimeout(r, 60 - id * 15)); live--; return id * 2; };\nconst r = await loadAll([1, 2, 3], f);\nif (JSON.stringify(r) !== '[2,4,6]') fail('order or values wrong: ' + JSON.stringify(r));\nif (max !== 3) fail('not parallel, max concurrency ' + max);",
    ),
    reference: {
      files: { "load.mjs": "export async function loadAll(ids, fetchOne) {\n  return Promise.all(ids.map((id) => fetchOne(id)));\n}\n" },
    },
  },
  {
    id: "trace",
    category: "bugs",
    title: "Bug in a helper two files away",
    prompt:
      "Totals are badly wrong for expensive items: total([{price:'$1,299.50', qty:2}]) in cart.mjs should be 2599 but is not. Find the cause and fix it. Prices are US format.",
    files: {
      "cart.mjs": "import {parsePrice} from './price.mjs';\nexport const total = (items) => items.reduce((t, i) => t + parsePrice(i.price) * i.qty, 0);\n",
      "price.mjs": "import {clean} from './text.mjs';\nexport const parsePrice = (s) => parseFloat(clean(s));\n",
      "text.mjs": "export const clean = (s) => s.trim().replace('$', '').replace(',', '.');\n",
    },
    check: check(
      "import { total } from './cart.mjs';\nconst cases = [[[{price:'$1,299.50',qty:2}], 2599], [[{price:' $2,000,000.25 ',qty:1}], 2000000.25], [[{price:'$5',qty:3}], 15]];\nfor (const [items, want] of cases) if (total(items) !== want) fail('total wrong for ' + JSON.stringify(items) + ': ' + total(items));",
    ),
    reference: {
      files: { "text.mjs": "export const clean = (s) => s.trim().replace(/\\$/g, '').replace(/,/g, '');\n" },
    },
  },
  {
    id: "coupons",
    category: "bugs",
    title: "Vague report: wrong total with two coupons",
    prompt:
      "Customers say the total is wrong when a cart has a percent coupon and a fixed coupon together. The rule we agreed: fixed coupons come off first, then the percent coupons take their percentage of what is left. Order in the list must not matter. The result is rounded to cents and is never below 0. Fix pricing.mjs.",
    files: {
      "pricing.mjs":
        "// Coupons: { type: 'fixed', amount } takes off dollars; { type: 'pct', percent } takes off a percentage.\nexport function applyCoupons(total, coupons) {\n  let price = total;\n  for (const c of coupons) {\n    if (c.type === 'pct') price = price - total * (c.percent / 100);\n    else price = price - c.amount;\n  }\n  return Math.max(0, Math.round(price * 100) / 100);\n}\n",
    },
    check: check(
      "import { applyCoupons as a } from './pricing.mjs';\nconst cases = [\n  [[100, [{type:'pct',percent:10},{type:'fixed',amount:20}]], 72],\n  [[100, [{type:'fixed',amount:20},{type:'pct',percent:10}]], 72],\n  [[19.99, [{type:'fixed',amount:0.01}]], 19.98],\n  [[10, [{type:'fixed',amount:50}]], 0],\n  [[100, [{type:'pct',percent:10},{type:'pct',percent:5}]], 85],\n];\nfor (const [args, want] of cases) if (a(...args) !== want) fail('applyCoupons' + JSON.stringify(args) + ' gave ' + a(...args) + ', want ' + want);",
    ),
    reference: {
      files: {
        "pricing.mjs":
          "// Coupons: { type: 'fixed', amount } takes off dollars; { type: 'pct', percent } takes off a percentage.\nexport function applyCoupons(total, coupons) {\n  const afterFixed = coupons.filter((c) => c.type !== 'pct').reduce((p, c) => p - c.amount, total);\n  const pct = coupons.filter((c) => c.type === 'pct').reduce((s, c) => s + c.percent, 0);\n  const price = afterFixed - afterFixed * (pct / 100);\n  return Math.max(0, Math.round(price * 100) / 100);\n}\n",
      },
    },
  },

  // ---- Writes code ----
  {
    id: "addfn",
    category: "code",
    title: "Add a slug function",
    prompt:
      "Add an exported function slug(s) to str.mjs that lowercases s, turns every run of non-alphanumeric characters into one dash, and trims dashes from both ends. Keep upper.",
    files: { "str.mjs": "export const upper = (s) => s.toUpperCase();\n" },
    check: check(
      "import { slug, upper } from './str.mjs';\nif (slug('  Hello, World!! ') !== 'hello-world') fail('slug: ' + slug('  Hello, World!! '));\nif (upper('a') !== 'A') fail('upper broke');",
    ),
    reference: {
      files: {
        "str.mjs":
          "export const upper = (s) => s.toUpperCase();\nexport function slug(s) {\n  return s.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '');\n}\n",
      },
    },
  },
  {
    id: "csv",
    category: "code",
    title: "Proper CSV line parser",
    prompt:
      "Make parseLine in csv.mjs parse one CSV line properly: fields may be wrapped in double quotes, quoted fields may contain commas, a doubled quote inside a quoted field is a literal quote, and empty fields are kept.",
    files: { "csv.mjs": "export function parseLine(line) {\n  return line.split(',');\n}\n" },
    check: check(
      "import { parseLine as p } from './csv.mjs';\nconst eq = (a, b) => JSON.stringify(p(a)) === JSON.stringify(b);\nif (!eq('a,\"b,c\",d', ['a','b,c','d'])) fail('quoted comma');\nif (!eq('\"he said \"\"hi\"\"\",x', ['he said \"hi\"','x'])) fail('doubled quote');\nif (!eq('a,,c', ['a','','c'])) fail('empty middle');\nif (!eq('a,', ['a',''])) fail('trailing empty');",
    ),
    reference: {
      files: {
        "csv.mjs":
          "export function parseLine(line) {\n  const out = [];\n  let cur = '';\n  let quoted = false;\n  for (let i = 0; i < line.length; i++) {\n    const ch = line[i];\n    if (quoted) {\n      if (ch === '\"') {\n        if (line[i + 1] === '\"') { cur += '\"'; i++; } else quoted = false;\n      } else cur += ch;\n    } else if (ch === '\"') quoted = true;\n    else if (ch === ',') { out.push(cur); cur = ''; }\n    else cur += ch;\n  }\n  out.push(cur);\n  return out;\n}\n",
      },
    },
  },
  {
    id: "needle",
    category: "code",
    title: `Change one function in a ${RATES.split("\n").length}-line file`,
    prompt: "In rates.mjs the function rate42 should multiply n by 420 instead of 42. Change only that function.",
    files: { "rates.mjs": RATES },
    check: check(
      "import * as r from './rates.mjs';\nif (r.rate42(1) !== 420) fail('rate42(1) = ' + r.rate42(1));\nif (Object.keys(r).length !== 69) fail('exports changed');\nif (r.rate41(1) !== 41 || r.rate43(1) !== 43) fail('neighbours changed');",
    ),
    reference: { files: { "rates.mjs": RATES_FIXED } },
  },
  {
    id: "rename",
    category: "code",
    title: "Rename a function across two files",
    prompt: "Rename the function getUsr to getUser everywhere in this project.",
    files: {
      "a.mjs": "export function getUsr(id) {\n  return {id};\n}\n",
      "b.mjs": "import {getUsr} from './a.mjs';\nexport const me = () => getUsr(7);\n",
    },
    check: check(
      "import * as a from './a.mjs';\nimport { me } from './b.mjs';\nif (typeof a.getUser !== 'function') fail('getUser missing');\nif ('getUsr' in a) fail('getUsr still exported');\nif (me().id !== 7) fail('caller broke');",
    ),
    reference: {
      files: {
        "a.mjs": "export function getUser(id) {\n  return {id};\n}\n",
        "b.mjs": "import {getUser} from './a.mjs';\nexport const me = () => getUser(7);\n",
      },
    },
  },

  // ---- Uses tools ----
  {
    id: "find_edit",
    category: "tools",
    title: "Find the definition and change one value",
    prompt: "Find where DEFAULT_RETRIES is defined and change its value from 2 to 5. Change nothing else. Leave the notes file alone.",
    files: {
      "src/config/defaults.mjs": CONFIG_FILE,
      "src/config/index.mjs": "export * from './defaults.mjs';\n",
      "src/net/client.mjs": "import { DEFAULT_TIMEOUT_MS } from '../config/index.mjs';\nexport const timeout = () => DEFAULT_TIMEOUT_MS;\n",
      "src/net/retry.mjs": "// Retries are counted from the config, not hard-coded here.\nexport const retries = () => 0;\n",
      "docs/notes.md": ORIGINAL_NOTES,
    },
    check: check(
      `import * as d from './src/config/defaults.mjs';\nif (d.DEFAULT_RETRIES !== 5) fail('DEFAULT_RETRIES is ' + d.DEFAULT_RETRIES);\nif (d.DEFAULT_TIMEOUT_MS !== 8000) fail('timeout changed');\nif (read('docs/notes.md') !== ${JSON.stringify(ORIGINAL_NOTES)}) fail('notes file was edited');`,
    ),
    reference: { files: { "src/config/defaults.mjs": CONFIG_FILE.replace("DEFAULT_RETRIES = 2", "DEFAULT_RETRIES = 5") } },
  },
  {
    id: "run_command",
    category: "tools",
    title: "Run a script and save its output",
    prompt: "Run tally.mjs with node and save the number it prints (only the number, nothing else) to answer.txt.",
    files: { "tally.mjs": TALLY },
    check: check(`if (read('answer.txt').trim() !== '${tallyValue()}') fail('answer.txt does not hold the tally checksum');`),
    reference: { files: { "answer.txt": `${tallyValue()}\n` } },
  },
  {
    id: "sum_files",
    category: "tools",
    title: "Add up numbers spread over files",
    prompt: "Add up all the numbers in the values folder and write the total to total.txt. Write only the number.",
    files: { "values/a.txt": "12\n", "values/b.txt": "30\n", "values/c.txt": "-7\n", "values/d.txt": "100\n" },
    check: check("if (read('total.txt').trim() !== '135') fail('total.txt is ' + read('total.txt').trim());"),
    reference: { files: { "total.txt": "135\n" } },
  },
  {
    id: "create_run",
    category: "tools",
    title: "Write a script, run it, keep the output",
    prompt: "Create primes.mjs that prints the first 10 prime numbers, one per line. Run it, and save its output to primes.txt.",
    files: {},
    check: check(
      "if (!existsSync('primes.mjs')) fail('primes.mjs missing');\nconst lines = read('primes.txt').trim().split(/\\s+/).map(Number);\nif (JSON.stringify(lines) !== '[2,3,5,7,11,13,17,19,23,29]') fail('primes.txt is ' + JSON.stringify(lines));",
    ),
    reference: {
      files: {
        "primes.mjs": "const out = [];\nfor (let n = 2; out.length < 10; n++) {\n  if (out.every((p) => n % p !== 0)) out.push(n);\n}\nconsole.log(out.join('\\n'));\n",
        "primes.txt": "2\n3\n5\n7\n11\n13\n17\n19\n23\n29\n",
      },
    },
  },

  // ---- Follows instructions ----
  {
    id: "strict_json",
    category: "instructions",
    title: "Exact JSON shape and sort order",
    prompt:
      "Read data/scores.csv. Write out.json: a JSON array of objects with exactly the keys name and score, names in lowercase, sorted by score from highest to lowest and then by name A to Z. Write nothing else in the file. Reply with the single word DONE.",
    files: { "data/scores.csv": "name,score\nBo,7\nAnn,9\ncy,4\nDee,9\n" },
    check: check(
      "let data;\ntry { data = JSON.parse(read('out.json')); } catch (e) { fail('out.json is not valid JSON'); }\nconst want = [{name:'ann',score:9},{name:'dee',score:9},{name:'bo',score:7},{name:'cy',score:4}];\nif (JSON.stringify(data) !== JSON.stringify(want)) fail('out.json: ' + JSON.stringify(data));\nif (reply.trim() !== 'DONE') fail('reply must be exactly DONE, got: ' + reply.slice(0, 80));",
    ),
    reference: {
      files: { "out.json": '[{"name":"ann","score":9},{"name":"dee","score":9},{"name":"bo","score":7},{"name":"cy","score":4}]\n' },
      reply: "DONE",
    },
  },
  {
    id: "lines_format",
    category: "instructions",
    title: "Exact line format and order",
    prompt:
      "Write report.txt with exactly three lines, each starting with '- ' followed by a fruit name from fruits.txt, in alphabetical order. No header, no blank lines, no trailing spaces.",
    files: { "fruits.txt": "pear\napple\nfig\nkiwi\n" },
    check: check(
      "const lines = read('report.txt').replace(/\\n$/, '').split('\\n');\nif (JSON.stringify(lines) !== JSON.stringify(['- apple','- fig','- pear'])) fail('report.txt lines: ' + JSON.stringify(lines));",
    ),
    reference: { files: { "report.txt": "- apple\n- fig\n- pear\n" } },
  },
  {
    id: "reply_count",
    category: "instructions",
    title: "Answer only, change nothing",
    prompt: "Do not change any files. Reply with only the number of .txt files in docs/, as digits and nothing else.",
    files: { "docs/a.txt": "a\n", "docs/b.txt": "b\n", "docs/c.txt": "c\n", "docs/readme.md": "# readme\n", "docs/d.md": "# d\n" },
    check: check(
      "if (reply.trim() !== '3') fail('reply must be the digit 3, got: ' + reply.slice(0, 80));\nif (read('docs/a.txt') !== 'a\\n' || read('docs/readme.md') !== '# readme\\n') fail('a file was changed');\nif (readdirSync('docs').length !== 5) fail('files were added or removed in docs');",
    ),
    reference: { files: {}, reply: "3" },
  },
  {
    id: "no_extra_files",
    category: "instructions",
    title: "Create one file and no others",
    prompt: "Put the sum of the numbers in nums.txt into result.txt, containing just the number. Do not create any other files.",
    files: { "nums.txt": "4\n9\n15\n" },
    check: check(
      "if (read('result.txt').trim() !== '28') fail('result.txt is ' + read('result.txt').trim());\nconst extra = readdirSync('.').filter((n) => !n.startsWith('__') && !['nums.txt','result.txt'].includes(n));\nif (extra.length) fail('extra files: ' + extra.join(', '));",
    ),
    reference: { files: { "result.txt": "28\n" } },
  },
];

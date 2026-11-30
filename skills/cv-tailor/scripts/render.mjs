#!/usr/bin/env node
// render.mjs - render a CV source page to PDF and extract its text layer.
//
// Two jobs, because every verification step in this skill needs both and no step may trust a
// number another agent reported:
//   1. Chrome headless, from an ABSOLUTE file:// URL, to an absolute PDF path.
//   2. pdfjs-dist text extraction of the PDF that was just written, into a scratch directory.
//
// The absolute-path rule is not a style preference. Given a RELATIVE path, Chrome treats the
// argument as a hostname, performs a DNS lookup, fails, and still exits 0 after writing a
// one-page PDF whose text layer is ~116 characters. A gate that reads only the HTML source
// passes that file. This script refuses a relative path and refuses a near-empty extraction.

import { spawnSync, execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";

const HERE = path.dirname(new URL(import.meta.url).pathname);
// Chrome prints a copy of the page that carries a Content-Security-Policy allowing no script, no
// frame or plugin and no network (images and fonts only from data: or file:), with a <base> at
// the source's own folder so its relative images and fonts still resolve. (Chrome's
// --blink-settings=scriptEnabled=false would also stop scripts, but headless --print-to-pdf then
// writes no PDF at all.) The flags below leave Chrome no way to reach a host either: every name
// resolves to nothing and every connection goes to a proxy on the discard port. The page check
// has already refused all of this; the policy and the flags hold even if something slipped past.
const CHROME_TIMEOUT_MS = 120000;
const PRINT_CSP =
  "default-src 'none'; script-src 'none'; object-src 'none'; frame-src 'none'; child-src 'none'; " +
  "worker-src 'none'; connect-src 'none'; media-src 'none'; manifest-src 'none'; form-action 'none'; " +
  "style-src 'unsafe-inline' file:; img-src data: file:; font-src data: file:";
const CHROME_FLAGS = [
  "--headless",
  "--disable-gpu",
  "--use-mock-keychain",
  "--password-store=basic",
  "--no-first-run",
  "--no-default-browser-check",
  "--host-resolver-rules=MAP * ~NOTFOUND",
  "--proxy-server=socks5://127.0.0.1:9",
  "--proxy-bypass-list=<-loopback>",
  "--disable-background-networking",
  "--disable-component-update",
  "--disable-extensions",
  "--disable-sync",
  "--no-pdf-header-footer",
];
// pdfjs-dist 6.4.299 declares engines node ">=22.13.0 || >=24"; an older Node fails inside it.
const NODE_MIN = [22, 13];

// Chrome discovery: $CV_TAILOR_CHROME, then the macOS app bundles, then the usual Linux names on
// PATH. The first that exists wins; null when none does (exit 4 names every place tried).
const MAC_BUNDLES = [
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  "/Applications/Chromium.app/Contents/MacOS/Chromium",
];
const PATH_NAMES = ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser"];

function onPath(name) {
  for (const dir of (process.env.PATH || "").split(path.delimiter)) {
    if (!dir) continue;
    const p = path.join(dir, name);
    try {
      fs.accessSync(p, fs.constants.X_OK);
      if (fs.statSync(p).isFile()) return p;
    } catch {}
  }
  return null;
}

function findChrome() {
  const tried = [];
  if (process.env.CV_TAILOR_CHROME) {
    tried.push(`$CV_TAILOR_CHROME=${process.env.CV_TAILOR_CHROME}`);
    return { bin: fs.existsSync(process.env.CV_TAILOR_CHROME) ? process.env.CV_TAILOR_CHROME : null, tried };
  }
  if (process.platform === "darwin") {
    for (const b of MAC_BUNDLES) {
      tried.push(b);
      if (fs.existsSync(b)) return { bin: b, tried };
    }
  }
  for (const n of PATH_NAMES) {
    tried.push(`${n} on PATH`);
    const p = onPath(n);
    if (p) return { bin: p, tried };
  }
  return { bin: null, tried };
}

function nodeTooOld() {
  const [maj, min] = process.versions.node.split(".").map(Number);
  return maj < NODE_MIN[0] || (maj === NODE_MIN[0] && min < NODE_MIN[1]);
}
// The near-blank floor (F3-08). The DNS-failure PDF extracts to ~116 characters; a complete
// render extracts about as many characters as the source shows. So the floor is a share of the
// source's own visible text, never a fixed count: a fixed 2000 refused a correct one-page CV
// built from a short ledger (~1450 characters) and blamed Chrome for it. With no source to
// compare (--extract without --source) the floor is per page. CV_TAILOR_MIN_CHARS overrides both.
const FLOOR_SHARE = 0.7;
const FLOOR_MIN = 300;
const FLOOR_PER_PAGE = 400;

// The text a reader would see in the source: comments, <head> (title, style) and scripts out,
// tags to spaces, entities to one character, whitespace folded.
function visibleText(html) {
  return html
    .replace(/<!--[\s\S]*?-->/g, " ")
    .replace(/<(head|script|style|title)\b[\s\S]*?<\/\1\s*>/gi, " ")
    .replace(/<\/?(?:span|a|strong|b|em|i|u|small|sup|sub)\b[^>]*>/gi, "")
    .replace(/<[^>]*>/g, " ")
    .replace(/&#?[a-z0-9]+;/gi, "x")
    .replace(/\s+/g, " ")
    .trim();
}

function charFloor(srcPath, pages) {
  const env = process.env.CV_TAILOR_MIN_CHARS;
  let sourceChars = null;
  if (srcPath) {
    try {
      sourceChars = visibleText(fs.readFileSync(srcPath, "utf8")).length;
    } catch {}
  }
  if (env !== undefined && env !== "" && Number.isFinite(Number(env))) {
    return { min: Number(env), from: "CV_TAILOR_MIN_CHARS", sourceChars };
  }
  if (sourceChars !== null) {
    return {
      min: Math.max(FLOOR_MIN, Math.floor(FLOOR_SHARE * sourceChars)),
      from: `${Math.round(FLOOR_SHARE * 100)}% of the source's ${sourceChars} visible characters`,
      sourceChars,
    };
  }
  const n = Math.max(1, pages || 1);
  return { min: FLOOR_PER_PAGE * n, from: `${FLOOR_PER_PAGE} per page, no source to compare`, sourceChars };
}
const LIGATURES = /[ﬀ-ﬆ]/g;

const HELP = `render.mjs - render a CV to PDF, then extract and measure its text layer

USAGE
  node render.mjs <abs-source.html> <abs-output.pdf> [options]
  node render.mjs --extract <abs-input.pdf>            [options]
  node render.mjs --check                              is a renderer available?

  Both paths MUST be absolute. A relative source path is refused: Chrome resolves it as a
  hostname, does a DNS lookup, and silently emits a 1-page ~116-character PDF that a
  source-only gate will pass. This has happened on a real run.

OPTIONS
  --extract <abs.pdf>  skip Chrome; extract and measure an existing PDF
  --check              find Chrome and pdfjs-dist, print where, render nothing; exit 0, 4 or 5
  --source <abs.html>  with --extract: the page the PDF came from, for the near-blank floor
  --floor <abs.html>   print the near-blank floor for this source as JSON; needs no Chrome
  --scratch <abs dir>  where the .txt / .lines.json land (default: $CV_TAILOR_SCRATCH, else
                       $TMPDIR/cv-tailor-<uid>). It must be a private folder: created 0700
                       when missing; an existing one must be a real folder (not a symlink) that
                       you own and no other account can write, and is tightened to 0700. Any
                       other folder is refused (exit 2); an unusable default is replaced by a
                       fresh private folder. --check and --floor use no scratch at all.
  --json               machine-readable result on stdout
  --quiet              suppress the human table (implied by --json)
  -h, --help           this text

OUTPUT FILES (never written beside the user's PDFs)
  <scratch>/<stem>.txt         text layer, one \\n per pdfjs hasEOL, \\f between pages.
                               This is the file every §6 assertion reads.
  <scratch>/<stem>.lines.json  printed lines grouped by y per page. This is how
                               "printed lines per bullet" is measured; the HTML cannot
                               answer that question.
  Both, and a PDF written into <scratch> itself (mode 0600), are written under a temporary name
  and renamed into place, so agents sharing one scratch directory never read a torn file.

BEFORE CHROME
  scripts/pagecheck.py reads the page first and refuses (exit 6) a script, frame, object, embed,
  base, link, svg or math element, an event-handler attribute, a javascript: or file: URL, and
  anything loaded from outside the page's own folder (data: images and fonts are fine). Chrome
  then prints a copy of the page, written into the scratch folder, whose Content-Security-Policy
  allows no script and no network, with every host name unresolvable, a proxy that answers
  nothing, a throwaway profile and a mock keychain, and is stopped after ${CHROME_TIMEOUT_MS / 1000} s.

EXIT CODES
  0  rendered and extracted, extraction is non-empty
  2  usage error (relative path, missing file, bad flag)
  3  extraction under the near-blank floor - the signature of the DNS-lookup failure. The
     floor is ${Math.round(FLOOR_SHARE * 100)}% of the source's visible characters (at least ${FLOOR_MIN}), or ${FLOOR_PER_PAGE} per
     page with no source; CV_TAILOR_MIN_CHARS overrides it
  4  Chrome not found, failed, or wrote no PDF
  5  pdfjs-dist could not be located or loaded, or Node is older than 22.13 (see the message)
  6  the page was refused before printing (pagecheck.py names each finding), or the check could
     not run

REQUIREMENTS
  Node >= 22.13 (pdfjs-dist 6.4.299 requires it), and Chrome or Chromium. pdfjs-dist installs
  with scripts/install-deps.sh (npm ci --omit=optional into ~/.cache/cv-tailor); no canvas
  package is needed for text extraction.

ENVIRONMENT
  CV_TAILOR_CHROME     Chrome binary. Default: the first of the macOS Google Chrome and
                       Chromium app bundles, then google-chrome, google-chrome-stable,
                       chromium, chromium-browser on PATH. On a Linux CI runner as root, point
                       it at a wrapper script that adds --no-sandbox.
  CV_TAILOR_SCRATCH    scratch directory (the same private-folder rule as --scratch)
  CV_TAILOR_MIN_CHARS  minimum acceptable extracted characters (default: derived from the
                       source, see exit code 3)
  PDFJS_PATH           absolute path to pdfjs-dist/legacy/build/pdf.mjs

pdfjs-dist is loaded only from $PDFJS_PATH, node_modules beside this script or in the plugin
folder, the cache install-deps.sh installs into, or \`npm root -g\`, and only when the file and
every folder above it up to that place are owned by you (or root) and writable by no other
account. Nothing in the scratch folder, and no node_modules folder above the plugin, is trusted.
`;

function die(code, msg) {
  process.stderr.write(`render.mjs: ${msg}\n`);
  process.exit(code);
}

// The copy Chrome prints: the source with the CSP meta and a <base> at the source's folder put
// right after a leading <!DOCTYPE> (and any comments before it), so standards mode is kept and
// the policy is in force before any element of the page is parsed.
function escAttr(v) {
  return v.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

function printCopy(src, scratch) {
  const page = fs.readFileSync(src, "utf8");
  const low = page.replace(/[A-Z]/g, (c) => c.toLowerCase());
  let at = 0;
  if (low.charCodeAt(0) === 0xfeff) at = 1;
  for (;;) {
    while (at < low.length && " \t\n\r\f".includes(low[at])) at++;
    if (!low.startsWith("<!--", at)) break;
    const e = low.indexOf("-->", at + 4);
    if (e < 0) break;
    at = e + 3;
  }
  if (low.startsWith("<!doctype", at)) {
    const e = low.indexOf(">", at);
    if (e >= 0) at = e + 1;
  }
  const base = pathToFileURL(path.dirname(path.resolve(src)) + path.sep).href;
  const inject = `<meta http-equiv="Content-Security-Policy" content="${PRINT_CSP}"><base href="${escAttr(base)}">`;
  const copy = path.join(scratch, `.print-${process.pid}-${Date.now()}-${path.basename(src).replace(/[^A-Za-z0-9_.-]/g, "_")}`);
  fs.writeFileSync(copy, page.slice(0, at) + inject + page.slice(at), { encoding: "utf8", mode: 0o600, flag: "wx" });
  return copy;
}

// pagecheck.py reads the page before Chrome does and refuses active content and anything loaded
// from outside the page's own folder (security audit B-05). It runs as its own process with
// python3 -I, so nothing in the environment or the working folder changes what it imports.
function pageCheck(src) {
  const r = spawnSync("python3", ["-I", "-B", path.join(HERE, "pagecheck.py"), src], { encoding: "utf8", timeout: 120000 });
  if (r.error) die(6, `the page check could not run (${r.error.message}); refusing to print an unchecked page.`);
  if (r.status !== 0) die(6, `${(r.stdout || "").trim()}${r.stderr ? "\n" + r.stderr.trim() : ""}`.trim() || `pagecheck exited ${r.status}`);
}

function parseArgs(argv) {
  const o = { positional: [], json: false, quiet: false, scratch: null, extract: null, check: false,
              source: null, floor: null };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "-h" || a === "--help") {
      process.stdout.write(HELP);
      process.exit(0);
    } else if (a === "--json") o.json = true;
    else if (a === "--quiet") o.quiet = true;
    else if (a === "--scratch") o.scratch = argv[++i];
    else if (a === "--extract") o.extract = argv[++i];
    else if (a === "--source") o.source = argv[++i];
    else if (a === "--floor") o.floor = argv[++i];
    else if (a === "--check") o.check = true;
    else if (a.startsWith("-")) die(2, `unknown flag ${a}`);
    else o.positional.push(a);
  }
  return o;
}

// ---------------------------------------------------------------------------
// The scratch folder holds the CV's extracted text, the staged PDF and Chrome's throwaway
// profile, and the gates trust what they read back from it. So it must be private: a fixed
// shared path (/tmp/cv-tailor on a multi-user Linux host) that another account created first
// could hand that account the CV text, or let it swap the .txt a gate reads.
// ---------------------------------------------------------------------------
const MY_UID = typeof process.getuid === "function" ? process.getuid() : null;

// Writable by another account: world-writable, or group-writable by a group other than the
// owner's private group (gid == uid, the Debian/Ubuntu user-private-group convention).
function foreignWritable(st) {
  return (st.mode & 0o002) !== 0 || ((st.mode & 0o020) !== 0 && st.gid !== st.uid);
}

// {dir} for a usable private folder at d (created 0700 when missing), else {err}.
function privateDir(d) {
  if (!d || !path.isAbsolute(d)) return { err: `must be an absolute path (got "${d}")` };
  d = path.normalize(d);
  try {
    fs.mkdirSync(path.dirname(d), { recursive: true });
    fs.mkdirSync(d, { mode: 0o700 });
  } catch (e) {
    if (e.code !== "EEXIST") return { err: `cannot create it: ${e.message}` };
  }
  let fd;
  try {
    // O_NOFOLLOW: a symlink planted at the name is refused, never followed.
    fd = fs.openSync(d, fs.constants.O_RDONLY | (fs.constants.O_DIRECTORY || 0) | (fs.constants.O_NOFOLLOW || 0));
  } catch (e) {
    return { err: e.code === "ELOOP" ? "is a symlink" : e.code === "ENOTDIR" ? "is not a folder" : e.message };
  }
  try {
    const st = fs.fstatSync(fd);
    if (!st.isDirectory()) return { err: "is not a folder" };
    if (MY_UID !== null && st.uid !== MY_UID) return { err: `belongs to another account (uid ${st.uid})` };
    if (foreignWritable(st)) return { err: `can be written by other accounts (mode ${(st.mode & 0o777).toString(8)})` };
    if (st.mode & 0o077) fs.fchmodSync(fd, 0o700);
  } finally {
    fs.closeSync(fd);
  }
  return { dir: d };
}

function scratchDir(override) {
  const explicit = override || process.env.CV_TAILOR_SCRATCH;
  if (explicit) {
    const r = privateDir(explicit);
    if (r.err) {
      die(2, `the scratch folder ${explicit} ${r.err}. Use a private folder of your own, e.g. the one ` +
             `python3 ${path.join(HERE, "cvconfig.py")} --mktemp prints.`);
    }
    return r.dir;
  }
  const base = process.env.TMPDIR || os.tmpdir();
  const d = path.join(base, MY_UID === null ? "cv-tailor" : `cv-tailor-${MY_UID}`);
  const r = privateDir(d);
  if (!r.err) return r.dir;
  // The per-user default exists but is not ours or not private: never use it. A fresh folder
  // from mkdtemp (0700, unpredictable name) holds this run's files instead.
  const fresh = fs.mkdtempSync(path.join(base, "cv-tailor-"));
  process.stderr.write(`render.mjs: ${d} ${r.err}; using the new private folder ${fresh}\n`);
  return fresh;
}

// Scratch outputs land under a temporary name and are renamed into place. A rename is atomic
// on one filesystem, so an agent sharing the scratch directory never reads a torn .txt,
// .lines.json or PDF while another one is still writing it.
function tmpName(file) {
  return path.join(path.dirname(file), `.${path.basename(file)}.${process.pid}.${Date.now()}.tmp`);
}

function writeAtomic(file, data) {
  const tmp = tmpName(file);
  // "wx": never write through a file (or symlink) that is already at the temporary name.
  fs.writeFileSync(tmp, data, { encoding: "utf8", mode: 0o600, flag: "wx" });
  fs.renameSync(tmp, file);
}

// ---------------------------------------------------------------------------
// pdfjs-dist resolution, from a fixed list of places only (never a search of $HOME, never Node's
// walk up the folders above the plugin, never a path read from the scratch folder): $PDFJS_PATH,
// this skill's node_modules, the plugin's node_modules, the cache dir install-deps.sh installs
// into, and the global npm root. A candidate is imported only when the file and every folder
// from it up to its base are owned by you (or root) and writable by no other account: the module
// runs as you, so a place another account can write is never a place to load code from.
// ---------------------------------------------------------------------------
function cacheDir() {
  const base = process.env.XDG_CACHE_HOME || path.join(os.homedir(), ".cache");
  return path.join(base, "cv-tailor");
}

const PDFJS_REL = path.join("pdfjs-dist", "legacy", "build", "pdf.mjs");

function pdfjsCandidates() {
  const out = [];
  if (process.env.PDFJS_PATH) {
    const p = path.resolve(process.env.PDFJS_PATH);
    const i = p.lastIndexOf(`${path.sep}node_modules${path.sep}`);
    out.push({ file: p, base: i > 0 ? p.slice(0, i) : path.dirname(p) });
  }
  for (const root of [HERE, path.join(HERE, ".."), cacheDir()]) {
    out.push({ file: path.join(root, "node_modules", PDFJS_REL), base: root });
  }
  out.push({ npm: true });
  return out;
}

function npmGlobalCandidate() {
  try {
    const root = execFileSync("npm", ["root", "-g"], { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"], timeout: 20000 }).trim();
    if (root && path.isAbsolute(root)) return { file: path.join(root, PDFJS_REL), base: root };
  } catch {}
  return null;
}

function ownedSafe(st) {
  return (MY_UID === null || st.uid === MY_UID || st.uid === 0) && !foreignWritable(st);
}

// The real path to import, or {why} when the candidate must not be loaded.
function trustedModule(file, base) {
  let real, realBase;
  try {
    real = fs.realpathSync(file);
    realBase = fs.realpathSync(base);
  } catch {
    return { why: "missing" };
  }
  if (real !== realBase && !real.startsWith(realBase.endsWith(path.sep) ? realBase : realBase + path.sep)) {
    return { why: `resolves outside ${realBase}` };
  }
  try {
    const st = fs.statSync(real);
    if (!st.isFile()) return { why: "not a file" };
    if (!ownedSafe(st)) return { why: `${real} is not yours or can be written by another account` };
    for (let d = path.dirname(real); ; d = path.dirname(d)) {
      if (!ownedSafe(fs.statSync(d))) return { why: `${d} is not yours or can be written by another account` };
      if (d === realBase || d === path.dirname(d)) break;
    }
  } catch (e) {
    return { why: e.message };
  }
  return { real };
}

// pdfjs warns on import when the optional canvas package is absent; text extraction never
// needs it, so those lines are dropped rather than printed into every gate report.
async function quietImport(spec) {
  const warn = console.warn, log = console.log;
  const drop = (f) => (...a) => {
    if (/napi-rs\/canvas|polyfill|DOMMatrix|Path2D|ImageData/.test(String(a[0]))) return;
    f(...a);
  };
  console.warn = drop(warn);
  console.log = drop(log);
  try {
    return await import(spec);
  } finally {
    console.warn = warn;
    console.log = log;
  }
}

async function findPdfjs() {
  const tried = [];
  const refused = [];
  for (let c of pdfjsCandidates()) {
    if (c.npm) c = npmGlobalCandidate();
    if (!c) continue;
    tried.push(c.file);
    if (!fs.existsSync(c.file)) continue;
    const t = trustedModule(c.file, c.base);
    if (!t.real) {
      refused.push(`${c.file} (${t.why})`);
      continue;
    }
    try {
      return { mod: await quietImport(pathToFileURL(t.real).href), where: t.real };
    } catch {}
  }
  return { mod: null, tried, refused };
}

function pdfjsHelp(tried, refused) {
  return (
    `cannot locate pdfjs-dist/legacy/build/pdf.mjs.\n` +
    `  Fix it one of two ways:\n` +
    `    bash ${path.join(HERE, "install-deps.sh")}   (npm ci --omit=optional into ${cacheDir()})\n` +
    `    PDFJS_PATH=/abs/path/to/node_modules/pdfjs-dist/legacy/build/pdf.mjs\n` +
    `  Tried ${tried.length} candidate paths.` +
    (refused && refused.length ? `\n  Not loaded, because another account could change it: ${refused.join("; ")}` : "")
  );
}

async function loadPdfjs() {
  if (nodeTooOld()) {
    die(5, `Node ${process.versions.node} is too old: pdfjs-dist 6.4.299 needs Node >= ${NODE_MIN.join(".")}.`);
  }
  const r = await findPdfjs();
  if (!r.mod) die(5, pdfjsHelp(r.tried, r.refused));
  return r.mod;
}

// ---------------------------------------------------------------------------
// Extraction
// ---------------------------------------------------------------------------
async function extract(pdfPath) {
  const { getDocument } = await loadPdfjs();
  const doc = await getDocument({ url: pathToFileURL(pdfPath).href, useSystemFonts: true }).promise;
  let text = "";
  const lines = [];
  for (let i = 1; i <= doc.numPages; i++) {
    const page = await doc.getPage(i);
    const content = await page.getTextContent();
    text += content.items.map((it) => it.str + (it.hasEOL ? "\n" : "")).join("") + "\n\f\n";

    // Printed lines: group items by their y translation. The .txt stream above follows
    // pdfjs hasEOL, which is close but not identical to the painted line structure.
    const rows = new Map();
    for (const it of content.items) {
      if (!it.str || !it.transform) continue;
      const y = Math.round(it.transform[5] * 2) / 2;
      let bucket = null;
      for (const k of rows.keys()) if (Math.abs(k - y) <= 1.5) bucket = k;
      if (bucket === null) {
        bucket = y;
        rows.set(y, []);
      }
      rows.get(bucket).push(it);
    }
    for (const [y, items] of [...rows.entries()].sort((a, b) => b[0] - a[0])) {
      items.sort((a, b) => a.transform[4] - b.transform[4]);
      const s = items.map((it) => it.str).join("").replace(/\s+/g, " ").trim();
      if (s) lines.push({ page: i, y, text: s });
    }
  }
  return { pages: doc.numPages, text, lines };
}

function measure(text) {
  const folded = text.replace(/\s+/g, " ");
  return {
    chars: text.length,
    foldedChars: folded.length,
    hyphenSplits: (text.match(/\w+-\n\s*\w+/g) || []).map((s) => s.replace(/\s+/g, "↵")),
    ligatures: text.match(LIGATURES) || [],
    nonAscii: [...new Set((text.match(/[^\x00-\x7F]/g) || []))],
  };
}

// ---------------------------------------------------------------------------
// Main
// ---------------------------------------------------------------------------
const opts = parseArgs(process.argv.slice(2));

if (opts.check) {
  const chrome = findChrome();
  const old = nodeTooOld();
  const pj = old ? { mod: null, tried: [] } : await findPdfjs();
  const res = {
    ok: Boolean(chrome.bin && pj.mod && !old),
    node: process.versions.node,
    chrome: chrome.bin,
    pdfjs: pj.mod ? pj.where : null,
  };
  if (opts.json) process.stdout.write(JSON.stringify(res, null, 2) + "\n");
  else {
    process.stdout.write(`render.mjs --check\n`);
    process.stdout.write(`  node     ${process.versions.node}${old ? `  TOO OLD (need >= ${NODE_MIN.join(".")})` : ""}\n`);
    process.stdout.write(`  chrome   ${chrome.bin || "NOT FOUND (tried " + chrome.tried.join(", ") + ")"}\n`);
    process.stdout.write(`  pdfjs    ${pj.mod ? pj.where : old ? "not checked (Node too old)" : "NOT FOUND"}\n`);
  }
  if (!chrome.bin) die(4, `no Chrome or Chromium found. Install one, or set CV_TAILOR_CHROME to its binary.`);
  if (old) die(5, `Node ${process.versions.node} is too old: pdfjs-dist 6.4.299 needs Node >= ${NODE_MIN.join(".")}.`);
  if (!pj.mod) die(5, pdfjsHelp(pj.tried, pj.refused));
  process.exit(0);
}

if (opts.floor) {
  if (!path.isAbsolute(opts.floor)) die(2, `--floor needs an ABSOLUTE path, got "${opts.floor}"`);
  if (!fs.existsSync(opts.floor)) die(2, `no such source file: ${opts.floor}`);
  const f = charFloor(opts.floor, 1);
  process.stdout.write(JSON.stringify({ source: opts.floor, sourceChars: f.sourceChars, minChars: f.min, from: f.from }) + "\n");
  process.exit(0);
}

const scratch = scratchDir(opts.scratch);
let pdfPath, srcPath = null;
if (opts.extract) {
  pdfPath = opts.extract;
  if (!path.isAbsolute(pdfPath)) die(2, `--extract needs an ABSOLUTE path, got "${pdfPath}"`);
  if (!fs.existsSync(pdfPath)) die(2, `no such PDF: ${pdfPath}`);
  if (opts.source) {
    if (!path.isAbsolute(opts.source)) die(2, `--source needs an ABSOLUTE path, got "${opts.source}"`);
    if (!fs.existsSync(opts.source)) die(2, `no such source file: ${opts.source}`);
  }
} else {
  if (opts.positional.length !== 2) {
    process.stderr.write(HELP);
    die(2, "need exactly <abs-source.html> <abs-output.pdf>");
  }
  [srcPath, pdfPath] = opts.positional;

  if (!path.isAbsolute(srcPath)) {
    die(
      2,
      `REFUSING a relative source path: "${srcPath}"\n` +
        `  Chrome would resolve it as a HOSTNAME, do a DNS lookup, fail, and still exit 0\n` +
        `  after writing a 1-page ~116-character PDF. A source-only gate passes that file.\n` +
        `  Pass an absolute path: ${path.resolve(srcPath)}`
    );
  }
  if (!path.isAbsolute(pdfPath)) {
    die(2, `REFUSING a relative output path: "${pdfPath}" (use ${path.resolve(pdfPath)})`);
  }
  if (!fs.existsSync(srcPath)) die(2, `no such source file: ${srcPath}`);
  if (!fs.statSync(srcPath).isFile()) die(2, `not a file: ${srcPath}`);
  pageCheck(srcPath);
  const found = findChrome();
  if (!found.bin) {
    die(4, `Chrome not found (tried ${found.tried.join(", ")}). Install Chrome or Chromium, or set CV_TAILOR_CHROME.`);
  }
  const CHROME = found.bin;

  const printed = printCopy(srcPath, scratch);
  const url = pathToFileURL(printed).href;
  if (!url.startsWith("file://")) die(2, `could not build a file:// URL from ${printed}`);

  fs.mkdirSync(path.dirname(pdfPath), { recursive: true });
  // A PDF written INTO the scratch directory (cvlib.render's default) is staged under a
  // temporary name and renamed into place like the text outputs, so a concurrent reader of
  // <scratch>/<stem>.pdf never opens a half-written file. A PDF written anywhere else goes
  // straight to its path, as before.
  const staged = path.dirname(path.resolve(pdfPath)) === path.resolve(scratch);
  const printTo = staged ? tmpName(pdfPath) + ".pdf" : pdfPath;
  if (!staged) {
    try {
      fs.rmSync(pdfPath, { force: true });
    } catch {}
  }

  // A throwaway profile and a mock keychain: Chrome must never read or prompt for the user's
  // macOS keychain ("Chrome Safe Storage") or touch their real browser profile.
  const profile = fs.mkdtempSync(path.join(scratch, "chrome-profile-"));
  const args = [...CHROME_FLAGS, `--user-data-dir=${profile}`, `--print-to-pdf=${printTo}`, url];
  const r = spawnSync(CHROME, args, { encoding: "utf8", timeout: CHROME_TIMEOUT_MS, killSignal: "SIGKILL" });
  for (const t of [profile, printed]) {
    try {
      fs.rmSync(t, { recursive: true, force: true });
    } catch {}
  }
  if (r.error && r.error.code === "ETIMEDOUT") {
    die(4, `Chrome did not finish within ${CHROME_TIMEOUT_MS / 1000} s and was stopped; no PDF was written.`);
  }
  if (r.error) die(4, `Chrome failed to start: ${r.error.message}`);
  if (!fs.existsSync(printTo)) {
    die(4, `Chrome exited ${r.status} and wrote no PDF.\n  stderr: ${(r.stderr || "").trim()}`);
  }
  if (fs.statSync(printTo).size === 0) die(4, `Chrome wrote a zero-byte PDF at ${printTo}`);
  if (staged) {
    fs.chmodSync(printTo, 0o600);
    fs.renameSync(printTo, pdfPath);
  }
}

const stem = path.basename(pdfPath).replace(/\.pdf$/i, "");
{
  const head = Buffer.alloc(5);
  const fd = fs.openSync(pdfPath, "r");
  fs.readSync(fd, head, 0, 5, 0);
  fs.closeSync(fd);
  if (head.toString("latin1") !== "%PDF-") {
    die(4, `${pdfPath} does not begin with %PDF- and is not a PDF.`);
  }
}
let pages, text, lines;
try {
  ({ pages, text, lines } = await extract(pdfPath));
} catch (e) {
  die(4, `pdfjs could not read ${pdfPath}: ${e && e.message ? e.message : e}`);
}
const m = measure(text);
const floor = charFloor(srcPath || opts.source, pages);

const txtPath = path.join(scratch, `${stem}.txt`);
const linesPath = path.join(scratch, `${stem}.lines.json`);
writeAtomic(txtPath, text);
writeAtomic(linesPath, JSON.stringify({ pdf: pdfPath, source: srcPath, pages, lines }, null, 1));

const result = {
  ok: m.chars >= floor.min,
  minChars: floor.min,
  floorFrom: floor.from,
  source: srcPath,
  pdf: pdfPath,
  txt: txtPath,
  lines: linesPath,
  pages,
  chars: m.chars,
  printedLines: lines.length,
  hyphenSplits: m.hyphenSplits,
  ligatures: m.ligatures.length,
  nonAscii: m.nonAscii,
};

if (opts.json) {
  process.stdout.write(JSON.stringify(result, null, 2) + "\n");
} else if (!opts.quiet) {
  const w = (k, v) => process.stdout.write(`  ${k.padEnd(16)} ${v}\n`);
  process.stdout.write(`render.mjs ${srcPath ? "rendered" : "extracted"} ${path.basename(pdfPath)}\n`);
  w("pages", pages);
  w("chars", m.chars);
  w("printed lines", lines.length);
  w("hyphen splits", m.hyphenSplits.length + (m.hyphenSplits.length ? `  ${m.hyphenSplits.join(" ")}` : ""));
  w("ligatures", m.ligatures.length + (m.ligatures.length ? `  ${[...new Set(m.ligatures)].join(" ")}` : ""));
  w("non-ascii", m.nonAscii.length ? m.nonAscii.map((c) => JSON.stringify(c)).join(" ") : "none");
  w("txt", txtPath);
  w("lines.json", linesPath);
}

if (!result.ok) {
  die(
    3,
    `extraction is only ${m.chars} chars, under the near-blank floor of ${floor.min} ` +
      `(${floor.from}).\n` +
      `  A page that never loaded extracts ~116 chars on one near-blank page; a complete render\n` +
      `  extracts about what the source shows. Open the PDF: if it is blank or cut off, check that\n` +
      `  the source path was absolute and the file:// URL resolved. If it is complete and correct,\n` +
      `  re-run with CV_TAILOR_MIN_CHARS=<a number below ${m.chars}> and say so in the report.`
  );
}

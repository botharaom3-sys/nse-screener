const { JSDOM } = require("jsdom"); const fs = require("fs");
const SITE = process.argv[2], ROOT = process.argv[3];
const html = fs.readFileSync(ROOT + "/free/site/index.html", "utf8");
function run(name, { now, hash, map = {} }) {
  return new Promise((res) => {
    const FIXED = Date.parse(now);
    const dom = new JSDOM(html, { url: "https://x.github.io/nse-screener/#" + hash, runScripts: "dangerously", pretendToBeVisual: true,
      beforeParse(w) { const R = w.Date; class FD extends R { constructor(...a) { if (a.length === 0) super(FIXED); else super(...a); } static now() { return FIXED; } } w.Date = FD; w.scrollTo = () => {};
        w.fetch = (u) => { let n = u.replace(/\?.*$/, ""); if (map[n]) n = map[n]; const f = SITE + "/" + n; return fs.existsSync(f) ? Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(JSON.parse(fs.readFileSync(f))), text: () => Promise.resolve("") }) : Promise.resolve({ ok: false, status: 404, json: () => Promise.resolve(null), text: () => Promise.resolve("") }); }; } });
    const errs = []; dom.window.addEventListener("error", (e) => errs.push(e.message));
    setTimeout(() => { const D = dom.window.document; res({ name, errs, D, text: D.getElementById("app").textContent.replace(/\s+/g, " ") }); }, 700); });
}
let fails = 0;
const T = (ok, msg) => { if (!ok) fails++; console.log((ok ? "PASS " : "FAIL ") + msg); };
const rows = (D, title) => { const s = [...D.querySelectorAll("section")].find((x) => x.textContent.includes(title)); return s ? s.querySelectorAll(".tw > table > tbody > tr").length : -1; };
(async () => {
  const MON = "2026-12-14T05:40:00Z", SAT = "2026-12-12T05:40:00Z";
  let r = await run("live", { now: MON, hash: "intraday", map: { "data/intraday.json": "data/intraday_live.json" } });
  T(!r.errs.length && /LIVE VERIFIED/.test(r.text) && rows(r.D, "Intraday calls") === 1, "LIVE VERIFIED shows the call (rows=" + rows(r.D, "Intraday calls") + ")");
  r = await run("delayed", { now: MON, hash: "intraday", map: { "data/intraday.json": "data/intraday_delayed.json" } });
  T(!r.errs.length && /DELAYED DATA/.test(r.text) && !/LIVE VERIFIED/.test(r.text.replace(/Statuses:.*$/, "")) && rows(r.D, "Intraday calls") === 1, "DELAYED DATA is labelled as delayed, never as live, and still shows the call");
  r = await run("stale", { now: MON, hash: "intraday", map: { "data/intraday.json": "data/intraday_stale.json" } });
  T(!r.errs.length && /STALE DATA/.test(r.text) && /NO VERIFIED SIGNAL/.test(r.text) && rows(r.D, "Intraday calls") === 0, "STALE DATA (50 min old, live limit 20) hides the calls and says NO VERIFIED SIGNAL");
  T(/Review only: 1 call/.test(r.text), "   the withheld call is kept in a review-only list");
  r = await run("closed", { now: SAT, hash: "intraday", map: { "data/intraday.json": "data/intraday_yesterday.json" } });
  T(!r.errs.length && /END-OF-DAY DATA/.test(r.text) && /NO VERIFIED SIGNAL/.test(r.text) && rows(r.D, "Intraday calls") === 0, "market closed: calls from the last session are expired, not shown as actionable");
  r = await run("error", { now: MON, hash: "intraday", map: { "data/intraday.json": "data/intraday_live.json", "data/meta.json": "data/meta_err.json" } });
  T(!r.errs.length && /DATA ERROR/.test(r.text) && rows(r.D, "Intraday calls") === 0, "a data error in the last scan withholds the calls even though fresh-looking data exists");
  r = await run("equity", { now: MON, hash: "equity", map: { "data/swing.json": "data/swing_fresh.json" } });
  const plan = [...r.D.querySelectorAll("section")].find((x) => x.textContent.includes("Monday plan")); const prow = plan ? [...plan.querySelectorAll(".tw > table > tbody > tr")].map((tr) => tr.textContent.replace(/\s+/g, " ")) : [];
  T(!r.errs.length, "equity page renders without script errors (" + (r.errs.length ? r.errs : "none") + ")");
  T(prow.some((x) => /FRESHCO/.test(x) && /PAPER ONLY/.test(x)) && prow.some((x) => /OLDCO/.test(x) && /EXPIRED/.test(x)), "Monday plan: a current idea is judged, an idea past its 3-day window is EXPIRED and given no rules");
  T(prow.some((x) => /OLDCO/.test(x) && /signal window ended on 09 Dec/.test(x)), "   the expiry date is stated (04 Dec + 3 trading days = 09 Dec)");
  r = await run("equity-stale", { now: MON, hash: "equity", map: { "data/swing.json": "data/swing_stale.json" } });
  T(!r.errs.length && /STALE DATA/.test(r.text) && !/STALECO/.test(r.text), "a swing result a week old is STALE: its ideas are not shown at all");
  r = await run("market", { now: MON, hash: "market", map: { "data/intraday.json": "data/intraday_live.json", "data/swing.json": "data/swing_fresh.json", "data/backtest.json": "data/backtest_ev.json", "data/journal.json": "data/journal_ev.json", "data/options.json": "data/options_old.json" } });
  const ev = [...r.D.querySelectorAll("section")].find((x) => x.textContent.includes("Evidence board")); const erow = ev ? [...ev.querySelectorAll(".tw > table > tbody > tr")].map((tr) => tr.textContent.replace(/\s+/g, " ")) : [];
  T(!r.errs.length && erow.length === 4, "evidence board lists NR7, RANGE, PULLBACK and ORB (" + erow.length + " rows; errors: " + (r.errs.length ? r.errs : "none") + ")");
  const row = (n) => erow.find((x) => x.startsWith(n)) || "";
  T(/FAILED: do not trade/.test(row("NR7")), "NR7: back-test NOT PASSED on 1,037 trades -> FAILED");
  T(/UNPROVEN: 62 more trades needed/.test(row("RANGE")), "RANGE: 38 trades -> UNPROVEN, 62 more needed");
  T(/PROVEN SO FAR/.test(row("PULLBACK")) && /3 of 5 years|4 of 5 years/.test(row("PULLBACK")), "PULLBACK: passed + 34 forward trades averaging +0.2R -> PROVEN SO FAR; year stability shown");
  T(/UNPROVEN/.test(row("ORB")) && /none: free data is too short/.test(row("ORB")), "ORB: intraday has no back-test, judged by forward trades only, still UNPROVEN");
  T(!/9\.00R/.test(ev ? ev.textContent : ""), "the ALTERED trade (9.0R) does not feed the evidence board");
  T(/Daily history behind the swing screen: 400 stocks checked, 3 left out/.test(r.text) && /SPLITCO/.test(r.text) && /27 left out/.test(r.text), "data health shows how many stocks were left out of the screen and the back-test, with an example");
  T(/Option calls/.test(r.text) && /UNVERIFIED|BUILT/.test(r.text), "data health lists option calls");
  r = await run("journal", { now: MON, hash: "journal", map: { "data/journal.json": "data/journal_ev.json", "data/backtest.json": "data/backtest_ev.json" } });
  T(!r.errs.length && /JOURNAL INTEGRITY ALERT/.test(r.text) && /The journal was restarted/.test(r.text), "journal shows the integrity alert and the restart notice");
  T(/MISSED ENTRY/.test(r.text) && /ENTRY PENDING/.test(r.text) && /ACTIVE/.test(r.text) && /TARGET HIT/.test(r.text) && /STOP-LOSS HIT/.test(r.text) && /ALTERED/.test(r.text), "journal uses the proper status names (MISSED ENTRY, ENTRY PENDING, ACTIVE, TARGET HIT, STOP-LOSS HIT) and marks ALTERED rows");
  console.log(fails ? "FAILED: " + fails : "ALL PAGE CHECKS PASSED");
  process.exit(fails ? 1 : 0);
})();

"""Same-evening NAV prices straight from the fund companies' own websites.

The SEC Open Data feed runs 2-3 business days behind (and sometimes stops for a week),
while each fund company (บลจ.) posts its prices on its own site the same evening.
This script opens each company's price page in a hidden browser, reads every price table
and matches the rows to the fund classes already known from the SEC.

Prices found here are "preliminary": the SEC's official price replaces them as soon as
it arrives. Every price is checked against the fund's last SEC price, and anything more
than 30% away is thrown out, so a page that changes its layout can't put a wrong number
on the site.

    python fastnav.py collect          # normal run: updates data/fast/navs.json
    python fastnav.py collect --probe  # also saves page snapshots to probe/ for checking

Each company can be switched off in SOURCES below (enabled: False).
"""
import datetime as dt
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).parent
DATA = ROOT / "data"
FAST = DATA / "fast"
PROBE = ROOT / "probe"
BKK = dt.timezone(dt.timedelta(hours=7))

# "amc" must match the company name used in data/funds.json
SOURCES = [
    {"key": "krungsri", "amc": "Krungsri", "enabled": True,
     "urls": ["https://www.krungsriasset.com/TH/Nav", "https://www.krungsriasset.com/EN/Nav"]},
    {"key": "kasset", "amc": "Kasikorn", "enabled": True,
     "urls": ["https://www.kasikornasset.com/kasset/th/mutual-fund/nav/Pages/index.aspx"], "pages": True},
    # SCBAM shows automated visitors an error page instead of its site, so it stays off
    {"key": "scbam", "amc": "Scb", "enabled": False,
     "urls": ["https://www.scbam.com/th/fund/nav/"]},
    {"key": "bblam", "amc": "Bbl", "enabled": True,
     "urls": ["https://www.bangkokbank.com/th/personal/save-and-invest/mutual-funds/fund-prices"], "names": True},
    {"key": "ktam", "amc": "Krung Thai", "enabled": True,
     "urls": ["https://smarttrade.ktam.co.th/smarttrade/smarttradeweb/index.php?page=mutualfund"]},
    # KKPAM answers "403 Forbidden" to automated visitors, so it stays off
    {"key": "kkpam", "amc": "Kiatnakin Phatra", "enabled": False,
     "urls": ["https://am.kkpfg.com/th/home"]},
]

MAX_JUMP = 0.30          # reject prices more than 30% away from the last SEC price
KEEP_DAYS = 21           # forget preliminary prices older than this


def log(*a):
    print(*a, flush=True)


def read(p, default=None):
    try:
        return json.loads(Path(p).read_text())
    except Exception:
        return default


def write(p, obj):
    Path(p).parent.mkdir(parents=True, exist_ok=True)
    Path(p).write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))


def norm(code):
    return re.sub(r"[\s​]+", "", (code or "").upper())


# ---------------------------------------------------------------- fund code index

def norm_th(name):
    t = re.sub(r"\*+|\s+|\u200b", "", name or "")
    t = re.sub(r"^(กองทุนเปิด|กองทุนรวม|กองทุน)", "", t)
    return t


def code_index():
    """{amc: {normalised code: (pid, cls)}} plus the last SEC price of every class."""
    funds = (read(DATA / "funds.json") or {"funds": []})["funds"]
    idx = {}
    for f in funds:
        m = idx.setdefault(f.get("amc", ""), {})
        classes = list((f.get("classes") or {}).keys())
        for c in classes:
            if c != "main":
                m[norm(c)] = (f["id"], c)
        if f.get("abbr"):
            m.setdefault(norm(f["abbr"]), (f["id"], classes[0] if len(classes) == 1 else "main"))
        if f.get("th") and len(classes) == 1:  # matching by Thai name, only when there's one class
            m.setdefault("TH:" + norm_th(f["th"]), (f["id"], classes[0]))
    last = {}
    for fp in sorted((DATA / "daily").glob("*.json"))[-30:]:
        day = read(fp) or {}
        for pid, cls, nav, *_ in day.get("rows", []):
            last[f"{pid}|{cls}"] = (day["date"], nav)
    # a fund whose only SEC class is "main" is reported under its abbreviation
    for m in idx.values():
        for k, (pid, cls) in list(m.items()):
            if f"{pid}|{cls}" not in last and f"{pid}|main" in last and cls != "main" and len([1 for v in m.values() if v[0] == pid]) == 1:
                m[k] = (pid, "main")
    return idx, last


# ---------------------------------------------------------------- reading tables

TH_MONTHS = {m: i + 1 for i, m in enumerate(["ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."])}
TH_MONTHS.update({m: i + 1 for i, m in enumerate(["มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน", "กรกฎาคม", "สิงหาคม", "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม"])})
EN_MONTHS = {m: i + 1 for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}


def fix_year(y):
    y = int(y)
    if y < 100:
        y += 2500 if y > 50 else 2000
    return y - 543 if y > 2400 else y


def parse_date(text):
    t = text or ""
    m = re.search(r"\b(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})\b", t)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), fix_year(m.group(3))
        try:
            return dt.date(y, mo, d).isoformat()
        except ValueError:
            return None
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", t)
    if m:
        return m.group(0)
    m = re.search(r"\b(\d{1,2})\s+([A-Za-z]{3})[a-z]*\.?,?\s+(\d{4})\b", t) or re.search(r"\b([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2}),?\s+(\d{4})\b", t)
    if m:
        a, b, y = m.groups()
        d, mon = (a, b) if a.isdigit() else (b, a)
        if mon.lower() in EN_MONTHS:
            try:
                return dt.date(fix_year(y), EN_MONTHS[mon.lower()], int(d)).isoformat()
            except ValueError:
                return None
    for name, mo in sorted(TH_MONTHS.items(), key=lambda x: -len(x[0])):
        m = re.search(r"(\d{1,2})\s*" + re.escape(name) + r"\s*(\d{2,4})", t)
        if m:
            try:
                return dt.date(fix_year(m.group(2)), mo, int(m.group(1))).isoformat()
            except ValueError:
                return None
    return None


NUM = re.compile(r"^-?[\d,]*\.\d{2,}$")
NAV_HEAD = re.compile(r"(nav\s*/\s*unit|nav\s*per|^nav$|unit\s*price|มูลค่าหน่วยลงทุน|มูลค่าต่อหน่วย|ราคาต่อหน่วย|nav\s*\(|^nav\b)", re.I)
NOT_NAV_HEAD = re.compile(r"(ทรัพย์สินสุทธิ|net\s*asset\s*value|aum|เปลี่ยนแปลง|change|%)", re.I)


def to_num(s):
    s = (s or "").strip().replace(",", "")
    try:
        return float(s)
    except ValueError:
        return None


DATE_ANY = re.compile(r"\d{1,2}\s*(" + "|".join(re.escape(m) for m in sorted(TH_MONTHS, key=len, reverse=True)) + r")\s*\d{2,4}|\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4}")


def rows_from_tables(tables, codes, page_date, names=False):
    """tables: [[ [cell text, …] per row ], …] → {code: (date, nav)} and a count of rows seen."""
    out, seen = {}, 0
    for t in tables:
        head, nav_col = None, None
        for cells in t:
            cells = [re.sub(r"\s+", " ", c or "").strip() for c in cells]
            if not any(cells):
                continue
            # a header row: names a NAV column and holds no fund code
            if any(NAV_HEAD.search(c) and not NOT_NAV_HEAD.search(c) for c in cells) and not any(NUM.match(c) for c in cells):
                head = cells
                nav_col = next((i for i, c in enumerate(cells) if NAV_HEAD.search(c) and not NOT_NAV_HEAD.search(c)), None)
                continue
            seen += 1
            code = None
            for c in cells[:3]:
                for tok in [c] + c.split(" ")[:2]:
                    if norm(tok) in codes:
                        code = norm(tok)
                        break
                if code:
                    break
            if not code and names:
                for c in cells[:3]:
                    k = "TH:" + norm_th(DATE_ANY.sub("", c))
                    if k in codes:
                        code = k
                        break
            if not code:
                continue
            date = next((d for d in (parse_date(c) for c in cells) if d), None) or page_date
            nav = None
            if nav_col is not None and head:
                col = nav_col - max(0, len(head) - len(cells))  # rows under a merged first cell are shorter
                if 0 <= col < len(cells):
                    nav = to_num(cells[col])
            if nav is None:  # no header: the first price-looking number after the code
                for c in cells[1:]:
                    if NUM.match(c) and not parse_date(c):
                        v = to_num(c)
                        if v and v < 100000:
                            nav = v
                            break
            if date and nav and nav > 0:
                if code not in out or date > out[code][0]:
                    out[code] = (date, nav)
    return out, seen


def click_pages(page):
    """Click through every page number under each table (KAsset shows 5-10 funds per page)."""
    extra, pagers = [], page.locator("[class*=pag] a, [class*=pag] button, [class*=pag] li")
    labels = []
    try:
        for i in range(min(pagers.count(), 400)):
            t = (pagers.nth(i).inner_text(timeout=2000) or "").strip()
            if re.fullmatch(r"\d{1,2}", t) and t != "1":
                labels.append(i)
    except Exception:
        pass
    for i in labels:
        try:
            pagers.nth(i).click(timeout=4000)
            time.sleep(1.2)
            extra += page.evaluate(JS_TABLES)
        except Exception:
            pass
    log(f"   clicked {len(labels)} page numbers")
    if not labels:
        info = page.evaluate("""() => [...document.querySelectorAll('*')].filter(e => e.children.length === 0 && e.innerText && e.innerText.trim() === '2')
          .slice(0, 4).map(e => e.parentElement.parentElement.outerHTML.slice(0, 700))""")
        tail = page.evaluate("""() => { const t = document.querySelector('.table-blocking__table'); return t ? t.outerHTML.slice(-1500) : ''; }""")
        log("   table end html:", re.sub(r"\s+", " ", tail))
        html = page.content()
        log("   html size", len(html), "fund-code mentions", len(re.findall(r"K-[A-Z0-9]", html)),
            "scripts with data:", [m.start() for m in re.finditer(r"(var|let|const)\s+\w*(data|nav|fund)\w*\s*=\s*[\[{]", html, re.I)][:10])
    return extra


JS_TABLES = """() => [...document.querySelectorAll('table')].map(t =>
  [...t.querySelectorAll('tr')].map(r => [...r.querySelectorAll('th,td')].map(c => c.innerText)))"""

JS_PAGE_DATE = r"""() => { const t = document.body ? document.body.innerText : "";
  const m = t.match(/(ข้อมูล\s*ณ\s*วันที่|as of|information as of|ประกาศ\s*ณ\s*วันที่|daily nav)[^\n]{0,40}/i); return m ? m[0] : ""; }"""

JS_LINKS = r"""() => [...document.querySelectorAll('a')].map(a => [a.innerText.trim().slice(0,80), a.href])
  .filter(([t,h]) => /nav|มูลค่าหน่วย|ราคาหน่วย|ราคากองทุน|fund-price|fundprice/i.test(t + ' ' + h)).slice(0, 60)"""


def collect(probe=False):
    from playwright.sync_api import sync_playwright

    idx, last = code_index()
    store = read(FAST / "navs.json", {"navs": {}})
    navs = store.get("navs", {})
    report = {"run": dt.datetime.now(BKK).isoformat(timespec="minutes"), "sources": {}}
    if probe:
        PROBE.mkdir(exist_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        for src in SOURCES:
            r = report["sources"].setdefault(src["key"], {"amc": src["amc"], "enabled": src["enabled"]})
            if not src["enabled"]:
                r["status"] = "switched off"
                continue
            codes = idx.get(src["amc"], {})
            found, seen, errors = {}, 0, []
            for n, url in enumerate(src["urls"]):
                ctx = browser.new_context(locale="th-TH", viewport={"width": 1366, "height": 900})
                page = ctx.new_page()
                jsons, feed_dates = [], []
                page.on("request", lambda req, fd=feed_dates: fd.append(m.group(0)) if (m := re.search(r"\d{2}/\d{2}/\d{4}$", req.url)) and "Price" in req.url else None)
                if probe:
                    def on_resp(resp, jsons=jsons):
                        try:
                            ct = resp.headers.get("content-type", "")
                            if ("json" in ct or "javascript" not in ct and resp.request.resource_type in ("xhr", "fetch")) and len(jsons) < 40:
                                body = resp.text()
                                jsons.append({"url": resp.url, "status": resp.status, "type": ct, "size": len(body), "start": body[:3000]})
                        except Exception:
                            pass
                    page.on("response", on_resp)
                try:
                    resp = page.goto(url, wait_until="domcontentloaded", timeout=60000)
                    status = resp.status if resp else None
                    try:
                        page.wait_for_load_state("networkidle", timeout=30000)
                    except Exception:
                        pass
                    for _ in range(6):  # some pages fill tables as you scroll
                        page.mouse.wheel(0, 4000)
                        time.sleep(0.7)
                    tables = page.evaluate(JS_TABLES)
                    if src.get("pages"):
                        tables += click_pages(page)
                    page_date = parse_date(page.evaluate(JS_PAGE_DATE)) or (parse_date(feed_dates[-1]) if feed_dates else None)
                    got, s = rows_from_tables(tables, codes, page_date, names=src.get("names", False))
                    seen += s
                    for k, v in got.items():
                        if k not in found or v[0] > found[k][0]:
                            found[k] = v
                    log(f"[{src['key']}] {url} → HTTP {status}, {len(tables)} tables, {s} rows, {len(got)} matched")
                    if probe:
                        stem = f"{src['key']}-{n}"
                        (PROBE / f"{stem}.html").write_text(page.content())
                        page.screenshot(path=str(PROBE / f"{stem}.png"), full_page=False)
                        write(PROBE / f"{stem}-tables.json", tables[:30])
                        write(PROBE / f"{stem}-network.json", jsons)
                        write(PROBE / f"{stem}-links.json", page.evaluate(JS_LINKS))
                        (PROBE / f"{stem}-text.txt").write_text(page.evaluate("() => document.body ? document.body.innerText : ''")[:60000])
                        write(PROBE / f"{stem}-meta.json", {"url": url, "final_url": page.url, "status": status, "page_date": page_date})
                        if len(got) < 100:  # print what the page held, to help fix the reader
                            log(f"---- {stem} final URL {page.url} page date {page_date}")
                            for t in tables[:6]:
                                for row in t[:4]:
                                    log("   row:", " | ".join(re.sub(r"\s+", " ", c)[:40] for c in row)[:300])
                            for j in jsons:
                                if j["size"] > 300:
                                    log(f"   data {j['status']} {j['size']}B {j['url'][:160]}")
                                    log("      ", re.sub(r"\s+", " ", j["start"][:500 if "FundPrice" not in j["url"] else 1500]))
                            for t, h in page.evaluate(JS_LINKS)[:25]:
                                log("   link:", t[:50], h[:150])
                            log("   text:", re.sub(r"\s+", " ", page.evaluate("() => document.body ? document.body.innerText : ''"))[:1200])
                except Exception as e:
                    errors.append(f"{url}: {str(e)[:200]}")
                    log(f"[{src['key']}] {url} → ERROR {str(e)[:200]}")
                finally:
                    ctx.close()

            # check every price against the fund's last SEC price, then keep the newer ones
            ok, rejected, newer = 0, [], 0
            for code, (date, nav) in found.items():
                pid, cls = codes[code]
                key = f"{pid}|{cls}"
                sec = last.get(key)
                if not sec:
                    rejected.append(f"{code}: no SEC history")
                    continue
                if abs(nav / sec[1] - 1) > MAX_JUMP:
                    rejected.append(f"{code}: {nav} vs SEC {sec[1]}")
                    continue
                ok += 1
                if date > sec[0]:
                    navs.setdefault(key, {})[date] = [nav, src["key"]]
                    newer += 1
            dates = sorted(d for d, _ in found.values())
            r.update({"status": "ok" if ok else ("blocked or empty" if not seen else "no matches"),
                      "rows_seen": seen, "matched": len(found), "accepted": ok, "newer_than_sec": newer,
                      "newest_date": dates[-1] if dates else None, "rejected": rejected[:15], "errors": errors})
            log(f"[{src['key']}] {r['status']}: {ok} prices accepted, {newer} newer than SEC, newest {r['newest_date']}")
        browser.close()

    # drop preliminary prices the SEC has caught up with, or that are too old
    cutoff = (dt.datetime.now(BKK).date() - dt.timedelta(days=KEEP_DAYS)).isoformat()
    for key in list(navs):
        sec_date = (last.get(key) or ("", 0))[0]
        navs[key] = {d: v for d, v in navs[key].items() if d > sec_date and d >= cutoff}
        if not navs[key]:
            del navs[key]
    write(FAST / "navs.json", {"updated": report["run"], "navs": navs})
    write(FAST / "report.json", report)
    log(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "collect":
        collect(probe="--probe" in sys.argv)
    else:
        print(__doc__)

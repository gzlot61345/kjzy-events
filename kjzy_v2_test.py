"""V2 experiment: retain existing valid listings and independently collect candidates.
Never writes SC_Events.html or deploys. All new rows are experimental.
"""
import json, re, html
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo
from collections import Counter
from kjzy_expiration_preview import CalendarParser, final_day
from kjzy_shared_collector import main as collect

PAC = ZoneInfo("America/Los_Angeles")
TRUSTED = {"KJZY Community Calendar", "Green Music Center — Official Events",
"Luther Burbank Center for the Arts — Official Events", "Santa Rosa Symphony"}
def norm(s):
    return re.sub(r"[\W_]+", " ", html.unescape(s).casefold()).strip()

def parse_date(value):
    if re.fullmatch(r"\d{8}", value):
        return datetime.strptime(value, "%Y%m%d").date(), ""
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return date.fromisoformat(value), ""
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    # Midnight UTC often encodes a calendar date, not an actual local time.
    # Hold ambiguous records rather than silently shifting them.
    if dt.utcoffset() is not None and dt.utcoffset().total_seconds() == 0 and dt.hour == dt.minute == dt.second == 0:
        raise ValueError("ambiguous UTC midnight")
    if dt.tzinfo:
        dt = dt.astimezone(PAC)
    return dt.date(), dt.strftime("%I:%M %p").lstrip("0")

def baseline(content, today):
    p = CalendarParser(content)
    p.feed(content)
    rows = []
    expired = 0
    for a,b,y,m in p.events:
        block = content[a:b]
        label = re.search(r'<div class="date">([^<]+)</div>', block)
        title = re.search(r'<div class="event-name">\s*<a[^>]*>(.*?)</a>', block,re.S)
        if not label or not title or not y or not m:
            raise ValueError("Unrecognized existing listing")
        label = html.unescape(label[1])
        end = final_day(label,y,m)
        if end and end < today:
            expired += 1
            continue
        first = re.match(r"\d{1,2}",label)
        start = date(y,m,int(first[0])) if first else date(y,m,1)
        rows.append({"title":html.unescape(re.sub("<[^>]+>","",title[1])),
                     "date":start.isoformat(),"end":end.isoformat() if end else None,
                     "label":label,"block":block,"source":"retained master"})
    return rows, expired, len(p.events)

def main():
    today = datetime.now(PAC).date()
    master = Path("SC_Events.html")
    original = master.read_text()
    retained, expired, original_count = baseline(original,today)
    collect()
    sources = json.loads(Path("kjzy_shared_collector_report.json").read_text())["sources"]
    # Add calendar-specific API pilots independently of generic page access.
    from kjzy_all_sources_probe import pilot
    for source in sources:
        if source["source"] not in ("Luther Burbank Center for the Arts — Official Events", "Happening in Sonoma County"):
            continue
        for p in pilot(source):
            print("V2 API PILOT", source["source"], p["endpoint"], p["status"], p.get("count",0), p.get("error",""))
            for e in p["events"]:
                if not e.get("timezone") or not isinstance(e.get("venue"),str):
                    continue
                try:
                    dt = datetime.fromisoformat(e["start_date"])
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=ZoneInfo(e["timezone"]))
                    source["events"].append({"title":html.unescape(e["title"]), "start_date":dt.isoformat(),
                        "event_url":e["url"],"venue":e["venue"],"format":"official_calendar_api"})
                except (ValueError,TypeError,KeyError,AttributeError):
                    continue
        source["candidate_count"] = len(source["events"])
        if source["events"]:
            source["status"] = "candidates_found"
    # Use the station's existing direct single-date extractor, not JSON-LD.
    from kjzy_final_addition_review import Existing, trusted_community_rows
    station = next(s for s in sources if s["source"] == "KJZY Community Calendar")
    try:
        existing = Existing()
        existing.feed(original)
        for e in trusted_community_rows(existing):
            if e["final_status"] != "ready_for_manual_publication_review":
                continue
            dt = datetime.strptime(e["date"]+" "+e["time_pacific"], "%Y-%m-%d %I:%M %p").replace(tzinfo=PAC)
            station["events"].append({"title":e["title"],"start_date":dt.isoformat(),
                "venue":e["location"],"event_url":e["url"],"format":"station_direct"})
        station["candidate_count"] = len(station["events"])
        if station["events"]:
            station["status"] = "candidates_found"
    except Exception as exc:
        station["errors"].append("Direct station import: "+str(exc))
    additions, held, stats = [], [], []
    keys = {(norm(r["title"]),r["date"]) for r in retained}
    for source in sources:
        counts = Counter()
        name = source["source"]
        for e in source["events"]:
            try:
                title = e["title"].strip()
                day, time = parse_date(e["start_date"])
                url = e.get("event_url") or ""
                venue = e.get("venue") or ""
                if day < today:
                    counts["expired"] += 1
                    continue
                if not title or not venue or urlsplit(url).scheme not in ("https","http") or not urlsplit(url).hostname:
                    raise ValueError("missing title, venue or usable link")
                if e.get("recurrence_rule"):
                    raise ValueError("recurrence needs expansion")
                key = (norm(title),day.isoformat())
                if key in keys:
                    counts["exact_title_date_duplicate"] += 1
                    continue
                if any(norm(r["title"]) == key[0] and r["end"] and r["date"] <= key[1] <= r["end"] for r in retained):
                    raise ValueError("existing range overlap")
                if name not in TRUSTED:
                    raise ValueError("third-party candidate: review required")
                end = day
                if e.get("end_date"):
                    end,_ = parse_date(e["end_date"])
                    if end < day:
                        raise ValueError("reversed range")
                    if end != day:
                        raise ValueError("multi-day semantics need adapter")
                if not time:
                    time = "Time not supplied"
                additions.append({"title":title,"date":day.isoformat(),"end":end.isoformat(),
                                  "venue":venue,"time":time,"url":url,"source":name})
                keys.add(key)
                counts["preview_additions"] += 1
            except (ValueError,TypeError,KeyError,AttributeError) as exc:
                counts["held"] += 1
                held.append({"source":name,"reason":str(exc),"record":e})
        stats.append({"source":name,"status":source["status"],"records":source["candidate_count"],
                      "errors":source["errors"],"counts":dict(counts)})
    out = Path("v2-output")
    out.mkdir(exist_ok=True)
    report = {"production_unchanged":True,"date":today.isoformat(),"original":original_count,
              "expired":expired,"retained":len(retained),"additions":len(additions),
              "preview_total":len(retained)+len(additions),"sources":stats,"held":held,
              "new_rows":additions,"limitations":["Existing collector reused as initial adapter layer",
              "No complete coverage claim; station ranges, CitySpark and Tourism adapters pending",
              "Exact title/date dedup only; similar titles and multiple showtimes need review"]}
    (out/"report.json").write_text(json.dumps(report,indent=2,ensure_ascii=False))
    esc = html.escape
    rows = []
    for r in retained:
        rows.append((r["date"],r["block"]))
    for r in additions:
        rows.append((r["date"],f'<div class="event"><div class="date">{esc(r["date"])}</div><div><a href="{esc(r["url"],quote=True)}">{esc(r["title"])}</a><div>{esc(r["venue"])} • {esc(r["time"])} • V2 candidate</div></div></div>'))
    # Standalone preview, not the production template.
    body = []
    for day,block in sorted(rows,key=lambda x:x[0]):
        body.append(f'<section><small>{esc(day)}</small>{block}</section>')
    (out/"calendar-preview.html").write_text('<!doctype html><html lang="en"><meta charset="utf-8"><title>KJZY V2 test</title><style>body{font:16px system-ui;max-width:900px;margin:2rem auto;padding:1rem}section{border-bottom:1px solid #ddd;padding:12px}.event{display:flex;gap:16px}.date{font-weight:bold}a{color:#5b2a86}</style><h1>KJZY V2 — experimental preview</h1><p>Not published. '+str(report["preview_total"])+' listings.</p>'+''.join(body)+'</html>')
    assert master.read_text() == original
    print(json.dumps({k:v for k,v in report.items() if k not in ("held","new_rows","sources")}))
    for s in stats:
        print(s["source"],s["status"],s["records"],s["counts"])
if __name__ == "__main__":
    main()

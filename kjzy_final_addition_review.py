"""Read-only final date-aware duplicate and source-page checks for KJZY additions."""
import html
import json
import re
from collections import Counter
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

from kjzy_candidate_review import canonical_url, normalize, similarity
from kjzy_expiration_preview import final_day, MONTHS

class Existing(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.year = None
        self.month = None
        self.heading = None
        self.head_parts = []
        self.depth = 0
        self.event_depth = None
        self.date_depth = None
        self.title_anchor = False
        self.events = []
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = a.get("class", "").split()
        if tag in ("h2", "h3") and ("year" in classes or "month" in classes):
            self.heading = "year" if "year" in classes else "month"
            self.head_parts = []
        if tag == "div":
            self.depth += 1
            if "event" in classes and self.event_depth is None:
                self.event_depth = self.depth
                self.current = {"year": self.year, "month": self.month, "date_label": "", "title": "", "url": ""}
            elif self.event_depth is not None and "date" in classes:
                self.date_depth = self.depth
        if tag == "a" and self.event_depth is not None and self.current.get("url", "") == "":
            self.current["url"] = a.get("href", "")
            self.title_anchor = True
    def handle_data(self, data):
        if self.heading:
            self.head_parts.append(data)
        if self.date_depth is not None:
            self.current["date_label"] += data
        if self.title_anchor:
            self.current["title"] += data
    def handle_endtag(self, tag):
        if tag in ("h2", "h3") and self.heading:
            value = "".join(self.head_parts).strip()
            if self.heading == "year" and value.isdigit():
                self.year = int(value)
            if self.heading == "month":
                self.month = MONTHS.get(value)
            self.heading = None
        if tag == "a":
            self.title_anchor = False
        if tag == "div":
            if self.depth == self.date_depth:
                self.date_depth = None
            if self.depth == self.event_depth:
                self.events.append(self.current)
                self.event_depth = None
            self.depth -= 1

def same_date(existing, candidate_date):
    year, month = existing["year"], existing["month"]
    if not year or not month:
        return True  # Uncertain: avoid approving duplicate
    try:
        target = date.fromisoformat(candidate_date)
    except ValueError:
        return True
    label = existing["date_label"].strip().replace("-", "–")
    end = final_day(label, year, month)
    if end is None:
        return True
    start_match = re.match(r"^(\d{1,2})", label)
    start = date(year, month, int(start_match.group(1))) if start_match else date(year, month, 1)
    return start <= target <= end


def trusted_community_rows(calendar):
    """Import explicit single-date listener listings from the station itself."""
    from kjzy_community_calendar_discovery import CalendarParser, URL, DATE, TIME
    from urllib.request import Request, urlopen
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    today = datetime.now(ZoneInfo("America/Los_Angeles")).date()
    with urlopen(Request(URL, headers={"User-Agent": "Mozilla/5.0"}), timeout=25) as response:
        if urlsplit(response.url).hostname not in ("kjzy.com", "www.kjzy.com"):
            raise ValueError("Unexpected community calendar redirect")
        raw = response.read(2000001)
    if len(raw) > 2000000:
        raise ValueError("Community calendar exceeds size limit")
    parser = CalendarParser()
    parser.feed(raw.decode("utf-8", errors="replace"))
    tokens = parser.tokens
    headings = [i for i,t in enumerate(tokens) if t["heading"]]
    rows = []
    for n,i in enumerate(headings):
        before = tokens[max((headings[n-1]+1 if n else 0), i-5):i]
        labels = [t["text"] for t in before]
        dates = [s for s in labels if DATE.fullmatch(s) or s.lower() == "today"]
        times = [s for s in labels if TIME.fullmatch(s)]
        title = tokens[i]["text"]
        if not dates:
            continue
        if len(dates) != 1 or any(s.lower() in ("thru","through","to") for s in labels):
            print("KJZY TRUSTED RANGE NEEDS DATE EXTRACTION:", title)
            continue
        if not times:
            print("KJZY TRUSTED TIME NOT PROVIDED:", title)
            continue
        label = dates[0]
        if label.lower() == "today":
            day = today
        else:
            m = re.search(r"([A-Za-z]+)\s+(\d{1,2})", label)
            if not m:
                continue
            month = datetime.strptime(m.group(1).title(), "%B").month
            options = []
            for year in (today.year-1, today.year, today.year+1):
                try:
                    d = date(year, month, int(m.group(2)))
                    if "," in label and d.strftime("%a").lower() != label.split(",")[0].lower():
                        continue
                    if today <= d <= today + timedelta(days=366):
                        options.append(d)
                except ValueError:
                    pass
            if len(options) != 1:
                print("KJZY TRUSTED DATE UNRESOLVED:", title, label)
                continue
            day = options[0]
        end = headings[n+1] if n+1 < len(headings) else len(tokens)
        section = tokens[i+1:end]
        location = ""
        link = URL
        for j,t in enumerate(section):
            s = t["text"]
            if s.lower().startswith("location:"):
                location = s.split(":",1)[1].strip() or (section[j+1]["text"] if j+1 < len(section) else "")
            if s.lower().rstrip(":") == "website":
                for a in section[j:j+5]:
                    if (a.get("href") or "").startswith("https://"):
                        link = a["href"]
                        break
        if not location:
            print("KJZY TRUSTED LOCATION NOT PROVIDED:", title)
            continue
        time = datetime.strptime(times[-1].split("-")[0].strip().upper(), "%I:%M %p").strftime("%I:%M %p").lstrip("0")
        candidate = {"source":"KJZY Community Calendar", "title":title, "url":link,
                     "date":day.isoformat(), "location":location, "time_pacific":time,
                     "status":"trusted_station_source", "verification_method":"station_published"}
        duplicate = any(same_date(e,candidate["date"]) and
                        (similarity(e["title"],title)>=0.78 or
                         (link != URL and canonical_url(e["url"])==canonical_url(link)))
                        for e in calendar.events)
        candidate["final_status"] = "hold_possible_duplicate" if duplicate else "ready_for_manual_publication_review"
        rows.append(candidate)
    print("KJZY TRUSTED SINGLE-DATE RECORDS:", len(rows))
    return rows


def main():
    calendar = Existing()
    calendar.feed(Path("SC_Events.html").read_text(encoding="utf-8"))
    addition = json.loads(Path("kjzy_addition_preview.json").read_text(encoding="utf-8"))
    verified = json.loads(Path("kjzy_event_page_verification.json").read_text(encoding="utf-8"))
    approved_pages = {(row["url"], row["date"]): row for row in verified["events"] if row["status"] == "page_metadata_matches"}
    rows = []
    for candidate in addition["events"]:
        if candidate["status"] != "needs_event_page_verification":
            continue
        key = (candidate["url"], candidate["date"])
        if key not in approved_pages:
            rows.append({**candidate, "final_status": "hold_page_not_verified"})
            continue
        matches = []
        for existing in calendar.events:
            if canonical_url(existing["url"]) == canonical_url(candidate["url"]):
                matches.append({"title": existing["title"], "reason": "same_link"})
            elif same_date(existing, candidate["date"]) and similarity(existing["title"], candidate["title"]) >= 0.78:
                matches.append({"title": existing["title"], "reason": "similar_title_on_overlapping_date"})
        status = "hold_possible_duplicate" if matches else "ready_for_manual_publication_review"
        rows.append({**candidate, "final_status": status, "matching_existing_events": matches[:5]})
    try:
        trusted = trusted_community_rows(calendar)
        for candidate in trusted:
            if any(r["final_status"] == "ready_for_manual_publication_review" and r["date"] == candidate["date"] and similarity(r["title"], candidate["title"]) >= .78 for r in rows):
                candidate["final_status"] = "hold_possible_duplicate"
            rows.append(candidate)
    except Exception as exc:
        print("KJZY TRUSTED IMPORT FAILED:", str(exc))
    counts = dict(Counter(r["final_status"] for r in rows))
    result = {"read_only": True, "calendar_events_checked": len(calendar.events), "status_counts": counts, "events": rows,
              "note": "No geographic exclusion for Novato or San Francisco. Ready for manual review is NOT authorization for automatic publishing."}
    Path("kjzy_final_addition_review.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("KJZY DATE-AWARE ADDITION SAFETY REVIEW")
    print("Calendar listings compared:", len(calendar.events))
    print("Results:", json.dumps(counts, sort_keys=True))
    for row in rows:
        print("REVIEW:", row["final_status"], "|", row["date"], "|", row["title"])
    print("READ ONLY. NO CALENDAR CHANGES.")

if __name__ == "__main__":
    main()

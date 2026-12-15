import json, re
from datetime import datetime, date
import requests
from bs4 import BeautifulSoup
from icalendar import Calendar
from playwright.sync_api import sync_playwright

TODAY = date.today().isoformat()
EVENTS = []

def add_event(start, end, title, venue, url):
    start = start[:10]
    end = (end or start)[:10]
    if end < TODAY or not title:
        return
    d1, d2 = date.fromisoformat(start), date.fromisoformat(end)
    label = str(d1.day) if d1 == d2 else (f"{d1.day}–{d2.day}" if d1.month == d2.month else f"{d1.strftime('%b')} {d1.day}–{d2.strftime('%b')} {d2.day}")
    EVENTS.append({
        "start": start,
        "end": end,
        "label": label,
        "title": " ".join(title.split()),
        "venue": " ".join(venue.split()),
        "url": url
    })

# 1 & 2: Direct iCal feeds (Luther Burbank Center & Sonoma Media Group)
ICAL_SOURCES = [
    ("https://lutherburbankcenter.org" + "/events/?ical=1", "Luther Burbank Center — Santa Rosa"),
    ("https://sonomamediagroup.com" + "/events/?ical=1", "Sonoma County")
]

for ical_url, default_venue in ICAL_SOURCES:
    try:
        cal = Calendar.from_ical(requests.get(ical_url, timeout=20).text)
        for comp in cal.walk("VEVENT"):
            s = comp.get("dtstart").dt
            e = comp.get("dtend").dt if comp.get("dtend") else s
            s_str = s.strftime("%Y-%m-%d") if hasattr(s, "strftime") else str(s)
            e_str = e.strftime("%Y-%m-%d") if hasattr(e, "strftime") else str(e)
            add_event(
                s_str,
                e_str,
                str(comp.get("summary", "")),
                str(comp.get("location", default_venue)) or default_venue,
                str(comp.get("url", ical_url))
            )
    except Exception as ex:
        print("iCal error:", ical_url, ex)

# 3: Green Music Center (Static HTML)
GMC_URL = "https://gmc.sonoma.edu" + "/all-events/"
try:
    soup = BeautifulSoup(requests.get(GMC_URL, timeout=20).text, "html.parser")
    for card in soup.select("h3"):
        a = card.find("a")
        if a and a.get("href"):
            txt = card.parent.get_text(" ", strip=True)
            m = re.search(r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+(\d{1,2})", txt)
            if m:
                yr = datetime.now().year
                dt = datetime.strptime(f"{m.group(1)} {m.group(2)} {yr}", "%b %d %Y").date()
                if dt < date.today():
                    dt = dt.replace(year=yr + 1)
                add_event(dt.isoformat(), dt.isoformat(), a.get_text(strip=True), "Green Music Center — Rohnert Park", a["href"])
except Exception as ex:
    print("GMC error:", ex)

# 4-8: JS Widgets & KJZY Pages via Headless Chromium
JS_SOURCES = [
    ("https://kjzy.com" + "/events/community-calendar", "KJZY Community Calendar"),
    ("https://kjzy.com" + "/local-events", "KJZY Local Events"),
    ("https://pressdemocrat.com" + "/events/#!/", "Sonoma County"),
    ("https://norcalpublicmedia.org" + "/arts-culture/event-calendar#!/", "North Bay"),
    ("https://happeningsonomacounty.com" + "/", "Sonoma County")
]

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page()
    for url, fallback_venue in JS_SOURCES:
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(4500)
            links = page.eval_on_selector_all(
                "a[href]",
                "els => els.map(e => ({t: e.innerText.trim(), h: e.href, p: e.parentElement ? e.parentElement.innerText : ''}))"
            )
            for item in links:
                if len(item["t"]) < 6 or len(item["t"]) > 110:
                    continue
                m = re.search(r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2})(?:,\s*(202\d))?", item["p"])
                if m:
                    yr = int(m.group(3)) if m.group(3) else datetime.now().year
                    dt = datetime.strptime(f"{m.group(1)[:3]} {m.group(2)} {yr}", "%b %d %Y").date()
                    if not m.group(3) and dt < date.today():
                        dt = dt.replace(year=yr + 1)
                    add_event(dt.isoformat(), dt.isoformat(), item["t"], fallback_venue, item["h"])
        except Exception as ex:
            print("Playwright error:", url, ex)
    browser.close()

# Deduplicate and sort
seen, unique = set(), []
for ev in sorted(EVENTS, key=lambda x: (x["start"], x["title"].lower())):
    key = (ev["start"], re.sub(r"\W+", "", ev["title"].lower())[:28])
    if key not in seen:
        seen.add(key)
        unique.append(ev)

with open("v2/events.json", "w", encoding="utf-8") as f:
    json.dump({"updated": datetime.now().strftime("%B %d, %Y"), "events": unique}, f, indent=2)
print(f"Saved {len(unique)} events.")

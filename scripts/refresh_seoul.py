"""Build the Seoul-area reptile directory from reviewed listings and official event pages."""

import argparse
import json
import os
import re
import sys
import tempfile
from datetime import date, datetime, timedelta
from functools import cache
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.robotparser import RobotFileParser
from zoneinfo import ZoneInfo

from refresh_tokyo import Page, SourceError, check, parse_date, require_https, stable_checks
from seoul_shop_candidates import MEMBER_DIRECTORY, MEMBER_HOST, shop_candidates

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "v2" / "seoul.json"
EDITORIAL = ROOT / "scripts" / "seoul_editorial.json"
SEOUL_ZONE = ZoneInfo("Asia/Seoul")
AT_SCHEDULE = "https://litt.ly/at_center"
PADONG_SCHEDULE = "https://padongexpo.com/fair-schedule"
SOURCE_HOSTS = {"litt.ly", "padongexpo.com", MEMBER_HOST}
USER_AGENT = "Anole-Directory/1.0 (+https://github.com/waynedwkim/anole-data)"
MAX_RESPONSE = 2_000_000
MAX_EVENTS = 12
HISTORY = timedelta(days=60)
REPTILE = re.compile(r"파충류|렙타일|reptile", re.IGNORECASE)
STATUS = {"행사 취소": "cancelled", "개최 취소": "cancelled",
          "행사 연기": "postponed", "개최 연기": "postponed"}
AT_ANNOUNCEMENT = re.compile(
    r"(?P<year>20\d\d)\s+(?P<title>.+?)\s+"
    r"(?P<month>\d{1,2})\.(?P<day>\d{1,2})\([월화수목금토일]\)"
    r"(?:\s*[-~–]\s*(?P<endmonth>\d{1,2})\.(?P<endday>\d{1,2})\([월화수목금토일]\))?"
    r",\s*(?P<hall>제\s?[12]\s?전시장)"
    r"(?:\s*[\[(]?(?P<notice>행사 취소|개최 취소|행사 연기|개최 연기)[\])]?)?"
)
PADONG_DATES = re.compile(
    r"(?P<year>20\d\d)\.(?P<month>\d{1,2})\.(?P<day>\d{1,2})"
    r"(?:\s*[-~–]\s*(?:(?P<endmonth>\d{1,2})\.)?(?P<endday>\d{1,2}))?"
)
# The venue alias must match the organizer's detail page. Address evidence is
# published separately because the organizer only publishes the venue name.
VENUES = {
    "송도컨벤시아": ("인천 연수구 / Yeonsu, Incheon",
                 "인천광역시 연수구 센트럴로 123",
                 "Songdo ConvensiA, Incheon",
                 "https://www.songdoconvensia.com/page/summary.do"),
    "일산 킨텍스 6홀": ("경기 고양시 / Goyang, Gyeonggi",
                   "경기도 고양시 일산서구 킨텍스로 217-60",
                   "KINTEX Hall 6, Goyang",
                   "https://www.data.go.kr/data/15112017/fileData.do"),
}
OUTSIDE_PILOT = {"부산벡스코 4AB"}
VENUE_COORDINATES = {
    "서울특별시 서초구 강남대로 27": (37.467138, 127.039582,
        "https://english.visitseoul.net/attractions/aT-Center/ENP029561"),
    "인천광역시 연수구 센트럴로 123": (37.388982, 126.646181,
        "https://english.visitkorea.or.kr/svc/whereToGo/locIntrdn/rgnContentsView.do?menuSn=351&vcontsId=92020"),
}
SOURCES = (("kr-event-at-", "aT Center"), ("kr-event-padong-", "PaDong"))
FETCH_ERRORS = (OSError, SourceError, ValueError)


def source_parts(url):
    parsed = urlsplit(url)
    check(require_https(url) and parsed.hostname in SOURCE_HOSTS, "Unsupported source URL")
    return parsed


class SourceRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check(source_parts(newurl).hostname == source_parts(req.full_url).hostname,
              "Official source redirected to another host")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(url, media):
    source_parts(url)
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": media, "Accept-Encoding": "identity"})
    with build_opener(SourceRedirects()).open(request, timeout=15) as response:
        check(response.headers.get_content_type() == media, "Unexpected source content type")
        body = response.read(MAX_RESPONSE + 1)
        check(len(body) <= MAX_RESPONSE, "Oversized source response")
        return body.decode(response.headers.get_content_charset() or "utf-8")


@cache
def robots(host):
    rules = RobotFileParser()
    try:
        rules.parse(download(f"https://{host}/robots.txt", "text/plain").splitlines())
    except HTTPError as error:
        if error.code != 404:
            raise
        rules.parse(["User-agent: *", "Disallow:"])
    return rules


@cache
def fetch(url):
    host = source_parts(url).hostname
    check(robots(host).can_fetch(USER_AGENT, url), f"robots.txt disallows {url}")
    return Page(download(url, "text/html"))


def date_span(match):
    year = int(match["year"])
    month = int(match["month"])
    day = int(match["day"])
    end_month = int(match["endmonth"] or month)
    end_year = year + (month == 12 and end_month == 1)
    start = date(year, month, day)
    end = date(end_year, end_month, int(match["endday"] or day))
    check(start <= end <= start + timedelta(days=7), "Unrecognized event date range")
    return start, end


def occurrence(ident, title, venue, dates, url, source, today, status="scheduled"):
    area, address, venue_en, address_source = venue
    row = {
        "id": ident, "name": title, "venue": venue_en[0], "venueEN": venue_en[1],
        "area": area, "address": address, "addressSourceURL": address_source,
        "startDate": dates[0].isoformat(), "endDate": dates[1].isoformat(),
        "url": url, "sourceURL": source, "checkedAt": today.isoformat(),
        "status": status, "participants": [],
    }
    if coordinates := VENUE_COORDINATES.get(address):
        latitude, longitude, source_url = coordinates
        row.update(latitude=latitude, longitude=longitude, coordinateSourceURL=source_url)
    return row


def at_events(read, today):
    page = read(AT_SCHEDULE)
    headings = {node.text() for node in page.nodes("h2")}
    check({"지금 aT센터에는 무슨 일이?", "더 많은 행사,이벤트,박람회 보러가기"} <= headings,
          "aT Center announcements format changed")
    rows = []
    for link in page.nodes("a"):
        label = link.text()
        if not REPTILE.search(label):
            continue
        match = AT_ANNOUNCEMENT.fullmatch(label)
        check(match is not None, "aT Center reptile announcement format changed")
        target = link.attrs.get("href", "")
        booking = re.fullmatch(r"https://booking\.naver\.com/booking/5/bizes/(\d+)", target)
        poster = re.fullmatch(
            r"https://www\.at\.or\.kr/ac/event/acko311200/posterView\.action\?eventId=(\d+)", target,
        )
        check(booking or poster, "Unrecognized link for aT Center event")
        token = booking[1] if booking else f"poster-{poster[1]}"
        hall = match["hall"].replace(" ", "")
        venue = (
            "서울 서초구 / Seocho, Seoul", "서울특별시 서초구 강남대로 27",
            (f"양재 aT센터 {hall}", f"Yangjae aT Center Hall {hall[1]}"),
            "https://www.at.or.kr/contents/acko331100/view.action",
        )
        name = f"{match['year']} {match['title']}"
        rows.append(occurrence(f"kr-event-at-{token}", name, venue, date_span(match),
                               target, AT_SCHEDULE, today, STATUS.get(match["notice"], "scheduled")))
    check(len(rows) <= MAX_EVENTS, "Too many aT Center announcements")
    return rows


def padong_links(page):
    check(any(node.text() == "Upcoming Events" for node in page.nodes("strong")),
          "PaDong event gallery format changed")
    links = {}
    for link in page.nodes("a"):
        for caption in link.nodes("div"):
            if "_txt_wrap" not in caption.attrs.get("class", "").split():
                continue
            title = next((node.text() for node in caption.nodes("h5")), "")
            if not REPTILE.search(title):
                continue
            url = urljoin(PADONG_SCHEDULE, link.attrs.get("href", ""))
            check(re.fullmatch(r"https://padongexpo\.com/[a-z0-9][a-z0-9-]{0,70}", url),
                  "Unrecognized PaDong event link")
            check(url not in links or links[url] == title, "Conflicting PaDong event titles")
            links[url] = title
    check(0 < len(links) <= MAX_EVENTS, "PaDong event gallery is empty or changed")
    return links


def padong_event(page, title, url, today):
    def content(tag):
        return [element.text() for node in page.nodes("div") if node.attrs.get("doz_type") == "text"
                for element in node.nodes(tag)]

    normalized_title = "".join(title.split())
    headings = {heading for heading in content("h3") if "".join(heading.split()) == normalized_title}
    check(len(headings) == 1, "PaDong detail title does not match its gallery")
    texts = content("p")
    matched = {line for line in texts if line in VENUES or line in OUTSIDE_PILOT}
    check(len(matched) == 1, "Missing or unknown PaDong venue; review the detail page")
    name = matched.pop()
    if name in OUTSIDE_PILOT:
        return None
    date_labels = {line for line in texts if PADONG_DATES.fullmatch(line)}
    check(len(date_labels) == 1, "Missing or ambiguous date on PaDong detail")
    dates = date_span(PADONG_DATES.fullmatch(date_labels.pop()))
    notices = {STATUS[line] for line in texts if line in STATUS}
    check(len(notices) <= 1, "Conflicting PaDong event notices")
    area, address, venue_en, address_source = VENUES[name]
    venue = (area, address, (name, venue_en), address_source)
    event_id = f"kr-event-padong-{urlsplit(url).path[1:]}"
    return occurrence(event_id, headings.pop(), venue, dates, url, url, today,
                      next(iter(notices), "scheduled"))


def padong_events(read, today, warn):
    links = padong_links(read(PADONG_SCHEDULE))
    rows = []
    successful_details = 0
    for url, title in links.items():
        try:
            row = padong_event(read(url), title, url, today)
        except FETCH_ERRORS as error:
            warn(f"PaDong: kept prior entry for {url} ({error})")
            continue
        successful_details += 1
        if row is not None:
            rows.append(row)
    check(successful_details > 0, "No PaDong event detail could be validated")
    return rows


def require_text(row, keys):
    for key in keys:
        check(isinstance(row.get(key), str) and 0 < len(row[key].strip()) <= 500,
              f"Invalid {key} in {row.get('id')}")


def validate(snapshot):
    check(snapshot.get("schemaVersion") == 1 and type(snapshot.get("revision")) is int
          and snapshot["revision"] > 0, "Invalid Seoul schema or revision")
    updated = parse_date(snapshot["updatedAt"])
    check(isinstance(snapshot["listings"], list) and isinstance(snapshot["events"], list),
          "Invalid Seoul snapshot collections")
    ids = set()
    for row in [*snapshot["listings"], *snapshot["events"]]:
        ident = row.get("id")
        check(isinstance(ident, str) and re.fullmatch(r"kr-[a-z0-9-]{1,96}", ident) and ident not in ids,
              "Bad or duplicate Seoul ID")
        ids.add(ident)
        check(parse_date(row["checkedAt"]) <= updated and require_https(row.get("url"))
              and require_https(row.get("sourceURL")), f"Invalid source or check date for {ident}")
        require_text(row, ("name", "area"))
    participants = {row["id"] for row in snapshot["listings"] if row["kind"] != "clinic"}
    for row in snapshot["listings"]:
        check(row["kind"] in {"shop", "breeder", "clinic"}, "Invalid listing kind")
        require_text(row, ("summaryEN", "summaryKO"))
        for key in ("species", "aliases"):
            values = row[key]
            check(isinstance(values, list) and all(isinstance(value, str) and 0 < len(value.strip()) <= 100
                  for value in values) and len(values) == len(set(values)), f"Invalid listing {key}")
        if "contactURL" in row:
            check(require_https(row["contactURL"])
                  and row.get("contactScope") in {"general", "existing", "information"}, "Invalid contact")
        else:
            check("contactScope" not in row, "Contact scope without public URL")
        if "address" in row:
            require_text(row, ("address",))
            check(row["kind"] != "breeder", "A breeder address requires a separately reviewed public storefront")
        if "phone" in row:
            check(row["kind"] == "clinic" and isinstance(row["phone"], str)
                  and re.fullmatch(r"\+82[1-9]\d{7,9}", row["phone"]), "Invalid Korean clinic phone")
        check("businessEmail" not in row, "Unreviewed Seoul listing field")
        if "featured" in row:
            check(type(row["featured"]) is bool and row["kind"] == "breeder"
                  and row.get("contactScope") == "general", "Invalid featured breeder")
        check(not {"latitude", "longitude", "coordinateSourceURL"} & row.keys(), "Unreviewed coordinates")
    for row in snapshot["events"]:
        require_text(row, ("venue", "address"))
        check(require_https(row.get("addressSourceURL")), "Missing event address evidence")
        start, end = parse_date(row["startDate"]), parse_date(row["endDate"])
        check(start <= end <= start + timedelta(days=7), "Invalid event date range")
        check(row["status"] in {"scheduled", "cancelled", "postponed"}, "Invalid event status")
        roster = row["participants"]
        check(isinstance(roster, list) and len(roster) == len(set(roster)) and set(roster) <= participants
              and (not roster or require_https(row.get("rosterURL"))), "Invalid event roster")
        if {"latitude", "longitude", "coordinateSourceURL"} & row.keys():
            coordinates = (row.get("latitude"), row.get("longitude"), row.get("coordinateSourceURL"))
            check(coordinates == VENUE_COORDINATES.get(row["address"]), "Unrecognized event coordinates")


def refresh(previous, editorial, read, today, warn):
    prior_events = {row["id"]: row for row in previous["events"]}
    events = {ident: row for ident, row in prior_events.items() if parse_date(row["endDate"]) >= today - HISTORY}
    collectors = (lambda: at_events(read, today), lambda: padong_events(read, today, warn))
    successes = 0
    for (prefix, name), collect in zip(SOURCES, collectors, strict=True):
        try:
            found = collect()
            ids = {row["id"] for row in found}
            check(len(ids) == len(found) and all(ident.startswith(prefix) for ident in ids),
                  "Unexpected or duplicate event IDs")
        except FETCH_ERRORS as error:
            warn(f"{name}: kept prior events ({error})")
            continue
        successes += 1
        for row in found:
            end = parse_date(row["endDate"])
            if end < today - HISTORY:
                continue
            ident = row["id"]
            prior = prior_events.get(ident)
            if prior and end < today and {**row, "checkedAt": prior["checkedAt"]} == prior:
                events[ident] = prior
            else:
                events[ident] = stable_checks(prior, row)
        # An item missing from a rotating notice board is inconclusive.
        # Keep its last confirmation and date rather than refresh or cancel it.
    check(successes > 0, "Every Seoul event source failed. Retained the published feed")
    collections = {
        "listings": sorted(editorial["listings"], key=lambda row: row["id"]),
        "events": sorted(events.values(), key=lambda row: (row["startDate"], row["id"])),
    }
    if previous["revision"] == 0:
        check(collections["listings"] and collections["events"], "Initial Seoul feed needs listings and events")
    if all(rows == previous[key] for key, rows in collections.items()):
        return previous
    snapshot = {"schemaVersion": 1, "revision": previous["revision"] + 1, "updatedAt": today.isoformat(),
                **collections}
    validate(snapshot)
    return snapshot


def write_snapshot(snapshot):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=OUTPUT.parent,
                                     delete=False) as handle:
        temp = Path(handle.name)
        try:
            with handle:
                json.dump(snapshot, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            temp.replace(OUTPUT)
        finally:
            temp.unlink(missing_ok=True)


def store_review(read, listings, warn):
    try:
        return shop_candidates(read(MEMBER_DIRECTORY), listings)
    except FETCH_ERRORS as error:
        warn(f"Storefront review source unavailable ({error})")
        return []


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="validate the snapshot without fetching sources")
    mode.add_argument("--dry-run", action="store_true", help="collect and compare without writing the snapshot")
    options = parser.parse_args()
    previous = json.loads(OUTPUT.read_text(encoding="utf-8")) if OUTPUT.exists() else {
        "revision": 0, "listings": [], "events": [],
    }
    if previous["revision"] or options.check:
        validate(previous)
    editorial = json.loads(EDITORIAL.read_text(encoding="utf-8"))
    if options.check:
        check(previous["listings"] == sorted(editorial["listings"], key=lambda row: row["id"]),
              "Reviewed listings differ from the published snapshot")
        print(f"Seoul revision {previous['revision']} is valid")
        return
    warnings = []

    def warn(message):
        warnings.append(message)
        print(message, file=sys.stderr)

    today = datetime.now(SEOUL_ZONE).date()
    snapshot = refresh(previous, editorial, fetch, today, warn)
    candidates = store_review(fetch, snapshot["listings"], warn)
    changed = snapshot != previous
    if changed and not options.dry_run:
        write_snapshot(snapshot)
    action = "would update" if changed and options.dry_run else "updated" if changed else "unchanged"
    upcoming = sum(row["status"] == "scheduled" and parse_date(row["endDate"]) >= today
                   for row in snapshot["events"])
    result = (f"Seoul revision {snapshot['revision']} ({action}): {len(snapshot['listings'])} listings, "
              f"{upcoming} upcoming events, {len(candidates)} storefront candidates, "
              f"{len(warnings)} source warnings.")
    print(result)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write("\n".join([result, *(f"- {warning}" for warning in warnings), ""]))
            if candidates:
                handle.write("\n### Storefront candidates pending review\n\n")
                handle.write(f"[Association membership directory]({MEMBER_DIRECTORY})\n\n")
                for item in candidates:
                    detail = f" — {item['url']}" if item["url"] else ""
                    handle.write(f"- {item['name']} · {item['region']} · {item['id']}{detail}\n")


if __name__ == "__main__":
    main()

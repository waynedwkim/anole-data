"""Refresh the Tokyo directory from bounded, first-party HTML sources."""

import argparse
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from functools import cache
from hashlib import sha256
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.robotparser import RobotFileParser

from tokyo_coordinates import add_venue_coordinates


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "v2/tokyo.json"
EDITORIAL = ROOT / "scripts/tokyo_editorial.json"
USER_AGENT = "AnoleDirectoryBot/1.0 (+https://waynedwkim.github.io/anole-data/support.html)"
JRS = "https://www.rep-japan.co.jp/jrs/"
TOUREP = "https://www.tourep.jp/overview.html"
BUS = "https://aquariumbus.com/event/"
EXPO = "https://reptile-expo-jp.com/"
KENNY = "https://www.kenny-exotic.com/shops/"
HACHIKURA = "https://hachikura.com/contact/"
TAITO = "東京都立産業貿易センター 台東館"
TAITO_ADDRESS = "東京都台東区花川戸2-6-5"
TOKYO_ZONE = timezone(timedelta(hours=9))
ALLOWED_HOSTS = {urlsplit(url).hostname for url in (JRS, TOUREP, BUS, EXPO, KENNY, HACHIKURA)}
MAX_RESPONSE = 2 * 1024 * 1024
VOID = set("area base br col embed hr img input link meta param source track wbr".split())
SKIP = {"script", "style", "template", "noscript"}


class SourceError(ValueError):
    """Expected fetch failure or unsupported source format."""


class RosterPending(SourceError):
    """The organizer has not published a roster for the current occurrence."""


def check(condition, message):
    if not condition:
        raise SourceError(message)


def plain(value):
    return " ".join(unicodedata.normalize("NFKC", value).split())


def require_https(url):
    if not isinstance(url, str) or any(character.isspace() for character in url):
        return False
    try:
        parsed = urlsplit(url)
        return parsed.scheme == "https" and bool(parsed.hostname) and not parsed.username and not parsed.password and parsed.port in (None, 443)
    except ValueError:
        return False


def require_source(url):
    check(require_https(url) and urlsplit(url).hostname in ALLOWED_HOSTS, "URL outside official source allowlist")


class OfficialRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, url):
        require_source(url)
        check(urlsplit(url).hostname == urlsplit(request.full_url).hostname, "Redirect changed official host")
        return super().redirect_request(request, fp, code, message, headers, url)


def download(url, media):
    require_source(url)
    opener = build_opener(OfficialRedirects())
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": media})
    with opener.open(request, timeout=20) as response:
        check(response.headers.get_content_type() == media, f"Unexpected type from {url}")
        body = response.read(MAX_RESPONSE + 1)
        check(len(body) <= MAX_RESPONSE, f"Oversized response from {url}")
        return body.decode(response.headers.get_content_charset() or "utf-8", errors="strict")


@cache
def robots(host):
    parser = RobotFileParser()
    try:
        parser.parse(download(f"https://{host}/robots.txt", "text/plain").splitlines())
    except HTTPError as error:
        if error.code != 404:
            raise
        parser.parse(["User-agent: *", "Disallow:"])
    return parser


@cache
def fetch(url):
    require_source(url)
    check(robots(urlsplit(url).hostname).can_fetch(USER_AGENT, url), f"robots.txt disallows {url}")
    return Page(download(url, "text/html"))


@dataclass
class Element:
    tag: str
    attrs: dict = field(default_factory=dict)
    children: list = field(default_factory=list)
    parent: "Element | None" = field(default=None, repr=False, compare=False)

    def nodes(self, *tags):
        for node in self.children:
            if isinstance(node, Element) and node.tag not in SKIP:
                if not tags or node.tag in tags:
                    yield node
                yield from node.nodes(*tags)

    def raw_text(self):
        if self.tag in SKIP:
            return ""
        return "".join(child if isinstance(child, str) else child.raw_text() for child in self.children)

    def text(self):
        return plain(self.raw_text())


class Page(HTMLParser):
    def __init__(self, source):
        super().__init__(convert_charrefs=True)
        self.root = Element("document")
        self.current = self.root
        self.feed(source)
        self.close()

    def handle_starttag(self, tag, attrs):
        node = Element(tag, dict(attrs), parent=self.current)
        self.current.children.append(node)
        if tag in {"br", "li", "p", "h1", "h2", "h3", "tr", "td", "th"}:
            node.children.append("\n")
        if tag not in VOID:
            self.current = node

    def handle_endtag(self, tag):
        node = self.current
        while node.parent:
            if node.tag == tag:
                self.current = node.parent
                if tag in {"li", "p", "td", "th"}:
                    self.current.children.append("\n")
                return
            node = node.parent

    def handle_data(self, data):
        self.current.children.append(data)

    def nodes(self, *tags):
        return self.root.nodes(*tags)


def cells(row):
    return [node for node in row.children if isinstance(node, Element) and node.tag in {"th", "td"}]


def table_fields(page):
    fields = {}
    for row in page.nodes("tr"):
        columns = cells(row)
        if len(columns) == 2 and columns[0].tag == "th":
            fields.setdefault(columns[0].text(), columns[1])
    return fields


DATE_JA = re.compile(r"(20\d{2})年\s*(\d{1,2})月\s*(\d{1,2})日")
END_DAY = re.compile(r"^(?:[月火水木金土日]曜日|\([月火水木金土日](?:曜(?:日)?)?\))?\s*[・、~〜～–-]\s*(?:(\d{1,2})月\s*)?(\d{1,2})日")


def japanese_dates(text):
    match = DATE_JA.search(text)
    check(match, "Missing Japanese event date")
    start = date(*map(int, match.groups()))
    last = END_DAY.match(text[match.end():])
    if not last:
        return start, start
    month, day = last.groups()
    end_month = int(month) if month else start.month
    end = date(start.year + (end_month < start.month), end_month, int(day))
    check(start <= end <= start + timedelta(days=7), "Unreasonable event length")
    return start, end


def event_status(text):
    if re.search(r"(?:開催|イベント)\s*(?:を\s*)?(?:は\s*)?(?:中止|キャンセル)|【中止】|\[中止\]", text):
        return "cancelled"
    if re.search(r"(?:開催|イベント)\s*(?:を\s*)?(?:は\s*)?延期|【延期】|\[延期\]", text):
        return "postponed"
    return "scheduled"


def event(ident, name, venue, address, dates, url, today, status="scheduled"):
    start, end = dates
    occurrence = {
        "id": ident, "name": name, "venue": venue, "address": address,
        "startDate": start.isoformat(), "endDate": end.isoformat(),
        "url": url, "checkedAt": today.isoformat(), "status": status, "participants": [],
    }
    add_venue_coordinates(occurrence)
    return occurrence


JRS_PAGES = {
    "gymex": ("gymex/", "ジャパンレプタイルズショー in 東京 GYM-EX", "GYM-EX"),
    "big": ("corner321/", "ジャパンレプタイルズショー in 東京 BIGレプ", "ビッグサイト"),
}


def jrs_event(kind, read, today):
    path, name, venue_marker = JRS_PAGES[kind]
    url = urljoin(JRS, path)
    page = read(url)
    # The official details are a date list followed by a venue/address list.
    entries = [node.text() for node in page.nodes("li")]
    date_lines = [line for line in entries if DATE_JA.match(line)]
    check(len(date_lines) == 1, "Ambiguous JRS occurrence date")
    start, end = japanese_dates(date_lines[0])
    address_index = next((index for index, line in enumerate(entries) if re.match(r"^〒\s*\d{3}-\d{4} 東京都", line)), 0)
    check(address_index and venue_marker in entries[address_index - 1], "Missing JRS event venue/address")
    venue, address = entries[address_index - 1:address_index + 1]
    season = "spring" if start.month < 7 else "autumn"
    occurrence = f"{start.year}-{season}" if kind == "big" else str(start.year)
    headlines = " ".join(node.text() for node in page.nodes("h1", "h2", "h3", "title"))
    result = event(f"jrs-{kind}-{occurrence}", name, venue, address, (start, end), url, today, event_status(headlines))
    roster_url = next((urljoin(url, link.attrs["href"]) for link in page.nodes("a")
                       if "exhibiton" in link.attrs.get("href", "") and "pdf" not in link.attrs["href"]), None)
    return result, roster_url


def matching_domain(url):
    parsed = urlsplit(url)
    return (parsed.hostname or "").removeprefix("www.")


def legal_roster_link(listing, name, url):
    if listing["kind"] == "clinic":
        return False
    domain = matching_domain(url)
    names = [listing["name"], *listing["aliases"]]
    exact = plain(name).casefold() in {plain(value).casefold() for value in names}
    domains = {matching_domain(listing["url"]), *listing.get("rosterDomains", [])}
    if listing["id"] == "shop-kenny-tokyo-honten":
        domains.add("kaitoriking.blog.fc2.com")
    if domain in {"x.com", "twitter.com", "instagram.com"}:
        identity = "x.com" if domain == "twitter.com" else domain
        profile = (identity + urlsplit(url).path.rstrip("/")).casefold()
        return exact and profile in listing.get("rosterProfiles", [])
    return exact and (domain in domains or not url and listing.get("rosterNameOnly") is True)


def storefront_candidates(exhibitors, listings):
    """Surface a bounded set of storefront-looking first-party URLs for review."""
    known = {matching_domain(row["url"]) for row in listings.values()}
    candidates = set()
    for name, url in exhibitors:
        if not require_https(url) or matching_domain(url) in known:
            continue
        domain, path = matching_domain(url), urlsplit(url).path
        if domain in {"x.com", "instagram.com", "twitter.com", "youtube.com", "facebook.com", "sites.google.com"}:
            continue
        if re.search(r"(?:専門店|ショップ|[\u3041-\u30ff\u3400-\u9fff]店|\b(?:shop|store)\b)", name, re.I) and re.search(
            r"/(?:stores?|shops?|tenpo|access|location)(?:[/_.-]|$)", path, re.I
        ):
            candidates.add(urlsplit(url)._replace(query="", fragment="").geturl())
    return sorted(candidates)[:5]


def apply_jrs_roster(result, roster_url, listings, read):
    # The publisher reuses the URL. Title evidence must match this occurrence.
    page = read(roster_url)
    heading = " ".join(node.text() for node in page.nodes("h2", "h3"))
    year = result["startDate"][:4]
    if "出展" not in heading or year not in heading:
        raise RosterPending("Official roster for this occurrence is pending")
    if "gymex" in result["id"]:
        if "GYM-EX" not in heading or "冬" not in heading:
            raise RosterPending("Official winter roster is pending")
    else:
        season = "春" if "-spring" in result["id"] else "秋"
        if season not in heading or "東京" not in heading:
            raise RosterPending("Official BIG roster for this edition is pending")
    exhibitors = []
    for cell in page.nodes("td"):
        if "cmc" not in cell.attrs.get("class", "").split() or not cell.text():
            continue
        links = [urljoin(roster_url, link.attrs["href"]) for link in cell.nodes("a") if link.attrs.get("href")
                 and matching_domain(urljoin(roster_url, link.attrs["href"])) != matching_domain(roster_url)]
        exhibitors.extend((cell.text(), url) for url in (links or [""]))
    check(len(exhibitors) >= 5, "No populated JRS exhibitor roster")
    result["rosterURL"] = roster_url
    result["participants"] = sorted(
        listing["id"] for listing in listings.values()
        if any(legal_roster_link(listing, name, url) for name, url in exhibitors)
    )
    return storefront_candidates(exhibitors, listings)


def world_events(read, today):
    fields = table_fields(read(TOUREP))
    check({"タイトル", "日程", "会場"} <= fields.keys(), "Missing Tourep overview fields")
    name, date_text, location = (fields[key].text() for key in ("タイトル", "日程", "会場"))
    check("東京レプタイルズワールド" in name and "東京都" in location, "Unexpected Tourep occurrence")
    start, end = japanese_dates(date_text)
    venue, address = location.split("東京都", maxsplit=1)
    edition = "first-half" if start.month <= 7 else "second-half"
    return [event(f"tourep-{start.year}-{edition}", name, venue.strip(), "東京都" + address, (start, end),
                  TOUREP, today, event_status(date_text))]


def bus_events(read, today):
    fields = table_fields(read(BUS))
    check({"次回開催日", "開催場所", "今後の開催予定"} <= fields.keys(), "Missing Aquarium Bus schedule fields")
    check("東京都台東区花川戸2-6-5" in fields["開催場所"].text() and "台東館" in fields["開催場所"].text(),
          "Unexpected Aquarium Bus venue")
    next_text = fields["次回開催日"].text()
    edition = re.search(r"第(\d+)回アクアリウムバス", next_text)
    check(edition, "Missing Aquarium Bus next edition")
    start, end = japanese_dates(next_text)
    current_edition = int(edition[1])
    result = {current_edition: event(f"aquariumbus-{current_edition}", f"アクアリウムバス 第{current_edition}回",
                                    TAITO, TAITO_ADDRESS, (start, end), BUS, today, event_status(next_text))}
    schedule = fields["今後の開催予定"].raw_text().splitlines()
    rows = 0
    for row in map(plain, schedule):
        match = re.search(r"(20\d{2})/(\d{1,2})/(\d{1,2})\s*第(\d+)回アクアリウムバス", row)
        if not match:
            continue
        rows += 1
        edition = int(match[4])
        published_date = date(*map(int, match.groups()[:3]))
        if edition == current_edition:
            check(published_date == start, "Aquarium Bus calendar disagrees with next-event date")
        else:
            result[edition] = event(f"aquariumbus-{edition}", f"アクアリウムバス 第{edition}回", TAITO, TAITO_ADDRESS,
                                    (published_date, published_date), BUS, today, event_status(row))
    check(rows > 0, "Aquarium Bus calendar has no date rows")
    return list(result.values())


def expo_events(read, today):
    result = []
    year = None
    recognized_calendar = False
    for node in read(EXPO).nodes("h2", "tr"):
        if node.tag == "h2":
            heading = node.text()
            match = re.match(r"(20\d{2})年.*開催日・開催場所", heading)
            year = int(match[1]) if match else None
            continue
        columns = cells(node)
        if year is None or len(columns) != 2:
            continue
        day, venue = [column.text() for column in columns]
        match = re.match(r"^(\d{1,2})/(\d{1,2})", day)
        if not match:
            continue
        recognized_calendar = True
        if "東京都立産業貿易センター" not in venue or "台東館" not in venue:
            continue
        start = date(year, int(match[1]), int(match[2]))
        result.append(event(f"exotic-expo-{start}", "エキゾチックレプタイルエキスポ",
                            venue, TAITO_ADDRESS, (start, start), EXPO, today, event_status(day + " " + venue)))
    check(recognized_calendar, "No recognized Exotic Reptile Expo calendar")
    return result


def tokyo_address(line):
    address = re.sub(r"^〒\s*\d{3}-\d{4}\s*", "", line)
    match = re.match(r"^東京都(.+?(?:区|市|町|村))(.+)", address)
    check(match and any(character.isdecimal() for character in match[2]), "Missing Tokyo storefront street address")
    return match[1], address


def store_record(ident, name, location, url, source, today, aliases=()):
    area, address = tokyo_address(location)
    return {
        "id": ident, "kind": "shop", "name": name, "area": f"東京都{area}",
        "summaryEN": "Reptile shop with an in-person storefront. Check the official location page for opening times and stock.",
        "summaryJA": "実店舗のある爬虫類ショップです。営業時間と在庫は公式の店舗案内でご確認ください。",
        "url": url, "sourceURL": source, "checkedAt": today.isoformat(),
        "species": [], "aliases": list(aliases), "address": address,
    }


def kenny_stores(read, today):
    page = read(KENNY)
    rows = []
    found = 0
    for heading in page.nodes("h3"):
        if "store-title" not in heading.attrs.get("class", "").split():
            continue
        found += 1
        card = heading.parent
        links = [link.attrs.get("href", "") for link in heading.nodes("a")]
        check(len(links) == 1 and links[0].startswith("https://www.kenny-exotic.com/store_information/"),
              "Malformed KENNY store card")
        address = next((item.text() for item in card.nodes("p") if item.text().startswith("〒")), "")
        check(address, "Missing address in KENNY store card")
        if "東京都" not in address or re.search(r"閉店しました|閉店いたしました|閉業|営業終了", card.text()):
            continue
        details = read(links[0]).root.text()
        check("営業時間" in details and address.split("東京都", 1)[1] in details.replace(" ", ""),
              "KENNY branch details disagree with official storefront index")
        branch = urlsplit(links[0]).path.rstrip("/").rsplit("/", 1)[-1].replace("_", "-")
        row = store_record(f"shop-kenny-{branch}", heading.text(), address, links[0], KENNY, today)
        if branch == "tokyo-honten":
            row["aliases"] = ["Kenny東京", "KENNY Tokyo"]
        rows.append(row)
    check(found >= 3, "KENNY chain index incomplete")
    return rows


def hachikura_stores(read, today):
    page = read(HACHIKURA)
    rows = []
    found = 0
    for heading in page.nodes("h3"):
        if "day_box" not in heading.parent.attrs.get("class", "").split():
            continue
        fields = table_fields(heading.parent)
        if "所在地" not in fields:
            continue
        found += 1
        address = fields["所在地"].text()
        if "東京都" not in address or re.search(r"閉店しました|閉店いたしました|閉業|営業終了", heading.parent.text()):
            continue
        check("営業時間" in fields, "Missing storefront information on Hachikura index")
        branch = heading.text()
        # The index gives no branch IDs for these cards. Hash the branch name,
        # so a move keeps the same ID. The Nakano name is already public.
        ident = "shop-hachikura-nakano" if branch == "中野店" else stable_id("shop-hachikura", branch)
        aliases = ("Hachikura Nakano", "爬虫類倶楽部") if branch == "中野店" else ()
        rows.append(store_record(ident, f"爬虫類倶楽部 {branch}", address, HACHIKURA, HACHIKURA, today, aliases))
    check(found >= 3, "Hachikura chain index incomplete")
    return rows


def stable_id(prefix, name):
    slug = sha256(plain(name).casefold().encode("utf-8")).hexdigest()[:16]
    return f"{prefix}-{slug}"


def parse_date(value):
    parsed = date.fromisoformat(value)
    check(parsed.isoformat() == value, f"Noncanonical date {value!r}")
    return parsed


def require_strings(record, keys):
    for key in keys:
        check(isinstance(record.get(key), str) and bool(record[key].strip()) and len(record[key]) <= 500,
              f"Invalid field {key} on {record.get('id', '?')}")


def validate(snapshot):
    check(snapshot.get("schemaVersion") == 1 and type(snapshot.get("revision")) is int and snapshot["revision"] > 0,
          "Unexpected Tokyo schema or revision")
    updated = parse_date(snapshot["updatedAt"])
    seen = set()
    listings = snapshot["listings"]
    events = snapshot["events"]
    check(isinstance(listings, list) and isinstance(events, list), "Invalid Tokyo snapshot collections")
    for item in [*listings, *events]:
        ident = item.get("id")
        check(isinstance(ident, str) and re.fullmatch(r"[a-z0-9-]{1,100}", ident) and ident not in seen, "Bad or duplicate Tokyo ID")
        seen.add(ident)
        check(parse_date(item["checkedAt"]) <= updated, f"Future check date: {ident}")
        check(require_https(item["url"]), f"Invalid URL: {ident}")
        if any(key in item for key in ("latitude", "longitude", "coordinateSourceURL")):
            latitude, longitude = item.get("latitude"), item.get("longitude")
            check(type(latitude) in (int, float) and -90 <= latitude <= 90
                  and type(longitude) in (int, float) and -180 <= longitude <= 180
                  and require_https(item.get("coordinateSourceURL")), "Invalid sourced coordinates")
    participant_ids = {item["id"] for item in listings if item["kind"] != "clinic"}
    for item in listings:
        require_strings(item, ("name", "area", "summaryEN", "summaryJA"))
        check(item["kind"] in {"breeder", "shop", "clinic"}, "Invalid listing kind")
        check(require_https(item["sourceURL"]), "Invalid listing source")
        for key in ("aliases", "species"):
            values = item[key]
            check(isinstance(values, list) and all(isinstance(value, str) and 0 < len(value.strip()) <= 100 for value in values),
                  f"Invalid listing {key}")
            check(len(values) == len(set(values)), f"Duplicate listing {key}")
        if "contactURL" in item:
            check(require_https(item["contactURL"]) and item.get("contactScope") in {"general", "existing", "information"},
                  "Invalid public contact")
        else:
            check("contactScope" not in item, "Contact scope without URL")
        if "phone" in item:
            check(item["kind"] == "clinic" and isinstance(item["phone"], str)
                  and re.fullmatch(r"\+81[0-9]{9,10}", item["phone"]), "Invalid clinic phone")
        if "businessEmail" in item:
            check(item["kind"] == "breeder" and item.get("contactScope") == "general"
                  and isinstance(item["businessEmail"], str)
                  and re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", item["businessEmail"]),
                  "Invalid breeder business email")
        if "address" in item:
            require_strings(item, ("address",))
            check(item["kind"] != "breeder", "Breeder storefront addresses are published separately")
        if "featured" in item:
            check(type(item["featured"]) is bool and item["kind"] == "breeder", "Invalid featured listing")
    for item in events:
        require_strings(item, ("name", "venue", "address"))
        check(item["status"] in {"scheduled", "cancelled", "postponed"}, "Invalid event status")
        start, end = parse_date(item["startDate"]), parse_date(item["endDate"])
        check(start <= end <= start + timedelta(days=7), "Invalid event date range")
        participants = item["participants"]
        check(isinstance(participants, list) and len(participants) == len(set(participants))
              and set(participants) <= participant_ids, "Invalid participants")
        check("rosterURL" not in item or require_https(item["rosterURL"]), "Invalid roster URL")
        check(not participants or "rosterURL" in item, "Missing participant source")


def withhold_missing_future_dates(events, replacements, source, today):
    """An authoritative successful calendar no longer supports these dates."""
    available = {entry["id"] for entry in replacements}
    for ident, entry in list(events.items()):
        if (entry["url"] == source and entry["status"] == "scheduled"
                and parse_date(entry["endDate"]) >= today and ident not in available):
            del events[ident]


def stable_checks(previous, current, refresh_after_days=14):
    if previous and {key: value for key, value in previous.items() if key != "checkedAt"} == {
        key: value for key, value in current.items() if key != "checkedAt"
    } and parse_date(current["checkedAt"]) - parse_date(previous["checkedAt"]) < timedelta(days=refresh_after_days):
        current["checkedAt"] = previous["checkedAt"]
    return current


FETCH_ERRORS = (ValueError, URLError, TimeoutError, OSError)


def refresh(previous, editorial, read, today, warn=print, candidate=lambda _: None):
    prior_events = {item["id"]: item for item in previous["events"]}
    prior_listings = {item["id"]: item for item in previous["listings"]}
    suppressed = set(editorial.get("hide", []))
    profiles = {item["id"]: dict(item) for item in editorial["listings"]}
    check(len(profiles) == len(editorial["listings"]), "Duplicate editorial listing")
    editorial_ids = set(profiles)
    successes = 0
    for scraper, prefix in ((kenny_stores, "shop-kenny-"), (hachikura_stores, "shop-hachikura-")):
        known = {ident: row for ident, row in prior_listings.items() if ident.startswith(prefix) and ident not in suppressed}
        try:
            found = {row["id"]: row for row in scraper(read, today)}
            check(found or not known, "Shop source would remove every published branch")
            profiles.update(found)
            successes += 1
        except FETCH_ERRORS as error:
            warn(f"{scraper.__name__}: retained previous branches ({error})")
            profiles.update(known)
    profiles = {ident: row for ident, row in profiles.items() if ident not in suppressed}
    listings = {}
    for ident, entry in profiles.items():
        row = {key: value for key, value in entry.items() if key not in {
            "rosterDomains", "rosterNameOnly", "rosterProfiles", "featureEligible",
        }}
        listings[ident] = row if ident in editorial_ids else stable_checks(prior_listings.get(ident), row)

    events = {ident: row for ident, row in prior_events.items()
              if parse_date(row["endDate"]) >= today - timedelta(days=60)}
    for kind in JRS_PAGES:
        try:
            occurrence, roster = jrs_event(kind, read, today)
        except FETCH_ERRORS as error:
            warn(f"JRS {kind}: retained previous schedule ({error})")
            continue
        previous_event = prior_events.get(occurrence["id"])
        if roster and occurrence["status"] == "scheduled" and parse_date(occurrence["endDate"]) >= today:
            try:
                for link in apply_jrs_roster(occurrence, roster, profiles, read):
                    candidate(link)
            except RosterPending as error:
                print(f"JRS {kind}: {error}")
            except FETCH_ERRORS as error:
                warn(f"JRS {kind}: retained occurrence roster where valid ({error})")
                if previous_event and previous_event["startDate"] == occurrence["startDate"] and previous_event.get("rosterURL"):
                    occurrence["rosterURL"] = previous_event["rosterURL"]
                    occurrence["participants"] = previous_event["participants"]
        if parse_date(occurrence["endDate"]) >= today:
            withhold_missing_future_dates(events, [occurrence], occurrence["url"], today)
        if parse_date(occurrence["endDate"]) >= today - timedelta(days=60):
            events[occurrence["id"]] = stable_checks(previous_event, occurrence)
        successes += 1
    for scraper, source in ((world_events, TOUREP), (bus_events, BUS), (expo_events, EXPO)):
        try:
            results = scraper(read, today)
            check(len({row["id"] for row in results}) == len(results), "Duplicate official occurrence")
            successes += 1
        except FETCH_ERRORS as error:
            warn(f"{scraper.__name__}: retained previous schedule ({error})")
            continue
        # Explicit statuses remain visible. Dates silently withdrawn from a
        # successfully recognized schedule are withheld until republished.
        if any(parse_date(row["endDate"]) >= today for row in results):
            withhold_missing_future_dates(events, results, source, today)
        for occurrence in results:
            ident = occurrence["id"]
            if parse_date(occurrence["endDate"]) >= today - timedelta(days=60):
                events[ident] = stable_checks(prior_events.get(ident), occurrence)
    check(successes > 0, "Every Tokyo source failed. The last published snapshot was retained")
    events = {ident: {**entry, "participants": [participant for participant in entry["participants"] if participant in listings]}
              for ident, entry in events.items() if ident not in suppressed}
    upcoming = {participant for entry in events.values() if entry["status"] == "scheduled"
                and parse_date(entry["endDate"]) >= today for participant in entry["participants"]}
    for ident in upcoming:
        if profiles[ident].get("featureEligible", False):
            listings[ident]["featured"] = True

    public = {
        "listings": sorted(listings.values(), key=lambda row: row["id"]),
        "events": sorted(events.values(), key=lambda row: (row["startDate"], row["id"])),
    }
    if previous["revision"] == 0:
        check(public["listings"] and public["events"], "Initial Tokyo snapshot requires listings and a validated date")
    if public == {key: previous[key] for key in public}:
        return previous
    snapshot = {"schemaVersion": 1, "revision": previous["revision"] + 1, "updatedAt": today.isoformat(), **public}
    validate(snapshot)
    return snapshot


def write_snapshot(path, snapshot):
    validate(snapshot)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        try:
            with handle:
                json.dump(snapshot, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="validate the current feed without fetching sources")
    parser.add_argument("--dry-run", action="store_true", help="collect and compare without writing the feed")
    options = parser.parse_args()
    previous = json.loads(OUTPUT.read_text(encoding="utf-8")) if OUTPUT.exists() else {
        "revision": 0, "events": [], "listings": [],
    }
    if previous["revision"] or options.check:
        validate(previous)
    if options.check:
        print(f"Tokyo revision {previous['revision']} is valid")
        return
    editorial = json.loads(EDITORIAL.read_text(encoding="utf-8"))
    warnings = []
    candidates = set()

    def warn(message):
        warnings.append(message)
        print(message, file=sys.stderr)

    today = datetime.now(TOKYO_ZONE).date()
    snapshot = refresh(previous, editorial, fetch, today, warn, candidates.add)
    validate(snapshot)
    changed = snapshot != previous
    if changed and not options.dry_run:
        write_snapshot(OUTPUT, snapshot)
    upcoming = [entry for entry in snapshot["events"]
                if entry["status"] == "scheduled" and parse_date(entry["endDate"]) >= today]
    kinds = {kind: sum(item["kind"] == kind for item in snapshot["listings"]) for kind in ("breeder", "shop", "clinic")}
    result = (f"Tokyo revision {snapshot['revision']} ({'would update' if changed and options.dry_run else 'updated' if changed else 'unchanged'}): "
              f"{kinds['breeder']} breeders, {kinds['shop']} shops, {kinds['clinic']} clinics, "
              f"{len(upcoming)} upcoming events. {len(warnings)} source warnings.")
    print(result)
    for link in sorted(candidates):
        print(f"Storefront candidate for editorial review: {link}")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(result + "\n")
            for warning in warnings:
                handle.write(f"- {warning}\n")
            if candidates:
                handle.write("\nStorefront candidates for editorial review (pending verification)\n")
                for link in sorted(candidates):
                    handle.write(f"- `{link}`\n")


if __name__ == "__main__":
    main()

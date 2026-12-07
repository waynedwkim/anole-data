"""Find local reptile business profiles for storefront review."""

import re
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from refresh_tokyo import check, parse_date

MEMBER_DIRECTORY = "https://reptile.or.kr/html/membership/introduction.php"
MEMBER_HOST = "reptile.or.kr"
COLUMNS = ("로고", "지역", "상호명", "회원번호", "인증마크", "정회원 가입일",
           "대표자명", "주소", "연락처", "홈페이지")
REGIONS = {
    "서울": re.compile(r"^서울(?:특별시|시)?\s"),
    "경기": re.compile(r"^경기(?:도)?\s"),
    "인천": re.compile(r"^인천(?:광역시|시)?\s"),
}
BUSINESS_NAME = re.compile(r"파충류|렙타일|게코|도마뱀|크레|reptiles?|geckos?", re.IGNORECASE)
PRIVATE_CONTACT = re.compile(
    r"(?<!\d)(?:\+?82[\s.-]?|0)(?:1\d|2|[3-6]\d|70)[\s.()-]*\d{3,4}[\s.()-]*\d{4}(?!\d)"
    r"|[^\s/@]+@[^\s/@]+\.[a-z]{2,}",
    re.IGNORECASE,
)
TRACKING = {"fbclid", "gclid", "igsh", "igshid"}


def identity(name):
    return "".join(character for character in name.casefold() if character.isalnum())


def profile_parts(url):
    if not url:
        return None
    try:
        parsed = urlsplit(f"https://{url}" if url.startswith("www.") else url)
        host = parsed.hostname
        if (parsed.scheme not in {"http", "https"} or not host or parsed.username or parsed.password
                or parsed.port is not None or not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", host)
                or not re.fullmatch(r"/[a-zA-Z0-9._%~/-]*", parsed.path or "/")
                or PRIVATE_CONTACT.search(unquote(parsed.path))):
            return None
        query = urlencode([(key, value) for key, value in
                           parse_qsl(parsed.query, keep_blank_values=True, max_num_fields=20)
                           if key.casefold() not in TRACKING and not key.casefold().startswith("utm_")])
    except ValueError:
        return None
    path = parsed.path.rstrip("/")
    if host.removeprefix("www.") == "instagram.com":
        path = path.removesuffix("/profilecard").lower()
    if host == "m.smartstore.naver.com":
        host = "smartstore.naver.com"
    return parsed.scheme, host.removeprefix("www."), path, query


def shop_candidates(page, listings):
    tables = [table for table in page.nodes("table")
              if tuple(cell.text() for cell in table.nodes("th")) == COLUMNS]
    check(len(tables) == 1, "Association directory format changed")
    rows = [cells for row in tables[0].nodes("tr") if (cells := list(row.nodes("td")))]
    check(rows and all(len(cells) == len(COLUMNS) for cells in rows), "Association directory rows changed")

    known_names = {identity(name) for row in listings for name in (row["name"], *row["aliases"])}
    known_profiles = set()
    for item in listings:
        for field in ("url", "sourceURL", "contactURL"):
            if parts := profile_parts(item.get(field)):
                known_profiles.add(parts[1:])

    candidates = []
    member_ids = set()
    for cells in rows:
        region, name, member = (cells[index].text() for index in (1, 2, 3))
        if (region not in REGIONS or not REGIONS[region].match(cells[7].text())
                or not BUSINESS_NAME.search(name) or PRIVATE_CONTACT.search(name) or identity(name) in known_names):
            continue
        check(re.fullmatch(r"A\d{4,6}", member), "Association membership identifier changed")
        joined = cells[5].text()
        check(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", joined), "Association membership date format changed")
        since = parse_date(joined)
        profiles = [profile_parts(link.attrs.get("href", "").strip()) for link in cells[9].nodes("a")]
        profile = next((candidate for candidate in profiles if candidate), None)
        if profile and profile[1:] in known_profiles:
            continue
        # Only include a business label. The roster also contains legal names,
        # registered addresses and telephone numbers; those cells never leave this parser.
        label = re.sub(r"[^0-9A-Za-z가-힣 .&()_-]", "", name).strip()
        check(label and len(label) <= 100, "Invalid association business label")
        if member not in member_ids:
            url = None
            if profile and profile[0] == "https" and not profile[3]:
                scheme, host, path, _ = profile
                url = urlunsplit((scheme, host, path, "", ""))
            candidates.append((since, member, region, label, url, profile[1:] if profile else None))
            member_ids.add(member)

    found = []
    for _, member, region, name, url, profile in sorted(candidates, reverse=True):
        normalized = identity(name)
        if normalized in known_names or profile in known_profiles:
            continue
        known_names.add(normalized)
        if profile:
            known_profiles.add(profile)
        found.append({"id": member, "region": region, "name": name, "url": url})
    return found

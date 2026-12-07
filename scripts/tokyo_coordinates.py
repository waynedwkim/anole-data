"""Map positions for public venues, matched to the organizer's name and full address."""

import re
import unicodedata


def address_key(address):
    value = unicodedata.normalize("NFKC", address)
    value = re.sub(r"^〒\s*\d{3}-\d{4}\s*", "", value)
    value = re.sub(r"\s+", "", value)
    return value.replace("丁目", "-").replace("番地", "-").replace("番", "-").replace("号", "").replace("−", "-")


# The Taito City CSV row names the exact building. Ariake GYM-EX is the
# repurposed Ariake Gymnastics Centre (Tokyo Big Sight, GYM-EX Facilities).
VENUES = {
    "東京都台東区花川戸2-6-5": (
        "台東館", 35.71432465, 139.7988729, "台東区",
        "https://www.city.taito.lg.jp/kusei/online/opendata/seikatu/shisethutizujouhou.html",
    ),
    "東京都江東区有明1-10-1": (
        "GYM-EX", 35.6414, 139.7917, "Wikidata (CC0)",
        "https://www.wikidata.org/wiki/Q55532859",
    ),
}


def add_venue_coordinates(row):
    match = VENUES.get(address_key(row["address"]))
    if match:
        marker, lat, lon, credit, url = match
        if marker in unicodedata.normalize("NFKC", row["venue"]):
            row.update(latitude=lat, longitude=lon, coordinateSourceURL=url, coordinateCredit=credit)
    return row

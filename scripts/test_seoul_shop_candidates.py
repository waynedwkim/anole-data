import unittest

from refresh_tokyo import Page, SourceError
from seoul_shop_candidates import COLUMNS, shop_candidates


def member(region, name, ident, address, url="javascript:;", since="2026-12-07"):
    fields = ("", region, name, ident, "", since, "Private Name", address, "010-0000-0000",
              f'<a href="{url}">사이트 바로가기</a>')
    return "<tr>" + "".join(f"<td>{item}</td>" for item in fields) + "</tr>"


def directory(*rows):
    headers = "".join(f"<th>{name}</th>" for name in COLUMNS)
    return Page("<table><thead><tr>" + headers + "</tr></thead><tbody>" + "".join(rows) + "</tbody></table>")


class ShopCandidatesTests(unittest.TestCase):
    def test_only_local_reptile_candidates_and_business_links_are_disclosed(self):
        page = directory(
            member("서울", "새 렙타일숍", "A1001", "서울특별시 AA구 아파트 101호",
                   "https://www.instagram.com/new_reptile/profilecard/?utm_source=qr"),
            member("인천", "인천게코", "A1002", "인천광역시 AA구", "https://example.org/"),
            member("경기", "경기렙타일", "A1003", "경기도 AA시", "http://example.net/"),
            member("경기", "등록 지역이 다른 파충류", "A1004", "충북 AA시"),
            member("부산", "부산게코", "A1005", "부산광역시 AA구"),
            member("경기", "개인 이름", "A1006", "경기도 AA시"),
        )
        candidates = shop_candidates(page, [])
        self.assertEqual([
            {"id": "A1003", "region": "경기", "name": "경기렙타일", "url": None},
            {"id": "A1002", "region": "인천", "name": "인천게코", "url": "https://example.org"},
            {"id": "A1001", "region": "서울", "name": "새 렙타일숍", "url": "https://instagram.com/new_reptile"},
        ], candidates)

    def test_deduplicates_known_aliases_and_profile_variants(self):
        page = directory(
            member("서울", "네스트 렙타일", "A1001", "서울 AA구"),
            member("경기", "기존 게코", "A1002", "경기도 AA시", "https://www.example.com/"),
            member("경기", "추가 게코", "A1003", "경기도 AA시",
                   "https://instagram.com/newgecko/?utm_source=qr", since="2026-12-01"),
            member("경기", "추가 렙타일", "A1004", "경기도 AA시",
                   "https://www.instagram.com/newgecko/profilecard/"),
            member("서울", "추가 렙타일", "A1005", "서울시 AA구", since="2026-11-01"),
        )
        existing = [{"name": "네스트", "aliases": ["네스트렙타일"], "url": "https://example.net",
                     "sourceURL": "https://example.com"}]
        candidates = shop_candidates(page, existing)
        self.assertEqual(["A1004"], [candidate["id"] for candidate in candidates])

    def test_identifying_queries_and_personal_contacts_are_not_published(self):
        page = directory(
            member("서울", "서울게코", "A1001", "서울 AA구", "https://example.org/shop?id=123"),
            member("서울", "새 파충류샵", "A1002", "서울 AA구", "https://example.org/shop?id=456"),
            member("서울", "게코 01012345678", "A1003", "서울 AA구"),
            member("서울", "게코 name@example.org", "A1004", "서울 AA구"),
            member("서울", "서울 파충류샵", "A1005", "서울 AA구", "https://example.org/01012345678"),
            member("서울", "동네 파충류샵", "A1006", "서울 AA구", "https://example.org/name%40example.org"),
        )
        candidates = shop_candidates(page, [])
        self.assertEqual(["A1006", "A1005", "A1002", "A1001"], [row["id"] for row in candidates])
        self.assertTrue(all(row["url"] is None for row in candidates))

    def test_changed_or_empty_directory_fails_for_review(self):
        for page in (Page("<p>Service unavailable</p>"), directory()):
            with self.subTest(page=page), self.assertRaises(SourceError):
                shop_candidates(page, [])


if __name__ == "__main__":
    unittest.main()

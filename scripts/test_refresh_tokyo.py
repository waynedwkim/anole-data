from copy import deepcopy
from datetime import date, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock
from urllib.error import URLError

import refresh_tokyo as tokyo


TODAY = date(2026, 12, 8)
ROSTER = tokyo.JRS + "gymex/exhibiton_gymex/"
GYMEX = tokyo.JRS + "gymex/"
BIG = tokyo.JRS + "corner321/"


def jrs_page():
    return tokyo.Page("""
        <title>ジャパンレプタイルズショーin東京</title>
        <ul><li>２０２６年１２月２６日土曜日・２７日日曜日の2日間</li></ul>
        <ul><li>東京ビッグサイト 有明GYM-EX(ジメックス)</li>
            <li>〒135-0063 東京都江東区有明1丁目10−1</li></ul>
        <a href="/jrs/gymex/exhibiton_gymex/"><img alt="出展企業"></a>
    """)


def roster_page(heading="ジャパンレプタイルズショーin東京GYM-EX2026冬 出展企業様一覧"):
    return tokyo.Page(f"""
        <h2>{heading}</h2>
        <a href="https://example.net/">Unrelated header link</a>
        <table><tr>
            <td class="cmc set-1"><a href="https://example.com/">Breeder A</a></td>
            <td class="cmc set-2"><a href="https://x.com/Re_Crested/">Breeder B</a></td>
            <td class="cmc set-3"><a href="https://example.org/">Ordinary Vendor</a></td>
            <td class="cmc set-4"><a href="https://example.com/clinic">Clinic</a></td>
            <td class="cmc set-5"><a href="https://x.com/other/">Breeder C</a></td>
        </tr></table>
    """)


def profile(ident, name, kind="breeder"):
    return {
        "id": ident, "kind": kind, "name": name, "area": "Tokyo",
        "url": "https://example.com/", "sourceURL": "https://example.com/",
        "checkedAt": TODAY.isoformat(), "summaryEN": "Source description.",
        "summaryJA": "公式案内", "species": [], "aliases": [],
    }


def source_page(url):
    if url == GYMEX:
        return jrs_page()
    if url == ROSTER:
        return roster_page()
    raise URLError("source unavailable")


class TokyoRefreshTests(TestCase):
    def test_occurrence_date_range_and_roster_are_specific(self):
        result, url = tokyo.jrs_event("gymex", source_page, TODAY)
        self.assertEqual(result["id"], "jrs-gymex-2026")
        self.assertEqual((result["startDate"], result["endDate"]), ("2026-12-26", "2026-12-27"))
        self.assertEqual(url, ROSTER)
        entries = {
            "a": profile("a", "Breeder A"),
            "b": {**profile("b", "Breeder B"), "rosterProfiles": ["x.com/re_crested"]},
            "c": {**profile("c", "Breeder C"), "rosterProfiles": ["x.com/re_crested"]},
            "clinic": profile("clinic", "Clinic", "clinic"),
        }
        tokyo.apply_jrs_roster(result, url, entries, source_page)
        self.assertEqual(result["participants"], ["a", "b"])
        self.assertEqual(result["rosterURL"], ROSTER)
        with self.assertRaises(tokyo.RosterPending):
            tokyo.apply_jrs_roster(result, url, entries, lambda _: roster_page("GYM-EX2025冬 出展一覧"))

    def test_unparseable_and_old_roster_links_are_not_inherited_by_a_new_occurrence(self):
        first = tokyo.refresh({"revision": 0, "events": [], "listings": []},
                              {"listings": [profile("a", "Breeder A")]}, source_page, TODAY, warn=lambda _: None)
        rollover = tokyo.Page("""
            <ul><li>2027年12月25日土曜日・26日日曜日</li></ul>
            <ul><li>東京ビッグサイト 有明GYM-EX(ジメックス)</li>
            <li>〒135-0063 東京都江東区有明1丁目10−1</li></ul>
            <a href="/jrs/gymex/exhibiton_gymex/">出展企業</a>
        """)
        newer = tokyo.refresh(first, {"listings": [profile("a", "Breeder A")]},
                              lambda url: rollover if url == GYMEX else source_page(url), TODAY, warn=lambda _: None)
        self.assertEqual(len(newer["events"]), 1)
        self.assertEqual(newer["events"][0]["id"], "jrs-gymex-2027")
        self.assertEqual(newer["events"][0]["participants"], [])
        self.assertNotIn("rosterURL", newer["events"][0])

    def test_broken_sources_retain_their_healthy_records_and_total_failure_does_not_write(self):
        editorial = {"listings": [profile("a", "Breeder A")]}
        first = tokyo.refresh({"revision": 0, "events": [], "listings": []}, editorial,
                              source_page, TODAY, warn=lambda _: None)
        def fail(_):
            raise URLError("source unavailable")

        with TemporaryDirectory() as temp:
            path = Path(temp) / "tokyo.json"
            tokyo.write_snapshot(path, first)
            original = path.read_bytes()
            with mock.patch.multiple(tokyo, OUTPUT=path, fetch=fail), mock.patch("sys.argv", ["refresh_tokyo.py"]):
                editorial_path = Path(temp) / "editorial.json"
                editorial_path.write_text(json.dumps(editorial), encoding="utf-8")
                with mock.patch.object(tokyo, "EDITORIAL", editorial_path), self.assertRaises(tokyo.SourceError):
                    tokyo.main()
            self.assertEqual(path.read_bytes(), original)

        def roster_failure(url):
            return source_page(url) if url != ROSTER else fail(url)

        retained = tokyo.refresh(first, editorial, roster_failure, TODAY, warn=lambda _: None)
        self.assertEqual(retained, first)

    def test_editorial_recheck_advances_while_automatic_check_window_is_bounded(self):
        editorial = {"listings": [profile("a", "Breeder A")]}
        first = tokyo.refresh({"revision": 0, "events": [], "listings": []}, editorial,
                              source_page, TODAY, warn=lambda _: None)
        next_day = TODAY + timedelta(days=1)
        updated_editorial = deepcopy(editorial)
        updated_editorial["listings"][0]["checkedAt"] = next_day.isoformat()
        second = tokyo.refresh(first, updated_editorial, source_page, next_day, warn=lambda _: None)
        self.assertEqual(second["revision"], 2)
        self.assertEqual(second["listings"][0]["checkedAt"], next_day.isoformat())
        self.assertEqual(second["events"][0]["checkedAt"], TODAY.isoformat())
        third = tokyo.refresh(second, updated_editorial, source_page, TODAY + timedelta(days=14), warn=lambda _: None)
        self.assertEqual(third["events"][0]["checkedAt"], "2026-12-22")

    def test_chain_discovery_requires_storefront_and_matching_detail(self):
        index = tokyo.Page("""
            <div><h3 class="store-title"><a href="/bad">Out of scope</a></h3>
            <p>〒123-4567 埼玉県川口市1-2-3</p></div>
        """)
        with self.assertRaises(tokyo.SourceError):
            tokyo.kenny_stores(lambda _: index, TODAY)
        links = {place: f"https://www.kenny-exotic.com/store_information/{place}/"
                 for place in ("tokyo_honten", "new_branch", "other")}
        cards = "".join(f'<div><h3 class="store-title"><a href="{links[branch]}">{branch}</a></h3>'
                        f'<p>〒123-4567 <br>{address}</p><p>営業時間 10:00–20:00</p></div>'
                        for branch, address in (("tokyo_honten", "東京都北区志茂3-12-5"),
                                                ("new_branch", "東京都杉並区高円寺1-2-3"),
                                                ("other", "埼玉県川口市1-2-3")))
        pages = {
            tokyo.KENNY: tokyo.Page(cards),
            links["tokyo_honten"]: tokyo.Page("<p>営業時間 東京都北区志茂3-12-5</p>"),
            links["new_branch"]: tokyo.Page("<p>営業時間 東京都杉並区高円寺1-2-3</p>"),
        }
        result = tokyo.kenny_stores(pages.__getitem__, TODAY)
        self.assertEqual({entry["id"] for entry in result}, {"shop-kenny-tokyo-honten", "shop-kenny-new-branch"})
        self.assertEqual(result[1]["address"], "東京都杉並区高円寺1-2-3")
        pages[links["new_branch"]] = tokyo.Page("<p>営業時間 東京都杉並区高円寺1-2-4</p>")
        with self.assertRaises(tokyo.SourceError):
            tokyo.kenny_stores(pages.__getitem__, TODAY)

    def test_candidate_summary_exposes_only_distinct_storefront_urls(self):
        vendors = [
            ("爬虫類専門店 Example", "https://example.org/stores/tokyo/?utm_source=calendar"),
            ("爬虫類専門店 Example", "https://example.org/stores/tokyo/#address"),
            ("Individual Person", "https://disallowed.example/shop/"),
            ("Reptile Shop", "https://www.instagram.com/shop/personal"),
            ("Reptile Shop", "https://example.com/shop/"),
        ]
        known = {"test-shop": profile("test-shop", "Known retail shop", "shop")}
        self.assertEqual(tokyo.storefront_candidates(vendors, known), ["https://example.org/stores/tokyo/"])

    def test_reviewed_withdrawals_may_leave_empty_collections(self):
        editorial = {"listings": [profile("a", "Breeder A")]}
        first = tokyo.refresh({"revision": 0, "events": [], "listings": []}, editorial,
                              source_page, TODAY, warn=lambda _: None)
        updated = tokyo.refresh(first, {**editorial, "hide": ["a", "jrs-gymex-2026"]},
                                source_page, TODAY, warn=lambda _: None)
        self.assertEqual(updated["events"], [])
        self.assertEqual(updated["listings"], [])
        tokyo.validate(updated)

    def test_expo_calendar_discovers_and_withholds_dates_but_retains_explicit_cancellation(self):
        schedule = tokyo.Page("""
            <h2>2027年開催日・開催場所</h2><table>
            <tr><th>2/28(日)【中止】</th><td>東京都立産業貿易センター台東館</td></tr>
            <tr><th>4/4(日)</th><td>東京都立産業貿易センター台東館</td></tr>
            <tr><th>1/31(日)</th><td>さいたまスーパーアリーナ</td></tr></table>
        """)
        result = tokyo.expo_events(lambda _: schedule, TODAY)
        self.assertEqual([(row["startDate"], row["status"]) for row in result],
                         [("2027-02-28", "cancelled"), ("2027-04-04", "scheduled")])
        previous = {row["id"]: row for row in result}
        missing = date(2027, 1, 1)
        prior = tokyo.event("exotic-expo-2027-01-01", "Expo", tokyo.TAITO, tokyo.TAITO_ADDRESS,
                            (missing, missing), tokyo.EXPO, TODAY)
        previous[prior["id"]] = prior
        tokyo.withhold_missing_future_dates(previous, result, tokyo.EXPO, TODAY)
        self.assertNotIn(prior["id"], previous)
        self.assertIn(result[0]["id"], previous)

    def test_tourep_two_editions_in_one_year_keep_distinct_ids(self):
        def page(day):
            return tokyo.Page(f"""
                <table><tr><th>タイトル</th><td>東京レプタイルズワールド2027</td></tr>
                <tr><th>日程</th><td>2027年{day}</td></tr>
                <tr><th>会場</th><td>東京流通センター<br>東京都大田区平和島6-1-1</td></tr></table>
            """)

        first = tokyo.world_events(lambda _: page("4月17日(土)・18日(日)"), TODAY)[0]
        second = tokyo.world_events(lambda _: page("11月20日(土)・21日(日)"), TODAY)[0]
        self.assertNotEqual(first["id"], second["id"])

    def test_schema_rejects_duplicate_ids_bad_dates_links_and_contact_scope(self):
        first = tokyo.refresh({"revision": 0, "events": [], "listings": []}, {"listings": [profile("a", "Breeder A")]},
                              source_page, TODAY, warn=lambda _: None)
        for collection, field, value in (
            ("events", "id", "a"),
            ("events", "startDate", "2026-02-31"),
            ("events", "participants", ["missing"]),
            ("listings", "url", "http://example.com"),
            ("listings", "contactScope", "existing"),
            ("listings", "businessEmail", "info@example.com"),
        ):
            with self.subTest(field=field):
                broken = deepcopy(first)
                broken[collection][0][field] = value
                with self.assertRaises(ValueError):
                    tokyo.validate(broken)

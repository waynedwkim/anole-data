import json
import unittest
from datetime import date, timedelta

from refresh_seoul import (
    AT_SCHEDULE,
    EDITORIAL,
    PADONG_SCHEDULE,
    Page,
    SourceError,
    at_events,
    padong_events,
    refresh,
    store_review,
    validate,
)

TODAY = date(2026, 12, 8)
SONGDO_EVENT = "https://padongexpo.com/12-dre-ic"
YANGJAE_TICKET = "https://booking.naver.com/booking/5/bizes/1737789"


def at_page(label="2026 아쿠아리움·수족관·파충류 박람회 12.26(토) - 12.27(일), 제1전시장",
            url=YANGJAE_TICKET):
    return f"""<h2>지금 aT센터에는 무슨 일이?</h2>
        <a href="{url}">{label}</a><h2>더 많은 행사,이벤트,박람회 보러가기</h2>"""


def gallery(*links):
    cards = "".join(f'<a href="{path}"><div class="txt _txt_wrap"><h5>{title}</h5></div></a>'
                    for path, title in links)
    return f"<strong>Upcoming Events</strong>{cards}"


def detail(title, venue, dates, extra=""):
    return f'<div doz_type="text"><h3>{title}</h3><p>{venue}</p><p>{dates}</p>{extra}</div>'


class SeoulRefreshTests(unittest.TestCase):
    def setUp(self):
        self.warnings = []
        self.pages = {
            AT_SCHEDULE: at_page(),
            PADONG_SCHEDULE: gallery(("/12-dre-ic", "공룡파충류박람회in송도"), ("/2612bs", "파충류동반자in부산")),
            SONGDO_EVENT: detail("공룡파충류박람회 in 송도", "송도컨벤시아", "2026.12.12 - 13"),
            "https://padongexpo.com/2612bs": detail("파충류동반자in부산", "부산벡스코 4AB", "2026.12.05 - 06"),
        }
        self.editorial = json.loads(EDITORIAL.read_text(encoding="utf-8"))
        self.initial = {"revision": 0, "listings": [], "events": []}

    def read(self, url):
        value = self.pages[url]
        if isinstance(value, Exception):
            raise value
        return Page(value)

    def collect(self, before=None, year_day=TODAY):
        return refresh(self.initial if before is None else before, self.editorial,
                       self.read, year_day, self.warnings.append)

    def test_official_events_and_exact_geography(self):
        snapshot = self.collect()
        incheon, seoul = snapshot["events"]
        self.assertEqual(1, snapshot["revision"])
        self.assertEqual("kr-event-padong-12-dre-ic", incheon["id"])
        self.assertEqual("2026-12-12", incheon["startDate"])
        self.assertEqual("2026-12-13", incheon["endDate"])
        self.assertEqual("인천광역시 연수구 센트럴로 123", incheon["address"])
        self.assertEqual("kr-event-at-1737789", seoul["id"])
        self.assertEqual("2026-12-26", seoul["startDate"])
        self.assertEqual(YANGJAE_TICKET, seoul["url"])
        self.assertIn("서울 서초구", seoul["area"])
        self.assertEqual((37.467138, 127.039582), (seoul["latitude"], seoul["longitude"]))
        self.assertIn("english.visitseoul.net", seoul["coordinateSourceURL"])
        self.assertEqual([], self.warnings)

    def test_discovers_new_detail_and_keeps_changed_page(self):
        previous = self.collect()
        self.pages[AT_SCHEDULE] = "<p>temporary outage</p>"
        self.pages[PADONG_SCHEDULE] = gallery(
            ("/12-dre-ic", "공룡파충류박람회in송도"), ("/future-is", "공룡파충류박람회in일산"),
        )
        self.pages[SONGDO_EVENT] = detail("공룡파충류박람회 in 송도", "Unknown address", "2026.12.15 - 16")
        self.pages["https://padongexpo.com/future-is"] = detail(
            "공룡파충류박람회 in 일산", "일산 킨텍스 6홀", "2026.12.31 - 1.2",
        )
        result = self.collect(previous)
        self.assertEqual(2, result["revision"])
        self.assertEqual(previous["events"], result["events"][:2])
        new = result["events"][-1]
        self.assertEqual("2027-01-02", new["endDate"])
        self.assertIn("경기 고양시", new["area"])
        self.assertEqual(2, len(self.warnings))

    def test_same_confirmation_does_not_advance_editorial_dates(self):
        before = self.collect()
        self.assertIs(before, self.collect(before, TODAY + timedelta(days=1)))
        refreshed = self.collect(before, TODAY + timedelta(days=14))
        self.assertEqual(2, refreshed["revision"])
        self.assertEqual(before["listings"], refreshed["listings"])
        self.assertEqual("2026-12-08", refreshed["events"][0]["checkedAt"])
        self.assertEqual("2026-12-22", refreshed["events"][1]["checkedAt"])

    def test_confirmed_schedule_change_and_cancellation(self):
        before = self.collect()
        self.pages[SONGDO_EVENT] = detail(
            "공룡파충류박람회 in 송도", "송도컨벤시아", "2026.12.20 - 21", "<p>행사 취소</p>",
        )
        changed = self.collect(before)
        self.assertEqual(before["events"][0]["id"], changed["events"][0]["id"])
        self.assertEqual("2026-12-20", changed["events"][0]["startDate"])
        self.assertEqual("cancelled", changed["events"][0]["status"])

    def test_all_sources_fail_and_previous_stays_untouched(self):
        before = self.collect()
        self.pages[AT_SCHEDULE] = OSError("timed out")
        self.pages[PADONG_SCHEDULE] = "<p>unrecognized structure</p>"
        with self.assertRaises(SourceError):
            self.collect(before)
        self.assertEqual(1, before["revision"])

    def test_single_day_a_t_event(self):
        self.pages[AT_SCHEDULE] = at_page("2027 파충류 박람회 1.3(일), 제2전시장")
        only_event = at_events(self.read, TODAY)[0]
        self.assertEqual("2027-01-03", only_event["startDate"])
        self.assertEqual(only_event["startDate"], only_event["endDate"])

    def test_unavailable_store_review_leaves_verified_feed_alone(self):
        snapshot = self.collect()

        def unavailable(_url):
            raise OSError("site unavailable")

        self.assertEqual([], store_review(unavailable, snapshot["listings"], self.warnings.append))
        self.assertEqual(2, len(snapshot["events"]))
        self.assertIn("Storefront review source unavailable", self.warnings[-1])

    def test_wrong_url_and_invalid_range_are_rejected(self):
        self.pages[AT_SCHEDULE] = at_page(url="https://example.com/ticket")
        with self.assertRaises(SourceError):
            at_events(self.read, TODAY)
        self.pages[SONGDO_EVENT] = detail("공룡파충류박람회 in 송도", "송도컨벤시아", "2026.12.28 - 20")
        self.pages["https://padongexpo.com/2612bs"] = OSError("timed out")
        with self.assertRaises(SourceError):
            padong_events(self.read, TODAY, self.warnings.append)

    def test_validation_rejects_private_breeder_address(self):
        snapshot = self.collect()
        breeder = next(row for row in snapshot["listings"] if row["kind"] == "breeder")
        breeder["address"] = "An unreviewed address"
        with self.assertRaises(SourceError):
            validate(snapshot)


if __name__ == "__main__":
    unittest.main()

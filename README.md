# anole-data

Public directory data for the Anole iPhone app in the United States, Tokyo and the Seoul area.

- `events.json` — upcoming US reptile expo events. The app fetches this at launch, so updating this file updates every installed app without an App Store release.
- `v2/tokyo.json` and `v2/seoul.json` supply shops, breeders, reptile clinics and expo dates to Anole 1.1.

## events.json schema

```json
{
  "id": "repticon-tampa-2026-09-12",
  "seriesId": "repticon",
  "title": "Repticon Tampa",
  "city": "Tampa",
  "state": "FL",
  "venue": "Florida State Fairgrounds",
  "startDate": "2026-09-12",
  "endDate": "2026-09-13",
  "url": "https://repticon.com/florida/tampa/",
  "source": "https://repticon.com/show-calendar/"
}
```

Every US event carries a `source` URL for its dates. The [weekly refresh](.github/workflows/refresh-events.yml) checks supported organizer feeds each Monday at 13:00 UTC, preserves manually added future dates and rebuilds the downloadable calendars.

## Submissions

Run a show or shop we should list? Email kjs140611@gmail.com.

## Tokyo directory

The current Tokyo snapshot is served at the [raw data URL](https://raw.githubusercontent.com/waynedwkim/anole-data/main/v2/tokyo.json). GitHub Pages can retain an earlier revision because a commit made with the Actions repository token does not trigger a build for the legacy branch publishing source. The feed uses a monotonic revision so a client can detect older mirrors. [GitHub Pages publishing documentation](https://docs.github.com/en/pages/getting-started-with-github-pages/configuring-a-publishing-source-for-your-github-pages-site)

The [Tokyo refresh workflow](.github/workflows/refresh-tokyo.yml) runs daily at 07:19 JST on the default branch and can also be run manually. It discovers occurrence dates from [Japan Reptiles Show](https://www.rep-japan.co.jp/jrs/), [Tokyo Reptiles World](https://www.tourep.jp/overview.html), [Aquarium Bus](https://aquariumbus.com/event/) and [Exotic Reptile Expo](https://reptile-expo-jp.com/). Published exhibitor links come from the official JRS roster for the matching year and edition. The setup checks new Tokyo branches in the [KENNY](https://www.kenny-exotic.com/shops/) and [Hachikura](https://hachikura.com/contact/) directories against first-party storefront evidence. Other independent stores enter the feed through editorial review. The workflow summary can surface a small set of store-shaped URLs from the event roster for review.

Automatic source checks use Tokyo calendar dates, site-specific validators and each host's robots rules. Network failures, blocked requests and unrecognized formats keep the affected source's last validated records. A valid schedule can withdraw dates or publish a cancellation. The workflow commits only after the candidate passes validation. Automatically checked records retain their check date for up to 14 days when their validated content is unchanged.

Reviewed breeders, independent shops and clinics are in [the editorial source](scripts/tokyo_editorial.json). Reopen the published evidence before moving a reviewed date forward. Check clinic contact and service evidence within 30 days and breeder inquiry availability within 90 days. Each breeder's inquiry scope comes from its official channel. Each public address belongs to a visitor-facing venue, store or clinic. Featured breeders have both evidence of breeding and a listing on a current official Tokyo roster.

Request a correction, withdrawal, or addition via [Anole Support](https://waynedwkim.github.io/anole-data/support.html). Include the listing or event name and an official link. To withhold a record on the next refresh, add its ID to `hide` in the editorial source. A listing withdrawal also clears participant references in the next snapshot.

Verified venue coordinates use [Taito City facility open data](https://www.city.taito.lg.jp/kusei/online/opendata/seikatu/shisethutizujouhou.html) for the Tokyo Metropolitan Industrial Trade Center Taito building and [Wikidata CC0 coordinates](https://www.wikidata.org/wiki/Q55532859) for the former Ariake Gymnastics Centre, identified by [Tokyo Big Sight's GYM-EX facility page](https://www.bigsight.jp/organizer/buildings/gym-ex/facilities/). The feed matches coordinates to the official venue name and address.

```sh
python -m unittest discover -s scripts -p 'test*tokyo*.py'
python scripts/refresh_tokyo.py --check
python scripts/refresh_tokyo.py --dry-run
```


## Seoul directory

The [Seoul snapshot](https://raw.githubusercontent.com/waynedwkim/anole-data/main/v2/seoul.json) uses the same versioned payload as Tokyo with Korean and English directory descriptions. The pilot covers Seoul and selected listings in neighboring Incheon and Gyeonggi. Each non-Seoul entry carries its actual city or province.

The same daily run checks the [Korean Amphibian and Reptile Association membership directory](https://reptile.or.kr/html/membership/introduction.php) for storefront review candidates. It uses the Seoul, Gyeonggi and Incheon rows from one roster request and deduplicates against the feed, membership IDs, business names and profile links. Membership and registered location alone do not establish a storefront. A workflow run's summary lists business labels, region, member ID and a public HTTPS profile when supplied. Registered addresses, owner names and phone numbers are excluded. Only a separate review of the business's reptile specialty, visitor-facing address and current visit policy adds a shop to the app.

The [Seoul refresh workflow](.github/workflows/refresh-seoul.yml) runs daily at 07:43 KST and can be run manually. It collects reptile event dates and notices from the [aT Center announcement page](https://litt.ly/at_center) and the [PaDong event gallery](https://padongexpo.com/fair-schedule). It follows PaDong's linked details only when the gallery, date and venue can be recognized. Each event stores the address source separately from the schedule. The collected schedule keeps the last confirmation on network errors, unfamiliar formats and missing entries from rotating announcement pages. Events age out after 60 days. The raw URL tracks workflow commits directly. Event venue pins come from the public maps maintained by [Visit Seoul for aT Center](https://english.visitseoul.net/attractions/aT-Center/ENP029561) and [the Korea Tourism Organization for Songdo ConvensiA](https://english.visitkorea.or.kr/svc/whereToGo/locIntrdn/rgnContentsView.do?menuSn=351&vcontsId=92020).

The [reviewed listings](scripts/seoul_editorial.json) use public storefront pages, breeder channels and clinic service pages. Visit and contact details follow the operator's published scope. Breeder listings exclude private addresses. Clinic information is reviewed against published reptile service and appointment information. Review the cited page before changing an editorial check date. Automatic event collection leaves those dates as reviewed. Featured breeder records reflect their published breeding programs and contact channels. Event participation requires a separate official roster.

To update the snapshot after changing the editorial file, run the collector without flags. Use the dry run to check live sources and the network-free check to validate the committed snapshot.

```sh
python -m unittest discover -s scripts -p 'test*seoul*.py'
python scripts/refresh_seoul.py --dry-run
python scripts/refresh_seoul.py --check
```

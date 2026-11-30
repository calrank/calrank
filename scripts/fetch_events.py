"""
calrank 대회 일정 자동 수집 (다중 소스, 상호 독립).

현재 소스: roadrun.co.kr, cyclo.kr, runningwikii.com, triathlon.or.kr, runningmap.kr, runneron.com
(hyroxsouthkorea.com은 robots.txt에서 AI 크롤러를 명시적으로 차단하여 2026-08-27부로 사용 중단)

사용 예시:
  python scripts/fetch_events.py --out events.json
"""

import os
import json
import re
import argparse
import random
import time
from datetime import datetime, timedelta
from urllib.parse import quote, urlsplit

import requests
from bs4 import BeautifulSoup

# 일부 사이트가 requests 라이브러리의 기본 User-Agent를 자동 차단하는 경우가 있어,
# 실제 브라우저처럼 보이는 공통 헤더를 모든 요청에 씁니다.
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
}

ROADRUN_URL = "http://www.roadrun.co.kr/schedule/list.php"
ROADRUN_DETAIL_BASE = "http://www.roadrun.co.kr/schedule/"
CYCLO_API_URL = "https://cyclo.kr/api/meetup/schedule"
CYCLO_FALLBACK_URL = "https://cyclo.kr/schedule"

TRAIL_KEYWORDS = ["트레일", "UTMB", "산악", "임도", "알프스"]
CYCLING_KEYWORDS = ["그란폰도", "메디오폰도", "자전거", "사이클"]

REGIONS = [
    "서울", "부산", "대구", "인천", "광주", "대전", "울산", "세종",
    "경기", "강원", "충북", "충남", "전북", "전남", "경북", "경남", "제주",
]


def guess_sport(name: str) -> tuple[str, str]:
    if any(k in name for k in TRAIL_KEYWORDS):
        return "trail", "트레일"
    if any(k in name for k in CYCLING_KEYWORDS):
        return "cycling", "자전거"
    return "marathon", "마라톤"


# location에 광역 약칭("경기")이 아니라 정식 명칭("경기도")이나 시/군 단위
# 지명("충주", "홍천")만 있는 경우가 자전거·인라인 소스에서 흔해, 이 둘을
# 보강하지 않으면 전부 "전국"으로 떨어져 지역 랜딩이 텅 비게 된다.
REGION_FULL_NAME = {
    "서울특별시": "서울", "부산광역시": "부산", "대구광역시": "대구",
    "인천광역시": "인천", "광주광역시": "광주", "대전광역시": "대전",
    "울산광역시": "울산", "세종특별자치시": "세종", "경기도": "경기",
    "강원도": "강원", "강원특별자치도": "강원",
    "충청북도": "충북", "충청남도": "충남",
    "전라북도": "전북", "전북특별자치도": "전북", "전라남도": "전남",
    "경상북도": "경북", "경상남도": "경남",
    "제주도": "제주", "제주특별자치도": "제주",
}
# 장소 이름에 흔히 붙는 꼬리말. 지역 약칭과 글자가 겹쳐 오판을 만든다.
#   "창원종합경기장"  -> "경기"장 을 경기도로 (실제로 32건이 이렇게 잘못 들어가 있었다)
#   "공원주차장"      -> 공"원주"차장 을 원주(강원)로
# 그래서 지역을 찾기 전에 이 말들을 먼저 지운다.
# 대학 이름에 지역 약칭이 들어 있는데 실제 소재지가 다른 곳들.
# "전남대 대운동장"은 광주에 있다. 약칭보다 먼저 본다.
CAMPUS_TO_REGION = {"전남대": "광주", "경북대": "대구", "충남대": "대전"}

VENUE_NOISE = re.compile(
    r"종합경기장|보조경기장|국제경기장|조정경기장|월드컵경기장|주경기장|경기장|"
    r"종합운동장|공설운동장|시민운동장|대운동장|운동장|"
    r"스포츠파크|스포츠타운|체육공원|생활체육|근린공원|시민공원|체육관|"
    r"공원|주차장|축구장|야구장|육상트랙|둔치|고수부지"
)

CITY_TO_REGION = {
    "영월": "강원", "원주": "강원", "홍천": "강원", "춘천": "강원", "삼척": "강원",
    "가평": "경기", "여주": "경기", "양평": "경기",
    "부안": "전북", "정읍": "전북", "무주": "전북", "전주": "전북",
    "예천": "경북", "문경": "경북", "상주": "경북", "안동": "경북",
    "김해": "경남", "고성": "강원",  # "경상남도 고성군"은 정식 명칭 단계에서 먼저 "경남"으로 잡힌다
    "여수": "전남", "나주": "전남",
    "제천": "충북", "영동": "충북", "충주": "충북",
    "공주": "충남", "부여": "충남",
    # 아래는 "종합경기장" 오판을 고치면서 '전국'으로 떨어지게 된 곳들.
    # 실제 데이터에서 확인한 것만 넣는다.
    "장수": "전북", "군산": "전북", "정읍": "전북",
    "창원": "경남", "양산": "경남",
    "정선": "강원", "화천": "강원", "평창": "강원", "태백": "강원", "가평": "경기",
    "홍주": "충남", "홍성": "충남",
    "울진": "경북",
    "담양": "전남",
    # 서울에서 대회가 자주 열리는 장소 이름
    "상암": "서울", "여의도": "서울", "뚝섬": "서울", "잠실": "서울", "반포": "서울",
}


def guess_region(location: str) -> str:
    text = str(location or "")
    # 정식 명칭("경상남도")은 꼬리말과 글자가 겹칠 일이 없으니 먼저 본다.
    for full, short in REGION_FULL_NAME.items():
        if full in text:
            return short
    # 약칭("경기")은 "경기장" 같은 꼬리말과 겹치므로 그걸 지우고 본다.
    for campus, region in CAMPUS_TO_REGION.items():
        if campus in text:
            return region
    cleaned = VENUE_NOISE.sub(" ", text)
    for r in REGIONS:
        if r in cleaned:
            return r
    # 시·군 이름은 다른 낱말 한가운데 박혀 있으면 지명이 아니다.
    # 설"익산"한계령, 우"이천" 다목적광장 같은 것을 걸러낸다.
    for city, region in CITY_TO_REGION.items():
        c = re.escape(city)
        # 낱말 맨 앞에 오거나, 뒤에 행정 단위가 붙으면 지명으로 본다.
        # 설"익산"한계령, 우"이천" 은 둘 다 아니라서 걸러진다.
        if re.search(rf"(?<![가-힣]){c}", cleaned) or re.search(rf"{c}[시군읍면동구]", cleaned):
            return region
    return "전국"


def guess_year(month: int, day: int) -> int:
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    candidate = datetime(today.year, month, day)
    grace_period_days = 90
    if (today - candidate).days > grace_period_days:
        return today.year + 1
    return today.year


def slugify(name: str, date: str, prefix: str) -> str:
    base = re.sub(r"[^0-9A-Za-z가-힣]+", "-", name).strip("-").lower()
    return f"{prefix}-{base}-{date}"


def blank_event(**kwargs) -> dict:
    base = {
        "id": None,
        "sport": "marathon",
        "sportLabel": "마라톤",
        "name": "",
        "date": None,
        "time": "미확인",
        "location": "",
        "region": "전국",
        "distances": ["거리 미확인"],
        "organizer": None,
        "organizerPhone": None,
        "regDeadline": None,
        "regClosed": None,
        "lat": None,
        "lng": None,
        "saves": 0,
        "savesTrend7d": 0,
        "sourceUrl": None,
        "applyUrl": None,
    }
    base.update(kwargs)
    return base


def parse_date_cell(text: str) -> str | None:
    m = re.search(r"(\d{1,2})/(\d{1,2})", text)
    if not m:
        return None
    month, day = int(m.group(1)), int(m.group(2))
    # 로드런 목록은 날짜 칸 첫 줄에 연도(2027 등)를 적는다. 있으면 그대로 쓴다.
    # 월/일만으로 추정하면 내년 9월 대회가 올해(지난) 9월로 잘못 들어간다.
    ym = re.search(r"(20\d{2})\s*\n?\s*" + re.escape(m.group(0)), text)
    year = int(ym.group(1)) if ym else guess_year(month, day)
    return f"{year:04d}-{month:02d}-{day:02d}"


def parse_name_cell(text: str) -> tuple[str, list[str]]:
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    if not lines:
        return "", []
    name = lines[0]
    distances = []
    for l in lines[1:]:
        distances.extend([d.strip() for d in l.split(",") if d.strip()])
    return name, distances or ["거리 미확인"]


def parse_organizer_cell(cell) -> tuple[str | None, str | None]:
    text = cell.get_text("\n", strip=True)
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    if not lines:
        return None, None
    name = None
    phone = None
    for l in lines:
        if l.startswith("☎"):
            phone = l.replace("☎", "").strip()
        elif name is None:
            name = l
    return name, phone


def parse_homepage_url(organizer_cell) -> str | None:
    for a in organizer_cell.find_all("a"):
        href = a.get("href", "").strip()
        if href.startswith("http://") or href.startswith("https://"):
            return href
    return None


def parse_detail_url(cell) -> str | None:
    a = cell.find("a")
    if not a:
        return None
    href = a.get("href", "")
    m = re.search(r"view\.php\?no=\d+", href)
    if not m:
        return None
    return ROADRUN_DETAIL_BASE + m.group(0)


def fetch_roadrun_deadline(detail_url: str) -> str | None:
    """roadrun.co.kr 목록 페이지엔 접수기간이 없고, 개별 상세 페이지(view.php?no=...)에만
    '접수기간: 2026년6월30일~2026년7월31일' 형태로 존재한다. 상세 페이지를 추가로 방문해
    종료일(~ 뒤 날짜)만 뽑아 ISO 형식으로 반환한다. 실패해도 조용히 None을 반환해
    전체 수집이 중단되지 않도록 한다."""
    try:
        resp = requests.get(detail_url, timeout=10, headers=HEADERS)
        resp.encoding = resp.apparent_encoding
        soup = BeautifulSoup(resp.text, "html.parser")
        tds = soup.find_all("td")
        for i, td in enumerate(tds):
            if td.get_text(strip=True) == "접수기간" and i + 1 < len(tds):
                period_text = tds[i + 1].get_text(strip=True)
                m = re.search(r"~\s*(\d{4})년\s*(\d{1,2})월\s*(\d{1,2})일", period_text)
                if m:
                    y, mo, d = m.groups()
                    return f"{int(y):04d}-{int(mo):02d}-{int(d):02d}"
                return None
    except Exception:
        return None
    return None


def roadrun_next_year_params() -> dict:
    """내년 1월 1일(한국 시간)부터의 목록. 기본 목록은 올해 말까지만 보여 줘서 내년 대회가 통째로 빠졌다.
    로드런 '전체일정' 주소(list.php?today=<초 단위 시각>&todays=Y)의 today 값을 내년 1월 1일 0시(KST)로 바꾼 것이다."""
    from datetime import timezone, timedelta
    kst = timezone(timedelta(hours=9))
    y = datetime.now(kst).year + 1
    return {"today": int(datetime(y, 1, 1, tzinfo=kst).timestamp()), "todays": "Y"}


def _roadrun_probe():
    """임시 진단: 로드런 검색 폼의 전송 방식과 필드 이름·값을 로그에 찍는다(확인 뒤 지운다)."""
    try:
        r = requests.get(ROADRUN_URL, timeout=15, headers=HEADERS)
        r.encoding = r.apparent_encoding
        sp = BeautifulSoup(r.text, "html.parser")
        for f in sp.find_all("form"):
            print("  [probe] form action=%r method=%r" % (f.get("action"), f.get("method")))
            for el in f.find_all(["select", "input"]):
                if el.name == "select":
                    opts = [(o.get("value"), o.get_text(strip=True)) for o in el.find_all("option")][:14]
                    print("  [probe]   select name=%r options=%s" % (el.get("name"), opts))
                else:
                    print("  [probe]   input name=%r type=%r value=%r" % (el.get("name"), el.get("type"), el.get("value")))
        for sc in sp.find_all("script"):
            t = sc.get_text()
            if "year" in t.lower() or "submit" in t.lower():
                print("  [probe] script:", t.strip()[:300].replace("\n", " "))
    except Exception as exc:
        print("  [probe] 실패:", exc)


def fetch_roadrun() -> list[dict]:
    _roadrun_probe()
    events = _fetch_roadrun_page(None)
    seen = {e["id"] for e in events}
    try:
        extra = _fetch_roadrun_page(roadrun_next_year_params())
    except Exception as exc:  # 내년 목록이 막혀도 기본 목록 수집은 유지한다
        print(f"  [roadrun] 내년 목록 수집 실패: {exc}")
        extra = []
    added = [e for e in extra if e["id"] not in seen]
    print(f"  [roadrun] 기본 목록 {len(events)}건 + 내년 목록 {len(added)}건 추가")
    return events + added


def _fetch_roadrun_page(params: dict | None) -> list[dict]:
    resp = requests.get(ROADRUN_URL, params=params, timeout=15, headers=HEADERS)
    resp.encoding = resp.apparent_encoding
    soup = BeautifulSoup(resp.text, "html.parser")

    tables = soup.find_all("table")
    target = max(tables, key=lambda t: len(t.find_all("tr")))

    events = []
    for row in target.find_all("tr"):
        cells = row.find_all("td")
        if len(cells) != 4:
            continue

        date_text = cells[0].get_text("\n", strip=True)
        name_text = cells[1].get_text("\n", strip=True)
        location = cells[2].get_text(" ", strip=True)

        date_iso = parse_date_cell(date_text)
        name, distances = parse_name_cell(name_text)
        if not date_iso or not name:
            continue

        sport, sport_label = guess_sport(name)
        organizer, phone = parse_organizer_cell(cells[3])
        detail_url = parse_detail_url(cells[1])
        homepage_url = parse_homepage_url(cells[3])

        # 목록에 없는 접수기간을 상세 페이지에서 추가로 가져온다. 대상 사이트에
        # 부담을 주지 않도록 매 요청 사이 짧은 랜덤 딜레이를 둔다.
        reg_deadline = None
        if detail_url:
            reg_deadline = fetch_roadrun_deadline(detail_url)
            time.sleep(random.uniform(0.15, 0.35))

        events.append(blank_event(
            id=slugify(name, date_iso, "rr"),
            sport=sport,
            sportLabel=sport_label,
            name=name,
            date=date_iso,
            location=location,
            region=guess_region(location),
            distances=distances,
            organizer=organizer,
            organizerPhone=phone,
            regDeadline=reg_deadline,
            sourceUrl=ROADRUN_URL,
            applyUrl=homepage_url or detail_url or ROADRUN_URL,
        ))

    return events


CYCLO_MEETUP_API_BASE = "https://cyclo.kr/api/meetup/"


def format_km(distance: float) -> str:
    if distance == int(distance):
        return f"{int(distance)}km"
    return f"{distance}km"


def fetch_cyclo_detail(meetup_id: int) -> tuple[str | None, list[str], bool | None, float | None, float | None]:
    """개별 대회 상세 API에서 원문 링크, 코스 거리, 접수 마감 여부, 좌표를 함께 가져옵니다.
    cyclo.kr API는 명시적인 접수 마감일 필드가 없고, 대신 is_closed(현재 마감 여부) 불리언만 제공합니다.
    위경도는 최상위가 아니라 address.latitude/longitude에 중첩되어 있습니다."""
    try:
        resp = requests.get(f"{CYCLO_MEETUP_API_BASE}{meetup_id}", timeout=10, headers=HEADERS)
        data = resp.json()
        outlink = data.get("outlink") or None
        courses = data.get("courses") or []
        distances = [format_km(c["distance"]) for c in courses if c.get("distance")]
        is_closed = data.get("is_closed")
        address = data.get("address") or {}
        lat = address.get("latitude")
        lng = address.get("longitude")
        return outlink, distances, is_closed, lat, lng
    except Exception:
        return None, [], None, None, None


def fetch_cyclo() -> list[dict]:
    resp = requests.get(CYCLO_API_URL, timeout=15, headers=HEADERS)
    resp.raise_for_status()
    groups = resp.json()

    events = []
    for group in groups:
        for m in group.get("meetups", []):
            name = m.get("name", "").strip()
            dest_date = m.get("dest_date")
            if not name or not dest_date:
                continue

            date_iso = dest_date.split(" ")[0]
            time_str = dest_date.split(" ")[1][:5] if " " in dest_date else "미확인"
            location = (m.get("address") or {}).get("name", "장소 미확인")
            organizer = m.get("organizer")
            meetup_id = m.get("id")

            outlink, distances, is_closed, lat, lng = fetch_cyclo_detail(meetup_id) if meetup_id else (None, [], None, None, None)
            detail_url = f"https://cyclo.kr/event_detail/{meetup_id}" if meetup_id else CYCLO_FALLBACK_URL

            events.append(blank_event(
                id=slugify(name, date_iso, "cy"),
                sport="cycling",
                sportLabel="자전거",
                name=name,
                date=date_iso,
                time=time_str,
                location=location,
                region=guess_region(location),
                distances=distances or ["거리 미확인"],
                organizer=organizer,
                regClosed=is_closed,
                lat=lat,
                lng=lng,
                sourceUrl=CYCLO_FALLBACK_URL,
                applyUrl=outlink or detail_url,
            ))

    return events


RUNNINGWIKI_URL = "https://runningwikii.com/"


def fetch_runningwiki() -> list[dict]:
    resp = requests.get(RUNNINGWIKI_URL, timeout=15, headers=HEADERS)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    table = soup.find("table")
    if not table:
        return []

    events = []
    this_year = datetime.now().year

    for row in table.find_all("tr"):
        cells = row.find_all("td")
        if len(cells) != 4:
            continue

        date_text = cells[0].get_text(" ", strip=True)
        m = re.search(r"(\d{1,2})월\s*(\d{1,2})일", date_text)
        if not m:
            continue
        month, day = int(m.group(1)), int(m.group(2))
        date_iso = f"{this_year:04d}-{month:02d}-{day:02d}"

        name_link = cells[1].find("a")
        if not name_link:
            continue
        name = name_link.get_text(strip=True)
        course_span = cells[1].find("span", class_="race-courses")
        distances = [course_span.get_text(strip=True)] if course_span else ["거리 미확인"]

        region = cells[2].get_text(strip=True) or "전국"

        status_span = cells[3].find("span")
        reg_deadline = status_span.get("data-deadline") if status_span else None

        detail_url = name_link.get("href")

        sport, sport_label = guess_sport(name)

        events.append(blank_event(
            id=slugify(name, date_iso, "rw"),
            sport=sport,
            sportLabel=sport_label,
            name=name,
            date=date_iso,
            location=region,
            region=guess_region(region),
            distances=distances,
            regDeadline=reg_deadline,
            sourceUrl=RUNNINGWIKI_URL,
            applyUrl=detail_url or RUNNINGWIKI_URL,
        ))

    return events


HYROX_LIST_URL = "https://hyroxsouthkorea.com/find-your-race/"
HYROX_CITY_KEYWORDS = ["SEOUL", "INCHEON"]
MONTH_ABBR = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
    "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12,
}


def parse_hyrox_date(text: str) -> str | None:
    m = re.search(r"(\d{1,2})\.\s*([A-Za-z]{3})\.?\s*(\d{4})", text)
    if not m:
        return None
    day = int(m.group(1))
    month = MONTH_ABBR.get(m.group(2))
    year = int(m.group(3))
    if not month:
        return None
    return f"{year:04d}-{month:02d}-{day:02d}"


def fetch_hyrox_ticket_url(detail_url: str) -> str | None:
    try:
        resp = requests.get(detail_url, timeout=15, headers=HEADERS)
        soup = BeautifulSoup(resp.text, "html.parser")
        for a in soup.find_all("a"):
            href = a.get("href", "")
            if "hyrox.com/event" in href:
                return href
    except Exception:
        pass
    return None


def fetch_hyrox() -> list[dict]:
    resp = requests.get(HYROX_LIST_URL, timeout=15, headers=HEADERS)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    items = soup.select(".w-grid-item.event")
    events = []

    for item in items:
        text = item.get_text(" ", strip=True)
        if not any(city in text.upper() for city in HYROX_CITY_KEYWORDS):
            continue

        link = item.find("a")
        if not link:
            continue
        detail_url = link.get("href")

        name_el = item.select_one(".post_title")
        name = name_el.get_text(strip=True) if name_el else text[:40]

        date_iso = parse_hyrox_date(text)
        if not date_iso:
            continue

        location = "서울" if "SEOUL" in text.upper() else "인천"
        ticket_url = fetch_hyrox_ticket_url(detail_url) if detail_url else None

        events.append(blank_event(
            id=slugify(name, date_iso, "hx"),
            sport="hyrox",
            sportLabel="하이록스",
            name=name,
            date=date_iso,
            location=location,
            region=location,
            distances=["하이록스"],
            sourceUrl=HYROX_LIST_URL,
            applyUrl=ticket_url or detail_url or HYROX_LIST_URL,
        ))

    return events


TRIATHLON_URL = "https://triathlon.or.kr/events/tour/"
TRIATHLON_BASE = "https://triathlon.or.kr"

TRIATHLON_NON_RACE_KEYWORDS = ["정기교육", "세미나", "강습회", "심판"]
TRIATHLON_COURSE_KEYWORDS = [
    "아이언맨", "하프코스", "올림픽코스", "스탠다드", "스프린트", "슈퍼스프린트",
    "아쿠아슬론", "듀애슬론", "킹코스", "숏코스", "미니코스",
]


def parse_triathlon_date(text: str) -> str | None:
    m = re.match(r"(\d{4})\.(\d{1,2})\.(\d{1,2})", text.strip())
    if not m:
        return None
    year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
    return f"{year:04d}-{month:02d}-{day:02d}"


def is_triathlon_non_race(name: str) -> bool:
    """대회규정 정기교육, 심판 강습회, 승급 세미나 등 실제 대회가 아닌 협회 공지를 걸러냅니다."""
    return any(k in name for k in TRIATHLON_NON_RACE_KEYWORDS)


def parse_triathlon_course(info_text: str, name: str = "") -> list[str]:
    """목록 페이지의 '코스: ...' 텍스트, 없으면 제목의 괄호/키워드에서 종목·코스 정보를 추출합니다."""
    m = re.search(r"코스:\s*(.+)", info_text)
    if m:
        course_text = m.group(1).strip()
        if course_text:
            return [course_text]

    # Fallback 1: 제목 괄호 안에 코스 정보가 있는 경우
    # 예: "...전국 철인3종대회(토요일: 스프린트 / 일요일: 스탠다드)"
    paren_m = re.search(r"\(([^)]+)\)", name)
    if paren_m and any(k in paren_m.group(1) for k in TRIATHLON_COURSE_KEYWORDS):
        parts = [p.strip() for p in re.split(r"[/,]", paren_m.group(1)) if p.strip()]
        if parts:
            return parts

    # Fallback 2: 제목 자체에 코스 키워드가 포함된 경우
    found = [k for k in TRIATHLON_COURSE_KEYWORDS if k in name]
    if found:
        return found

    return ["종목 미확인"]


def fetch_triathlon() -> list[dict]:
    resp = requests.get(TRIATHLON_URL, timeout=15, headers=HEADERS)
    resp.encoding = resp.apparent_encoding
    soup = BeautifulSoup(resp.text, "html.parser")

    events = []
    for row in soup.select("table tr"):
        cells = row.find_all("td")
        if len(cells) != 3:
            continue

        info_text = cells[0].get_text("\n", strip=True)
        lines = [l for l in info_text.split("\n") if l.strip()]
        if len(lines) < 2:
            continue

        name = lines[1] if lines[0] in ("접수중", "접수예정", "접수마감") else lines[0]
        if is_triathlon_non_race(name):
            continue

        location_match = re.search(r"장소:\s*(.+)", info_text)
        location = location_match.group(1).strip() if location_match else "전국"
        distances = parse_triathlon_course(info_text, name)

        date_text = cells[1].get_text(strip=True)
        date_iso = parse_triathlon_date(date_text)
        if not date_iso or not name:
            continue

        link = cells[0].find("a")
        detail_url = None
        if link:
            href = link.get("href", "")
            detail_url = TRIATHLON_BASE + href if href.startswith("/") else href

        events.append(blank_event(
            id=slugify(name, date_iso, "tri"),
            sport="triathlon",
            sportLabel="철인3종",
            name=name,
            date=date_iso,
            location=location,
            region=guess_region(location),
            distances=distances,
            sourceUrl=TRIATHLON_URL,
            applyUrl=detail_url or TRIATHLON_URL,
        ))

    return events

RUNNINGMAP_BASE = "https://runningmap.kr"
RUNNINGMAP_SUPABASE_URL = "https://cukapfkyrfchluxgpixt.supabase.co/rest/v1/races"


def find_runningmap_supabase_key() -> str | None:
    try:
        html = requests.get(RUNNINGMAP_BASE, timeout=15, headers=HEADERS).text
        script_match = re.search(r'src="(/assets/index-[^"]+\.js)"', html)
        if not script_match:
            return None
        js_url = RUNNINGMAP_BASE + script_match.group(1)
        js_text = requests.get(js_url, timeout=15, headers=HEADERS).text

        new_format = re.search(r"sb_publishable_[\w-]+", js_text)
        if new_format:
            return new_format.group(0)
        old_format = re.search(r"eyJ[\w-]+\.[\w-]+\.[\w-]+", js_text)
        return old_format.group(0) if old_format else None
    except Exception:
        return None


def fetch_runningmap() -> list[dict]:
    key = find_runningmap_supabase_key()
    if not key:
        return []

    headers = {**HEADERS, "apikey": key, "Authorization": f"Bearer {key}"}

    # limit 없이 한 번만 부르면 안 된다. PostgREST 는 서버 쪽 상한이 걸려 있을
    # 수 있고, 정렬이 race_date 오름차순이라 잘리는 쪽이 하필 가장 나중 대회다.
    # 즉 내년 대회부터 사라진다. 끝까지 받아 온다.
    #
    # 한 번에 몇 개를 주는지는 서버가 정한다. 받은 만큼만 건너뛰면 상한이
    # 얼마든 상관없이 끝까지 간다. 날짜가 같은 줄의 순서가 흔들려 겹쳐
    # 들어와도 뒤의 중복 제거가 걸러 준다.
    rows, offset, page = [], 0, 0
    while True:
        resp = requests.get(
            f"{RUNNINGMAP_SUPABASE_URL}?select=*&order=race_date.asc"
            f"&limit=1000&offset={offset}",
            headers=headers, timeout=15,
        )
        resp.raise_for_status()
        batch = resp.json()
        if not isinstance(batch, list) or not batch:
            break
        rows.extend(batch)
        offset += len(batch)
        page += 1
        if offset >= 50000 or page >= 60:
            print("[runningmap] 받은 줄이 너무 많다 — 끊는다 (%d줄)" % offset,
                  file=sys.stderr)
            break
    print("[runningmap] %d줄 (%d쪽)" % (len(rows), page))

    events = []
    for row in rows:
        name = row.get("name")
        date_iso = row.get("race_date")
        if not name or not date_iso:
            continue
        date_iso = str(date_iso)[:10]

        location = row.get("location") or "장소 미확인"
        # 소스가 지역을 "전국"으로 주는 경우가 많은데, 장소에 "경상남도 양산시"
        # 처럼 또렷한 지명이 들어 있으면 그쪽이 더 정확하다. 전국은 "모름"으로 본다.
        region = row.get("region") or ""
        if region in ("", "전국"):
            region = guess_region(location) or "전국"
        reg_deadline = row.get("reg_end")
        apply_url = row.get("apply_url") or row.get("homepage_url")
        organizer = row.get("organizer")
        courses = row.get("courses")
        distances = courses if isinstance(courses, list) and courses else ["거리 미확인"]
        race_time = row.get("race_time") or "미확인"
        lat = row.get("lat")
        lng = row.get("lng")

        sport, sport_label = guess_sport(name)

        events.append(blank_event(
            id=slugify(name, date_iso, "rm"),
            sport=sport,
            sportLabel=sport_label,
            name=name,
            date=date_iso,
            time=race_time,
            location=location,
            region=region,
            distances=distances,
            organizer=organizer,
            regDeadline=str(reg_deadline)[:10] if reg_deadline else None,
            lat=lat,
            lng=lng,
            sourceUrl=RUNNINGMAP_BASE,
            applyUrl=apply_url or RUNNINGMAP_BASE,
        ))

    return events


RUNNERON_LIST_URL = "https://www.runneron.com/marathon"
RUNNERON_BASE = "https://www.runneron.com"


def fetch_runneron_detail(detail_url: str) -> tuple[str | None, str | None, str | None]:
    try:
        resp = requests.get(detail_url, timeout=15, headers=HEADERS)
        soup = BeautifulSoup(resp.text, "html.parser")

        homepage = None
        for a in soup.find_all("a"):
            if "공식 홈페이지" in a.get_text() or "접수 페이지" in a.get_text():
                href = a.get("href", "")
                if href.startswith("http"):
                    homepage = href
                    break

        text = soup.get_text()
        m = re.search(r"접수기간\s*([\d.]+)\s*~\s*([\d.]+)", text)
        reg_start = reg_end = None
        if m:
            reg_start = m.group(1).replace(".", "-")
            reg_end = m.group(2).replace(".", "-")

        return homepage, reg_start, reg_end
    except Exception:
        return None, None, None


def fetch_runneron() -> list[dict]:
    resp = requests.get(RUNNERON_LIST_URL, timeout=15, headers=HEADERS)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    events = []
    for card in soup.select("a.marathon_card"):
        name = card.select_one(".marathon_card_name")
        if not name:
            continue
        name = name.get_text(strip=True)

        date_el = card.select_one(".marathon_card_date")
        date_text = date_el.get_text(" ", strip=True) if date_el else ""
        m = re.search(r"(\d{1,2})\.(\d{1,2})", date_text)
        if not m:
            continue
        month, day = int(m.group(1)), int(m.group(2))
        date_iso = f"{guess_year(month, day):04d}-{month:02d}-{day:02d}"

        loc_el = card.select_one(".marathon_card_loc")
        location = loc_el.get_text(strip=True) if loc_el else "장소 미확인"
        region_el = card.select_one(".marathon_card_region")
        region = region_el.get_text(strip=True) if region_el else guess_region(location)

        meta_el = card.select_one(".marathon_card_meta")
        distances = ["거리 미확인"]
        if meta_el:
            meta_lines = [l.strip() for l in meta_el.get_text("\n").split("\n") if l.strip() and l.strip() != location]
            if meta_lines:
                distances = meta_lines

        detail_href = card.get("href", "")
        detail_url = RUNNERON_BASE + detail_href if detail_href.startswith("/") else detail_href

        homepage, reg_start, reg_end = fetch_runneron_detail(detail_url) if detail_url else (None, None, None)

        sport, sport_label = guess_sport(name)

        events.append(blank_event(
            id=slugify(name, date_iso, "ro"),
            sport=sport,
            sportLabel=sport_label,
            name=name,
            date=date_iso,
            location=location,
            region=region,
            distances=distances,
            regDeadline=reg_end,
            sourceUrl=RUNNERON_LIST_URL,
            applyUrl=homepage or detail_url or RUNNERON_LIST_URL,
        ))

    return events


KOREASKATE_API_URL = "https://koreaskate.or.kr/api/schedule"
KOREASKATE_BASE_URL = "https://koreaskate.or.kr/news/schedule/"
KOREASKATE_OVERSEAS_KEYWORDS = ["중국", "일본", "대만", "이탈리아", "브라질", "파라과이", "세네갈", "미국", "유럽"]


def fetch_koreaskate() -> list[dict]:
    """대한롤러스포츠연맹 API에서 '생활체육'/'마라톤' 카테고리(동호인 참가형)만 골라 수집합니다.
    학교/실업팀 대항전, 국가대표 선발전 등 엘리트 전용 대회와 해외 대회는 제외합니다."""
    events = []
    current_year = datetime.now().year
    for year in (current_year, current_year + 1):
        try:
            resp = requests.get(f"{KOREASKATE_API_URL}?year={year}", timeout=15, headers=HEADERS)
            resp.raise_for_status()
            items = resp.json()
        except Exception:
            continue

        for item in items:
            title = (item.get("title") or "").strip()
            if not title or not ("생활체육" in title or "마라톤" in title):
                continue
            location = item.get("location") or "장소 미확인"
            if any(kw in location for kw in KOREASKATE_OVERSEAS_KEYWORDS):
                continue
            event_date = item.get("eventDate")
            if not event_date:
                continue
            date_iso = str(event_date)[:10]

            events.append(blank_event(
                id=slugify(title, date_iso, "ks"),
                sport="inline",
                sportLabel="인라인",
                name=title,
                date=date_iso,
                location=location,
                region=guess_region(location),
                distances=["거리 미확인"],
                sourceUrl=KOREASKATE_BASE_URL,
                applyUrl=KOREASKATE_BASE_URL,
            ))
    return events


SOURCES = [
    ("roadrun.co.kr", fetch_roadrun),
    ("cyclo.kr", fetch_cyclo),
    ("runningwikii.com", fetch_runningwiki),
    # ("hyroxsouthkorea.com", fetch_hyrox),  # 2026-08-27: robots.txt에서 anthropic-ai 등 AI 크롤러를 명시적으로 차단하고 있어 사용 중단
    ("triathlon.or.kr", fetch_triathlon),
    ("runningmap.kr", fetch_runningmap),
    ("runneron.com", fetch_runneron),
    ("koreaskate.or.kr", fetch_koreaskate),
]


# 같은 대회가 소스마다 조금씩 다르게 적혀 들어온다.
#   "제3회서울트레일런 대회" / "제3회 서울트레일런 대회"   (띄어쓰기)
#   "2026 연수 꿈이음길 러닝대회" / "연수 꿈이음길 러닝대회"  (앞머리 연도)
# 예전에는 이름을 글자 그대로 비교해서 이런 것들이 전부 별개 대회로 남았고,
# 그 결과 전체의 19%가 중복이었다. 캘린더에 같은 대회가 세 번 뜨고,
# e/<id>.html 도 세 벌씩 생겨 검색엔진에는 중복 콘텐츠로 보인다.
def normalize_name(name: str) -> str:
    s = str(name or "")
    s = re.sub(r"^\s*20\d{2}\s*년?\s*", "", s)   # 앞머리 연도
    s = re.sub(r"제?\s*\d+\s*회", "", s)          # 제N회
    s = re.sub(r"\s*20\d{2}\s*$", "", s)          # 뒤쪽 연도
    # 소스에 따라 이름 끝에 거리가 붙어 온다 ("마블런 20265km10km2.")
    s = re.sub(r"(\d+(\.\d+)?\s*k?m?\s*)+\d*\.?$", "", s)
    s = re.sub(r"[^0-9A-Za-z가-힣]", "", s)        # 공백·기호
    s = re.sub(r"대회$", "", s)                     # 끝에 붙은 "대회"
    return s.lower()

# 주의: "… in 올림픽공원" 처럼 장소가 이름에 붙는 경우는 지우지 않는다.
# "사우나런 in 올림픽공원" 과 "사우나런 in 석촌호수" 는 같은 날 열리는
# 서로 다른 대회라서, 지웠다가는 하나를 잘못 지운다.


def _meaningful(v) -> bool:
    if v is None:
        return False
    s = str(v).strip()
    return bool(s) and not _PLACEHOLDER_RE.fullmatch(s)


def _completeness(ev: dict) -> int:
    """정보가 더 많이 찬 레코드를 대표로 삼기 위한 점수."""
    score = 0
    for f in ("regDeadline", "applyUrl", "organizer", "organizerPhone", "sourceUrl"):
        if _meaningful(ev.get(f)):
            score += 1
    if ev.get("lat") and ev.get("lng"):
        score += 2
    score += len([d for d in (ev.get("distances") or []) if _meaningful(d)])
    # 지역명("서울")보다 실제 장소("낙산공원 중앙광장")가 쓸모 있다
    loc, region = ev.get("location"), ev.get("region")
    if _meaningful(loc) and str(loc).strip() != str(region or "").strip():
        score += 2
    return score


# ── 손으로 바로잡는 자리 ────────────────────────────────────────
# 소스가 틀린 날짜·이름을 주는 경우가 있다. 자동 규칙으로는 못 고친다 —
# 같은 이름이 다른 날짜에 있는 36건 중 대부분은 정당한 연례 개최라서
# (희망드림 2026-02-14 / 2027-02-14), 묶으면 멀쩡한 회차가 사라진다.
# 그래서 사실을 확인한 것만 data/event_overrides.json 에 적어 두고 쓴다.
OVERRIDES_PATH = "data/event_overrides.json"


def load_overrides() -> dict:
    try:
        with open(OVERRIDES_PATH, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {"drop": {}, "rename": {}}
    return {"drop": d.get("drop") or {}, "rename": d.get("rename") or {}}


def apply_renames(events: list, ren: dict) -> int:
    """중복 제거 전에 이름을 맞춰 둔다. 그래야 같은 묶음으로 들어간다."""
    n = 0
    for ev in events:
        new = ren.get(ev.get("id"))
        if new and ev.get("name") != new:
            ev["name"] = new
            n += 1
    return n


def apply_drops(events: list, drop: dict, aliases: dict) -> int:
    """지정한 id 를 빼고, 그 주소는 같은 대회의 살아남은 쪽으로 넘긴다."""
    if not drop:
        return 0
    bad = set(drop)
    keep = [e for e in events if e.get("id") not in bad]
    gone = [e for e in events if e.get("id") in bad]
    by_norm = {}
    for e in keep:
        by_norm.setdefault(normalize_name(e.get("name")), e["id"])
    for e in gone:
        target = drop.get(e["id"]) or by_norm.get(normalize_name(e.get("name")))
        if target:
            aliases[e["id"]] = target
    events[:] = keep
    return len(gone)


# ── 같은 대회가 '코스명이 앞에 붙은 이름'으로 한 번 더 들어온다 ──────
# 소스가 코스/부문을 제목에 끼워 넣은 채로 한 줄을 더 내보낸다:
#   "제16회 대전서구청장배 마라톤대회"
#   "가족코스 건강코스 제16회 대전서구청장배 마라톤대회"   ← 같은 대회
#   "제3회 무등산더블하트국제트레일런대회 추가접수"          ← 같은 대회
# normalize_name 은 "제N회"와 앞머리 연도만 떼므로 이런 건 못 잡고,
# 11/15 하루에만 29건 중 6건이 이렇게 중복이었다(전체의 21%).
#
# 이름만으로는 판단이 위험해서(같은 장소에서 다른 대회가 열린다),
# 날짜·주최·접수처가 모두 같은 묶음 안에서, 한쪽 이름이 다른 쪽을
# 통째로 품고 있을 때만 긴 쪽의 이름을 짧은 쪽에 맞춘다. 이름이 같아지면
# 그 다음의 dedupe_across_sources 가 평소대로 하나로 합친다.
_CANCEL_RE = re.compile(r"취소")

# 이름에 덧붙어 들어오는 군더더기: 코스·부문·참가형태, 접수 상태,
# 그리고 소스가 흘린 기호/숫자 조각("-P", "37: 20:11", "100s -J").
_JUNK_AFFIX_RE = re.compile(
    r"코스|부문|학생부?|초등|중등|고등|대학부|일반부|장애인|휠체어|가족|패밀리"
    r"|단체|개인|커플|인1조|인조|걷기|워킹|walk|run&|추가접수|접수|모집|마감"
    r"|준비중|회전|차레이스|레이스$|운동|프로그램|건강|슬로조깅|로드레이스"
    r"|산악|트레일런$|지역|체험|이벤트|기념품"
    # 소스가 기사 제목을 이름에 흘려 넣는 경우("…마라톤마라톤 완주 팁")
    r"|완주\s*팁|후기|방법|준비물|가이드|안내|정보|추천|주의", re.I)


def _is_junk_affix(extra: str) -> bool:
    """덧붙은 조각이 대회 이름의 일부가 아니라 군더더기인가."""
    e = (extra or "").strip()
    if not e:
        return False
    if _JUNK_AFFIX_RE.search(e):
        return True
    # 글자가 거의 없는 조각은 소스가 흘린 찌꺼기로 본다
    letters = re.sub(r"[^가-힣A-Za-z]", "", e)
    return len(letters) <= 2


def _apply_host(u) -> str:
    """접수 URL 의 호스트. 영남알프스마라톤.kr 과 xn--... 는 같은 곳이다."""
    if not _meaningful(u):
        return ""
    raw = str(u).strip()
    h = urlsplit(raw if "//" in raw else "http://" + raw).netloc.lower().split(":")[0]
    if h.startswith("www."):
        h = h[4:]
    if h.startswith("xn--"):
        try:
            h = h.encode("ascii").decode("idna")
        except Exception:
            pass
    return h


def canonicalize_variant_names(events: list[dict]) -> int:
    """코스명·부문명이 덧붙은 변형 이름을 정식 이름으로 되돌린다."""
    groups: "dict[tuple, list[dict]]" = {}
    for ev in events:
        org = re.sub(r"[^0-9A-Za-z가-힣]", "", str(ev.get("organizer") or "")).lower()
        host = _apply_host(ev.get("applyUrl"))
        if not org or not host:
            continue          # 주최나 접수처를 모르면 손대지 않는다
        groups.setdefault((ev.get("date"), org, host), []).append(ev)

    fixed = 0
    for items in groups.values():
        if len(items) < 2:
            continue
        # 짧은 이름을 정식으로 본다. 덧붙은 쪽이 항상 더 길다.
        ranked = sorted(items, key=lambda e: len(normalize_name(e.get("name"))))
        _ = ranked
        for short in ranked:
            ns = normalize_name(short.get("name"))
            if not ns:
                continue
            for long in ranked:
                if long is short:
                    continue
                nl = normalize_name(long.get("name"))
                if nl == ns or not (nl.startswith(ns) or nl.endswith(ns)):
                    continue
                # 어느 쪽을 보여 줄지는 '덧붙은 부분'이 군더더기냐로 정한다.
                # 코스·부문 이름이면 짧은 쪽이 정식 명칭이지만,
                # "2027 서울 세계청년대회 성공 기원 평화런" 처럼 긴 쪽이
                # 정식 명칭인 경우도 있어서 짧은 쪽을 무조건 쓰면 이름이 잘린다.
                extra = nl[len(ns):] if nl.startswith(ns) else nl[: len(nl) - len(ns)]
                canon = short if _is_junk_affix(extra) else long
                # 소스가 이름을 중간에서 자른 흔적(괄호가 안 닫힘)이 있으면
                # 긴 쪽을 쓰지 않는다. "… (SEOUL PETLYMPIC & RUN" 같은 것.
                if canon is long and str(long.get("name") or "").count("(") != \
                   str(long.get("name") or "").count(")"):
                    canon = short
                other = long if canon is short else short
                if _CANCEL_RE.search(str(other.get("name") or "")) and \
                   not _CANCEL_RE.search(str(canon.get("name") or "")):
                    canon["name"] = str(canon["name"]).rstrip() + "(취소)"
                other["name"] = canon["name"]
                fixed += 1
    return fixed


def dedupe_across_sources(
    events: list[dict], known_ids: "set[str] | None" = None
) -> "tuple[list[dict], dict[str, str]]":
    """이름을 정규화해 같은 대회를 하나로 합친다.

    돌려주는 두 번째 값은 {사라진 id: 살아남은 id} 다. 이미 색인된 주소가
    404 가 되지 않도록 vercel.json 에 301 리다이렉트로 깔기 위한 것이다.
    """
    known = known_ids or set()
    groups: "dict[tuple, list[dict]]" = {}
    for ev in events:
        groups.setdefault((normalize_name(ev.get("name")), ev.get("date")), []).append(ev)

    out: list[dict] = []
    aliases: dict[str, str] = {}

    for items in groups.values():
        # 대표는 '이미 배포된 주소'를 최우선으로 고른다. 검색엔진이 알고 있는
        # 주소를 유지해야 쌓인 색인이 날아가지 않는다.
        published = [e for e in items if e.get("id") in known]
        pool = published or items
        winner = max(pool, key=_completeness)

        merged = {**winner}
        for other in items:
            if other is winner:
                continue
            for field in ("regDeadline", "organizer", "organizerPhone", "applyUrl",
                          "sourceUrl", "time", "region"):
                if not _meaningful(merged.get(field)) and _meaningful(other.get(field)):
                    merged[field] = other[field]
            # "전국"은 소스가 지역을 안 적었을 때 들어가는 기본값이다. 다른 소스가
            # 실제 지역을 알고 있으면 그쪽을 쓴다. 안 그러면 지역별 페이지에서
            # 그 대회가 통째로 빠진다(현재 전체의 22%가 "전국"으로 묶여 있다).
            if merged.get("region") == "전국" and _meaningful(other.get("region")) \
               and other["region"] != "전국":
                merged["region"] = other["region"]
            if not (merged.get("lat") and merged.get("lng")) and other.get("lat") and other.get("lng"):
                merged["lat"], merged["lng"] = other["lat"], other["lng"]
            # 지역명뿐이면 구체적인 장소로 바꾼다
            if _meaningful(other.get("location")) and \
               str(other["location"]).strip() != str(other.get("region") or "").strip() and \
               (not _meaningful(merged.get("location")) or
                    str(merged["location"]).strip() == str(merged.get("region") or "").strip()):
                merged["location"] = other["location"]
            # 거리는 소스마다 일부만 적어 두는 일이 많아 합집합으로 모은다
            seen = [d for d in (merged.get("distances") or []) if _meaningful(d)]
            for d in (other.get("distances") or []):
                if _meaningful(d) and d not in seen:
                    seen.append(d)
            merged["distances"] = seen
            merged["saves"] = max(merged.get("saves") or 0, other.get("saves") or 0)

        out.append(merged)
        for other in items:
            if other.get("id") and other["id"] != merged["id"]:
                aliases[other["id"]] = merged["id"]

    return out, aliases


def merge_and_dedupe(existing: list[dict], new_events: list[dict]) -> list[dict]:
    by_id = {ev["id"]: ev for ev in existing}
    for ev in new_events:
        prev = by_id.get(ev["id"], {})
        merged = {**ev}
        merged["saves"] = prev.get("saves", ev["saves"])
        merged["savesTrend7d"] = prev.get("savesTrend7d", ev["savesTrend7d"])
        by_id[ev["id"]] = merged

    # 예전에 저장된 철인3종 비-대회 게시물(정기교육/세미나/강습회 등)은
    # 이후 수집에서 더 이상 나타나지 않아도 계속 남아있으므로 여기서 함께 제거합니다.
    values = [
        ev for ev in by_id.values()
        if not (ev.get("sport") == "triathlon" and is_triathlon_non_race(ev.get("name", "")))
        # hyroxsouthkorea.com은 2026-08-27부로 소스에서 제외되어 더 이상 갱신되지 않으므로,
        # 남아있는 하이록스 데이터도 함께 정리합니다.
        and ev.get("sport") != "hyrox"
    ]
    return sorted(values, key=lambda e: e["date"])


# 주최측이 아직 안 정한 항목에 들어오는 문구들. 라벨이 붙은 형태도 함께 잡는다.
_PLACEHOLDER_RE = re.compile(r"(장소|시간|주최|접수|코스|거리|종목)?\s*(미확인|미정|확인\s*중|추후\s*공지|별도\s*공지)")


def ics_escape(text: str) -> str:
    return (text or "").replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;").replace("\n", "\\n")


def ics_fold(line: str) -> str:
    """RFC 5545: 한 줄은 75옥텟을 넘지 못한다. 넘으면 접고 다음 줄을 공백으로 시작한다.
    한글은 UTF-8에서 3바이트라 글자 중간에서 자르면 캘린더 앱이 깨뜨린다.
    그래서 바이트가 아니라 '글자를 더해 가며 바이트를 세는' 방식으로 자른다."""
    out, cur, used, first = [], [], 0, True
    for ch in line:
        n = len(ch.encode("utf-8"))
        limit = 75 if first else 74   # 이어지는 줄은 앞의 공백 1옥텟을 쓴다
        if used + n > limit:
            out.append("".join(cur))
            cur, used, first = [ch], n, False
        else:
            cur.append(ch)
            used += n
    out.append("".join(cur))
    return "\r\n ".join(out)


# 구독자가 실제로 받고 싶은 알림은 둘이다: 접수 마감(놓치면 출전 불가)과 대회 당일.
# 둘 다 VALARM 으로 넣으면 구글/애플 캘린더가 알아서 푸시를 보내 준다.
# 서버도, 계정도, 이메일 발송도 필요 없다.
def _valarm(trigger: str, text: str) -> list[str]:
    return ["BEGIN:VALARM", "ACTION:DISPLAY",
            f"TRIGGER:{trigger}", f"DESCRIPTION:{ics_escape(text)}", "END:VALARM"]


def _event_block(ev: dict, now_stamp: str) -> list[str]:
    """대회 하루 + (접수 마감이 아직 안 지났으면) 접수 마감일, 두 개의 일정을 만든다."""
    blocks: list[str] = []
    name = ev.get("name", "대회")
    dt = ev["date"].replace("-", "")
    url = f"https://calrank.kr/e/{quote(ev['id'])}.html"

    def val(key):
        """'미확인', '장소 미확인' 같은 자리채움 값은 빼고 돌려준다.
        캘린더에 그대로 들어가면 알림마다 의미 없는 줄이 하나씩 붙는다."""
        v = ev.get(key)
        if v is None:
            return None
        v = str(v).strip()
        if not v or v in {"-", "none", "None"}:
            return None
        if _PLACEHOLDER_RE.fullmatch(v):
            return None
        return v

    desc_parts = []
    dists = [str(d).strip() for d in (ev.get("distances") or [])]
    dists = [d for d in dists if d and not _PLACEHOLDER_RE.fullmatch(d)]
    if dists:
        desc_parts.append("종목: " + ", ".join(dists))
    for key, label in (("time", "시간"), ("location", "장소"),
                       ("regDeadline", "접수 마감"), ("organizer", "주최"),
                       ("applyUrl", "신청")):
        v = val(key)
        if v:
            desc_parts.append(f"{label}: {v}")
    desc_parts.append(url)
    desc = ics_escape("\n".join(desc_parts))

    blocks += [
        "BEGIN:VEVENT",
        f"UID:{ev['id']}@calrank.vercel.app",
        f"DTSTAMP:{now_stamp}",
        f"DTSTART;VALUE=DATE:{dt}",
        f"SUMMARY:{ics_escape(name)}",
        f"LOCATION:{ics_escape(ev.get('location', ''))}",
        f"DESCRIPTION:{desc}",
        f"URL:{url}",
        "TRANSP:TRANSPARENT",
    ]
    blocks += _valarm("-P7D", f"{name} D-7 — 준비물과 교통편을 확인하세요")
    blocks += _valarm("-P1D", f"{name} 내일입니다 — 배번과 출발 시간을 확인하세요")
    blocks.append("END:VEVENT")

    # 접수 마감일: 아직 지나지 않았고 대회일보다 앞설 때만 별도 일정으로 넣는다
    dl = ev.get("regDeadline")
    if dl and isinstance(dl, str) and len(dl) == 10:
        try:
            dl_date = datetime.strptime(dl, "%Y-%m-%d").date()
        except ValueError:
            dl_date = None
        if dl_date and dl_date >= datetime.now().date() and dl < ev["date"]:
            blocks += [
                "BEGIN:VEVENT",
                f"UID:{ev['id']}-deadline@calrank.vercel.app",
                f"DTSTAMP:{now_stamp}",
                f"DTSTART;VALUE=DATE:{dl.replace('-', '')}",
                f"SUMMARY:{ics_escape('[접수 마감] ' + name)}",
                f"DESCRIPTION:{desc}",
                f"URL:{url}",
                "TRANSP:TRANSPARENT",
            ]
            blocks += _valarm("-P3D", f"{name} 접수 마감 3일 전입니다")
            blocks += _valarm("-P1D", f"{name} 접수가 내일 마감됩니다")
            blocks.append("END:VEVENT")
    return blocks


def _write_ics(path: str, cal_name: str, cal_desc: str, events: list[dict]) -> int:
    now_stamp = datetime.now().strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//calrank//KO",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{ics_escape(cal_name)}",
        f"X-WR-CALDESC:{ics_escape(cal_desc)}",
        "X-WR-TIMEZONE:Asia/Seoul",
        # 캘린더 앱이 하루 두 번 다시 받아 가도록 (새 대회가 알아서 들어온다)
        "REFRESH-INTERVAL;VALUE=DURATION:PT12H",
        "X-PUBLISHED-TTL:PT12H",
    ]
    for ev in events:
        lines += _event_block(ev, now_stamp)
    lines.append("END:VCALENDAR")

    with open(path, "w", encoding="utf-8") as f:
        f.write("\r\n".join(ics_fold(l) for l in lines) + "\r\n")
    return len(events)


def generate_ics_feed(events: list[dict], out_path: str = "feed.ics") -> None:
    """예정 대회를 iCalendar 구독 피드로 만든다.

    전체 1,000여 개를 한 덩어리로 주면 아무도 구독하지 못하므로 종목별 피드도 같이 낸다.
    구독해 두면 새 대회가 올라올 때마다 캘린더가 알아서 받아 가고, 접수 마감과
    대회 당일에 알림이 울린다 — 계정도 이메일 발송 설비도 필요 없는 재방문 장치다."""
    today = datetime.now().date()
    upcoming = []
    for ev in events:
        try:
            ev_date = datetime.strptime(ev["date"], "%Y-%m-%d").date()
        except (KeyError, ValueError, TypeError):
            continue
        if ev_date >= today:
            upcoming.append(ev)
    upcoming.sort(key=lambda e: e["date"])

    n = _write_ics(out_path, "calrank 전체 대회 일정",
                   "calrank.kr — 마라톤·자전거·트레일·철인3종·인라인 대회 일정", upcoming)
    print(f"[feed.ics] {n}개 대회 캘린더 구독 피드 생성 완료")

    # 종목 라벨은 상수로 두지 않고 데이터에서 그대로 읽는다 (새 종목이 생겨도 따라온다)
    sports: dict[str, str] = {}
    for e in upcoming:
        sp = e.get("sport")
        if sp and sp not in sports:
            sports[sp] = e.get("sportLabel") or sp

    for sport, label in sorted(sports.items()):
        subset = [e for e in upcoming if e.get("sport") == sport]
        if not subset:
            continue
        _write_ics(f"feed-{sport}.ics", f"calrank {label} 대회 일정",
                   f"calrank.kr — {label} 대회 일정과 접수 마감 알림", subset)
        print(f"[feed-{sport}.ics] {len(subset)}개 {label} 대회")

# 첫 화면의 제목·설명은 검색에서 가장 큰 자리다. 경쟁 사이트들은 전부
# "마라톤 대회 일정"이라는 말을 제목에 그대로 넣는데, 예전 제목은
# "calrank — 전종목 대회 캘린더"여서 사람들이 치는 말이 하나도 없었다.
# 연도와 대회 수가 들어가므로 매일 갱신해 준다(안 그러면 해가 바뀌어도 그대로다).
HOME_PATH = "index.html"

# 지역 이름은 "서울 마라톤 대회 일정" 처럼 실제로 쓰이는 검색어다.
# 반면 개별 대회 이름(춘천마라톤 등)은 쓰지 않는다. 주최측과 무관한 우리가
# 그 이름을 소개문에 적으면 연관된 것처럼 읽히고, 대회가 끝나면 거짓이 된다.
MAJOR_REGIONS = ("서울", "경기", "부산", "인천", "대구", "광주", "대전",
                 "울산", "강원", "충북", "충남", "전북", "전남", "경북",
                 "경남", "제주", "세종")


def _top_regions(events: list[dict], today_iso: str, limit: int = 3) -> list[str]:
    """예정 대회가 많은 지역을 많은 순서로 고른다."""
    counts: dict[str, int] = {}
    for ev in events:
        if (ev.get("date") or "") < today_iso:
            continue
        region = str(ev.get("region") or "").strip()
        for name in MAJOR_REGIONS:
            if region.startswith(name):
                counts[name] = counts.get(name, 0) + 1
                break
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return [name for name, _n in ranked[:limit]]


# 홈 화면의 대회 목록은 script.js 가 events.json 을 받아 그린다. 그래서 서버가
# 내려주는 index.html 에는 대회가 한 건도 없고, 목록 자리에 "대회를 불러오는 중…"
# 만 남아 있었다. 자바스크립트를 돌리지 않는 크롤러에게 홈은 빈 페이지였다.
# 제목은 "2026 마라톤 대회 일정"인데 정작 대회가 없으니, 그 검색어에 대한
# 관련성이 생기지 않는다. (네이버 '마라톤 대회 일정' 노출 0회)
#
# 그래서 가까운 대회를 서버 HTML 로 미리 심는다. script.js 는 render() 에서
# grid.innerHTML = "" 로 이 자리를 비우고 다시 그리므로, 사람이 보는 화면은
# 그대로다. 자바스크립트가 늦거나 꺼져 있으면 이 목록이 그대로 보인다.
HOME_PRERENDER_LIMIT = 60

SPORT_TAG = {"marathon": "MAR", "cycling": "BIK", "trail": "TRL",
             "triathlon": "TRI", "inline": "INL"}
SPORT_VAR = {"marathon": "--marathon", "cycling": "--cycling", "trail": "--trail",
             "triathlon": "--triathlon", "inline": "--inline"}


def _h(value) -> str:
    """HTML 특수문자를 막는다. 대회 이름은 주최측이 적은 글이라 그대로 믿지 않는다."""
    return (str(value or "")
            .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def _home_cards(upcoming: list[dict]) -> str:
    rows = sorted(upcoming, key=lambda e: str(e.get("date") or ""))[:HOME_PRERENDER_LIMIT]
    out = []
    for ev in rows:
        try:
            d = datetime.strptime(str(ev.get("date")), "%Y-%m-%d").date()
            when = f"{d.month}월 {d.day}일"
        except (TypeError, ValueError):
            when = ""
        sport = str(ev.get("sport") or "marathon")
        meta = " · ".join(x for x in (_h(ev.get("location")), when,
                                      _h(ev.get("organizer"))) if x)
        out.append(
            f'<a class="event-card" href="e/{quote(str(ev.get("id")))}.html"'
            f' style="--sport-color:var({SPORT_VAR.get(sport, "--marathon")});">'
            f'<span class="ev-tag">{SPORT_TAG.get(sport, "MAR")}</span>'
            f'<div class="event-body"><div class="event-top">'
            f'<span class="event-name">{_h(ev.get("name"))}</span></div>'
            f'<p class="event-meta">{meta}</p></div>'
            f'<span class="event-chevron">\u203a</span></a>'
        )
    return "\n".join(out)


def refresh_home_meta(events: list[dict]) -> None:
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), HOME_PATH)
    if not os.path.exists(path):
        return
    today = datetime.now().date()
    today_iso = today.isoformat()
    upcoming = [e for e in events if (e.get("date") or "") >= today_iso]
    opening = [e for e in upcoming
               if e.get("regDeadline") and str(e["regDeadline"]) >= today_iso]
    year = today.year

    title = (f"{year} 전국 마라톤 대회 일정 | 마라톤·트레일러닝·자전거 접수 캘린더 | 칼랭크 CALRANK")
    # 제목은 사람들이 실제로 치는 말("마라톤 대회 일정")을 지킨다. 아무도
    # "러닝 등급 판정"으로 검색하지 않으니 제목을 그걸로 바꾸면 들어올 문이 닫힌다.
    # 대신 설명문·og는 하는 일을 앞에 둔다. 클릭 직전과 공유될 때 읽히는 자리라,
    # 여기서 "여긴 일정만 모아 둔 곳이 아니구나"가 생긴다.
    desc = (f"10km와 하프, 풀코스 기록을 넣으면 나이·성별까지 반영해 어느 등급인지 바로 나옵니다. "
            f"{year} 전국 마라톤 대회 일정에서 다음 출발선을 고르고, 접수 마감일은 "
            f"캘린더로 받으세요. 예정 대회 {len(upcoming)}개, 접수 진행 중 {len(opening)}개.")
    og_desc = (f"내 기록은 몇 등급일까. 기록 등급 판정과 {year} 전국 마라톤 대회 일정을 "
               f"한곳에서. 예정 대회 {len(upcoming)}개.")
    # 연도를 박으면 해가 바뀔 때마다 틀린 말이 되고, '캘린더'는 화면을 보면
    # 아는 말이라 뺀다. 다만 '대회 일정'은 남긴다 — 사람들이 실제로 치는
    # 검색어고, 이게 빠지면 들어올 문이 좁아진다.
    h1 = ('전국 마라톤 대회 일정'
          '<span class="h1-kinds">마라톤 · 자전거 · 트레일러닝 · 철인3종 · 인라인</span>')

    with open(path, encoding="utf-8") as f:
        html = f.read()
    before = html

    def swap(pattern: str, replacement: str) -> None:
        nonlocal html
        html = re.sub(pattern, lambda _m: replacement, html, count=1, flags=re.S)

    swap(r"<title>[^<]*</title>", f"<title>{title}</title>")
    swap(r'<meta name="description" content="[^"]*">',
         f'<meta name="description" content="{desc}">')
    swap(r'<meta property="og:title" content="[^"]*">',
         f'<meta property="og:title" content="{title}">')
    swap(r'<meta property="og:description" content="[^"]*">',
         f'<meta property="og:description" content="{og_desc}">')
    swap(r'<meta name="twitter:title" content="[^"]*">',
         f'<meta name="twitter:title" content="{title}">')
    swap(r'<meta name="twitter:description" content="[^"]*">',
         f'<meta name="twitter:description" content="{og_desc}">')
    swap(r"<h1>.*?</h1>", f"<h1>{h1}</h1>")

    # 히어로 소개 문단. 사람들이 실제로 검색하는 말("전국 마라톤 대회 일정",
    # "10km 하프 풀코스", "마라톤 접수")을 본문에 글로 남긴다.
    regions = _top_regions(events, today_iso)
    next_month = 1 if today.month == 12 else today.month + 1
    # 검색어를 가운뎃점으로 엮어 문장인 척 늘어놓으면 기계가 쓴 글이 된다.
    # 예전 문단에는 한 단락에 가운뎃점이 여섯 개, 괄호 설명이 겹쳐 있었다.
    # 같은 말을 사람이 하는 방식으로 쓴다. 검색어는 그대로 다 들어 있다.
    lead = ("<b>내 기록은 몇 등급일까?</b> 칼랭크는 기록이 어느 등급인지 읽어 주는 곳입니다. "
            "10km, 하프, 풀코스 기록을 넣으면 나이와 성별을 반영한 등급이 나옵니다. "
            "<b>전국 마라톤 대회 일정</b>도 월별, 지역별로 모아 두었습니다.")
    # id 를 빠뜨리면 script.js 의 setupHeroLead 가 요소를 못 찾고 그냥 빠져나간다.
    # 그러면 접기가 안 걸리는데 '더보기' 버튼은 .hero-more{display:block} 가
    # hidden 속성을 이겨서 그대로 남는다 — 눌러도 아무 일 없는 버튼이 된다.
    swap(r'<p class="hero-lead"[^>]*>.*?</p>',
         f'<p class="hero-lead" id="heroLead">{lead}</p>')

    # 목록 자리에 가까운 대회를 미리 심는다 (위 HOME_PRERENDER_LIMIT 주석 참고).
    swap(r'<p class="result-count" id="resultCount">.*?</p>',
         f'<p class="result-count" id="resultCount">예정 대회 {len(upcoming)}개</p>')
    swap(r'(<section class="event-list" id="eventGrid"[^>]*>).*?(</section>)',
         f'<section class="event-list" id="eventGrid" aria-live="polite">\n'
         f'{_home_cards(upcoming)}\n</section>')

    if html != before:
        with open(path, "w", encoding="utf-8") as f:
            f.write(html)
        print(f"[index.html] 제목·설명 갱신 (예정 {len(upcoming)}개, 접수중 {len(opening)}개)")


def _indexed_ids() -> set:
    """서치 콘솔에서 이미 색인된 대회. 오래됐어도 사이트맵에서 빼지 않는다."""
    try:
        with open("data/indexed_events.json", encoding="utf-8") as f:
            return set(json.load(f).get("ids", []))
    except (OSError, ValueError):
        return set()


def generate_event_sitemap(events: list[dict], out_path: str = "sitemap-events.xml") -> None:
    """대회별 정적 상세 페이지(e/<id>.html) URL을 모은 sitemap을 자동 생성합니다.
    구글이 개별 대회 페이지를 빠르게 발견할 수 있도록, 매 크롤링마다 최신 상태로 갱신됩니다."""
    today = datetime.now().date()
    # generate_event_pages.py가 지난 대회 페이지도 약 3년간 남긴다.
    # "○○마라톤 기록"은 대회가 끝난 뒤에 검색되므로, 지난 대회도 사이트맵에
    # 넣어야 보존한 의미가 있다. (예전에는 예정 대회만 넣어 지난 페이지가
    # 파일로만 존재하고 검색엔진에는 제출되지 않았다.)
    # 색인 신호가 약한 신생 도메인에서는 사이트맵이 크면 Google이 "발견됨 - 크롤링 안 됨"으로
    # 쌓아 두므로, 끝난 대회는 결과 검색이 몰리는 직후 90일만 제출한다. (페이지 자체는 유지)
    oldest = today - timedelta(days=90)
    listed = []
    for ev in events:
        try:
            ev_date = datetime.strptime(ev["date"], "%Y-%m-%d").date()
        except (KeyError, ValueError, TypeError):
            continue
        if ev_date >= oldest or ev.get("id") in _indexed_ids():
            # 내용이 얇아 noindex 로 둔 페이지는 사이트맵에 넣지 않는다.
            try:
                from generate_event_pages import is_thin_event
                if is_thin_event(ev):
                    continue
            except ImportError:
                pass
            listed.append((ev, ev_date >= today))

    # 한 번에 늘리는 URL 수를 제한한다(docs/new-page-criteria.md §4).
    # 신생 도메인에서 한꺼번에 늘리면 구글이 "발견됨 - 색인 안 됨"으로 쌓아 둔다.
    # 이전 사이트맵에 이미 있던 주소는 그대로 두고, 새로 들어올 주소만 임박한 대회부터 상한까지 받는다.
    # 나머지는 다음 실행(매일)에 이어서 들어간다. 페이지 파일 자체는 그대로 있다.
    NEW_URL_CAP = 50
    try:
        with open(out_path, encoding="utf-8") as pf:
            prev_locs = set(re.findall(r"<loc>([^<]+)</loc>", pf.read()))
    except OSError:
        prev_locs = None
    if prev_locs:
        def _u(ev):
            return f"https://calrank.kr/e/{quote(ev['id'])}.html"
        kept = [x for x in listed if _u(x[0]) in prev_locs]
        fresh = sorted((x for x in listed if _u(x[0]) not in prev_locs), key=lambda x: x[0]["date"])
        deferred = max(0, len(fresh) - NEW_URL_CAP)
        allowed = {_u(x[0]) for x in kept + fresh[:NEW_URL_CAP]}
        listed = [x for x in listed if _u(x[0]) in allowed]   # 원래 순서를 유지해 불필요한 diff 를 만들지 않는다
        if deferred:
            print(f"[sitemap-events.xml] 신규 {len(fresh)}개 중 {NEW_URL_CAP}개만 추가, {deferred}개는 다음 실행으로 미룸")

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
    ]
    for ev, is_upcoming in listed:
        # 검색엔진이 내용을 바로 읽을 수 있는 정적 페이지(e/<id>.html)를 가리킨다.
        # (event.html?id=... 는 내용을 JS가 채워서 색인에 불리했다)
        url = f"https://calrank.kr/e/{quote(ev['id'])}.html"
        lines.append("  <url>")
        lines.append(f"    <loc>{url}</loc>")
        # 끝난 대회는 내용이 더 바뀌지 않는다
        lines.append(f"    <changefreq>{'weekly' if is_upcoming else 'yearly'}</changefreq>")
        lines.append(f"    <priority>{'0.5' if is_upcoming else '0.4'}</priority>")
        lines.append("  </url>")
    lines.append("</urlset>")

    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    past_n = sum(1 for _, up in listed if not up)
    print(f"[sitemap-events.xml] {len(listed)}개 대회 URL 기록 완료 (지난 대회 {past_n}개 포함)")


ALIAS_PATH = "event_aliases.json"
VERCEL_PATH = "vercel.json"
VERCEL_REDIRECT_CAP = 900   # Vercel 한도는 1024. 여유를 둔다.

ICS_FEEDS = ["feed.ics", "feed-marathon.ics", "feed-trail.ics",
             "feed-cycling.ics", "feed-triathlon.ics", "feed-inline.ics"]


def update_aliases(new_aliases: dict, live_ids: set) -> dict:
    """중복으로 사라진 주소를 계속 모아 둔다.

    한 번 색인된 주소는 나중에 다시 요청이 들어오므로, 이번 실행에서 합쳐진
    것만이 아니라 과거에 합쳐진 것도 계속 리다이렉트해야 한다.
    """
    stored = {}
    if os.path.exists(ALIAS_PATH):
        try:
            with open(ALIAS_PATH, encoding="utf-8") as f:
                stored = json.load(f)
        except (OSError, ValueError):
            stored = {}

    stored.update(new_aliases)

    # 사슬을 편다 (a->b, b->c  ==>  a->c). 리다이렉트가 두 번 도는 걸 막는다.
    def resolve(i, depth=0):
        while i in stored and depth < 10:
            nxt = stored[i]
            if nxt == i:
                break
            i, depth = nxt, depth + 1
        return i

    flat = {src: resolve(dst) for src, dst in stored.items()}
    # 목적지가 더 이상 존재하지 않거나 자기 자신이면 버린다
    flat = {k: v for k, v in flat.items() if v in live_ids and k != v and k not in live_ids}

    with open(ALIAS_PATH, "w", encoding="utf-8") as f:
        json.dump(dict(sorted(flat.items())), f, ensure_ascii=False, indent=1)
    return flat


def generate_vercel_config(aliases: dict) -> None:
    """ICS 헤더와 301 리다이렉트를 vercel.json 으로 쓴다.

    Vercel 은 리다이렉트를 파일시스템보다 먼저 평가하므로, 합쳐져 사라진
    e/<id>.html 이 아직 남아 있어도 곧바로 대표 주소로 넘어간다.
    """
    redirects = [
        {"source": f"/e/{quote(src)}.html",
         "destination": f"/e/{quote(dst)}.html",
         "permanent": True}
        for src, dst in sorted(aliases.items())[:VERCEL_REDIRECT_CAP]
    ]
    cfg = {
        "$schema": "https://openapi.vercel.sh/vercel.json",
        "headers": [
            {"source": f"/{name}",
             "headers": [
                 {"key": "Content-Type", "value": "text/calendar; charset=utf-8"},
                 {"key": "Cache-Control",
                  "value": "public, max-age=0, s-maxage=3600, must-revalidate"},
             ]}
            for name in ICS_FEEDS
        ],
        "redirects": redirects,
    }
    with open(VERCEL_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print(f"[vercel.json] 301 리다이렉트 {len(redirects)}개 기록")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="events.json")
    args = parser.parse_args()

    try:
        with open(args.out, encoding="utf-8") as f:
            existing = json.load(f)
    except FileNotFoundError:
        existing = []

    all_new = []
    for i, (source_name, fetch_fn) in enumerate(SOURCES):
        try:
            new_events = fetch_fn()
            print(f"[{source_name}] {len(new_events)}개 수집 성공")
            all_new.extend(new_events)
        except Exception as e:
            print(f"[{source_name}] 수집 실패, 건너뜀: {e}")

        # 상대 사이트에 부담을 덜 주기 위해 소스 간에 짧은 랜덤 딜레이를 둡니다.
        if i < len(SOURCES) - 1:
            time.sleep(random.uniform(1.5, 3.5))

    # 이미 배포된 주소를 알려 줘야 대표를 고를 때 색인된 쪽을 남길 수 있다.
    known_ids = {ev["id"] for ev in existing if ev.get("id")}

    # 중복 제거는 '합친 뒤 전체'에 대고 한다. 새로 긁어온 것만 정리하면,
    # merge_and_dedupe 가 기존 events.json 을 통째로 seed 로 쓰기 때문에
    # 예전에 쌓인 중복이 그대로 되살아난다.
    ov = load_overrides()
    renamed = apply_renames(existing, ov["rename"]) + apply_renames(all_new, ov["rename"])

    merged = merge_and_dedupe(existing, all_new)
    variants = canonicalize_variant_names(merged)
    merged, aliases = dedupe_across_sources(merged, known_ids=known_ids)
    dropped = apply_drops(merged, ov["drop"], aliases)
    if variants:
        print("[events] 코스명이 덧붙은 변형 이름 %d건을 정식 이름으로 되돌림" % variants)
    if renamed or dropped:
        print("[events] 수동 보정 — 이름 %d건, 제거 %d건" % (renamed, dropped))
    merged.sort(key=lambda e: e["date"])

    live_ids = {ev["id"] for ev in merged if ev.get("id")}

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(merged, f, ensure_ascii=False, indent=2)

    all_aliases = update_aliases(aliases, live_ids)
    generate_vercel_config(all_aliases)
    refresh_home_meta(merged)
    generate_event_sitemap(merged)
    generate_ics_feed(merged)

    print(f"[{datetime.now().isoformat()}] {len(merged)}개 대회 저장 완료 ({args.out})")


if __name__ == "__main__":
    main()

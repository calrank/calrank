"""대회별 공식 페이지에서 참가비를 읽어 data/entry_fees.json 에 담는다.

원칙
  - 확실히 읽힌 금액만 담는다. 애매하면 비워 둔다(틀린 금액을 보여 주는 것이 비어 있는 것보다 나쁘다).
  - 대회마다 형식이 달라서 '참가비'류 낱말 근처의 'N원'만 본다. 이미지 포스터·PDF 는 읽지 못한다.
  - 공개 페이지만, robots.txt 를 지키고, 호스트마다 간격을 두고 가져온다.
  - 이 파일은 표시용 참고값이다. 화면에는 '참고용, 신청 페이지에서 확인' 을 함께 적는다.

쓰는 법
  python scripts/fetch_entry_fees.py --limit 40            # 측정(파일에 쓰지 않고 요약만 출력)
  python scripts/fetch_entry_fees.py --write               # data/entry_fees.json 갱신
"""
import argparse
import json
import random
import re
import sys
import time
import urllib.robotparser as rp
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "entry_fees.json"
UA = "Mozilla/5.0 (compatible; calrank-bot/1.0; +https://calrank.kr/about.html)"
KST = timezone(timedelta(hours=9))
RETRY_DAYS = 7             # 못 읽은 페이지는 일주일 뒤에 다시 본다
MAX_BYTES = 1_500_000
KEY = re.compile(r"참가\s*비|참가\s*료|참가\s*신청\s*비|등록\s*비|등록\s*금|신청\s*비|참가\s*금|접수\s*비|신청\s*금액|참가\s*금액|Entry\s*Fee|Registration\s*Fee|참가비용", re.I)
# 같은 줄이나 바로 뒤 줄에서 '이름 + 금액' 쌍을 찾는다. 금액은 쉼표 있는 숫자(30,000원) 또는 N만원.
AMT = re.compile(r"(\d{1,3}(?:,\d{3})+|\d{4,6})\s*원|(\d{1,2}(?:\.\d)?)\s*만\s*원")
NOISE = re.compile(r"환불|취소|배송|택배|기념품|보험|할인|쿠폰|적립|포인트|보증금|위약")


def amount_of(m):
    if m.group(1):
        return int(m.group(1).replace(",", ""))
    return int(round(float(m.group(2)) * 10000))


def clean_label(s: str) -> str:
    s = re.sub(r"\s+", " ", s).strip(" :-–·,/|()[]·")
    return s[-18:].strip()


def extract_fees(text: str) -> list[dict]:
    """페이지 글자에서 [{label, amount}] 를 뽑는다. 읽힌 것이 없으면 빈 목록."""
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    found, seen = [], set()
    for i, line in enumerate(lines):
        if not KEY.search(line):
            continue
        block = " ".join(lines[i:i + 14])             # 키워드 줄과 그 뒤 13줄(표는 줄마다 한 칸씩 나온다)
        block = block[KEY.search(block).start():][:900]
        cut = NOISE.search(block)
        if cut:
            block = block[:cut.start()]               # 환불·기념품 같은 낱말 뒤는 참가비가 아니다
        if not AMT.search(block) and re.search(r"참가[비료]\s*[:\-–]?\s*무료", block):
            return [{"label": "", "amount": 0}]
        prev_end = 0
        for m in AMT.finditer(block):
            amt = amount_of(m)
            if not (1000 <= amt <= 500000):
                continue
            label = clean_label(block[prev_end:m.start()])
            label = re.sub(r"^.*?(?:참가\s*비|참가\s*료|참가신청비|등록\s*비|신청\s*비|접수\s*비)\s*[:\-–]?\s*", "", label)
            prev_end = m.end()
            key = (label, amt)
            if key in seen:
                continue
            seen.add(key)
            found.append({"label": label, "amount": amt})
        if found:
            break                                     # 첫 번째 참가비 구역만 쓴다
    return found[:8]


_robots = {}


def allowed(url: str) -> bool:
    host = urlparse(url).netloc
    if host not in _robots:
        r = rp.RobotFileParser()
        try:
            resp = requests.get(f"{urlparse(url).scheme}://{host}/robots.txt", timeout=8, headers={"User-Agent": UA})
            if resp.status_code == 200:
                r.parse(resp.text.splitlines())
            else:
                r.parse([])                           # robots.txt 가 없으면 허용
        except Exception:
            r.parse([])
        _robots[host] = r
    return _robots[host].can_fetch(UA, url)


SUBLINK = re.compile(r"대회\s*요강|대회\s*안내|참가\s*안내|접수\s*안내|참가\s*신청|신청\s*안내|참가\s*요강|종목|코스\s*안내|Registration|Entry", re.I)


def _open(pw, url):
    br = pw.chromium.launch()
    pg = br.new_page(user_agent=UA, viewport={"width": 1200, "height": 1000})
    try:
        pg.goto(url, wait_until="networkidle", timeout=25000)
    except Exception:
        pg.goto(url, wait_until="domcontentloaded", timeout=25000)   # 광고·통계 스크립트 때문에 idle 이 안 오는 사이트
    pg.wait_for_timeout(2500)
    return br, pg


def _frame_texts(pg) -> str:
    """본문과 iframe 안의 글자를 모두 모은다(게시판 본문이 iframe 에 들어 있는 사이트가 있다)."""
    out = []
    for fr in pg.frames:
        try:
            out.append(fr.inner_text("body"))
        except Exception:
            pass
    return "\n".join(out)


def fetch_rendered(url: str):
    """자바스크립트로 그려지는 페이지(iframe 포함)를 헤드리스 브라우저로 열어 글자를 얻는다. playwright 가 없으면 빈 글자."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        return "", []
    try:
        with sync_playwright() as pw:
            br, pg = _open(pw, url)
            text = _frame_texts(pg)
            links = []
            for a in pg.query_selector_all("a[href]")[:300]:
                lt = (a.inner_text() or "").strip()
                if lt and SUBLINK.search(lt) and len(lt) <= 24:
                    h = a.get_attribute("href") or ""
                    if h.startswith("http") and urlparse(h).netloc == urlparse(url).netloc and h != url:
                        links.append((lt, h.split("#")[0]))
            br.close()
            return text, links[:3]
    except Exception:
        return "", []



def fetch_text(url: str):
    """(글자, 상태, 링크목록). 상태: ok / robots / http / fail / nontext. 링크는 (글자, 주소) 쌍."""
    if not allowed(url):
        return "", "robots", []
    try:
        resp = requests.get(url, timeout=15, headers={"User-Agent": UA}, stream=True)
        if resp.status_code != 200:
            return "", "http", []
        ct = resp.headers.get("Content-Type", "")
        if "html" not in ct and "text" not in ct:
            return "", "nontext", []
        raw = resp.raw.read(MAX_BYTES, decode_content=True)
        enc = resp.encoding or resp.apparent_encoding or "utf-8"
        html = raw.decode(enc, errors="replace")
        soup = BeautifulSoup(html, "html.parser")
        links = []
        base_host = urlparse(url).netloc
        for a in soup.find_all("a", href=True):
            lt = a.get_text(" ", strip=True)
            if lt and SUBLINK.search(lt) and len(lt) <= 24:
                from urllib.parse import urljoin
                u2 = urljoin(url, a["href"]).split("#")[0]
                if u2.startswith("http") and urlparse(u2).netloc == base_host and u2 != url and (lt, u2) not in links:
                    links.append((lt, u2))
        for t in soup(["script", "style", "noscript"]):
            t.decompose()
        return soup.get_text("\n", strip=True), "ok", links[:3]
    except Exception:
        return "", "fail", []


# ---- 이미지 포스터 읽기(OCR, 무료): 참가비가 그림에만 있는 페이지용 -------------------------------
# 낮은 신뢰로 취급한다. 숫자를 잘못 읽을 수 있어서 저장할 때 via="ocr" 로 표시하고 공개 전에 사람이 본다.
import io
import shutil
import subprocess
import tempfile

DIST = re.compile(r"풀코스|풀|하프|FULL|HALF|MARATHON|마라톤|\d{1,3}\s*(?:km|k)\b|\d{1,3}\s*K\b", re.I)


DEBUG_IMG = True


def page_images(url: str) -> list:
    """헤드리스 브라우저로 페이지를 열어 큰 이미지 주소를 모은다(크기 큰 순서 최대 5개)."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        return []
    try:
        with sync_playwright() as pw:
            br, pg = _open(pw, url)
            # 긴 페이지의 지연 로딩 이미지를 깨우려고 끝까지 내려 본다.
            for _ in range(8):
                pg.mouse.wheel(0, 2500)
                pg.wait_for_timeout(500)
            imgs = []
            for fr in pg.frames:                      # iframe 안 이미지까지
                try:
                    imgs += fr.evaluate("""() => Array.from(document.images).map(i => ({src: i.currentSrc || i.src || i.getAttribute('data-src') || '', w: i.naturalWidth, h: i.naturalHeight}))""")
                except Exception:
                    pass
            if DEBUG_IMG:
                allimg = len(imgs)
                bg = pg.evaluate("""() => Array.from(document.querySelectorAll('*')).map(e => getComputedStyle(e).backgroundImage).filter(b => b && b !== 'none').length""")
                frames = pg.evaluate("() => document.querySelectorAll('iframe').length")
                print(f"  [img진단] <img> {allimg}개 · 배경이미지 {bg}개 · iframe {frames}개 · 샘플 {[(i['src'][-40:], i['w'], i['h']) for i in imgs[:6]]}")
            br.close()
        imgs = [i for i in imgs if i["src"].startswith("http") and i["w"] >= 400 and i["h"] >= 300 and not i["src"].lower().endswith(".svg")]
        imgs.sort(key=lambda i: i["w"] * i["h"], reverse=True)
        out, seen = [], set()
        for i in imgs:
            if i["src"] not in seen:
                seen.add(i["src"]); out.append(i["src"])
        return out[:5]
    except Exception:
        return []


def ocr_image(src: str) -> str:
    """이미지 한 장을 내려받아 tesseract(한국어+영어)로 읽는다. 긴 이미지는 조각내어 읽는다."""
    if not shutil.which("tesseract"):
        return ""
    try:
        from PIL import Image
        r = requests.get(src, timeout=20, headers={"User-Agent": UA}, stream=True)
        if r.status_code != 200:
            return ""
        raw = r.raw.read(6_000_000, decode_content=True)
        im = Image.open(io.BytesIO(raw)).convert("RGB")
        if im.width < 1000:
            k = 1000 / im.width
            im = im.resize((1000, int(im.height * k)))
        texts, step, ov = [], 1600, 120
        y = 0
        while y < im.height:
            crop = im.crop((0, y, im.width, min(im.height, y + step)))
            with tempfile.NamedTemporaryFile(suffix=".png") as f:
                crop.save(f.name)
                out = subprocess.run(["tesseract", f.name, "stdout", "-l", "kor+eng", "--psm", "6"],
                                     capture_output=True, text=True, timeout=60).stdout
            texts.append(out)
            if y + step >= im.height:
                break
            y += step - ov
        return "\n".join(texts)
    except Exception:
        return ""


def extract_fees_ocr(text: str) -> list:
    """OCR 글자에서 '거리 + 금액' 쌍만 뽑는다. 거리 낱말이 없는 금액(옵션·추가 요금)은 버린다."""
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    found, seen = [], set()
    for i, line in enumerate(lines):
        if NOISE.search(line):
            continue
        for m in AMT.finditer(line):
            amt = amount_of(m)
            if not (1000 <= amt <= 500000):
                continue
            ctx = line[:m.start()] or ""
            d = DIST.search(ctx)
            if not d and i > 0:
                d = DIST.search(lines[i - 1][-20:])
            if not d:
                continue
            label = clean_label(d.group(0))
            if (label, amt) in seen:
                continue
            seen.add((label, amt))
            found.append({"label": label, "amount": amt})
    return found[:8]


def ocr_fees(url: str):
    """페이지의 큰 이미지들을 읽어 (금액목록, 읽은이미지수). 도구가 없으면 ([], 0)."""
    if not shutil.which("tesseract"):
        return [], 0
    imgs = page_images(url)
    for n, src in enumerate(imgs, 1):
        txt = ocr_image(src)
        if DEBUG_IMG:
            nums = re.findall(r"[^\n]{0,14}\d[\d,]{3,}[^\n]{0,8}", txt)
            print(f"  [OCR{n}] {src[-50:]} 글자 {len(txt)}자 · 숫자 줄 {nums[:10]} · 앞부분 {txt[:140]!r}")
        fees = extract_fees_ocr(txt)
        if fees:
            return fees, n
    return [], len(imgs)


# ---- 규칙이 못 읽은 페이지를 AI 가 읽는다(선택: ANTHROPIC_API_KEY 가 있을 때만) ----
import os

LLM_MODEL = os.environ.get("FEE_LLM_MODEL", "claude-haiku-4-5")
PROMPT = """아래는 한국 스포츠 대회(마라톤·트레일·자전거 등) 공식 페이지에서 가져온 글자입니다.
참가비(참가 신청비)만 찾아 JSON 으로만 답하세요. 형식: {"fees":[{"label":"종목 또는 거리","amount":정수(원)}],"evidence":"원문에서 그대로 옮긴 한 줄"}
규칙: 원문에 적힌 금액만 쓰고 계산·추측하지 마세요. 환불·배송·기념품·보험 금액은 제외합니다.
조기·일반처럼 요금이 나뉘면 가장 먼저 나오는 현재 접수 구간 하나만 쓰세요. 참가비가 없거나 불확실하면 {"fees":[]} 로 답하세요."""


def windows(text: str) -> str:
    """키워드 둘레만 잘라 AI 에 보낸다(비용·잡음을 줄인다). 키워드가 없으면 빈 문자열."""
    parts, last = [], -1
    for m in KEY.finditer(text):
        if m.start() < last:
            continue
        a, b = max(0, m.start() - 200), min(len(text), m.end() + 900)
        parts.append(text[a:b]); last = b
        if len(parts) >= 4:
            break
    return "\n---\n".join(parts)[:5000]


def verified(fees: list, text: str) -> list:
    """AI 가 준 금액이 원문에 실제로 적혀 있는 것만 남긴다(지어낸 금액 차단)."""
    flat = re.sub(r"[\s,]", "", text)
    ok = []
    for f in fees:
        try:
            amt = int(f["amount"])
        except Exception:
            continue
        if not (1000 <= amt <= 500000):
            continue
        man = amt / 10000
        forms = {str(amt), (str(int(man)) + "만원") if man == int(man) else ("%g만원" % man)}
        if any(x in flat for x in forms):
            ok.append({"label": str(f.get("label", ""))[:18], "amount": amt})
    return ok[:8]


def llm_fees(text: str) -> list:
    key = os.environ.get("ANTHROPIC_API_KEY")
    snippet = windows(text)
    if not key or not snippet:
        return []
    try:
        r = requests.post("https://api.anthropic.com/v1/messages", timeout=40,
                          headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                          json={"model": LLM_MODEL, "max_tokens": 400,
                                "messages": [{"role": "user", "content": PROMPT + "\n\n" + snippet}]})
        if r.status_code != 200:
            return []
        out = "".join(b.get("text", "") for b in r.json().get("content", []))
        m = re.search(r"\{.*\}", out, re.S)
        data = json.loads(m.group(0)) if m else {}
        return verified(data.get("fees") or [], text)
    except Exception:
        return []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--url", action="append", help="이 주소만 읽어 보고 결과를 출력(파일에 쓰지 않는다)")
    ap.add_argument("--ocr", action="store_true", help="규칙이 못 읽은 페이지의 이미지를 OCR 로 읽는다(낮은 신뢰)")
    ap.add_argument("--diagnose", action="store_true", help="못 읽은 페이지의 구조를 출력")
    a = ap.parse_args()
    if a.url:
        for u in a.url:
            text, st, links = fetch_text(u)
            if st == "ok" and len(text) < 300:
                rt, rl = fetch_rendered(u)
                if len(rt) > len(text):
                    text, links = rt, rl
            fees = extract_fees(text) if st == "ok" else []
            amts = re.findall(r"[^\n]{0,24}\d{1,3}(?:,\d{3})+\s*원[^\n]{0,10}", text)
            ofees, nimg = ([], 0)
            if a.ocr and st == "ok" and not fees:
                ofees, nimg = ocr_fees(u)
            if st == "ok":
                rt, rl = fetch_rendered(u)
                print(f"  [브라우저] 글자 {len(rt)}자(정적 {len(text)}자) · '원' {len(re.findall('원', rt))}개 · 읽음 {extract_fees(rt)}")
                if len(rt) > len(text) and not fees:
                    fees = extract_fees(rt)
            print(f"[url] {u}\n  OCR: 이미지 {nimg}장 읽음 → {ofees}\n  상태 {st} · 글자 {len(text)}자 · 규칙으로 읽음 {fees}\n  '원' 근처 줄 {len(amts)}개: {amts[:8]}\n  하위링크 {links}")
        return
    today = datetime.now(KST).date().isoformat()
    ev = json.load(open(ROOT / "events.json", encoding="utf-8"))
    book = json.load(open(OUT, encoding="utf-8")) if OUT.exists() else {}
    todo = []
    for e in sorted(ev, key=lambda x: x["date"]):
        u = (e.get("applyUrl") or "").strip()
        if e["date"] < today or not u.startswith("http") or u == (e.get("sourceUrl") or ""):
            continue
        if re.search(r"취소|연기|중단", e.get("name", "")):
            continue                                  # 취소·연기된 대회는 참가비를 보여 줄 이유가 없다
        old = book.get(e["id"])
        if old and old.get("fees"):
            continue                                  # 이미 읽은 것은 다시 안 읽는다
        if old and old.get("checked", "") > (datetime.now(KST) - timedelta(days=RETRY_DAYS)).date().isoformat():
            continue
        todo.append(e)
    if a.limit:
        todo = todo[:a.limit]
    stat = {"ok_fee": 0, "ok_nofee": 0, "robots": 0, "http": 0, "fail": 0, "nontext": 0, "llm_fee": 0}
    samples, last_host_at = [], {}
    for e in todo:
        u = e["applyUrl"]
        host = urlparse(u).netloc
        wait = 1.0 - (time.time() - last_host_at.get(host, 0))
        if wait > 0:
            time.sleep(wait + random.uniform(0.1, 0.4))
        text, st, links = fetch_text(u)
        last_host_at[host] = time.time()
        if st == "ok" and len(text) < 300:             # 글자가 거의 없으면 자바스크립트로 그려지는 페이지다
            rt, rl = fetch_rendered(u)
            if len(rt) > len(text):
                text, links = rt, rl
                stat["rendered"] = stat.get("rendered", 0) + 1
        fees = extract_fees(text) if st == "ok" else []
        if st == "ok" and not fees:
            for lt, u2 in links[:2]:                  # 메인에 없으면 '대회요강·참가안내' 같은 하위 링크를 한 번 따라간다
                time.sleep(1.0 + random.uniform(0.1, 0.4))
                t2, st2, _ = fetch_text(u2)
                if st2 == "ok":
                    fees = extract_fees(t2)
                    if fees:
                        text = t2
                        break
        if a.ocr and st == "ok" and not fees:
            ofees, _ = ocr_fees(u)
            if ofees:
                fees, via = ofees, "ocr"
                stat["ocr_fee"] = stat.get("ocr_fee", 0) + 1
        if a.diagnose and st == "ok" and not fees:
            ks = [l for l in text.split("\n") if KEY.search(l)][:3]
            print(f"  [진단] {host} 글자 {len(text)}자 · 키워드줄 {len([l for l in text.split(chr(10)) if KEY.search(l)])}개 · '원' {len(re.findall('원', text))}개 · 하위링크 {[x[0] for x in links]}")
            for k in ks:
                print("        키워드줄:", k[:90])
        via = "rule"
        if st == "ok" and not fees:
            fees = llm_fees(text); via = "llm" if fees else "rule"
            stat["llm_fee"] = stat.get("llm_fee", 0) + (1 if fees else 0)
        if st == "ok":
            stat["ok_fee" if fees else "ok_nofee"] += 1
        else:
            stat[st] += 1
        book[e["id"]] = {"fees": fees, "src": u, "checked": today, "status": st, "via": via}
        if fees and len(samples) < 12:
            samples.append((e["name"][:28], host, fees[:3]))
    n = len(todo)
    print(f"[entry-fees] 대상 {n}건: 참가비 읽음 {stat['ok_fee']}, 페이지는 열렸으나 못 읽음 {stat['ok_nofee']}, "
          f"robots 금지 {stat['robots']}, HTTP 오류 {stat['http']}, 접속 실패 {stat['fail']}, 글자 아님 {stat['nontext']}, "
          f"그중 AI 로 읽음 {stat.get('llm_fee', 0)}, 브라우저로 다시 연 페이지 {stat.get('rendered', 0)}")
    for s in samples:
        print("  ", s)
    if a.write:
        OUT.parent.mkdir(exist_ok=True)
        OUT.write_text(json.dumps(book, ensure_ascii=False, sort_keys=True, indent=0) + "\n", encoding="utf-8")
        print(f"[entry-fees] {OUT.name} 기록 ({sum(1 for v in book.values() if v.get('fees'))}건에 금액)")


if __name__ == "__main__":
    sys.exit(main())

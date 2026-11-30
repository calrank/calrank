"""핵심 페이지만 모은 sitemap-core.xml 을 sitemap.xml 에서 뽑아 만든다.

왜: 서치 콘솔 사이트맵 보고서는 파일별로 제출·색인 수를 보여 준다. 산·코스·대회 페이지(수백 개)가
섞인 sitemap.xml 하나로는 등급표·기어·칼럼 같은 핵심 페이지가 얼마나 색인됐는지 따로 볼 수 없다.
핵심 목록을 따로 제출하면 그 숫자를 분리해서 볼 수 있고, 크롤링 우선순위를 알리는 신호도 된다
(속도가 얼마나 빨라지는지는 보장되지 않는다).

원칙: sitemap.xml 은 건드리지 않는다(여러 생성기가 거기에 항목을 더한다). 이 파일은 거기서 파생한다.
같은 주소가 두 사이트맵에 있어도 문제없다.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# 개별 산·코스·트레일 상세 페이지는 핵심에서 뺀다. 대회 상세(e/)는 sitemap-events.xml 에 따로 있다.
EXCLUDE = re.compile(r"^(mountain|mountainarea|course|trailroute|trailarea)-[^/]*\.html$")


def main():
    xml = (ROOT / "sitemap.xml").read_text(encoding="utf-8")
    head = xml.split("<url>", 1)[0].rstrip() + "\n"
    blocks = re.findall(r"<url>.*?</url>", xml, flags=re.S)
    keep = []
    for b in blocks:
        loc = re.search(r"<loc>(.*?)</loc>", b)
        if not loc:
            continue
        name = loc.group(1).split("calrank.kr/", 1)[-1]
        if name.startswith("e/") or EXCLUDE.match(name):
            continue
        keep.append(b)
    out = head + "  " + "\n  ".join(keep) + "\n</urlset>\n"
    (ROOT / "sitemap-core.xml").write_text(out, encoding="utf-8")
    print(f"sitemap-core.xml: 핵심 {len(keep)}개 (전체 {len(blocks)}개 중)")


if __name__ == "__main__":
    main()

"""코스트코 코리아 '매장행사 안내' 페이지에서 할인 목록을 받아 app/deals.json 을 만든다.

실행: python update_deals.py
- 매장 전단(할인액, 품번, 구매제한, 기간, 점포 안내): https://www.costco.co.kr/events 의 배너 설명 텍스트
- 온라인몰 가격(참고용)과 상품 사진 주소: 같은 행사의 온라인 상품 목록
표준 라이브러리만 사용한다.
"""
import json
import re
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

BASE = "https://www.costco.co.kr"
OUT = Path(__file__).parent / "app" / "deals.json"
KST = timezone(timedelta(hours=9))
MIN_ITEMS = 20  # 이보다 적으면 페이지 구조가 바뀐 것으로 보고 저장하지 않는다

PERIOD = re.compile(
    r"행사기간\s*:\s*(\d{4})년\s*(\d+)월\s*(\d+)일\s*\([^)]*\)\s*~\s*(?:(\d{4})년\s*)?(\d+)월\s*(\d+)일\s*\([^)]*\)"
)
ITEM = re.compile(
    r"(?P<off>[가-힣]+\s*[\d,]+원(?:\s*/\s*[가-힣]+\s*[\d,]+원)+|[\d,]+원)\s*할인\s*OFF\s*구매제한\s*수량\s*"
    r"(?P<limit>NO LIMIT|LIMIT\s*\d+)\s*(?P<body>.*?)\s*Item\s*#\s*(?P<codes>\d+(?:\s*,\s*#\s*\d+)*)",
    re.S,
)

# 앞에 있는 규칙이 먼저 적용된다. (분류, 이름에 들어 있는 단어)
CATEGORIES = [
    ("가전·디지털", "TV|냉장고|세탁기|워시타워|청소기|스피커|드라이어|블렌더|전기 포트|면도기 Braun"),
    ("패션·완구·침구", "여행가방|레고|토퍼|패딩|팬츠|하이넥"),
    ("세탁·청소·주방", "섬유|페브리즈|세제|향기 부스터|탈취|청소포|키친타월|지퍼백|브러쉬 세트|수납함|프라이팬"),
    ("뷰티·욕실", "샴푸|컨디셔너|트리트먼트|칫솔|치실|치약|면도|쉐이빙|핸드워시|레인바스|헤라|크림 (?:AHC|Illiyoon)|아이크림|앰플|립 케어|로션|헤어"),
    ("건강식품", "마그네슘|구미|세브란스|당밸런스|프로틴"),
    ("음료·주류", "커피|보리|오트|투핸즈|와인"),
    ("신선·냉동·간편식", "티라미수|핫도그|치즈|석박지|파스타 Artisan|치킨 BBQ|떡볶이|오돌뼈|가리비|찰볼|크룽지"),
    ("간식·가공식품", "."),
]


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "ko", "Accept": "text/html,application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode("utf-8")


class Alts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found = []

    def handle_starttag(self, tag, attrs):
        alt = dict(attrs).get("alt") if tag == "img" else None
        if alt and "행사기간" in alt and "Item" in alt and alt not in self.found:
            self.found.append(alt)


UNIT = re.compile(r"^\d[\d.,]*(?:ml|l|g|kg|m|cm|p)$", re.I)


def split_name(body):
    """'한글 이름 English Name 규격' 을 (한글 이름, 규격)으로 나눈다. 가장 긴 영문 구간을 영문 상품명으로 본다."""
    tokens = body.split()
    best, i = (0, len(tokens), len(tokens)), 0
    while i < len(tokens):
        j = i
        while j < len(tokens) and not re.search("[가-힣]", tokens[j]) and not UNIT.match(tokens[j]):
            if tokens[j].isdigit() and tokens[j + 1:j + 2] == ["Pacs"]:
                break
            j += 1
        words = sum(bool(re.search("[A-Za-z]{2}", t)) for t in tokens[i:j])
        if words and words >= best[0] and i > 0:
            best = (words, i, j)
        i = max(j, i + 1)
    _, i, j = best
    if j - i > 2 and tokens[j - 1] in tokens[i:j - 1]:
        j -= 1
    return " ".join(tokens[:i]), " ".join(tokens[j:])


def category(text):
    return next(name for name, words in CATEGORIES if re.search(words, text))


def parse_flyer(alt):
    alt = alt.replace("\u200b", "").replace("\xa0", " ")
    title = re.search(r"행사명\s*:\s*(.*?)\s*행사기간", alt, re.S)
    periods = []
    for m in PERIOD.finditer(alt):
        y1, m1, d1, y2, m2, d2 = m.groups()
        periods.append((m.start(), f"{y1}-{int(m1):02}-{int(d1):02}", f"{y2 or y1}-{int(m2):02}-{int(d2):02}"))
    matches = list(ITEM.finditer(alt))
    declared = len(re.findall(r"할인\s*OFF", alt))
    if declared != len(matches):
        print(f"경고: 전단에 {declared}개가 있지만 {len(matches)}개만 읽었습니다.", file=sys.stderr)
    for i, m in enumerate(matches):
        start, end = [p for p in periods if p[0] < m.start()][-1][1:]
        tail = alt[m.end(): matches[i + 1].start() if i + 1 < len(matches) else len(alt)]
        note = re.search(r"※\s*([^※]*?)(?=\s*행사기간|\s*$)", tail, re.S)
        off_text = re.sub(r"\s+", " ", m["off"]).strip()
        text = " ".join(m["body"].split())
        name, spec = split_name(text)
        yield {
            "id": re.findall(r"\d+", m["codes"])[0],
            "codes": re.findall(r"\d+", m["codes"]),
            "name": name,
            "spec": spec,
            "off": max(int(n.replace(",", "")) for n in re.findall(r"([\d,]+)원", off_text)),
            "offText": off_text if "/" in off_text else "",
            "limit": int(re.search(r"\d+", m["limit"])[0]) if "NO" not in m["limit"] else 0,
            "start": start,
            "end": end,
            "note": re.sub(r"\s+", " ", note[1]).strip() if note else "",
            "cat": category(text),
            "event": re.sub(r"\s+", " ", title[1]) if title else "",
        }


def online_products():
    found = re.findall(r"/c/(FY\d+_P\d+W\d+_MemberSavings)", fetch(BASE + "/"))
    if not found:
        print("경고: 온라인 동시 할인 목록을 찾지 못해 온라인 가격 없이 저장합니다.", file=sys.stderr)
        return {}
    out, page, pages = {}, 0, 1
    while page < pages:
        data = json.loads(fetch(
            f"{BASE}/rest/v2/korea/products/search?fields=FULL&query=&category={found[0]}"
            f"&pageSize=48&currentPage={page}&lang=ko&curr=KRW"))
        pages = data["pagination"]["totalPages"]
        out.update({p["code"]: p for p in data["products"]})
        page += 1
    return out


def product(code):
    """행사 목록에 없는 상품을 품번으로 찾는다. 온라인몰에 없으면 None."""
    try:
        return json.loads(fetch(f"{BASE}/rest/v2/korea/products/{code}?fields=FULL&lang=ko&curr=KRW"))
    except (urllib.error.URLError, TimeoutError, ValueError):
        return None


def photo(p, size):
    images = {}
    for i in p.get("images", []):
        if i.get("url", "").startswith("/medias/"):
            images.setdefault(i.get("format"), i["url"])  # 첫 번째가 대표 사진
    path = images.get(size + "-webp") or images.get(size)
    return BASE + path if path else ""


def main():
    parser = Alts()
    parser.feed(fetch(BASE + "/events"))
    items = {}
    for alt in parser.found:
        for it in parse_flyer(alt):
            items.setdefault(it["id"], it)
    if len(items) < MIN_ITEMS:
        sys.exit(f"중단: 할인 상품을 {len(items)}개만 찾았습니다. 기존 deals.json 은 그대로 둡니다.")

    online = online_products()
    missing = [it["codes"][0] for it in items.values() if not any(c in online for c in it["codes"])]
    with ThreadPoolExecutor(6) as pool:
        online.update({c: p for c, p in zip(missing, pool.map(product, missing)) if p and p.get("url")})
    for it in items.values():
        p = next((online[c] for c in it["codes"] if c in online), None)
        if p:
            it["url"] = BASE + p["url"]
            for key, size in (("img", "results"), ("imgL", "product")):
                if photo(p, size):
                    it[key] = photo(p, size)
            if p.get("price") and p.get("basePrice"):
                it["price"] = p["price"]["intValue"]
                it["base"] = p["basePrice"]["intValue"]
            if p.get("numberOfReviews"):
                it["rating"], it["reviews"] = p["averageRating"], p["numberOfReviews"]
    result = {
        "updated": datetime.now(KST).strftime("%Y-%m-%dT%H:%M"),
        "source": BASE + "/events",
        "items": list(items.values()),
    }
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=0), encoding="utf-8")
    print(f"저장 완료: {len(items)}개 (온라인 가격 {sum('price' in i for i in items.values())}개, 사진 {sum('img' in i for i in items.values())}개)")


if __name__ == "__main__":
    main()

"""
경쟁사 모니터링 자동 캡처 — 브랜드검색(PC/MO) + 메타 광고 라이브러리 운영 소재 2종.

주의:
- search.naver.com과 facebook.com(Meta 광고 라이브러리)은 robots.txt/이용약관상 자동 수집을
  명시적으로 금지한다. 사용자 요청으로 저빈도(주 1회) 실행을 전제로 진행하되, 대량/고빈도 호출은
  절대 하지 않는다. 이 스크립트를 cron 등으로 하루에 여러 번 돌리지 말 것.
- Meta 광고 라이브러리는 브랜드명으로 키워드 검색하면 관련 없는 광고가 섞여 나온다. 검색창에 계정명을
  타이핑하면 뜨는 자동완성(광고주 정확 일치)의 view_all_page_id로 그 계정 전용 목록에 바로 들어가는
  방식으로 전환했다 (PAGE_ID_MAP, 2026-07-29). 소재는 카드 스크린샷이 아니라 실제 이미지 URL을 찾아
  다운로드하고, 패션 키워드에 맞는 소재를 우선 선택한다 (없으면 최신순 최상단 2개).
- 두 사이트 모두 마크업이 자주 바뀌는 편이라, 실패 시 조용히 넘어가지 말고 어떤 브랜드/슬롯이
  실패했는지 명확히 출력한다.
"""

import argparse
import base64
import os
import re
import sys
import urllib.parse
import uuid
from datetime import date, datetime
from pathlib import Path

import pandas as pd
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
IMG_DIR = ROOT / "data" / "competitor_monitor" / "images"
CSV_PATH = ROOT / "data" / "competitor_monitor" / "competitor_monitor.csv"
KEYWORDS_CSV_PATH = ROOT / "data" / "competitor_monitor" / "keywords.csv"
COMMENTS_CSV_PATH = ROOT / "data" / "competitor_monitor" / "comments.csv"

COMMENT_PROMPT = """\
아래는 경쟁사 브랜드검색(네이버) 광고 메인 비주얼 이미지입니다. 하단 썸네일 3개는 보지 말고,
좌측 메인 이미지(모델/제품 비주얼)와 우측 헤드카피만 근거로 삼아 이 소재에 대한 코멘트를
한 문장으로 작성하세요.

스타일 규칙(반드시 준수):
- 길이: 한 문장, 공백 포함 70자 내외
- 형식: "[메인 비주얼 묘사], [헤드카피 핵심 메시지]를 강조" 또는 이와 유사한 한 절 구조
- 헤드카피의 이벤트명/시즌명은 작은따옴표('')로 인용
- 하단 3개 썸네일 캡션 내용은 언급하지 말 것
- 수치(할인율 등)는 꼭 필요한 경우에만, 헤드카피에 있는 그대로만 사용
- 코멘트 문장만 출력 (설명, 따옴표로 감싸기, 줄바꿈 금지)

브랜드: {brand}
"""


def generate_comment(image_path: Path, brand: str) -> str | None:
    # 코멘트는 사람 검수가 필요한 "해석" 영역이라 프로젝트 CLAUDE.md에서 블라인드 자동 발송을
    # 금지하지만, 사용자가 명시적으로 "새로고침할 때마다 코멘트도 자동으로 작성해 달라"고 요청해
    # (2026-12-10) 여기서는 모델이 생성한 초안을 comments.csv에 자동 저장한다. 사람은 대시보드의
    # "코멘트 작성/수정" 폼에서 언제든 덮어쓸 수 있다 — 자동 생성값은 최종본이 아니라 초안 취급.
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        return None
    try:
        import anthropic
    except ImportError:
        return None

    media_type = "image/png" if image_path.suffix.lower() == ".png" else "image/jpeg"
    image_b64 = base64.standard_b64encode(image_path.read_bytes()).decode("utf-8")

    try:
        client = anthropic.Anthropic(api_key=api_key)
        resp = client.messages.create(
            model="claude-sonnet-4-5",
            max_tokens=200,
            messages=[{
                "role": "user",
                "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": image_b64}},
                    {"type": "text", "text": COMMENT_PROMPT.format(brand=brand)},
                ],
            }],
        )
        text = "".join(block.text for block in resp.content if block.type == "text").strip()
        return text or None
    except Exception:
        return None

BRANDS = ["더한섬닷컴", "SSF", "W컨셉", "미샤", "잇미샤", "온앤온", "바바더닷컴"]
# **2026-09-04: '신세계V' → 'SSF'로 교체** (사용자 요청, 차주 월요일 실행부터 적용). 브랜드검색은
# 이 이름을 그대로 naver 검색어로 쓰므로(capture_naver의 urllib.parse.quote(brand)) 실제 브랜드검색
# 광고가 노출되는 정확한 검색어인지 첫 실행 때 로그로 확인 필요 — 다르면 "SSF"를 다른 표기(예: "SSF샵")로
# 조정해야 할 수 있다.
# **2026-10-14: 미샤/잇미샤/온앤온 추가** (사용자 요청, 대시보드 COMPETITOR_BRANDS와 동일하게 확장).
# **2026-10-19: 사용자가 제공한 인스타그램 핸들로 ACCOUNT_MAP/PAGE_ID_MAP에 등록 완료** — 이제 세
# 브랜드 모두 메타소재 자동 수집이 동작한다 (온앤온은 운영사 라운지비 공용 계정이라 다른 입점 브랜드
# 소재가 섞일 수 있음, PAGE_ID_MAP 주석 참고).
# **2026-10-19 확인된 문제**: "미샤"를 그대로 naver 검색어로 쓰면 더 유명한 화장품 브랜드 MISSHA
# (에이블씨엔씨)가 잡힌다 — 우리가 추적하려는 건 여성 패션 브랜드 MICHAA(시선인터내셔널)다. 실행 로그의
# 자동 추출 키워드가 "NAD크림", "비비부머" 등 화장품 용어였던 것으로 확인됨. NAVER_QUERY_MAP으로
# 검색어만 보정한다 (저장되는 brand 표기 자체는 "미샤" 그대로 유지 — 대시보드 COMPETITOR_BRANDS와
# 일치시켜야 하므로). 처음엔 "미샤 MICHAA"로 보정했으나, 2026-10-19 사용자 요청으로 영문 검색어
# "michaa" 단독으로 변경 — 화장품 MISSHA와 더 확실히 구분되는지 확인 필요.

# 2026-07-24 기준 확인된 각 브랜드의 실제 메타 광고 라이브러리 계정명 (아바타 이미지 alt 텍스트 필터링용)
ACCOUNT_MAP = {
    "더한섬닷컴": "한섬",
    "SSF": "SSF SHOP",
    "W컨셉": "W컨셉",
    "바바더닷컴": "바바더닷컴",
    # 2026-10-19 확인 (사용자 제공 인스타그램 핸들로 Meta 광고 라이브러리 검색 → 자동완성 정확 일치 클릭):
    "미샤": "미샤 MICHAA House",
    "잇미샤": "itmichaa 잇미샤",
    # 온앤온은 전용 메타 페이지가 따로 없고, 운영사 라운지비(lounge-b.com, 복수 브랜드 통합몰)의
    # 공용 계정 "라운지 비"에서 광고가 집행된다 — 즉 이 계정 광고가 전부 온앤온 소재는 아닐 수 있다
    # (다른 입점 브랜드 소재가 섞일 가능성). 사용자가 명시적으로 이 계정(@loungeb_korea)을
    # 온앤온으로 지정해 등록.
    "온앤온": "라운지 비",
}

# 2026-10-19: naver 브랜드검색 검색어가 brand 표기와 달라야 하는 경우의 보정 맵. capture_naver /
# capture_naver_mobile은 이 맵에 있으면 검색어로 쓰고, 없으면 brand를 그대로 쓴다. "미샤"는 화장품
# 브랜드 MISSHA와 이름이 겹쳐 그냥 검색하면 엉뚱한 브랜드가 잡히므로 "미샤 MICHAA"로 보정한다.
NAVER_QUERY_MAP = {
    "미샤": "michaa",
}

# 2026-07-29 확인: 검색창에 브랜드 계정명을 한 글자씩 타이핑하면 뜨는 자동완성(광고주 정확 일치)을
# 클릭해 얻은 view_all_page_id. 이 값으로 바로 그 페이지 전용 광고 목록에 들어가면 키워드 검색과
# 달리 무관한 광고가 섞이지 않는다.
PAGE_ID_MAP = {
    "더한섬닷컴": "724882231232775",
    # SSF SHOP, 2026-09-04 확인 (Meta 광고 라이브러리 자동완성에서 "SSF" 검색 → 팔로워 2.3만·쇼핑몰
    # 계정 확인 후 클릭해 얻음)
    "SSF": "1055697371181404",
    "W컨셉": "189176731145096",
    "바바더닷컴": "451533041676254",
    # 2026-10-19 확인 (사용자 제공 인스타그램 핸들 → Meta 광고 라이브러리 검색창 자동완성 정확 일치):
    "미샤": "135957576467318",       # @michaachannel
    "잇미샤": "303710089644758",      # @itmichaa.official
    "온앤온": "114514518982697",      # @loungeb_korea (라운지 비 — 복수 브랜드 통합몰 공용 계정)
}

# 브랜드별로 항상 나오는 상시 캠페인이라 다양성이 떨어지는 키워드 — 메타소재 선택 시 후순위로
# 미룬다(완전히 제외하지는 않음, 다른 소재가 정말 없으면 최대 1개까지는 허용). 사용자 요청, 2026-07-31.
DEPRIORITIZE_KEYWORDS = {
    "바바더닷컴": ["바바데이"],
}

# 패션(의류·잡화) 소재인지 대략 판단하는 1순위 키워드. 신발은 사용자 요청에 따라 2순위(뷰티/라이프)로
# 뺐다. 완벽할 수 없으니 "패션 소재 우선, 없으면 뷰티/라이프/신발" 지침에 따라 필터가 아니라
# 우선순위로만 쓴다 (2026-07-29).
FASHION_KEYWORDS = [
    "원피스", "팬츠", "자켓", "재킷", "니트", "코트", "셔츠", "블라우스", "스커트", "청바지",
    "가디건", "후드", "맨투맨", "슬랙스", "아우터", "조끼", "점퍼", "트렌치코트",
    "가방", "백팩", "지갑", "벨트", "목도리", "스카프", "모자", "의류", "패션",
    "탑", "크롭", "베스트", "점프수트", "레깅스", "잠옷", "파자마", "수영복", "래시가드", "룩북",
]

# 2순위: 패션 관련 소재가 없을 때 대신 고를 뷰티/라이프/신발 키워드 (사용자 요청, 2026-07-29).
BEAUTY_LIFE_SHOES_KEYWORDS = [
    "신발", "슈즈", "부츠", "스니커즈", "샌들",
    "뷰티", "스킨케어", "향수", "크림", "세럼", "로션", "헤어", "샴푸", "바디", "클렌징", "메이크업",
    "쿠션", "립스틱", "선크림", "토너", "에센스",
    "리빙", "인테리어", "침구", "가전", "주방", "조명", "캔들", "홈웨어", "가구",
]


def is_fashion_related(text: str) -> bool:
    return any(kw in text for kw in FASHION_KEYWORDS)


def is_beauty_life_shoes(text: str) -> bool:
    return any(kw in text for kw in BEAUTY_LIFE_SHOES_KEYWORDS)


PRICE_PATTERN = re.compile(r"\d{1,3}(?:,\d{3})+원")
LIBRARY_ID_PATTERN = re.compile(r"라이브러리 ID:\s*(\d+)")
MEDIA_ID_PATTERN = re.compile(r"/(\d{10,})_")


def is_catalog_ad(text: str) -> bool:
    # 카탈로그(다이나믹 프로덕트) 광고는 낱개 상품마다 가격이 따로 붙어서 카드 안에 "00,000원" 형태
    # 가격 표기가 여러 번 반복된다. 컬렉션/이미지 광고는 보통 이런 개별 가격 표기가 없거나 1개뿐이라,
    # 광고 라이브러리 UI 자체에 "카탈로그/컬렉션/이미지" 형식 필터가 없어서 이 텍스트 패턴으로 대신
    # 구분한다 (사용자 요청, 2026-07-29).
    return len(PRICE_PATTERN.findall(text)) >= 2


def media_id_of(image_url: str) -> str:
    # Meta CDN URL의 파일명 앞자리 숫자(미디어 ID)로 동일 소재 재사용 여부를 판단한다. 같은 소재가
    # 여러 광고 항목(다른 타겟팅/캠페인)으로 중복 게재돼 있어도 이 ID는 같다 (사용자 요청 — 똑같은
    # 사진을 소재 1/2에 중복으로 넣지 않기, 2026-07-29).
    m = MEDIA_ID_PATTERN.search(image_url)
    return m.group(1) if m else image_url


CONTENT_STD_THRESHOLD = 28  # 아래 looks_like_content_photo 참고


def looks_like_content_photo(image_bytes: bytes) -> bool:
    # 제품 단독 컷(흰 배경/단색 배경 위 상품 사진, 텍스트 배너)은 이미지 모서리·테두리 색상이
    # 거의 균일하다. 모델 착용컷/라이프스타일 사진처럼 "콘텐츠로 만들어진" 이미지는 배경이 다양해서
    # 테두리 색상 편차가 크다. 이 편차(표준편차)로 대략 구분한다 (사용자 요청, 2026-07-29).
    # 완벽한 판별은 아니라서 애매하면(이미지 파싱 실패 등) 배제하지 않고 통과시킨다.
    try:
        from io import BytesIO

        from PIL import Image

        img = Image.open(BytesIO(image_bytes)).convert("RGB")
    except Exception:
        return True

    w, h = img.size
    if w < 20 or h < 20:
        return True

    patch = max(10, min(30, w // 8, h // 8))
    boxes = [
        (0, 0, patch, patch),
        (w - patch, 0, w, patch),
        (0, h - patch, patch, h),
        (w - patch, h - patch, w, h),
        (w // 2 - patch // 2, 0, w // 2 + patch // 2, patch),
        (w // 2 - patch // 2, h - patch, w // 2 + patch // 2, h),
        (0, h // 2 - patch // 2, patch, h // 2 + patch // 2),
        (w - patch, h // 2 - patch // 2, w, h // 2 + patch // 2),
    ]
    pixels = []
    for x0, y0, x1, y1 in boxes:
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(w, x1), min(h, y1)
        if x1 <= x0 or y1 <= y0:
            continue
        pixels.extend(img.crop((x0, y0, x1, y1)).getdata())
    if not pixels:
        return True

    import statistics

    std = (
        statistics.pstdev(p[0] for p in pixels)
        + statistics.pstdev(p[1] for p in pixels)
        + statistics.pstdev(p[2] for p in pixels)
    ) / 3
    return std >= CONTENT_STD_THRESHOLD

MOBILE_UA = (
    "Mozilla/5.0 (Linux; Android 13; SM-S911N) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36"
)


def save_row(rows: list, brand: str, slot: str, image_bytes: bytes, run_date: date, ext: str = ".png") -> str:
    IMG_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid.uuid4().hex}{ext}"
    (IMG_DIR / filename).write_bytes(image_bytes)
    rows.append({
        "date": run_date.isoformat(),
        "brand": brand,
        "slot": slot,
        "image_file": filename,
        "uploaded_at": datetime.now().isoformat(timespec="seconds"),
    })
    return filename


def clear_slot(rows: list, brand: str, slot: str, run_date: date):
    # 조건에 맞는 소재가 1개뿐이라 2번째 슬롯을 못 채울 때, 예전 날짜의 이미지가 계속 남아있지 않도록
    # "오늘은 값이 없음"을 명시적으로 기록한다 (image_file="" -> 대시보드에서 "미등록"으로 표시됨).
    rows.append({
        "date": run_date.isoformat(),
        "brand": brand,
        "slot": slot,
        "image_file": "",
        "uploaded_at": datetime.now().isoformat(timespec="seconds"),
    })


EXCLUDE_KEYWORD_LINES = {
    "이벤트", "광고", "홈페이지", "여성", "남성", "전체", "TOP 100", "신규", "쿠폰",
    "브랜드 SNS 소식",
}
PROMO_NUMBER_PATTERN = re.compile(r"\d")

CAMPAIGN_TOKEN_PATTERN = re.compile(r"[가-힣A-Za-z]{2,}")
CAMPAIGN_TOKEN_NOISE = {
    "홈페이지", "이벤트", "기획전", "혜택", "쿠폰", "받기", "추가", "할인", "한정", "지금",
    "바로가기", "바로", "확인", "광고",
    # 세일/프로모션 문구는 캠페인과 무관하게 거의 모든 광고에 공통으로 등장해서, 이런 단어 하나만
    # 겹쳐도 "같은 캠페인"으로 잘못 판정하기 쉽다 (2026-07-31 실사례: "베스트" 하나만 겹쳤는데
    # 실제로는 서로 다른 캠페인이었음). 토큰 집합에서 아예 제외한다.
    "베스트", "BEST", "세일", "SALE", "신상", "NEW", "특가", "인기", "여름", "브랜드",
}


def campaign_signature(box_text: str) -> set[str]:
    # PC/MO 브랜드검색 박스가 같은 캠페인인지 대략 비교하기 위한 토큰 집합. box_element.inner_text()는
    # (홈페이지 링크에서 조상을 타고 올라가 찾은) 박스 전체 텍스트라, 실제로는 화면에 캡처되는 광고
    # 카드 하나보다 훨씬 넓은 영역까지 포함한다. 특히 "브랜드 SNS 소식"(STYLE LAB 등 evergreen 콘텐츠
    # 티저)은 캠페인과 무관하게 항상 같은 문구가 붙어 있어서, 이걸 포함해버리면 실제로는 다른 캠페인인
    # PC/MO가 이 공통 문구 때문에 "같은 캠페인"으로 잘못 판정된다 (2026-07-31 실사례로 확인).
    # 그래서 "브랜드 SNS 소식" 이전까지만 잘라서 비교하고, 그마저 없으면 앞 200자로 제한한다.
    cutoff = box_text.find("브랜드 SNS 소식")
    scoped_text = box_text[:cutoff] if cutoff != -1 else box_text[:200]
    tokens = {t for t in CAMPAIGN_TOKEN_PATTERN.findall(scoped_text) if t not in CAMPAIGN_TOKEN_NOISE}
    return tokens


def extract_keywords_from_box(box_element, brand: str) -> list[str]:
    # 브랜드검색 박스 안 썸네일 캡션(예: "FW 신상", "맨즈 썸머룩")을 짧은 키워드로 뽑는다. 정교한
    # 파싱이 아니라 "짧고(2~12자) 숫자/가격/할인율 문구가 아니고 브랜드명 자체도 아닌 줄"이라는 대략적인
    # 규칙이다 — 사용자가 수기로 관리하던 스프레드시트의 "주요 키워드(해시태그)" 항목을 자동화한 것
    # (2026-07-29). 완벽한 파싱이 아니므로 노이즈(카테고리 탭 등)가 섞일 수 있다.
    text = box_element.inner_text()
    account_name = ACCOUNT_MAP.get(brand, brand)
    exclude = EXCLUDE_KEYWORD_LINES | {brand, account_name}
    keywords, seen = [], set()
    for raw_line in text.split("\n"):
        line = raw_line.strip()
        if not line or line in exclude:
            continue
        if len(line) < 2 or len(line) > 12:
            continue
        if PROMO_NUMBER_PATTERN.search(line):
            continue  # "최대 20%", "1만원 쿠폰" 같은 할인/가격 문구 제외
        if line in seen:
            continue
        seen.add(line)
        keywords.append(line)
    return keywords[:6]


def capture_naver(page, brand: str, rows: list, run_date: date, log: list, kw_map: dict, pc_image_map: dict | None = None) -> set[str]:
    # 반환값(캠페인 시그니처)은 capture_naver_mobile()이 "PC와 같은 캠페인인지" 비교하는 데 쓴다 —
    # 네이버 브랜드검색은 PC/모바일이 서로 다른 세션이라 광고가 독립적으로 로테이션되므로, 우연히
    # 같은 캠페인이 뜨지 않으면 서로 다른 소재가 캡처될 수 있다 (사용자 피드백, 2026-07-31).
    q = urllib.parse.quote(NAVER_QUERY_MAP.get(brand, brand))
    pc_signature: set[str] = set()
    try:
        page.goto(f"https://search.naver.com/search.naver?query={q}", wait_until="networkidle", timeout=30000)
        page.wait_for_timeout(1500)
        clip = {"x": 145, "y": 145, "width": 690, "height": 395}
        img = page.screenshot(clip=clip)
        filename = save_row(rows, brand, "브랜드검색 PC", img, run_date)
        if pc_image_map is not None:
            pc_image_map[brand] = filename
        log.append(f"[OK] {brand} · 브랜드검색 PC")

        try:
            home_link = page.get_by_text("홈페이지", exact=True).first
            handle = home_link.element_handle()
            best_box_el, best_area = None, 0
            for hops in range(2, 14):
                node = handle.evaluate_handle(
                    """(el, hops) => {
                        let n = el;
                        for (let j = 0; j < hops && n.parentElement; j++) n = n.parentElement;
                        return n;
                    }""",
                    hops,
                ).as_element()
                box = node.bounding_box()
                if box and box["width"] >= 350 and box["height"] < 1200 and box["height"] > best_area:
                    best_box_el, best_area = node, box["height"]
            if best_box_el:
                kw_map.setdefault(brand, set()).update(extract_keywords_from_box(best_box_el, brand))
                pc_signature = campaign_signature(best_box_el.inner_text())
        except Exception:
            pass  # 키워드 추출은 부가 기능이라 실패해도 이미지 캡처 자체는 실패로 치지 않는다.
    except Exception as e:
        log.append(f"[FAIL] {brand} · 브랜드검색 PC — {e}")
    return pc_signature


MOBILE_CAMPAIGN_MATCH_ATTEMPTS = 3  # PC와 다른 캠페인이 뜨면 재시도할 최대 횟수 (첫 시도 포함)


def capture_naver_mobile(browser, brand: str, rows: list, run_date: date, log: list, kw_map: dict, pc_signature: set[str]):
    q = urllib.parse.quote(NAVER_QUERY_MAP.get(brand, brand))
    # 뷰포트 너비: 실제 폰 너비(390)로 찍으면 하단 썸네일 행이 가로 스크롤 캐러셀이라 3~4개만 보이고
    # 나머지가 잘린다. 모바일 페이지는 반응형이라 너비를 넉넉히(700) 주면 캐러셀 없이 5개가 한 줄에
    # 다 펼쳐져서 스크롤 없는 전체 이미지를 얻을 수 있다 (2026-07-29 확인, 사용자 피드백으로 발견).
    MOBILE_CAPTURE_WIDTH = 700
    mpage = None
    try:
        matched = False
        for attempt in range(1, MOBILE_CAMPAIGN_MATCH_ATTEMPTS + 1):
            # 같은 페이지를 새로고침만 하면 광고 서버가 세션에 캠페인을 고정 배정해 매번 똑같은
            # 소재만 나온다(재시도해도 안 바뀜, 2026-07-31 실사례로 확인). 매 시도마다 쿠키 없는
            # 새 페이지(=새 세션)를 열어야 다른 캠페인이 나올 여지가 생긴다.
            if mpage is not None:
                mpage.close()
            mpage = browser.new_page(
                viewport={"width": MOBILE_CAPTURE_WIDTH, "height": 2000}, user_agent=MOBILE_UA, is_mobile=True
            )
            mpage.goto(f"https://m.search.naver.com/search.naver?query={q}", wait_until="networkidle", timeout=30000)
            mpage.wait_for_timeout(1500)

            # "홈페이지" 링크를 앵커로 조상을 한 단계씩 올라가며 박스 높이를 측정한다. 너무 얕으면
            # 제목줄만 잡히고, 너무 깊으면 페이지 전체(수천px)가 잡히므로, 그 사이의 "합리적인 카드
            # 크기"(<1200px) 중 가장 큰 것을 브랜드검색 박스로 판단한다. 박스마다 썸네일 개수(3~5개)가
            # 달라 고정 높이/고정 hop 수로는 브랜드마다 다르게 잘리는 문제가 있었음.
            home_link = mpage.get_by_text("홈페이지", exact=True).first
            handle = home_link.element_handle()
            best_box, best_box_el = None, None
            for hops in range(2, 14):
                node = handle.evaluate_handle(
                    """(el, hops) => {
                        let n = el;
                        for (let j = 0; j < hops && n.parentElement; j++) n = n.parentElement;
                        return n;
                    }""",
                    hops,
                ).as_element()
                box = node.bounding_box()
                if box and box["width"] >= 350 and box["height"] < 1200:
                    if not best_box or box["height"] > best_box["height"]:
                        best_box, best_box_el = box, node
            if not best_box:
                raise RuntimeError("브랜드검색 박스 높이를 판단하지 못함")

            # 네이버 브랜드검색은 PC/모바일이 독립적인 세션이라 광고가 따로 로테이션된다 — 우연히 같은
            # 캠페인이 뜨지 않으면 PC와 다른 소재가 캡처될 수 있다. PC/MO는 같은 컨셉이어야 하므로
            # 텍스트 토큰이 하나도 안 겹치면(=다른 캠페인으로 판단) 페이지를 새로고침해 재시도한다
            # (최대 MOBILE_CAMPAIGN_MATCH_ATTEMPTS회 — 사이트에 과도한 요청을 보내지 않도록 소량으로 제한).
            mo_signature = campaign_signature(best_box_el.inner_text())
            # 겹치는 단어가 1개뿐이면 흔한 세일 문구가 우연히 겹친 것일 수 있어 부족하다고 본다 —
            # 진짜 같은 캠페인이면 제목/해시태그 등에서 보통 2개 이상 겹친다.
            matched = bool(pc_signature) and len(pc_signature & mo_signature) >= 2
            if matched or not pc_signature or attempt == MOBILE_CAMPAIGN_MATCH_ATTEMPTS:
                break

        top = max(0, int(best_box["y"]) - 4)
        bottom = int(best_box["y"] + best_box["height"]) + 8
        try:
            kw_map.setdefault(brand, set()).update(extract_keywords_from_box(best_box_el, brand))
        except Exception:
            pass

        # 일부 브랜드는 "브랜드 SNS 소식" 섹션이 브랜드검색 박스와 같은 상위 컨테이너에 묶여 있어
        # 위 로직만으로는 그 섹션까지 포함돼버린다. 해당 제목이 박스 범위 안에 있으면 그 바로 위에서
        # 잘라낸다 (원하는 건 브랜드검색 박스만, SNS 소식은 제외).
        sns_heading = mpage.get_by_text("브랜드 SNS 소식", exact=True)
        if sns_heading.count() > 0:
            sns_box = sns_heading.first.bounding_box()
            if sns_box and sns_box["y"] < bottom:
                bottom = int(sns_box["y"]) - 12
        # 검색창/탭 영역은 제외하고 브랜드검색 박스 자체만 크롭한다 (대시보드 카드 헤더와 중복되므로).
        img = mpage.screenshot(clip={"x": 0, "y": top, "width": MOBILE_CAPTURE_WIDTH, "height": bottom - top})
        save_row(rows, brand, "브랜드검색 MO", img, run_date)
        note = "" if (matched or not pc_signature) else " (PC와 다른 캠페인일 수 있음 — 재시도 후에도 못 맞춤)"
        log.append(f"[OK] {brand} · 브랜드검색 MO{note}")
    except Exception as e:
        log.append(f"[FAIL] {brand} · 브랜드검색 MO — {e}")
    finally:
        if mpage is not None:
            mpage.close()


COOKIE_CONSENT_BUTTON_TEXTS = [
    "모든 쿠키 허용", "필수 쿠키만 허용", "허용", "Allow all cookies", "Decline optional cookies",
]


def dismiss_cookie_consent(page):
    # GitHub Actions 러너는 로컬/인터랙티브 브라우저와 접속 IP 지역대가 달라, Meta가 쿠키 동의
    # 배너를 띄우는 경우가 있다 — 이게 떠 있으면 실제 광고 카드가 DOM에 렌더링되지 않아
    # "게재 중인 광고를 찾지 못함"으로 잘못 보고된다 (2026-10-19 확인된 원인 후보). 떠 있으면
    # 눌러서 치운다 — 없으면(대부분의 경우) 그냥 넘어간다.
    for text in COOKIE_CONSENT_BUTTON_TEXTS:
        try:
            btn = page.get_by_role("button", name=text, exact=False)
            if btn.count() > 0 and btn.first.is_visible():
                btn.first.click(timeout=3000)
                page.wait_for_timeout(1500)
                return
        except Exception:
            continue


def capture_meta(page, brand: str, rows: list, run_date: date, log: list):
    page_id = PAGE_ID_MAP.get(brand)
    account_name = ACCOUNT_MAP.get(brand, brand)
    if not page_id:
        log.append(f"[SKIP] {brand} · 메타소재 — PAGE_ID_MAP에 페이지ID 미등록")
        return
    # view_all_page_id로 그 계정 전용 광고 목록에 바로 들어간다 (키워드 검색과 달리 무관한 광고가
    # 섞이지 않는다). sort_data[mode]=relevancy_monthly_grouped 가 UI의 "최신순"(게재 시작일 기준)
    # 정렬에 해당한다 (2026-07-24 UI에서 "최신순" 클릭해 URL로 확인).
    url = (
        "https://www.facebook.com/ads/library/?active_status=active&ad_type=all"
        f"&country=KR&view_all_page_id={page_id}&search_type=page"
        "&sort_data[mode]=relevancy_monthly_grouped&sort_data[direction]=desc"
    )
    try:
        page.goto(url, wait_until="networkidle", timeout=30000)
        page.wait_for_timeout(2500)
        dismiss_cookie_consent(page)
        markers = page.locator("text=라이브러리 ID:")
        try:
            # networkidle만으로는 광고 카드가 다 그려지기 전에 넘어올 수 있다 — "라이브러리 ID:"가
            # 하나라도 나타날 때까지 최대 10초 추가로 기다린다 (없으면 TimeoutError, 아래에서 처리).
            markers.first.wait_for(state="attached", timeout=10000)
        except Exception:
            pass
        total = markers.count()
        if total == 0:
            # 원인 진단을 위해 실패 시점 페이지 상태를 함께 남긴다 (쿠키 동의 배너, 로그인 요구,
            # 국가 제한 등 — GitHub Actions 환경에서만 재현되고 로컬/인터랙티브 브라우저에서는 정상
            # 동작하는 경우가 있어, 다음 실패 때 원인을 바로 알 수 있도록 디버그 정보를 남긴다).
            snippet = page.inner_text("body")[:200].replace("\n", " ")
            log.append(f"[FAIL] {brand} · 메타소재 — 게재 중인 광고를 찾지 못함 (페이지 상태: {snippet})")
            return

        candidates = []
        seen_media_ids = set()
        for i in range(min(total, 20)):
            marker = markers.nth(i)
            handle = marker.element_handle()
            card = handle.evaluate_handle(
                """(el) => {
                    let node = el;
                    for (let j = 0; j < 8 && node.parentElement; j++) node = node.parentElement;
                    return node;
                }"""
            ).as_element()
            text = card.inner_text()
            if is_catalog_ad(text):
                continue  # 카탈로그(다이나믹 프로덕트) 광고는 완전히 제외 (사용자 요청, 2026-07-29)

            # 카드 안 이미지 중 아바타(계정 프로필 사진, alt가 계정명과 같음)를 제외한 첫 이미지가
            # 실제 소재 이미지다. 비디오 소재 등 이미지가 없는 카드는 건너뛴다.
            image_url = None
            for img_el in card.query_selector_all("img"):
                alt = (img_el.get_attribute("alt") or "").strip()
                if alt == account_name:
                    continue
                src = img_el.get_attribute("src")
                if src:
                    image_url = src
                    break
            if not image_url:
                continue

            media_id = media_id_of(image_url)
            if media_id in seen_media_ids:
                continue  # 같은 소재가 여러 광고 항목에 중복 게재된 경우 — 한 번만 후보로 남김
            seen_media_ids.add(media_id)

            m = LIBRARY_ID_PATTERN.search(text)
            library_id = m.group(1) if m else "확인불가"

            resp = page.request.get(image_url)
            img_bytes = resp.body()
            is_content = looks_like_content_photo(img_bytes)
            candidates.append({
                "text": text,
                "image_url": image_url,
                "image_bytes": img_bytes,
                "library_id": library_id,
                "is_content": is_content,
                "tier": (
                    1 if is_fashion_related(text) else
                    2 if is_beauty_life_shoes(text) else
                    3
                ),
            })

        # 제품 단독 컷(흰/단색 배경 상품 사진, 텍스트 배너)은 쓰지 않는다 — 모델 착용·라이프스타일처럼
        # "콘텐츠로 만들어진" 사진만 후보로 남긴다 (사용자 요청, 2026-07-29).
        content_only = [c for c in candidates if c["is_content"]]
        excluded_product_only = len(candidates) - len(content_only)

        # 1순위 패션 → 2순위 뷰티/라이프/신발 → 3순위 그 외(콘텐츠 사진이기만 하면) 순으로,
        # 최신순 상단부터 채운다. 서로 다른 소재(media_id)만 있으므로 자연히 중복은 없다.
        content_only.sort(key=lambda c: c["tier"])

        deprioritize_terms = DEPRIORITIZE_KEYWORDS.get(brand, [])
        preferred = [c for c in content_only if not any(t in c["text"] for t in deprioritize_terms)]
        deprioritized = [c for c in content_only if any(t in c["text"] for t in deprioritize_terms)]

        # 2026-10-19: 카드 2개 → 5개로 확장 (사용자 요청). 조건에 맞는 소재가 5개 미만이면 있는
        # 만큼만 채우고 억지로 채우지 않는다 — 대시보드도 실제 저장된 슬롯만 카드로 렌더링한다.
        chosen = preferred[:5]
        if len(chosen) < 5 and deprioritized:
            # 후순위 키워드(예: 상시 캠페인) 소재는 정말 다른 소재가 없을 때만, 그것도 최대 1개까지만 허용.
            chosen += deprioritized[: min(5 - len(chosen), 1)]

        if not chosen:
            log.append(
                f"[FAIL] {brand} · 메타소재 — 조건에 맞는 소재를 찾지 못함 "
                f"(총 {len(candidates)}건 중 콘텐츠 사진 {len(content_only)}건, "
                f"제품 단독컷 제외 {excluded_product_only}건)"
            )
            return

        for idx, c in enumerate(chosen, start=1):
            url_path = c["image_url"].split("?")[0]
            ext = Path(url_path).suffix or ".jpg"
            save_row(rows, brand, f"메타소재 {idx}", c["image_bytes"], run_date, ext=ext)
            tag = {1: "패션", 2: "뷰티/라이프/신발", 3: "일반"}[c["tier"]]
            start_line = next((l for l in c["text"].split("\n") if "게재 시작" in l), "").strip()
            log.append(
                f"[OK] {brand} · 메타소재 {idx} ({tag}, 라이브러리ID:{c['library_id']}, {start_line})"
            )

        # chosen이 5개 미만이면 남은 슬롯(예: 메타소재 3~5)은 비워둔다(예전 실행에서 저장된 이미지가
        # 남아있지 않도록 명시적으로 "미등록" 처리) — 없는데 억지로 중복/부적합 이미지를 채우지 않는다
        # (사용자 요청, 2026-07-29 / 2026-10-19 5개로 확장하며 동일 원칙 유지).
        if len(chosen) < 5:
            for idx in range(len(chosen) + 1, 6):
                clear_slot(rows, brand, f"메타소재 {idx}", run_date)
            log.append(f"[INFO] {brand} · 메타소재 {len(chosen)}개만 조건에 맞아 나머지는 비워둠")
    except Exception as e:
        log.append(f"[FAIL] {brand} · 메타소재 — {e}")


def run(brands: list[str], run_date: date) -> list[str]:
    rows = []
    log = []
    kw_map: dict = {}
    pc_image_map: dict = {}
    with sync_playwright() as p:
        # GitHub Actions 러너의 기본 headless Chromium은 Meta 쪽에서 자동화 트래픽으로 감지되거나
        # (navigator.webdriver=true) 접속 지역대가 달라 쿠키 동의 배너가 뜨는 등, 로컬/인터랙티브
        # 브라우저와 다르게 동작해 메타소재 수집이 "게재 중인 광고를 찾지 못함"으로 실패하는 사례가
        # 있었다 (2026-10-19). --disable-blink-features=AutomationControlled와 일반 데스크톱
        # User-Agent/locale 지정으로 자동화 신호를 최대한 줄인다.
        browser = p.chromium.launch(args=["--disable-blink-features=AutomationControlled"])
        page = browser.new_page(
            viewport={"width": 1400, "height": 1200},
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
            ),
            locale="ko-KR",
        )
        for brand in brands:
            pc_signature = capture_naver(page, brand, rows, run_date, log, kw_map, pc_image_map)
            capture_naver_mobile(browser, brand, rows, run_date, log, kw_map, pc_signature)
            capture_meta(page, brand, rows, run_date, log)
        browser.close()

    if rows:
        CSV_PATH.parent.mkdir(parents=True, exist_ok=True)
        existing = pd.read_csv(CSV_PATH, encoding="utf-8-sig", keep_default_na=False) if CSV_PATH.exists() else pd.DataFrame(
            columns=["date", "brand", "slot", "image_file", "uploaded_at"]
        )
        new_df = pd.DataFrame(rows)
        # pandas merge 기반 dedup이 (date,brand,slot) 일치를 제대로 못 잡아 같은 슬롯이 계속 누적되는
        # 버그가 있었다. 순수 파이썬 튜플 집합 비교로 바꿔 확실하게 기존 행을 제거한다.
        new_keys = set(zip(new_df["date"], new_df["brand"], new_df["slot"]))
        if not existing.empty:
            existing = existing[[(d, b, s) not in new_keys for d, b, s in zip(existing["date"], existing["brand"], existing["slot"])]]
        combined = pd.concat([existing, new_df], ignore_index=True)
        combined.to_csv(CSV_PATH, index=False, encoding="utf-8-sig")

    if kw_map:
        KEYWORDS_CSV_PATH.parent.mkdir(parents=True, exist_ok=True)
        existing_kw = pd.read_csv(KEYWORDS_CSV_PATH, encoding="utf-8-sig", keep_default_na=False) if KEYWORDS_CSV_PATH.exists() else pd.DataFrame(
            columns=["date", "brand", "keywords", "updated_at"]
        )
        kw_rows = [
            {
                "date": run_date.isoformat(),
                "brand": brand,
                "keywords": ",".join(sorted(kws)),
                "updated_at": datetime.now().isoformat(timespec="seconds"),
            }
            for brand, kws in kw_map.items()
        ]
        kw_new_df = pd.DataFrame(kw_rows)
        kw_new_keys = set(zip(kw_new_df["date"], kw_new_df["brand"]))
        if not existing_kw.empty:
            existing_kw = existing_kw[[(d, b) not in kw_new_keys for d, b in zip(existing_kw["date"], existing_kw["brand"])]]
        kw_combined = pd.concat([existing_kw, kw_new_df], ignore_index=True)
        kw_combined.to_csv(KEYWORDS_CSV_PATH, index=False, encoding="utf-8-sig")
        for brand, kws in kw_map.items():
            log.append(f"[INFO] {brand} · 키워드 {len(kws)}개 추출: {', '.join(sorted(kws))}")

    if pc_image_map:
        if not os.environ.get("ANTHROPIC_API_KEY"):
            log.append("[INFO] ANTHROPIC_API_KEY 미설정 — 코멘트 자동 생성 건너뜀 (대시보드에서 수동 작성 가능)")
        comments_existing = pd.read_csv(COMMENTS_CSV_PATH, encoding="utf-8-sig", keep_default_na=False) if COMMENTS_CSV_PATH.exists() else pd.DataFrame(
            columns=["date", "brand", "comment", "updated_at"]
        )
        already_commented = set(zip(comments_existing["date"], comments_existing["brand"])) if not comments_existing.empty else set()
        comment_rows = []
        for brand, filename in pc_image_map.items():
            # 이 날짜에 이미 코멘트가 있으면(수동 작성분 포함) 자동 생성으로 덮어쓰지 않는다.
            if (run_date.isoformat(), brand) in already_commented:
                continue
            comment = generate_comment(IMG_DIR / filename, brand)
            if comment:
                comment_rows.append({
                    "date": run_date.isoformat(),
                    "brand": brand,
                    "comment": comment,
                    "updated_at": datetime.now().isoformat(timespec="seconds"),
                })
                log.append(f"[OK] {brand} · 코멘트 자동 생성")
            else:
                log.append(f"[INFO] {brand} · 코멘트 자동 생성 실패 (대시보드에서 수동 작성 가능)")
        if comment_rows:
            COMMENTS_CSV_PATH.parent.mkdir(parents=True, exist_ok=True)
            comments_combined = pd.concat([comments_existing, pd.DataFrame(comment_rows)], ignore_index=True)
            comments_combined.to_csv(COMMENTS_CSV_PATH, index=False, encoding="utf-8-sig")

    return log


def main():
    # Windows 콘솔 기본 코드페이지(cp949)로는 이모지·특수기호가 포함된 출력이 UnicodeEncodeError로
    # 죽어서 실제 성공 여부와 무관하게 "실패"로 보이는 문제가 있었다. 호출 방식(터미널 직접 실행,
    # 대시보드 subprocess, 작업 스케줄러)과 무관하게 항상 안전하도록 여기서 강제한다.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--brands", nargs="*", default=BRANDS, help="캡처할 브랜드 목록 (기본: 전체 7개)")
    args = parser.parse_args()

    log = run(args.brands, date.today())
    for line in log:
        print(line)

    failures = [l for l in log if l.startswith("[FAIL]")]
    if failures:
        print(f"\n{len(failures)}건 실패", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()

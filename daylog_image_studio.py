#!/usr/bin/env python3
"""
daylog 이미지 스튜디오 — 참고 이미지 탐색 → 구글 AI 스튜디오(Gemini 이미지) 생성 → 후처리 → (선택) 워드프레스 업로드

SKILL.md(recurring-calendar-builder)의 이미지 워크플로를 로컬에서 실행하는 도구입니다.
  1) 참고 이미지: 저작권 걱정 없는 무료 사진 API(Unsplash·Pexels·Pixabay)에서만 찾는다.
     (언론·공식 사이트 이미지는 가져오지 않는다. 참고 이미지는 '분위기 참고용'이며 게시하지 않는다.)
  2) 생성: SEO정보 탭에 있는 이미지 프롬프트를 Gemini 이미지 모델(구글 AI 스튜디오 API)에 그대로 요청한다.
       - 대표 이미지 2종(네이버 1:1, 워드프레스 16:9): 참고 이미지를 함께 넘겨 유사한 분위기로 새로 제작
       - 소주제 인포그래픽(16:9): 참고 이미지 없이 프롬프트만으로 제작
  3) 후처리: 비율 맞춤 크롭 → 정해진 크기로 리사이즈 → 오른쪽 아래 15% 영역을 밝게(워터마크 가림 규칙)
  4) 업로드(선택): daylog 워드프레스 미디어에 올리고 alt에 포커스 키워드를 넣는다(Rank Math 체크리스트).

사용 예
  python daylog_image_studio.py --data daiso-data.json --slug daiso-new-arrivals-buying-guide-2026-12 --dry-run
  python daylog_image_studio.py --data daiso-data.json --slug daiso-new-arrivals-buying-guide-2026-12
  python daylog_image_studio.py --spec spec.json --only wp --upload --post-id 240

입력 형식
  --data : 아티팩트 데이터 JSON ({"seo": {"focusKw","imgNaver","imgWp","subtopicImages"[,"refQueries"]}})
  --spec : 간단 명세 JSON
           {"slug": "...", "focus_kw": "...", "ref_queries": ["fluffy fur bag shelf", "..."],
            "prompts": {"naver_1_1": "...", "wp_16_9": "...", "subtopics": ["...", "..."]}}

필요한 환경변수(.env 가능): GEMINI_API_KEY 또는 GOOGLE_API_KEY (필수, --dry-run 제외)
  .env 탐색 순서: --env 경로 → DAYLOG_ENV_FILE → 같은 폴더 → ../blog-manager/.env → ~/.env
  선택: UNSPLASH_ACCESS_KEY, PEXELS_API_KEY, PIXABAY_API_KEY (참고 이미지 탐색),
        GEMINI_IMAGE_MODEL (기본 gemini-2.5-flash-image),
        WP_DAYLOG_USER / WP_DAYLOG_APP_PASSWORD (--upload, 기존 DAYLOG_WP_USERNAME / DAYLOG_WP_APP_PASSWORD 도 인식),
        TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID (완료 알림)
"""

import argparse
import hashlib
import io
import json
import logging
import os
import re
import sys
import time
from typing import Dict, List, Optional, Tuple

def _early_env_arg() -> str:
    """argparse 전에 --env 경로만 먼저 읽는다 (환경변수 로드가 설정값보다 먼저 필요하므로)."""
    for i, a in enumerate(sys.argv):
        if a == "--env" and i + 1 < len(sys.argv):
            return sys.argv[i + 1]
        if a.startswith("--env="):
            return a.split("=", 1)[1]
    return ""


# .env 로드 우선순위 (앞에서 찾은 값이 우선, 없는 키만 다음 파일에서 채움):
#   1) --env 경로  2) DAYLOG_ENV_FILE  3) 이 파일과 같은 폴더의 .env
#   4) ../blog-manager/.env (예: C:\Users\imabo\OneDrive\Desktop\blog\blog-manager\.env)  5) ~/.env
_HERE = os.path.dirname(os.path.abspath(__file__))
_ENV_CANDIDATES = [
    _early_env_arg(),
    os.environ.get("DAYLOG_ENV_FILE", ""),
    os.path.join(_HERE, ".env"),
    os.path.join(os.path.dirname(_HERE), "blog-manager", ".env"),
    os.path.expanduser("~/.env"),
]
LOADED_ENV_FILES: list = []
for _env_path in _ENV_CANDIDATES:
    if _env_path and os.path.isfile(_env_path):
        with open(_env_path, encoding="utf-8-sig") as _f:
            for _line in _f:
                _line = _line.strip()
                if _line and not _line.startswith("#") and "=" in _line:
                    _k, _v = _line.split("=", 1)
                    os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))
        LOADED_ENV_FILES.append(_env_path)

import requests
from PIL import Image, ImageChops

# ==========================================
# 1. 설정
# ==========================================
GEMINI_API_KEY   = os.environ.get("GEMINI_API_KEY", "") or os.environ.get("GOOGLE_API_KEY", "") or os.environ.get("GEMINI_KEY", "")
UNSPLASH_KEY     = os.environ.get("UNSPLASH_ACCESS_KEY", "")
PEXELS_KEY       = os.environ.get("PEXELS_API_KEY", "")
PIXABAY_KEY      = os.environ.get("PIXABAY_API_KEY", "")
WP_SITE_URL      = (os.environ.get("DAYLOG_WP_SITE_URL", "") or os.environ.get("WP_DAYLOG_SITE_URL", "") or os.environ.get("WP_DAYLOG_URL", "") or "https://daylog.bestwellth.org").rstrip("/")
WP_USERNAME      = os.environ.get("WP_DAYLOG_USER", "") or os.environ.get("DAYLOG_WP_USERNAME", "")
WP_APP_PASSWORD  = os.environ.get("WP_DAYLOG_APP_PASSWORD", "") or os.environ.get("DAYLOG_WP_APP_PASSWORD", "")
TELEGRAM_TOKEN   = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

IMAGE_MODELS = [m for m in [os.environ.get("GEMINI_IMAGE_MODEL", ""), "gemini-2.5-flash-image"] if m]
TEXT_MODEL = os.environ.get("GEMINI_TEXT_MODEL", "gemini-2.5-flash")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_ROOT = os.path.join(BASE_DIR, "images")

# 산출물 규격: (파일명, 비율 문자열, 가로, 세로)
SIZE_HERO_NAVER = ("hero_naver_1x1.png", "1:1", 1080, 1080)
SIZE_HERO_WP    = ("hero_wp_16x9.png", "16:9", 1600, 900)
SIZE_INFO       = ("infographic_{n}_16x9.png", "16:9", 1600, 900)

CORNER_FRAC = 0.15          # 오른쪽 아래 밝게 처리할 영역 비율 (SKILL.md 워터마크 가림 규칙)
MAX_REF_SIDE = 1024         # 참고 이미지를 모델에 넘길 때의 최대 변 길이
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/124.0 Safari/537.36",
}

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("daylog_image_studio")


# ==========================================
# 2. HTTP 헬퍼
# ==========================================
def safe_get(url: str, timeout: int = 20, retries: int = 3, **kwargs) -> Optional[requests.Response]:
    """재시도 포함 GET. 실패하면 None."""
    headers = {**HEADERS, **kwargs.pop("headers", {})}
    for attempt in range(retries):
        try:
            r = requests.get(url, timeout=timeout, headers=headers, **kwargs)
            if r.status_code == 200:
                return r
            log.warning("GET %s → %s (%d/%d)", url.split("?")[0], r.status_code, attempt + 1, retries)
        except requests.RequestException as e:
            log.warning("GET 실패 %s: %s (%d/%d)", url.split("?")[0], e, attempt + 1, retries)
        time.sleep(1.5 * (attempt + 1))
    return None


# ==========================================
# 3. 입력 불러오기
# ==========================================
def load_job(args) -> Dict:
    """--data 또는 --spec JSON을 공통 형식으로 정규화한다."""
    if bool(args.data) == bool(args.spec):
        raise SystemExit("--data 또는 --spec 중 하나만 지정하세요.")
    path = args.data or args.spec
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)

    if args.data:
        seo = raw.get("seo", {})
        job = {
            "slug": args.slug or seo.get("slug", ""),
            "focus_kw": seo.get("focusKw", ""),
            "ref_queries": seo.get("refQueries", []),
            "keywords": [seo.get("focusKw", ""), raw.get("naverTitle", "")],
            "naver_1_1": seo.get("imgNaver", ""),
            "wp_16_9": seo.get("imgWp", ""),
            "subtopics": list(seo.get("subtopicImages", [])),
        }
    else:
        prompts = raw.get("prompts", {})
        job = {
            "slug": args.slug or raw.get("slug", ""),
            "focus_kw": raw.get("focus_kw", ""),
            "ref_queries": raw.get("ref_queries", []),
            "keywords": [raw.get("focus_kw", "")] + raw.get("keywords", []),
            "naver_1_1": prompts.get("naver_1_1", ""),
            "wp_16_9": prompts.get("wp_16_9", ""),
            "subtopics": list(prompts.get("subtopics", [])),
        }
    if not job["slug"]:
        raise SystemExit("slug가 없습니다. --slug 로 지정하거나 입력 JSON에 slug를 넣으세요.")
    job["slug"] = re.sub(r"[^a-zA-Z0-9\-]+", "-", job["slug"]).strip("-").lower()
    return job


# ==========================================
# 4. 참고 이미지 탐색 (무료 사진 API 한정)
# ==========================================
def _is_photo_quality(img: Image.Image, min_w: int = 500, min_h: int = 350) -> bool:
    return img.width >= min_w and img.height >= min_h


def _download_image(url: str, used_hashes: set) -> Optional[Image.Image]:
    r = safe_get(url, timeout=25)
    if not r or len(r.content) < 20000:
        return None
    digest = hashlib.sha1(r.content).hexdigest()
    if digest in used_hashes:
        return None
    try:
        img = Image.open(io.BytesIO(r.content)).convert("RGB")
    except Exception:
        return None
    if not _is_photo_quality(img):
        return None
    used_hashes.add(digest)
    return img


def _search_unsplash(query: str, orientation: str, per_page: int = 10) -> List[Dict]:
    if not UNSPLASH_KEY:
        return []
    r = safe_get("https://api.unsplash.com/search/photos",
                 params={"query": query, "orientation": orientation, "per_page": per_page},
                 headers={"Authorization": f"Client-ID {UNSPLASH_KEY}"})
    if not r:
        return []
    return [{"url": it["urls"]["regular"], "credit": f"{it['user']['name']} / Unsplash",
             "page": it["links"]["html"], "source": "unsplash"} for it in r.json().get("results", [])]


def _search_pexels(query: str, orientation: str, per_page: int = 10) -> List[Dict]:
    if not PEXELS_KEY:
        return []
    r = safe_get("https://api.pexels.com/v1/search",
                 params={"query": query, "orientation": orientation, "per_page": per_page},
                 headers={"Authorization": PEXELS_KEY})
    if not r:
        return []
    return [{"url": it["src"]["large"], "credit": f"{it['photographer']} / Pexels",
             "page": it["url"], "source": "pexels"} for it in r.json().get("photos", [])]


def _search_pixabay(query: str, orientation: str, per_page: int = 10) -> List[Dict]:
    if not PIXABAY_KEY:
        return []
    ori = {"landscape": "horizontal", "squarish": "all", "portrait": "vertical"}.get(orientation, "all")
    r = safe_get("https://pixabay.com/api/",
                 params={"key": PIXABAY_KEY, "q": query, "image_type": "photo",
                         "orientation": ori, "per_page": max(per_page, 3), "safesearch": "true"})
    if not r:
        return []
    return [{"url": it["largeImageURL"], "credit": f"{it['user']} / Pixabay",
             "page": it["pageURL"], "source": "pixabay"} for it in r.json().get("hits", [])]


def translate_queries(keywords: List[str]) -> List[str]:
    """한국어 키워드를 영어 사진 검색어로 바꾼다 (무료 사진 사이트는 영어 검색이 정확). 실패하면 원문 사용."""
    keywords = [k for k in keywords if k]
    if not keywords or not GEMINI_API_KEY:
        return keywords
    try:
        from google import genai
        client = genai.Client(api_key=GEMINI_API_KEY)
        prompt = ("다음 한국어 키워드를 무료 사진 사이트(Unsplash/Pexels) 검색용 영어 검색어 3개로 바꿔라. "
                  "분위기가 잘 드러나는 구체적 사물·장면 위주(예: 'fluffy fur tote bag on shelf'), 브랜드명·사람 이름 금지. "
                  "한 줄에 하나씩, 번호나 설명 없이 검색어만 출력.\n키워드: " + " / ".join(keywords))
        resp = client.models.generate_content(model=TEXT_MODEL, contents=prompt)
        lines = [re.sub(r"^[\-\d\.\s]+", "", ln).strip() for ln in (resp.text or "").splitlines()]
        out = [ln for ln in lines if ln][:3]
        return out or keywords
    except Exception as e:
        log.warning("검색어 변환 실패, 원문 사용: %s", e)
        return keywords


def collect_reference_images(queries: List[str], out_dir: str, want: int = 3) -> List[Tuple[str, Image.Image]]:
    """무료 사진 API에서 참고 이미지를 모아 refs/ 폴더에 저장하고 (파일명, 이미지) 목록을 돌려준다."""
    if not (UNSPLASH_KEY or PEXELS_KEY or PIXABAY_KEY):
        log.warning("사진 API 키(UNSPLASH_ACCESS_KEY/PEXELS_API_KEY/PIXABAY_API_KEY)가 없어 참고 이미지 없이 진행합니다.")
        return []
    os.makedirs(out_dir, exist_ok=True)
    used: set = set()
    found: List[Tuple[str, Image.Image]] = []
    credits: List[Dict] = []
    for q in queries:
        for search in (_search_unsplash, _search_pexels, _search_pixabay):
            for cand in search(q, "landscape"):
                if len(found) >= want:
                    break
                img = _download_image(cand["url"], used)
                if img is None:
                    continue
                img.thumbnail((MAX_REF_SIDE, MAX_REF_SIDE))
                name = f"ref_{len(found) + 1}_{cand['source']}.jpg"
                img.save(os.path.join(out_dir, name), quality=88)
                found.append((name, img))
                credits.append({"file": name, "query": q, **{k: cand[k] for k in ("credit", "page", "source")}})
                log.info("참고 이미지 %s ← %s (%s)", name, cand["credit"], q)
            if len(found) >= want:
                break
        if len(found) >= want:
            break
    with open(os.path.join(out_dir, "credits.json"), "w", encoding="utf-8") as f:
        json.dump(credits, f, ensure_ascii=False, indent=2)
    return found


# ==========================================
# 5. 구글 AI 스튜디오(Gemini) 이미지 생성
# ==========================================
def _compose_request(prompt: str, ratio: str, has_refs: bool) -> str:
    """프롬프트 앞뒤에 요청 맥락을 붙인다. (프롬프트 본문은 SKILL.md 규칙대로 이미 작성돼 있음)"""
    head = f"다음 지시대로 {ratio} 비율의 이미지를 한 장 만들어 주세요.\n"
    if has_refs:
        head += ("첨부한 사진들은 분위기와 색감, 사물 구성을 참고하기 위한 자료입니다. 그대로 복제하지 말고 "
                 "비슷한 분위기의 새 이미지로 제작하세요. 첨부 사진 속 로고·상표·글자는 가져오지 마세요.\n")
    return head + "\n" + prompt


def _extract_image(resp) -> Tuple[Optional[Image.Image], str]:
    """응답에서 이미지를 꺼낸다. 이미지가 없으면 (None, 원인 설명)."""
    notes: List[str] = []
    fb = getattr(resp, "prompt_feedback", None)
    if fb is not None and getattr(fb, "block_reason", None):
        notes.append(f"프롬프트 차단: {fb.block_reason} {getattr(fb, 'block_reason_message', '') or ''}".strip())
    cands = getattr(resp, "candidates", None) or []
    if not cands:
        notes.append("candidates 없음")
    for cand in cands:
        fr = getattr(cand, "finish_reason", None)
        if fr is not None and str(fr) not in ("FinishReason.STOP", "STOP"):
            notes.append(f"종료 사유: {fr} {getattr(cand, 'finish_message', '') or ''}".strip())
        parts = (cand.content.parts if getattr(cand, "content", None) and cand.content.parts else []) or []
        for part in parts:
            inline = getattr(part, "inline_data", None)
            if inline is not None and getattr(inline, "data", None):
                return Image.open(io.BytesIO(inline.data)).convert("RGB"), ""
            text = getattr(part, "text", None)
            if text:
                notes.append("모델 답변: " + text.strip().replace("\n", " ")[:200])
        if not parts:
            notes.append("응답 내용(parts) 없음")
    return None, " | ".join(notes) or "원인 불명"


def generate_image(prompt: str, ratio: str, refs: List[Image.Image], retries: int = 3) -> Optional[Image.Image]:
    """Gemini 이미지 모델에 요청한다. 실패하면 None. 실패 원인은 로그로 남기고, 시도마다 요청 방식을 바꾼다."""
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=GEMINI_API_KEY)
    contents: list = [_compose_request(prompt, ratio, bool(refs))] + list(refs)
    # 시도별 설정: 1) 이미지 전용 + 비율 지정  2) 텍스트+이미지 + 비율 지정  3) 텍스트+이미지, 비율은 문구로만
    def make_cfg(attempt: int):
        mods = ["IMAGE"] if attempt == 0 else ["TEXT", "IMAGE"]
        if attempt <= 1:
            try:
                return types.GenerateContentConfig(response_modalities=mods,
                                                   image_config=types.ImageConfig(aspect_ratio=ratio))
            except Exception:
                pass
        return types.GenerateContentConfig(response_modalities=mods)

    for model in IMAGE_MODELS:
        for attempt in range(retries):
            try:
                resp = client.models.generate_content(model=model, contents=contents, config=make_cfg(attempt))
                img, why = _extract_image(resp)
                if img is not None:
                    return img
                log.warning("%s: 이미지 응답 없음 (%d/%d) — %s", model, attempt + 1, retries, why)
            except Exception as e:
                log.warning("%s 호출 실패 (%d/%d): %s", model, attempt + 1, retries, e)
            time.sleep(3 * (attempt + 1))
    return None


# ==========================================
# 5.5 제목·부제 글자 합성 (AI는 한글을 자주 깨뜨리므로 글자는 프로그램이 직접 얹는다)
# ==========================================
FONT_CANDIDATES_BOLD = [
    os.environ.get("DAYLOG_FONT", ""),
    r"C:\Windows\Fonts\malgunbd.ttf",                       # Windows 맑은 고딕 굵게
    "/System/Library/Fonts/AppleSDGothicNeo.ttc",               # macOS
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",      # Linux
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
]
FONT_CANDIDATES_REGULAR = [
    os.environ.get("DAYLOG_FONT_REGULAR", ""),
    r"C:\Windows\Fonts\malgun.ttf",
    "/System/Library/Fonts/AppleSDGothicNeo.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
]


def find_font(candidates: List[str], explicit: str = "") -> str:
    for path in ([explicit] if explicit else []) + candidates:
        if path and os.path.isfile(path):
            return path
    return ""


def parse_hero_text(prompt: str) -> Optional[Dict]:
    """대표 이미지 프롬프트에서 대제목·부제·강조 단어·색상을 읽는다. 찾지 못하면 None."""
    t = re.search(r'대제목 "([^"]+)"', prompt)
    st = re.search(r'부제 "([^"]+)"', prompt)
    if not (t and st):
        return None
    def hex_after(keyword: str, default: str) -> str:
        m = re.search(keyword + r'[^#]{0,160}?(#[0-9A-Fa-f]{6})', prompt)
        return m.group(1) if m else default
    acc = re.search(r'핵심 단어 "([^"]+)"', prompt)
    return {
        "title": t.group(1), "sub": st.group(1),
        "accent_word": acc.group(1) if acc else "",
        "title_color": hex_after("대제목", "#FFF4E0"),
        "accent_color": hex_after("핵심 단어", "#FFD66B"),
        "overlay_color": (lambda m: m.group(1) if m else "#5A3A2E")(
            re.search(r'(#[0-9A-Fa-f]{6})[^#]{0,30}반투명 오버레이', prompt)),
    }


def _rgb(hexstr: str) -> Tuple[int, int, int]:
    h = hexstr.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _wrap_title(draw, title: str, font, max_w: int) -> List[str]:
    """제목이 한 줄에 안 들어가면 공백 기준으로 두 줄로 나눈다."""
    if draw.textlength(title, font=font) <= max_w or " " not in title:
        return [title]
    words = title.split(" ")
    best, best_gap = [title], 10 ** 9
    for i in range(1, len(words)):
        a, b = " ".join(words[:i]), " ".join(words[i:])
        gap = abs(draw.textlength(a, font=font) - draw.textlength(b, font=font))
        if gap < best_gap:
            best, best_gap = [a, b], gap
    return best


def draw_title_block(img: Image.Image, info: Dict, bold_path: str, regular_path: str) -> Image.Image:
    """화면 정중앙(가로·세로)에 대제목(크게)+부제(알약, 절반 크기)를 가운데 정렬로 합성한다."""
    from PIL import ImageDraw, ImageFont

    w, h = img.size
    base = img.convert("RGBA")
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    title_font_size = int(w * (0.072 if w / h > 1.4 else 0.085))   # 가로형은 한 줄에 들어가게 작게
    max_w = int(w * 0.78)
    while True:
        tfont = ImageFont.truetype(bold_path, title_font_size)
        lines = _wrap_title(d, info["title"], tfont, max_w)
        widest = max(d.textlength(ln, font=tfont) for ln in lines)
        if widest <= max_w or title_font_size <= 24:
            break
        title_font_size -= 4
    sfont = ImageFont.truetype(regular_path or bold_path, max(18, int(title_font_size * 0.5)))

    line_h = int(title_font_size * 1.25)
    title_h = line_h * len(lines)
    pad_x, pad_y = int(sfont.size * 0.9), int(sfont.size * 0.45)
    sub_w = int(d.textlength(info["sub"], font=sfont)) + pad_x * 2
    sub_h = int(sfont.size * 1.25) + pad_y * 2
    gap = int(title_font_size * 0.35)
    block_h = title_h + gap + sub_h
    top = (h - block_h) // 2

    # 글자 뒤 반투명 둥근 패널 (가독성)
    panel_w = int(max(widest, sub_w) + title_font_size * 1.6)
    panel_h = int(block_h + title_font_size * 0.9)
    px0, py0 = (w - panel_w) // 2, (h - panel_h) // 2
    ov = _rgb(info["overlay_color"])
    d.rounded_rectangle((px0, py0, px0 + panel_w, py0 + panel_h), radius=int(title_font_size * 0.5),
                        fill=(ov[0], ov[1], ov[2], 150))

    # 대제목: 줄마다 가운데 정렬, 강조 단어만 포인트색
    tcol, acol = _rgb(info["title_color"]), _rgb(info["accent_color"])
    shadow = (0, 0, 0, 90)
    y = top
    for ln in lines:
        lw = d.textlength(ln, font=tfont)
        x = (w - lw) / 2
        accent = info["accent_word"]
        idx = ln.find(accent) if accent else -1
        segs = [(ln, False)] if idx < 0 else [(ln[:idx], False), (accent, True), (ln[idx + len(accent):], False)]
        for text, is_acc in segs:
            if not text:
                continue
            d.text((x + 2, y + 3), text, font=tfont, fill=shadow)
            d.text((x, y), text, font=tfont, fill=(*(acol if is_acc else tcol), 255))
            x += d.textlength(text, font=tfont)
        y += line_h

    # 부제: 크림색 둥근 알약 안에 짙은 글자
    sx0 = (w - sub_w) // 2
    sy0 = top + title_h + gap
    d.rounded_rectangle((sx0, sy0, sx0 + sub_w, sy0 + sub_h), radius=sub_h // 2, fill=(*tcol, 245))
    d.text((sx0 + pad_x, sy0 + pad_y - int(sfont.size * 0.05)), info["sub"], font=sfont, fill=(*ov, 255))

    return Image.alpha_composite(base, layer).convert("RGB")


NO_TEXT_NOTE = (
    "\n\n[이번 요청의 추가 지시 — 위 문장과 충돌하면 이 지시가 우선합니다] "
    "이미지 안에는 어떤 글자·숫자·문장도 넣지 마세요. 제목과 부제는 나중에 별도로 얹을 것이므로, "
    "화면 정중앙에 가로로 넓은 직사각형 영역(제목 한두 줄과 부제 한 줄이 들어갈 크기)을 "
    "글자 없이 비교적 단순하고 차분한 배경으로 비워 두세요. 사진 속 간판·가격표·상표·포장에도 "
    "읽을 수 있는 글자를 넣지 마세요."
)


# ==========================================
# 6. 후처리
# ==========================================
def crop_to_ratio(img: Image.Image, width: int, height: int) -> Image.Image:
    """중앙 기준으로 목표 비율에 맞게 잘라 목표 크기로 리사이즈한다."""
    target = width / height
    cur = img.width / img.height
    if cur > target:
        new_w = int(img.height * target)
        left = (img.width - new_w) // 2
        img = img.crop((left, 0, left + new_w, img.height))
    elif cur < target:
        new_h = int(img.width / target)
        top = (img.height - new_h) // 2
        img = img.crop((0, top, img.width, top + new_h))
    return img.resize((width, height), Image.LANCZOS)


def brighten_corner(img: Image.Image, frac: float = CORNER_FRAC) -> Image.Image:
    """오른쪽 아래 frac×frac 영역을 흰색으로 자연스럽게 밝힌다 (제미나이 별 워터마크 가림 규칙)."""
    w, h = img.size
    rw, rh = int(w * (frac + 0.07)), int(h * (frac + 0.07))      # 번짐 구간 포함
    base = Image.linear_gradient("L")                              # 위(검정)→아래(흰색)
    gv = base.resize((rw, rh))
    gh = base.transpose(Image.ROTATE_90).resize((rw, rh))                 # 왼쪽(검정)→오른쪽(흰색)
    mask = ImageChops.multiply(gv, gh).point(lambda p: min(255, int(p * 3.0)))
    box = (w - rw, h - rh, w, h)
    region = img.crop(box)
    region = Image.composite(Image.new("RGB", (rw, rh), "white"), region, mask)
    out = img.copy()
    out.paste(region, box)
    return out


def finalize(img: Image.Image, width: int, height: int, whiten: bool) -> Image.Image:
    img = crop_to_ratio(img, width, height)
    return brighten_corner(img) if whiten else img


# ==========================================
# 7. 워드프레스 업로드 (선택)
# ==========================================
def wp_upload_image(path: str, alt: str, title: str = "") -> Optional[Dict]:
    if not (WP_USERNAME and WP_APP_PASSWORD):
        log.error("WP_DAYLOG_USER / WP_DAYLOG_APP_PASSWORD 가 없어 업로드할 수 없습니다.")
        return None
    filename = os.path.basename(path)
    with open(path, "rb") as f:
        data = f.read()
    headers = {**HEADERS, "Content-Disposition": f'attachment; filename="{filename}"', "Content-Type": "image/png"}
    for attempt in range(4):
        try:
            r = requests.post(f"{WP_SITE_URL}/wp-json/wp/v2/media", data=data, headers=headers,
                              auth=(WP_USERNAME, WP_APP_PASSWORD), timeout=90)
            if r.status_code in (200, 201):
                media = r.json()
                requests.post(f"{WP_SITE_URL}/wp-json/wp/v2/media/{media['id']}",
                              json={"alt_text": alt, "title": title or alt},
                              headers=HEADERS, auth=(WP_USERNAME, WP_APP_PASSWORD), timeout=30)
                return {"id": media["id"], "url": media.get("source_url", "")}
            log.warning("미디어 업로드 %s → %s (%d/4)", filename, r.status_code, attempt + 1)
        except requests.RequestException as e:
            log.warning("미디어 업로드 실패 %s: %s (%d/4)", filename, e, attempt + 1)
        time.sleep(3 * (attempt + 1))
    return None


def wp_set_featured(post_id: int, media_id: int) -> bool:
    try:
        r = requests.post(f"{WP_SITE_URL}/wp-json/wp/v2/posts/{post_id}", json={"featured_media": media_id},
                          headers=HEADERS, auth=(WP_USERNAME, WP_APP_PASSWORD), timeout=30)
        return r.status_code == 200
    except requests.RequestException as e:
        log.warning("대표 이미지 지정 실패: %s", e)
        return False


def send_telegram(msg: str) -> None:
    if not (TELEGRAM_TOKEN and TELEGRAM_CHAT_ID):
        return
    try:
        requests.post(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
                      json={"chat_id": TELEGRAM_CHAT_ID, "text": msg}, timeout=15)
    except requests.RequestException as e:
        log.warning("텔레그램 전송 실패: %s", e)


# ==========================================
# 8. 실행
# ==========================================
def build_plan(job: Dict, only: str) -> List[Dict]:
    """만들 이미지 목록. kind: hero(참고 이미지 사용) / info(프롬프트만)."""
    plan: List[Dict] = []
    if only in ("hero", "naver", "all"):
        if job["naver_1_1"]:
            plan.append({"kind": "hero", "spec": SIZE_HERO_NAVER, "prompt": job["naver_1_1"], "label": "대표(네이버 1:1)"})
    if only in ("hero", "wp", "all"):
        if job["wp_16_9"]:
            plan.append({"kind": "hero", "spec": SIZE_HERO_WP, "prompt": job["wp_16_9"], "label": "대표(워드프레스 16:9)"})
    if only in ("infographic", "all"):
        for i, p in enumerate(job["subtopics"], 1):
            fname, ratio, w, h = SIZE_INFO
            plan.append({"kind": "info", "spec": (fname.format(n=i), ratio, w, h), "prompt": p, "label": f"인포그래픽 {i}"})
    return plan


def run(args) -> int:
    job = load_job(args)
    plan = build_plan(job, args.only)
    if not plan:
        log.error("만들 이미지가 없습니다. 입력 JSON의 프롬프트를 확인하세요.")
        return 1

    out_dir = os.path.join(args.out_dir or OUT_ROOT, job["slug"])
    refs_dir = os.path.join(out_dir, "refs")
    log.info("작업: %s (%d장) → %s", job["slug"], len(plan), out_dir)
    log.info(".env 로드: %s", ", ".join(LOADED_ENV_FILES) or "없음 (환경변수만 사용)")
    log.info("키 확인: Gemini=%s, 워드프레스 계정=%s", "있음" if GEMINI_API_KEY else "없음", "있음" if (WP_USERNAME and WP_APP_PASSWORD) else "없음")

    if args.dry_run:
        for item in plan:
            name, ratio, w, h = item["spec"]
            log.info("[dry-run] %s | %s %dx%d → %s | 프롬프트 %d자 | 참고이미지 %s",
                     item["label"], ratio, w, h, name, len(item["prompt"]),
                     "사용" if item["kind"] == "hero" and not args.no_refs else "없음")
        queries = job["ref_queries"] or job["keywords"]
        log.info("[dry-run] 참고 이미지 검색어: %s", [q for q in queries if q])
        return 0

    if not GEMINI_API_KEY:
        log.error("GEMINI_API_KEY 가 설정되지 않았습니다. (.env 에 GEMINI_API_KEY=... 추가)")
        return 1
    os.makedirs(out_dir, exist_ok=True)

    refs: List[Image.Image] = []
    if not args.no_refs and any(i["kind"] == "hero" for i in plan):
        queries = job["ref_queries"] or translate_queries(job["keywords"])
        refs = [img for _, img in collect_reference_images(queries, refs_dir, want=args.refs)]

    bold_font = find_font(FONT_CANDIDATES_BOLD, args.font or "")
    regular_font = find_font(FONT_CANDIDATES_REGULAR, args.font_regular or "") or bold_font
    log.info("글꼴: %s", bold_font or "없음")
    manifest: Dict = {"slug": job["slug"], "focus_kw": job["focus_kw"], "images": []}
    failed = 0
    for item in plan:
        name, ratio, w, h = item["spec"]
        log.info("생성 중: %s (%s)", item["label"], name)
        text_info = None
        gen_prompt = item["prompt"]
        if item["kind"] == "hero" and not args.ai_text:
            text_info = parse_hero_text(item["prompt"])
            if text_info and not bold_font:
                log.error("한글 글꼴을 찾지 못해 글자 합성을 건너뜁니다. --font 로 .ttf 경로를 지정하세요. (AI가 그린 글자는 깨질 수 있음)")
                text_info = None
            if text_info:
                gen_prompt = item["prompt"] + NO_TEXT_NOTE
        raw = generate_image(gen_prompt, ratio, refs if item["kind"] == "hero" else [])
        if raw is None:
            failed += 1
            log.error("생성 실패: %s", item["label"])
            continue
        final = crop_to_ratio(raw, w, h)
        if text_info:
            final = draw_title_block(final, text_info, bold_font, regular_font)
            log.info("제목 합성: '%s' / '%s'", text_info["title"], text_info["sub"])
        if not args.no_whiten:
            final = brighten_corner(final)
        path = os.path.join(out_dir, name)
        final.save(path, "PNG", optimize=True)
        entry = {"label": item["label"], "file": name, "size": [w, h]}

        if args.upload:
            alt = (job["focus_kw"] + " " if job["focus_kw"] else "") + item["label"]
            up = wp_upload_image(path, alt=alt.strip())
            if up:
                entry.update({"media_id": up["id"], "url": up["url"]})
                if args.post_id and item["spec"] is SIZE_HERO_WP:
                    entry["featured_set"] = wp_set_featured(args.post_id, up["id"])
        manifest["images"].append(entry)

    with open(os.path.join(out_dir, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    msg = f"[daylog 이미지] {job['slug']}: {len(manifest['images'])}/{len(plan)}장 생성" + (f", 실패 {failed}" if failed else "")
    log.info(msg)
    send_telegram(msg)
    return 0 if not failed else 2


def main() -> None:
    ap = argparse.ArgumentParser(description="daylog 이미지 스튜디오: 참고 이미지 탐색 → AI 스튜디오 생성 → 후처리 → 업로드")
    ap.add_argument("--data", help="아티팩트 데이터 JSON (seo.imgNaver / imgWp / subtopicImages)")
    ap.add_argument("--spec", help="간단 명세 JSON (slug, focus_kw, ref_queries, prompts)")
    ap.add_argument("--slug", help="산출물 폴더명(슬러그). 입력 JSON의 slug를 덮어쓴다")
    ap.add_argument("--only", choices=["all", "hero", "wp", "naver", "infographic"], default="all",
                    help="hero=대표 2종, wp=워드프레스 16:9 대표만, naver=네이버 1:1 대표만, infographic=소주제 인포그래픽")
    ap.add_argument("--refs", type=int, default=3, help="대표 이미지에 넘길 참고 이미지 수 (기본 3)")
    ap.add_argument("--no-refs", action="store_true", help="참고 이미지 없이 프롬프트만으로 생성")
    ap.add_argument("--ai-text", action="store_true", help="제목·부제를 AI가 직접 그리게 함 (한글이 깨질 수 있음). 기본은 프로그램이 글자를 합성")
    ap.add_argument("--font", help="제목용 굵은 한글 글꼴 .ttf 경로 (기본: 맑은 고딕 굵게 등 자동 탐색)")
    ap.add_argument("--font-regular", help="부제용 글꼴 .ttf 경로")
    ap.add_argument("--no-whiten", action="store_true", help="오른쪽 아래 밝게 처리 생략")
    ap.add_argument("--upload", action="store_true", help="워드프레스 미디어에 업로드 (alt에 포커스 키워드)")
    ap.add_argument("--post-id", type=int, help="--upload 시 이 글의 대표 이미지(featured)로 16:9 대표를 지정")
    ap.add_argument("--env", help=".env 파일 경로 지정 (기본: 같은 폴더 → ../blog-manager/.env → ~/.env 순으로 탐색)")
    ap.add_argument("--out-dir", help="산출물 상위 폴더 (기본: ./images)")
    ap.add_argument("--dry-run", action="store_true", help="API 호출 없이 계획만 출력")
    sys.exit(run(ap.parse_args()))


if __name__ == "__main__":
    main()

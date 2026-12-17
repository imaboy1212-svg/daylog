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
SIZE_HERO_NAVER = ("hero_naver_1x1.png", "1:1", 1344, 1344)
SIZE_HERO_WP    = ("hero_wp_16x9.png", "16:9", 1920, 1080)
SIZE_INFO       = ("infographic_{n}_1500x900.png", "10:6", 1500, 900)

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
            "infographics": list(seo.get("infoSpecs", [])),
            "hero_cards": list(seo.get("heroCards", [])),
            "hero_footnote": seo.get("heroFootnote", ""),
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
            "infographics": list(raw.get("infographics", [])),
            "hero_cards": list(raw.get("hero_cards", [])),
            "hero_footnote": raw.get("hero_footnote", ""),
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


def _neon_text(img: Image.Image, xy: Tuple[float, float], text: str, font, fill, glow_rgb, size: int, stroke: int) -> Image.Image:
    """가이드 순서: ① 검정 헤일로(stroke 100% → 글자 크기 20% 블러 → 알파 80%) ② 글자(같은 색 stroke로 굵게) ③ 색 글로우."""
    from PIL import ImageDraw, ImageFilter
    base = img.convert("RGBA")
    halo = Image.new("RGBA", base.size, (0, 0, 0, 0))
    ImageDraw.Draw(halo).text(xy, text, font=font, fill=(0, 0, 0, 255), stroke_width=max(2, int(size * 0.10)), stroke_fill=(0, 0, 0, 255))
    halo = halo.filter(ImageFilter.GaussianBlur(max(2, int(size * 0.20))))
    halo.putalpha(halo.getchannel("A").point(lambda v: int(v * 0.8)))
    base = Image.alpha_composite(base, halo)
    ImageDraw.Draw(base).text(xy, text, font=font, fill=(*fill, 255), stroke_width=stroke, stroke_fill=(*fill, 255))
    glow = Image.new("RGBA", base.size, (0, 0, 0, 0))
    ImageDraw.Draw(glow).text(xy, text, font=font, fill=(*glow_rgb, 255), stroke_width=stroke, stroke_fill=(*glow_rgb, 255))
    glow = glow.filter(ImageFilter.GaussianBlur(max(6, int(size * 0.22))))
    glow.putalpha(glow.getchannel("A").point(lambda v: int(v * 0.55)))
    return Image.alpha_composite(base, glow)


def draw_title_block(img: Image.Image, info: Dict, bold_path: str, regular_path: str = "") -> Image.Image:
    """대표 이미지: 사진 위에 어두운 타원 그라데이션(블러 150px·최대 70%)을 깔고, 가운데에 제목(흰색+시안 글로우)·부제(민트)를 넣는다.
    1:1이고 info['cards']가 있으면 y=890부터 반투명 카드 2장(520×300, 간격 36, 알파 190)을 얹는다."""
    from PIL import ImageDraw, ImageFont, ImageFilter
    W, H = img.size
    k = W / 1344 if W == H else W / 1920            # 가이드 기준 크기 대비 배율
    square = (W == H)
    T = TOKENS
    base = img.convert("RGBA")

    # 글자 자리를 비우는 어두운 타원 (블러 150px, 최대 70%)
    shade = Image.new("RGBA", base.size, (0, 0, 0, 0))
    ImageDraw.Draw(shade).ellipse((W * 0.04, H * (0.14 if square else 0.16), W * 0.96, H * (0.72 if square else 0.84)), fill=(6, 10, 24, int(255 * 0.70)))
    shade = shade.filter(ImageFilter.GaussianBlur(150 * k))
    base = Image.alpha_composite(base, shade)
    d = ImageDraw.Draw(base)

    title = info["title"]
    max_w = int(W * 0.86)
    tsize = int((120 if square else 112) * k)
    while True:
        tfont = ImageFont.truetype(bold_path, tsize)
        lines = _wrap_title(d, title, tfont, max_w)[:2]
        if max(d.textlength(l, font=tfont) for l in lines) <= max_w or tsize <= 40:
            break
        tsize -= 4
    ssize = int(50 * k)
    sfont = _fit_font(d, info["sub"], bold_path, ssize, max_w, 24)
    line_h = int(tsize * 1.22)
    block_h = line_h * len(lines) + int(tsize * 0.25) + int(sfont.size * 1.3)
    top = int(H * (0.46 if square else 0.5) - block_h / 2)

    cyan, mint = _rgb(T["cyan"]), _rgb(T["mint"])
    white = (255, 255, 255)
    y = top
    accent = info.get("accent_word", "")
    for ln in lines:
        lw = d.textlength(ln, font=tfont)
        x = (W - lw) / 2
        idx = ln.find(accent) if accent else -1
        segs = [(ln, False)] if idx < 0 else [(ln[:idx], False), (accent, True), (ln[idx + len(accent):], False)]
        for text, is_acc in segs:
            if not text:
                continue
            base = _neon_text(base, (x, y), text, tfont, cyan if is_acc else white, cyan, tsize, stroke=3)
            x += d.textlength(text, font=tfont)
        y += line_h
    sw = d.textlength(info["sub"], font=sfont)
    base = _neon_text(base, ((W - sw) / 2, y + int(tsize * 0.25)), info["sub"], sfont, mint, mint, sfont.size, stroke=2)

    # 1:1 반투명 카드 2장
    cards = info.get("cards") or []
    if square and cards:
        d = ImageDraw.Draw(base)
        cw, chh, gap = int(520 * k), int(300 * k), int(36 * k)
        x0 = int((W - (cw * len(cards[:2]) + gap * (len(cards[:2]) - 1))) / 2)
        cy = int(890 * k)
        layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer)
        for i, c in enumerate(cards[:2]):
            cx = x0 + i * (cw + gap)
            acc = [cyan, mint, _rgb(T["gold"])][i % 3]
            ld.rounded_rectangle((cx, cy, cx + cw, cy + chh), radius=int(58 * k), fill=(*_rgb(T["card"]), 190), outline=(*_rgb(T["card_border"]), 150), width=2)
            ld.rounded_rectangle((cx + 4, cy + int(40 * k), cx + 4 + int(9 * k), cy + chh - int(40 * k)), radius=4, fill=(*acc, 255))
            nfont = _fit_font(ld, str(c["num"]), bold_path, int(84 * k), cw - int(110 * k), 30)
            ld.text((cx + int(48 * k), cy + int(36 * k)), str(c["num"]), font=nfont, fill=(*acc, 255), stroke_width=2, stroke_fill=(*acc, 255))
            lfont = _fit_font(ld, str(c.get("label", "")), bold_path, int(34 * k), cw - int(110 * k), 18)
            ld.text((cx + int(48 * k), cy + int(36 * k) + int(nfont.size * 1.2)), str(c.get("label", "")), font=lfont, fill=(*_rgb(T["dim"]), 255), stroke_width=1, stroke_fill=(*_rgb(T["dim"]), 255))
        base = Image.alpha_composite(base, layer)
        d = ImageDraw.Draw(base)
    foot = info.get("footnote", "")
    if square and foot:
        ffont = _fit_font(d, foot, bold_path, int(28 * k), W - int(120 * k), 16)
        d.text((int(60 * k), H - int(70 * k)), foot, font=ffont, fill=(*_rgb(T["foot"]), 255))
    return base.convert("RGB")


COMPOSITE_MARKER = "[글자 합성 정보"


NO_TEXT_NOTE = (
    "\n\n[이번 요청의 추가 지시 — 위 문장과 충돌하면 이 지시가 우선합니다] "
    "이미지 안에는 어떤 글자·숫자·문장도 넣지 마세요. 제목과 부제는 나중에 별도로 얹을 것이므로, "
    "화면 정중앙에 가로로 넓은 직사각형 영역(제목 한두 줄과 부제 한 줄이 들어갈 크기)을 "
    "글자 없이 비교적 단순하고 차분한 배경으로 비워 두세요. 사진 속 간판·가격표·상표·포장에도 "
    "읽을 수 있는 글자를 넣지 마세요."
)


# ==========================================
# 5.7 인포그래픽 코드 렌더링 (infographic_guide.md 규격: 어두운 남색 배경 + 숫자 카드 3장)
# ==========================================
TOKENS = {
    "bg_top": "#0A0E1C", "bg_bottom": "#18223C", "card": "#121A2E", "card_border": "#2E3E5C",
    "cyan": "#56D8FF", "mint": "#78F5C8", "gold": "#FFD678", "white": "#FFFFFF",
    "dim": "#B0BED6", "mute": "#8296B2", "foot": "#C8D6EC", "glow1": "#003C5A", "glow2": "#002D3C",
}
FOOTER_TEXT = "daylog.bestwellth.org"


def find_kopub(weight: str) -> str:
    """KoPubWorld 돋움 글꼴 파일을 찾는다 (fonts 폴더, 사용자 글꼴 폴더, 시스템 글꼴 폴더). weight: 'Bold' | 'Medium'"""
    import glob
    dirs = [os.path.join(_HERE, "fonts"), os.path.join(_HERE, "font"),
            os.path.expanduser(r"~\AppData\Local\Microsoft\Windows\Fonts"), r"C:\Windows\Fonts",
            os.path.expanduser("~/Library/Fonts"), "/usr/share/fonts", os.path.expanduser("~/.fonts")]
    keys = [weight.lower()] + ([ "bd" ] if weight == "Bold" else ["md"])
    for d in dirs:
        for path in glob.glob(os.path.join(d, "**", "*"), recursive=True):
            low = os.path.basename(path).lower()
            if low.endswith((".ttf", ".otf", ".ttc")) and "kopub" in low and ("dotum" in low or "돋움" in low) \
                    and any(k in low for k in keys):
                return path
    return ""


_KOPUB_WARNED = False


def load_infographic_fonts(explicit_bold: str = "", explicit_regular: str = "") -> Tuple[str, str, bool]:
    """(굵은 글꼴, 같은 글꼴, KoPubWorld 사용 여부). 가이드는 KoPubWorld 돋움 Bold 하나만 쓴다. 없으면 임시로 다른 한글 글꼴을 쓰고 경고한다."""
    bold = explicit_bold or find_kopub("Bold")
    if bold:
        return bold, bold, ("kopub" in os.path.basename(bold).lower())
    global _KOPUB_WARNED
    if not _KOPUB_WARNED:
        _KOPUB_WARNED = True
        log.warning("KoPubWorld 돋움 Bold 글꼴을 찾지 못했습니다. 가이드는 다른 글꼴로 대체하지 않도록 정하고 있으니 "
                    "daylog\\fonts 폴더에 KoPubWorld 돋움 Bold 파일을 넣어 주세요. 이번에는 임시로 다른 한글 글꼴을 씁니다.")
    alt = find_font(FONT_CANDIDATES_BOLD)
    return alt, alt, False


def _fit_font(draw, text: str, path: str, size: int, max_w: int, min_size: int = 20):
    from PIL import ImageFont
    while size > min_size:
        f = ImageFont.truetype(path, size)
        if draw.textlength(text, font=f) <= max_w:
            return f
        size -= 2
    return ImageFont.truetype(path, min_size)


def _wrap_lines(draw, text: str, font, max_w: int, max_lines: int) -> List[str]:
    """공백 기준으로 줄바꿈. max_lines를 넘으면 마지막 줄에 이어 붙인다(이후 폰트 축소로 처리)."""
    words, lines, cur = text.split(" "), [], ""
    for wd in words:
        trial = (cur + " " + wd).strip()
        if draw.textlength(trial, font=font) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = wd
    if cur:
        lines.append(cur)
    if len(lines) > max_lines:
        lines = lines[:max_lines - 1] + [" ".join(lines[max_lines - 1:])]
    return lines


def _glow_text(img: Image.Image, xy: Tuple[int, int], text: str, font, fill, glow_color, glow_px: int) -> Image.Image:
    from PIL import ImageDraw, ImageFilter
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).text(xy, text, font=font, fill=(*glow_color, 200))
    layer = layer.filter(ImageFilter.GaussianBlur(glow_px))
    base = Image.alpha_composite(img.convert("RGBA"), layer)
    ImageDraw.Draw(base).text(xy, text, font=font, fill=fill)
    return base


ACCENTS_WHITE = {"blue": "#0B62D6", "teal": "#0D9476", "ochre": "#B0701A"}


def _tx(d, xy, text, font, fill, sw=0):
    """같은 색 stroke로 굵게 (제목·숫자 2~4px, 작은 라벨 1px)."""
    d.text(xy, text, font=font, fill=fill, stroke_width=sw, stroke_fill=fill)


def render_infographic(spec: Dict, bold_path: str, med_path: str = "", size: Tuple[int, int] = (1500, 900)) -> Image.Image:
    """infographic_guide.md의 카드뉴스 규격(1500×900, 흰 배경). 글꼴은 Bold 하나만 쓴다.
    spec: {category, no, title, hero:{num,caption}, accent:'blue|teal|ochre', diagram:{type, ...}, condition}
      diagram.type: ladder(rows:[{label,value}×3]) | pair(pairs:[{label,value}×2]) | badge(pills:[text,text]) | donut(pct, center)"""
    from PIL import ImageDraw, ImageFont
    W, H = size
    M = 104
    acc = _rgb(ACCENTS_WHITE.get(spec.get("accent", "blue"), "#0B62D6"))
    ink, gray, light = (17, 20, 28), (91, 100, 114), (242, 244, 247)
    img = Image.new("RGB", (W, H), (255, 255, 255))
    d = ImageDraw.Draw(img)
    F = lambda sz: ImageFont.truetype(bold_path, int(sz))

    # 상단: y=66 검정 규칙선 5px, 카테고리 칩(24pt), 번호(56pt 연회색)
    d.rectangle((M, 66, W - M, 70), fill=(0, 0, 0))
    cf = F(24)
    cat = str(spec.get("category", ""))
    cw = int(d.textlength(cat, font=cf)) + 40
    d.rounded_rectangle((M, 92, M + cw, 92 + 46), radius=23, fill=acc)
    _tx(d, (M + 20, 92 + 7), cat, cf, (255, 255, 255), 1)
    nf = F(56)
    no = str(spec.get("no", ""))
    _tx(d, (W - M - d.textlength(no, font=nf), 84), no, nf, (213, 217, 224), 1)

    # 제목 한 줄 52pt
    title = str(spec.get("title", ""))
    tf = _fit_font(d, title, bold_path, 52, W - 2 * M, 28)
    _tx(d, (M, 168), title, tf, ink, 2)

    # 히어로 숫자: 200pt에서 시작해 폭 700px에 맞춰 축소, 액센트색, stroke 4px
    hero = spec.get("hero", {})
    hnum = str(hero.get("num", ""))
    hf = _fit_font(d, hnum, bold_path, 200, 700, 60)
    hb = d.textbbox((0, 0), hnum, font=hf)
    hy = 330
    _tx(d, (M - hb[0], hy - hb[1]), hnum, hf, acc, 4)
    cap_y = hy + (hb[3] - hb[1]) + 34
    capf = _fit_font(d, str(hero.get("caption", "")), bold_path, 30, 760, 20)
    _tx(d, (M, cap_y), str(hero.get("caption", "")), capf, gray, 1)

    # 오른쪽(x=940~) 작은 도해 하나
    dg = spec.get("diagram", {})
    x0, x1 = 940, W - M
    dw = x1 - x0
    typ = dg.get("type", "")
    if typ == "ladder":
        rows = dg.get("rows", [])[:3]
        rh, rg = 118, 18
        y = 300
        for i, r in enumerate(rows):
            filled = (i == 0)
            d.rounded_rectangle((x0, y, x1, y + rh), radius=26, fill=acc if filled else light)
            lf = _fit_font(d, str(r.get("label", "")), bold_path, 24, dw - 60, 16)
            vf = _fit_font(d, str(r.get("value", "")), bold_path, 46, dw - 60, 24)
            _tx(d, (x0 + 30, y + 14), str(r.get("label", "")), lf, (255, 255, 255) if filled else gray, 1)
            _tx(d, (x0 + 30, y + 14 + int(lf.size * 1.25)), str(r.get("value", "")), vf, (255, 255, 255) if filled else ink, 2)
            y += rh + rg
    elif typ == "pair":
        pairs = dg.get("pairs", [])[:2]
        ph, pg = 170, 26
        y = 300
        for i, r in enumerate(pairs):
            d.rounded_rectangle((x0, y, x1, y + ph), radius=28, fill=light)
            d.rounded_rectangle((x0, y + 22, x0 + 9, y + ph - 22), radius=4, fill=acc)
            lf = _fit_font(d, str(r.get("label", "")), bold_path, 26, dw - 80, 16)
            vf = _fit_font(d, str(r.get("value", "")), bold_path, 56, dw - 80, 26)
            _tx(d, (x0 + 40, y + 22), str(r.get("label", "")), lf, gray, 1)
            _tx(d, (x0 + 40, y + 22 + int(lf.size * 1.3)), str(r.get("value", "")), vf, ink, 2)
            y += ph + pg
    elif typ == "badge":
        pills = dg.get("pills", [])[:2]
        y = 330
        for i, t in enumerate(pills):
            pf = _fit_font(d, str(t), bold_path, 36, dw - 60, 20)
            if i == 0:
                d.rounded_rectangle((x0, y, x1, y + 96), radius=48, fill=acc)
                _tx(d, (x0 + 40, y + 24), str(t), pf, (255, 255, 255), 2)
            else:
                d.rounded_rectangle((x0, y, x1, y + 96), radius=48, fill=(255, 255, 255), outline=acc, width=4)
                _tx(d, (x0 + 40, y + 24), str(t), pf, acc, 2)
            y += 96 + 28
    elif typ == "donut":
        cx, cy, r, th = x0 + dw // 2, 470, 138, 48
        box = (cx - r - th // 2, cy - r - th // 2, cx + r + th // 2, cy + r + th // 2)
        d.arc(box, 0, 360, fill=light, width=th)
        pct = float(dg.get("pct", 0))
        d.arc(box, -90, -90 + 360 * pct / 100.0, fill=acc, width=th)
        cf2 = _fit_font(d, str(dg.get("center", "")), bold_path, 74, 2 * (r - th) + 10, 30)
        bb = d.textbbox((0, 0), str(dg.get("center", "")), font=cf2)
        _tx(d, (cx - (bb[0] + bb[2]) / 2, cy - (bb[1] + bb[3]) / 2), str(dg.get("center", "")), cf2, ink, 3)

    # 하단 H−62: 조건 한 줄 21pt, 오른쪽 브랜드 20pt
    cond = str(spec.get("condition", ""))
    bf = F(20)
    brand_w = d.textlength(FOOTER_TEXT, font=bf)
    if cond:
        cf3 = _fit_font(d, cond, bold_path, 21, W - 2 * M - brand_w - 40, 14)
        _tx(d, (M, H - 62), cond, cf3, gray, 1)
    _tx(d, (W - M - brand_w, H - 62), FOOTER_TEXT, bf, (150, 158, 170), 1)
    return img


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
        specs = job.get("infographics") or []
        if specs:                                    # 가이드 방식: 코드로 직접 렌더링 (AI 호출 없음)
            for i, sp in enumerate(specs, 1):
                fname, ratio, w, h = SIZE_INFO
                plan.append({"kind": "render", "spec": (fname.format(n=i), ratio, w, h), "info": sp, "prompt": "", "label": f"인포그래픽 {i}"})
        else:                                        # 예전 방식: 프롬프트를 AI에 요청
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
                     "사용" if item["kind"] == "hero" and not args.no_refs else ("코드 렌더링" if item["kind"] == "render" else "없음"))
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

    bold_font, regular_font, _kopub = load_infographic_fonts(args.font or "", args.font_regular or "")
    log.info("글꼴: %s", bold_font or "없음")
    manifest: Dict = {"slug": job["slug"], "focus_kw": job["focus_kw"], "images": []}
    failed = 0
    for item in plan:
        name, ratio, w, h = item["spec"]
        log.info("생성 중: %s (%s)", item["label"], name)
        if item["kind"] == "render":
            ib, im_, kopub = load_infographic_fonts(args.font or "", args.font_regular or "")
            if not ib:
                failed += 1
                log.error("한글 글꼴이 없어 인포그래픽을 그릴 수 없습니다: %s", item["label"])
                continue
            final = render_infographic(item["info"], ib, im_, (w, h))
            log.info("인포그래픽 렌더링: '%s' (글꼴 %s)", item["info"].get("title", ""), "KoPubWorld" if kopub else "대체 글꼴")
            path = os.path.join(out_dir, name)
            final.save(path, "PNG", optimize=True)
            entry = {"label": item["label"], "file": name, "size": [w, h], "rendered": True}
            if args.upload:
                alt = item["info"].get("alt") or ((job["focus_kw"] + " ") if job["focus_kw"] else "") + item["label"]
                up = wp_upload_image(path, alt=alt.strip())
                if up:
                    entry.update({"media_id": up["id"], "url": up["url"]})
            manifest["images"].append(entry)
            continue
        text_info = None
        gen_prompt = item["prompt"]
        if item["kind"] == "hero" and not args.ai_text:
            text_info = parse_hero_text(item["prompt"])
            if text_info and not bold_font:
                log.error("한글 글꼴을 찾지 못해 글자 합성을 건너뜁니다. --font 로 .ttf 경로를 지정하세요. (AI가 그린 글자는 깨질 수 있음)")
                text_info = None
            if text_info:
                gen_prompt = item["prompt"].split(COMPOSITE_MARKER)[0].strip() + NO_TEXT_NOTE
                if "naver" in item["spec"][0] and job.get("hero_cards"):
                    text_info["cards"] = job["hero_cards"]
                    text_info["footnote"] = job.get("hero_footnote", "")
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

"""dedup معنایی: شباهت کسینوستی عنوان‌های فارسی در فضای embedding.

چرا: لایه‌ی امضای توکنی (cluster.py) همپوشانی *سطحی* را می‌سنجد. دو تیتر
که یک ماجرا را با زاویه‌های متفاوت روایت می‌کنند فقط ۲۰–۳۰٪ توکن مشترک
دارند و از dedup فرار می‌کنند — نمونه‌ی واقعی: سه پست GPT-6.3 Astra
(پیام‌های 1923/1925/1942، دسامبر 2026) که همه‌ی لایه‌ها را رد کردند.
«همان ماجرا؟» یک قضاوت معنایی است، پس با embedding سنجیده می‌شود.

کالیبراسیون (2026-12-13، gemini-embedding-001 @ 256d، ۳۳۴ عنوان واقعی
state.json، ۵۵٬۶۱۱ جفت):
- جفت‌های همان‌داستان: 0.896–0.954 (سه‌گانه‌ی GPT-6.3، معمای Majestic
  Million، هشدار ECC/NSA، پرونده‌ی Meta)
- داستان‌های متفاوت با شرکت مشترک (لانچ GPT-6.3 در برابر کاهش رشد درآمد
  OpenAI): 0.605–0.706
- باند 0.82–0.88 آمیخته است: تکراری واقعی تا 0.848 و مثبت کاذب تا 0.866
  («مهاجرت به Codeberg» در برابر «اختلال Codeberg») → یک آستانه‌ی واحد
  جواب نمی‌دهد؛ باند به tiebreaker زبانی می‌رود (translate.same_story).
- ≥ 0.88 در کل تاریخچه ۱۲ جفت دارد، همه تکراری واقعی و صفر مثبت کاذب.

آستانه‌ها متعلق به مدل‌اند: با تغییر مدلِ embedding، ایندکس بی‌اعتبار است
(فیلد model در فایل) و پنجره‌ی WINDOW_H ساعته بازسازی می‌شود. بازی
کالیبراسیون قابل تکرار است: عنوان‌های state.posts را embed کن، همان
لنگرها را بخوان.

Fail-open: هر خطای embedding یا tiebreaker یعنی «پست برو» — این لایه هرگز
پست را بلوکه نمی‌کند، فقط تکراری‌ها را می‌گیرد (همان فلسفه‌ی _pretranslate).
"""

import base64
import json
import logging
import math
import struct
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from . import translate

log = logging.getLogger(__name__)

EMBED_MODEL = "gemini-embedding-001"
EMBED_DIM = 256
EMBED_ENDPOINT = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:batchEmbedContents"
)

# کالیبره‌شده 2026-12-13 — بالا: حذف خودکار. پایین‌تر از این: عبور.
# میانی: tiebreaker زبانی روی همان جفت‌های مشخص.
HARD = 0.88
SOFT = 0.82

# پنجره‌ی مقایسه — عمداً بلندتر از dedup لکسیکال (۷۲ ساعت، state.recent_stories):
# تصمیم کاربر 2026-12-15 — وقتی تنوع اخبار زیاد است، پیگیریِ همان ماجرا در ظرف
# یک هفته «خبر جدید» نیست. لنگر: جفت GitHub Sponsors (پیام‌های 1900/1967)،
# ۹۵ ساعت فاصله، کسینوس 0.879 — پست دوم صریحاً به رویداد پست اول ارجاع می‌داد
# و باز هم پست شد چون خارج از پنجره‌ی ۷۲ ساعته بود.
# به‌روزرسانی 2026-12-16 — پنجره ۷→۱۴ روز. لنگر: جفت Kodak میکروفیلم (پیام‌های
# 1879/2003)، ۱۷۵ ساعت فاصله، کسینوس 0.951 — پست دوم (404 Media) هفت روز بعد
# از پوشش HN همان رویداد را پست کرد و از پنجره‌ی ۱۶۸ ساعته با ۷ ساعت فرار کرد.
# کالیبراسیون کامل (۳۹۳ عنوان، replay 2026-12-16): هر ۱۷ جفت ≥0.88 تکراری
# واقعی و صفر مثبت کاذب — آستانه‌ها ثابت، فقط پنجره بلندتر شد.
# ~۱۶ پست در روز × ۱۴ روز ≈ ۲۲۴ entry — زیر سقف MAX_ENTRIES.
WINDOW_H = 336
MAX_ENTRIES = 300

# سقف تلاش برای 429 — آی‌پی مشترک پروکسی گاهی سهمیه‌ی دقیقه‌ای را پر می‌کند؛
# در Actions (آی‌پی آمریکا) عملاً هرگز. بعد از دو بار، fail-open.
EMBED_ATTEMPTS = 2
EMBED_RETRY_WAIT = 15


def _now() -> datetime:
    return datetime.now(timezone.utc)


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if not na or not nb:
        return 0.0
    return dot / (na * nb)


def _normalize(v: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def _pack(vec: list[float]) -> str:
    """float16 → base64: ~700 بایت به‌جای ~2.5KB برای هر داستان (git سبک).

    struct با فرمت «e» (نیمدقیق IEEE 754) — ماژول array این typecode را ندارد.
    دقت float16 (~3 رقم اعشار) برای کسینوس با حاشیه‌ی آستانه‌ی 0.014 کافی است.
    """
    return base64.b64encode(struct.pack(f"<{len(vec)}e", *vec)).decode("ascii")


def _unpack(raw: str) -> list[float]:
    data = base64.b64decode(raw)
    return list(struct.unpack(f"<{len(data) // 2}e", data))


def embed(texts: list[str], api_key: str, client: httpx.Client) -> list[list[float]] | None:
    """بردارهای متون با یک call batch. None یعنی fail-open (بدون قضاوت معنایی)."""
    if not texts:
        return None
    payload = {
        "requests": [
            {
                "model": f"models/{EMBED_MODEL}",
                "content": {"parts": [{"text": t}]},
                "outputDimensionality": EMBED_DIM,
            }
            for t in texts
        ]
    }
    c = translate._GEMINI_CLIENT or client
    for attempt in range(1, EMBED_ATTEMPTS + 1):
        try:
            resp = c.post(
                EMBED_ENDPOINT.format(model=EMBED_MODEL),
                headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                json=payload,
                timeout=60,
            )
        except httpx.HTTPError as exc:
            log.warning("embedding خطای شبکه (%s): %s", type(exc).__name__, str(exc)[:120])
            return None
        if resp.status_code == 429:
            if attempt < EMBED_ATTEMPTS:
                log.info("embedding 429 — %d ثانیه صبر", EMBED_RETRY_WAIT)
                time.sleep(EMBED_RETRY_WAIT)
                continue
            log.warning("embedding سهمیه‌ی دقیقه‌ای پر است — رد می‌شویم (fail-open)")
            return None
        if resp.status_code != 200:
            log.warning("embedding HTTP %s: %s", resp.status_code, resp.text[:120])
            return None
        try:
            values = [e["values"] for e in resp.json().get("embeddings", [])]
        except (ValueError, KeyError, TypeError) as exc:
            log.warning("embedding پاسخ بد: %s", str(exc)[:120])
            return None
        if len(values) != len(texts):
            log.warning("embedding %d از %d بردار داد — fail-open", len(values), len(texts))
            return None
        return [_normalize(v) for v in values]
    return None


def embed_one(text: str, api_key: str, client: httpx.Client) -> list[float] | None:
    got = embed([text], api_key, client)
    return got[0] if got else None


class SemanticIndex:
    """بردار عنوان پست‌های اخیر — sidecar کنار state.json (embeddings.json).

    جدا از state.json چون: فیلدهای dedup آن دست‌نخورده بمانند، حجمش با
    float16 کوچک است، و worker هرگز این فایل را نمی‌نویسد (مثل feedback.json
    تضاد commit پیش نمی‌آید). مرجع همیشه git است؛ این فایل هم commit می‌شود.
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        # pid -> {"title": str, "at": datetime, "vec": list[float]}
        self.entries: dict[str, dict] = {}

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            log.warning("embeddings.json خوانده نشد (%s) — از صفر", str(exc)[:120])
            return
        if raw.get("model") != EMBED_MODEL or raw.get("dim") != EMBED_DIM:
            log.warning(
                "مدل embedding عوض شده (%s@%s → %s@%d) — ایندکس بی‌اعتبار، "
                "پنجره‌ی %dh ساعته بازسازی می‌شود",
                raw.get("model"), raw.get("dim"), EMBED_MODEL, EMBED_DIM, WINDOW_H,
            )
            return
        now = _now()
        for pid, e in (raw.get("entries") or {}).items():
            try:
                at = datetime.fromisoformat(e["at"])
                vec = _unpack(e["vec"])
            except (ValueError, KeyError, TypeError) as exc:
                log.warning("ردیف embeddings.json خراب (pid %s): %s", pid, str(exc)[:80])
                continue
            if now - at > timedelta(hours=WINDOW_H):
                continue
            if len(vec) != EMBED_DIM:
                continue
            self.entries[str(pid)] = {"title": e.get("title", ""), "at": at, "vec": vec}
        log.info("ایندکس معنایی: %d داستان در پنجره‌ی %dh", len(self.entries), WINDOW_H)

    def save(self) -> None:
        now = _now()
        live = {
            pid: e for pid, e in self.entries.items()
            if now - e["at"] <= timedelta(hours=WINDOW_H)
        }
        if len(live) > MAX_ENTRIES:
            ordered = sorted(live.items(), key=lambda kv: kv[1]["at"], reverse=True)
            live = dict(ordered[:MAX_ENTRIES])
        self.entries = live
        payload = {
            "model": EMBED_MODEL,
            "dim": EMBED_DIM,
            "entries": {
                pid: {
                    "title": e["title"],
                    "at": e["at"].isoformat(),
                    "vec": _pack(e["vec"]),
                }
                for pid, e in live.items()
            },
        }
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def add(self, pid: str, title: str, vec: list[float]) -> None:
        self.entries[str(pid)] = {"title": title[:200], "at": _now(), "vec": vec}

    def best(self, vec: list[float], k: int = 2) -> list[tuple[float, str, str]]:
        """(شباهت، pid، عنوان) برای بهترین‌های داخل پنجره — نزولی."""
        now = _now()
        scored = [
            (cosine(vec, e["vec"]), pid, e["title"])
            for pid, e in self.entries.items()
            if now - e["at"] <= timedelta(hours=WINDOW_H)
        ]
        scored.sort(key=lambda t: -t[0])
        return scored[:k]


def is_duplicate(
    vec: list[float],
    title: str,
    index: SemanticIndex,
    api_key: str,
    models: list[str],
    client: httpx.Client,
) -> bool:
    """True یعنی همان ماجرای یک پست داخل پنجره است. هر خطا → False (fail-open)."""
    try:
        top = index.best(vec, k=2)
        if not top:
            return False
        score, pid, other = top[0]
        if score >= HARD:
            log.info(
                "dedup معنایی: %.3f ≥ %.2f با پست %s («%s»)",
                score, HARD, pid, other[:60],
            )
            return True
        if score >= SOFT:
            # باند آمیخته (کالیبراسیون 2026-12-13): واقعی و کاذب هر دو در
            # 0.82–0.88 دیده می‌شوند → روی همان جفت‌های مشخص قضاوت زبانی.
            for s2, pid2, other2 in top:
                if s2 < SOFT:
                    break
                if translate.same_story(title, other2, api_key, models, client):
                    log.info(
                        "dedup معنایی (tiebreak زبانی %.3f): همان ماجرای پست %s",
                        s2, pid2,
                    )
                    return True
            log.info(
                "dedup معنایی: باند %.3f ولی tiebreak گفت مختلفة — پست می‌رود",
                score,
            )
        return False
    except Exception as exc:  # هر چیز غیرمنتظره = fail-open
        log.warning("dedup معنایی خطا داد — پست می‌رود: %s", str(exc)[:150])
        return False
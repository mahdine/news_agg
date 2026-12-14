"""ترجمه و خلاصه‌سازی فارسی با Gemini free tier."""

import logging
import os
import time

import httpx

log = logging.getLogger(__name__)

# 503 یعنی مدل شلوغ است و چند ثانیه بعد جواب می‌دهد. 429 فرق دارد: سهمیه‌ی
# روزانه‌ی آن مدل تمام شده و صبرکردن فایده ندارد.
BUSY = {500, 503}
EXHAUSTED = 429
ATTEMPTS = 3

ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

# Google از آدرس‌های ایران 403 می‌دهد (geo-block). اگر GEMINI_HTTP_PROXY
# ست باشد، فقط دروازه‌های Gemini از آن پراکسی می‌روند — بقیه‌ی ترافیک
# (تلگرام، فچ مقاله، git) مستقیم می‌ماند. در GitHub Actions (آی‌پی آمریکایی)
# این متغیر خالی است و رفتار عوض نمی‌شود.
_PROXY = os.environ.get("GEMINI_HTTP_PROXY", "").strip()
_GEMINI_CLIENT: httpx.Client | None = (
    httpx.Client(proxy=_PROXY, timeout=90, follow_redirects=True) if _PROXY else None
)

PROMPT = """\
متن زیر یک خبر یا مقاله‌ی تکنولوژی است. زبانش هرچه باشد — انگلیسی، روسی یا
هر زبان دیگر — خروجی تو فارسی است.

خروجی دقیقاً این ساختار را دارد:

خط اول: یکی از این پنج دسته، و بعد از آن صفر تا دو برچسب از فهرست دوم،
همه با فاصله. فقط همین کلمات، دقیقاً با همین املا. چیزی از خودت نساز.

دسته (حتماً یکی):
AI · SECURITY · PROGRAMMING · NETWORK · TECH

برچسب (اختیاری، حداکثر دو تا، فقط اگر واقعاً موضوع متن است):
LINUX WINDOWS ANDROID APPLE GOOGLE MICROSOFT OPENSOURCE PYTHON JAVASCRIPT
RUST MALWARE RANSOMWARE BREACH VULNERABILITY PHISHING CRYPTO CLOUD DATABASE
MOBILE HARDWARE CHIP STARTUP PRIVACY LLM CHATBOT BROWSER GAMEDEV DEVOPS
CENSORSHIP SHUTDOWN IRAN VPN SURVEILLANCE

نمونه‌ی خط اول:  SECURITY RANSOMWARE WINDOWS

خط دوم: یک تیتر فارسی کوتاه، حداکثر دوازده کلمه، بدون نقطه‌ی پایانی.

بعد یک خط خالی، و بعد **یک پاراگراف**: حدود ۶۰ تا ۸۰ کلمه فارسی. بیشتر ننویس.

آن یک پاراگراف باید *توضیح* بدهد، نه اینکه تیتر را بازنویسی کند: چه اتفاقی
افتاده، و مهم‌ترین جزئیات مشخص مثل نام محصول، عدد، شماره‌ی CVE یا روش حمله.
جای همه‌ی جزئیات نیست؛ آن‌قدر بگو که خواننده بفهمد ماجرا چیست و تصمیم بگیرد
مقاله را باز کند یا نه.

قواعد:
- فارسی محاوره‌ای ننویس، ولی خشک و ماشینی هم نباشد.
- اصطلاحات فنی و نام محصولات و شرکت‌ها را به لاتین نگه دار.
- هیچ مقدمه‌ای مثل «در این خبر آمده است» ننویس. مستقیم برو سر اصل مطلب.
- فقط از چیزی که در متن هست بنویس. هیچ عدد، نام یا ادعایی از خودت اضافه نکن.
- اگر متن آن‌قدر محتوا نداشت، کوتاه‌تر بنویس. کش دادن ممنوع.

این کانال این موضوعات را دارد:
تکنولوژی · برنامه‌نویسی · هوش مصنوعی · هک و امنیت سایبری · شبکه و اینترنت
سانسور و فیلترینگ اینترنت · قطعی اینترنت · حقوق دیجیتال و حریم خصوصی

سیاستِ اینترنت جزو موضوعات ماست، نه سیاست عمومی. خبر فیلترینگ، قطعی اینترنت،
مسدودسازی سرویس، قانون‌گذاری روی داده و حریم خصوصی، و گزارش سازمان‌های حقوق
دیجیتال را نگه دار — مخصوصاً وقتی به ایران مربوط است.

اگر موضوع *اصلی* متن یکی از این پنج نیست، فقط بنویس SKIP و هیچ چیز دیگر.
«موضوع اصلی» یعنی خبر درباره‌ی خودِ آن است، نه اینکه گذری به یک دستگاه یا
نرم‌افزار اشاره کرده باشد.

اینها SKIP می‌شوند حتی اگر جالب باشند:
- حادثه‌ی صنعتی، نیروگاه، انرژی، خودرو، هوافضا، بدون جنبه‌ی نرم‌افزاری یا امنیتی
- پزشکی، زیست‌شناسی، اقلیم، فضا، فیزیک، ریاضیات محض
- سیاست عمومی، اقتصاد کلان، جنگ، جرم و جنایت عادی (ولی سیاستِ اینترنت نه)
- سرگرمی، فیلم، موسیقی، ورزش، بازی بدون بحث فنی
- تاریخ، فلسفه، هنر، یادداشت شخصی
- تبلیغ، کد تخفیف، معرفی محصول برای فروش، درخواست دنبال‌کردن

متن:
---
{text}
---"""


class TranslationError(RuntimeError):
    pass


def summarize(text: str, api_key: str, models: list[str], client: httpx.Client) -> tuple[str, str, str, list[str]] | None:
    """(تیتر، متن، هشتگ، موضوعات) برمی‌گرداند، یا None اگر مدل تشخیص داد ارزش پست‌کردن ندارد.

    موضوعات کلیدهای خام انگلیسی خط اول مدل‌اند (دسته + برچسب‌ها)؛ هشتگ‌های
    فارسی از همان‌ها ساخته می‌شوند ولی برای جمع‌بندی بازخورد خودِ کلیدها لازم
    است چون واژگان بسته و پایدارند.

    سهمیه‌ی رایگان Gemini «به ازای هر مدل در روز» است، نه کل حساب. پس وقتی یک
    مدل سهمیه‌اش تمام می‌شود سراغ مدل بعدی می‌رویم و بودجه‌ی روزانه چند برابر
    می‌شود بدون اینکه هزینه‌ای اضافه شود.
    """
    payload = {
        # حالا متن کامل مقاله می‌آید نه فقط تیتر، پس سقف ورودی بالاتر است.
        "contents": [{"parts": [{"text": PROMPT.format(text=text[:8000])}]}],
        "generationConfig": {"temperature": 0.3, "maxOutputTokens": 8192},
    }

    errors = []
    for model in models:
        resp = _ask(model, payload, api_key, client)
        if resp is None:
            errors.append(f"{model}: شلوغ")
            continue
        if resp.status_code == EXHAUSTED:
            log.info("سهمیه‌ی %s تمام شد، مدل بعدی", model)
            errors.append(f"{model}: سهمیه تمام")
            continue
        if resp.status_code != 200:
            errors.append(f"{model}: {resp.status_code} {resp.text[:120]}")
            continue
        return _extract(resp, model)

    raise TranslationError(" | ".join(errors) or "هیچ مدلی امتحان نشد")


def _ask(model, payload, api_key, client) -> httpx.Response | None:
    """None یعنی مدل بعد از چند تلاش هنوز شلوغ بود."""
    c = _GEMINI_CLIENT or client
    for attempt in range(1, ATTEMPTS + 1):
        try:
            resp = c.post(
                ENDPOINT.format(model=model),
                params={"key": api_key},
                json=payload,
                timeout=90,
            )
        except httpx.HTTPError as exc:
            # تاخیر شبکه یا قطع شدن: مثل 503 رفتار می‌کند — کمی صبر و دوباره.
            # اگر اینجا catch نشود کل اجرا crash می‌کند و state ذخیره نمی‌شود.
            if attempt < ATTEMPTS:
                backoff = 2**attempt
                log.info(
                    "%s خطای شبکه‌ای (%s) — %d ثانیه صبر",
                    model, type(exc).__name__, backoff,
                )
                time.sleep(backoff)
                continue
            log.warning("%s خطای شبکه‌ای ماند: %s", model, exc)
            return None
        if resp.status_code not in BUSY:
            return resp
        if attempt < ATTEMPTS:
            backoff = 2**attempt
            log.info("%s شلوغ است — %d ثانیه صبر", model, backoff)
            time.sleep(backoff)
    return None


def _extract(resp: httpx.Response, model: str) -> tuple[str, str, str, list[str]] | None:
    candidates = resp.json().get("candidates") or []
    if not candidates:
        raise TranslationError(f"پاسخ Gemini خالی بود: {resp.text[:300]}")

    parts = candidates[0].get("content", {}).get("parts") or []
    out = "".join(p.get("text", "") for p in parts).strip()

    if not out or out.upper().startswith("SKIP"):
        return None

    log.info("خلاصه با %s", model)
    return _split(out)


# دسته‌ها ثابت‌اند تا هشتگ‌ها یکدست بمانند. جستجوی داخل تلگرام روی رشته‌ی دقیق
# کار می‌کند، پس هشتگی که هر بار کمی فرق کند بی‌فایده است.
TAGS = {
    "AI": "#هوش_مصنوعی",
    "SECURITY": "#امنیت",
    "PROGRAMMING": "#برنامه_نویسی",
    "NETWORK": "#شبکه",
    "TECH": "#تکنولوژی",
}

# برچسب‌های مشخص. کسی «#تکنولوژی» را جستجو نمی‌کند ولی «#باج_افزار» را می‌کند.
# واژگان بسته است تا املا هر بار یکی باشد؛ هشتگی که کمی فرق کند حجم جمع نمی‌کند.
EXTRA = {
    "LINUX": "#لینوکس",
    "WINDOWS": "#ویندوز",
    "ANDROID": "#اندروید",
    "APPLE": "#اپل",
    "GOOGLE": "#گوگل",
    "MICROSOFT": "#مایکروسافت",
    "OPENSOURCE": "#متن_باز",
    "PYTHON": "#پایتون",
    "JAVASCRIPT": "#جاوااسکریپت",
    "RUST": "#Rust",
    "MALWARE": "#بدافزار",
    "RANSOMWARE": "#باج_افزار",
    "BREACH": "#نشت_اطلاعات",
    "VULNERABILITY": "#آسیب_پذیری",
    "PHISHING": "#فیشینگ",
    "CRYPTO": "#رمزارز",
    "CLOUD": "#کلاد",
    "DATABASE": "#دیتابیس",
    "MOBILE": "#موبایل",
    "HARDWARE": "#سخت_افزار",
    "CHIP": "#تراشه",
    "STARTUP": "#استارتاپ",
    "PRIVACY": "#حریم_خصوصی",
    "LLM": "#مدل_زبانی",
    "CHATBOT": "#چت_بات",
    "BROWSER": "#مرورگر",
    "GAMEDEV": "#بازی_سازی",
    "DEVOPS": "#DevOps",
    "CENSORSHIP": "#فیلترینگ",
    "SHUTDOWN": "#قطعی_اینترنت",
    "IRAN": "#اینترنت_ایران",
    "VPN": "#VPN",
    "SURVEILLANCE": "#نظارت",
}

# بیشتر از این، پست اسپم به نظر می‌رسد و forward نمی‌شود.
MAX_TAGS = 3


def _split(out: str) -> tuple[str, str, str, list[str]]:
    """خروجی مدل را به تیتر، متن، هشتگ و موضوعات می‌شکند.

    اگر مدل قالب را رعایت نکرد، بدترین حالت این است که تیتر خالی بماند و
    همه‌چیز متن شود؛ پست باز هم درست می‌رود.
    """
    lines = [line.strip() for line in out.splitlines()]
    tag = TAGS["TECH"]
    topics: list[str] = []

    words = lines[0].replace("·", " ").replace(",", " ").split() if lines else []
    keys = [w.strip("#*").upper() for w in words]
    if keys and keys[0] in TAGS:
        # کلیدهای خام را نگه می‌داریم: واژگان بسته است و برای جمع‌بندی
        # بازخورد به همین شکل پایدار لازم است.
        topics = [keys[0]] + [k for k in keys[1:] if k in EXTRA]
        picked = [TAGS[keys[0]]]
        for key in keys[1:]:
            if key in EXTRA and EXTRA[key] not in picked:
                picked.append(EXTRA[key])
        tag = "  ".join(picked[:MAX_TAGS])
        lines = lines[1:]

    while lines and not lines[0]:
        lines = lines[1:]
    if not lines:
        return "", out.strip(), tag, topics

    title = lines[0].lstrip("#*• ").rstrip(".")
    body = "\n".join(lines[1:]).strip()
    if not body:
        return "", title, tag, topics
    return title, body, tag, topics


# ── ترجمه‌ی کامل (درخواست کاربر) ────────────────────────────────────

FULL_PROMPT = """\
متن زیر یک خبر یا مقاله‌ی تکنولوژی است به زبان اصلی. خروجی تو ترجمه‌ی
فارسیِ کاملِ تمامِ متن است — نه خلاصه.

قالب خروجی (دقیق):
- خط اول: عنوانِ فارسیِ مقاله (ترجمه‌ی تیتر اصلی)
- یک خط خالی
- بعدش: ترجمه‌ی کامل

قواعد:
- پاراگراف به پاراگراف ترجمه کن و شکست‌های پاراگراف متن اصلی را حفظ کن.
- اگر در ورودی تکه‌های منوی ناوبری یا برچسب‌های رابط کاربری یک‌کلمه‌ای
  (مثل «اخبار»، «خدمات»، «خانه») یا تکرار تیتر در انتها دیده می‌شود،
  حذفشان کن و ترجمه نکن.
- اصطلاحات فنی، نام محصولات، شرکت‌ها و کد را به لاتین نگه دار.
- چیزی اضافه یا کم نکن: نه مقدمه، نه جمع‌بندی، نه «در این خبر آمده است».
- اعداد، درصد، تاریخ و نام‌ها را دقیق نگه دار.
- فارسی روان و رسمی، نه ماشینی و خشک.

متن:
---
{text}
---"""


def split_full_text(raw: str) -> tuple[str, str]:
    """خروجی translate_full → (عنوان فارسی، بدنه).

    قرارداد خط اول = عنوان. اگر مدل عنوان ندهد (خط اول بلند است یا
    خط خالی بعدش نیست) عنوان خالی برمی‌گردد و worker تیتر قبلی را
    نگه می‌دارد.
    """
    lines = [l.strip() for l in raw.splitlines()]
    non_empty = [i for i, l in enumerate(lines) if l]
    if not non_empty:
        return "", raw.strip()
    first = non_empty[0]
    title = lines[first]
    if len(title) > 120 or first + 1 >= len(lines) or lines[first + 1] != "":
        # خط اول شبیه بدنه است (بلند است یا خط خالی بعدش نیست) — عنوان معتبر نیست.
        return "", raw.strip()
    body = "\n".join(lines[first + 1:]).strip("\n")
    return title, body


def translate_full(text: str, api_key: str, models: list[str], client: httpx.Client) -> str | None:
    """ترجمه‌ی کامل متن، با همان زنجیره‌ی fallback مدل‌های summarize.

    TranslationError اگر هیچ مدلی جواب نداد (شلوغ ماند / سهمیه تمام).
    """
    payload = {
        "contents": [{"parts": [{"text": FULL_PROMPT.format(text=text[:8000])}]}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 8192},
    }

    errors = []
    for model in models:
        resp = _ask(model, payload, api_key, client)
        if resp is None:
            errors.append(f"{model}: شلوغ")
            continue
        if resp.status_code == EXHAUSTED:
            log.info("سهمیه‌ی %s تمام شد، مدل بعدی", model)
            errors.append(f"{model}: سهمیه تمام")
            continue
        if resp.status_code != 200:
            errors.append(f"{model}: {resp.status_code} {resp.text[:120]}")
            continue
        candidates = resp.json().get("candidates") or []
        if not candidates:
            errors.append(f"{model}: پاسخ خالی")
            continue
        out = "".join(
            p.get("text", "") for p in candidates[0].get("content", {}).get("parts") or []
        ).strip()
        if not out:
            errors.append(f"{model}: خروجی خالی")
            continue
        log.info("ترجمه‌ی کامل با %s", model)
        return out

    raise TranslationError(" | ".join(errors) or "هیچ مدلی امتحان نشد")


# ── tiebreaker باند میانی dedup معنایی (semantic.is_duplicate) ──────────
# کالیبراسیون 2026-12-13 نشان داد باند 0.82–0.88 شباهت‌سنج *آمیخته* است:
# تکراری واقعی (دوبین نشت داده، 0.864) و مثبت کاذب («مهاجرت به Codeberg» در
# برابر «اختلال Codeberg»، 0.866) هر دو در آن‌اند. یک آستانه جدا نمی‌کند،
# ولی قضاوت زبانی روی همان جفت مشخص می‌کند.

SAME_PROMPT = """\
آیا این دو تیتر فارسی درباره‌ی یک خبر/رویدادِ واحد هستند؟

«یک خبر» یعنی رویداد اصلی‌شان یکی است، نه فقط موضوع مشترک. اینها «نه» هستند:
دو داستان متفاوت درباره‌ی یک شرکت؛ یک رویداد و واکنش جداگانه به آن؛ دو جنبه‌ی
مختلف از دو رویداد مرتبط.

تیتر A: {a}
تیتر B: {b}

فقط یک کلمه بنویس: بله یا نه."""


def same_story(a: str, b: str, api_key: str, models: list[str], client: httpx.Client) -> bool:
    """tiebreaker بله/خیر برای دو تیتر. Fail-open: هر خطا → False (پست می‌رود).

    برخلاف summarize، TranslationError بالا نمی‌دهد: این قضاوت یک لایه‌ی
    کمکی است و شکستش نباید پست را بلوکه کند.
    """
    payload = {
        "contents": [{"parts": [{"text": SAME_PROMPT.format(a=a[:200], b=b[:200])}]}],
        "generationConfig": {"temperature": 0.0, "maxOutputTokens": 8},
    }
    errors = []
    for model in models:
        resp = _ask(model, payload, api_key, client)
        if resp is None:
            errors.append(f"{model}: شلوغ")
            continue
        if resp.status_code == EXHAUSTED:
            errors.append(f"{model}: سهمیه تمام")
            continue
        if resp.status_code != 200:
            errors.append(f"{model}: {resp.status_code}")
            continue
        candidates = resp.json().get("candidates") or []
        parts = (candidates[0].get("content", {}).get("parts") if candidates else None) or []
        out = "".join(p.get("text", "") for p in parts).strip()
        verdict = out.lower().startswith(("بله", "yes"))
        log.info("tiebreak same_story (%s): «%s» → %s", model, out[:20], "همان" if verdict else "مختلف")
        return verdict
    log.warning("tiebreak same_story جواب نداد — پست می‌رود: %s", " | ".join(errors))
    return False

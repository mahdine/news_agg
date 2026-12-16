"""کشف منبع: رادار دامنه‌های نو + کاوش فید RSS.

تب «کشف منبع» صفحه‌ی scorecard داده‌اش را از اینجا می‌گیرد:

۱. ۱۰۰۰ خبر برتر HN (Algolia) در پنجره‌ی WINDOW_DAYS روز اخیر با امتیاز
   بالای MIN_POINTS گرفته می‌شود — رادارِ «چه چیزی در دنیای تک مهم است».
۲. دامنه‌ی هر خبر نرمال می‌شود؛ آن‌هایی که قبلاً در config فعال‌اند
   (url/handle — با تطبیق registrable تا feeds.arstechnica.com هم خبرهای
   arstechnica.com را پوشش‌داده‌شده حساب کند) یا پلتفرم‌اند حذف می‌شوند.
   برای میزبان‌های اشتراکی (substack و …) تطبیق فقط host کامل است، وگرنه
   هر بلاگی روی همان سرویس «پوشش‌داده‌شده» حساب می‌شد.
۳. TOP_N دامنه‌ی برتر (بیشترین تکرار) موازی کاوش می‌شوند: اول
   <link rel="alternate"> صفحه‌ی اصلی (اعلام خودِ سایت)، بعد مسیرهای
   متداول فید. هر نتیجه با feedparser اعتبارسنجی می‌شود (فید واقعی، نه
   HTML با ظاهر XML).

Fail-open: هر خطای شبکه = فهرست خالی + پیام در تب، و بقیه‌ی scorecard
سالم می‌ماند. این ماژول هیچ‌جا نمی‌نویسد؛ افزودن واقعی از طریق جریان
edits/YAML همان صفحه انجام می‌شود.
"""

from __future__ import annotations

import html as _html
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

import feedparser
import httpx

from .sources import UA

log = logging.getLogger(__name__)

HN_SEARCH = "https://hn.algolia.com/api/v1/search"
# برای گرفتن صفحه‌ی اصلی (HTML) از Accept مرورگرگونه استفاده کن —
# هدرِ RSS-محورِ sources.UA برای بعضی WAFها «ربات‌گونه» است.
BROWSER_HEADERS = {
    **UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}
WINDOW_DAYS = 90
MIN_POINTS = 100
MAX_HITS = 1000
TOP_N = 12

PROBE_WORKERS = 8
PROBE_TIMEOUT_S = 6.0
PROBE_DEADLINE_S = 30.0
# مسیرهای متداول فید، به ترتیب احتمال — حلقه با اولین مورد موفق
# برمی‌گردد، پس ترتیب مهم است (سایت‌های پرفید زود و ارزان پیدا می‌شوند).
FEED_PATHS = (
    "/feed", "/rss", "/rss.xml", "/feed.xml", "/atom.xml", "/index.rss",
    "/blog/feed", "/blog/rss.xml", "/news/rss.xml", "/?format=rss",
)
SUGGESTED_AUTHORITY = 0.6

# پلتفرم‌ها و جمع‌کننده‌هایی که خودشان «منبع خبری» نیستند (فقط apex
# حذف می‌شود؛ زیردامنه‌هایشان مثل someblog.substack.com کاندید می‌مانند).
PLATFORMS = {
    "news.ycombinator.com", "github.com", "gitlab.com", "youtube.com",
    "x.com", "twitter.com", "nitter.net", "wikipedia.org", "en.wikipedia.org",
    "amazon.com", "medium.com", "substack.com", "linkedin.com",
    "facebook.com", "instagram.com", "reddit.com", "quora.com",
    "stackoverflow.com", "play.google.com", "apps.apple.com",
}

# میزبان‌های اشتراکی: برای این‌ها تطبیق «دامنه‌ی ثبتی» بیش‌ازحد broadly
# است (هر بلاگی روی همان سرویس)، پس پوشش فقط با host کامل سنجیده می‌شود.
SHARED_HOSTS = {
    "substack.com", "medium.com", "wordpress.com", "blogspot.com",
    "ghost.io", "netlify.app", "vercel.app", "pages.dev", "gitlab.io",
    "github.io", "notion.site", "t.me", "telegram.me", "myshopify.com",
    "wixsite.com", "squarespace.com", "weebly.com", "bsky.social",
}

# پسوندهای دوسطحی که registrable شدن با دو برچسب آخر غلط است.
_TLD2 = {"co", "com", "org", "net", "gov", "edu", "ac", "or", "ne", "go"}

# خطوط url:/handle: در config.yaml — شامل بلوک‌های کامنت‌شده هم می‌شود،
# یعنی منبعی که کاربر عمداً خاموش کرده دوباره پیشنهاد نشود.
_FIELD_RE = re.compile(r"^[#\s]*(url|handle)\s*:\s*(\S+)", re.MULTILINE)


def _registrable(host: str) -> str:
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in _TLD2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def _covered(config_text: str) -> tuple[set[str], set[str]]:
    """(hostهای فعال config, دامنه‌های ثبتی آن‌ها) از خطوط url/handle."""
    hosts: set[str] = set()
    regs: set[str] = set()
    for m in _FIELD_RE.finditer(config_text):
        v = m.group(2).strip().strip("\"'")
        if v.startswith("http"):
            h = (urlparse(v).netloc or "").lower()
        elif "." in v and " " not in v and not v.startswith("@"):
            h = v.lower()  # handle دامنه‌نما (bluesky)
        else:
            continue
        h = h[4:] if h.startswith("www.") else h
        h = h.rstrip(".")
        if not h or "." not in h:
            continue
        hosts.add(h)
        r = _registrable(h)
        if r not in SHARED_HOSTS:
            regs.add(r)
    return hosts, regs


def _hn_hits(client: httpx.Client) -> list[dict]:
    cutoff = int(time.time()) - WINDOW_DAYS * 86400
    r = client.get(
        HN_SEARCH,
        params={
            "tags": "story",
            "numericFilters": f"points>{MIN_POINTS},created_at_i>{cutoff}",
            "hitsPerPage": MAX_HITS,
        },
        timeout=25.0,
    )
    r.raise_for_status()
    return r.json().get("hits", [])


def _aggregate(hits: list[dict], cov_hosts: set[str], cov_regs: set[str]) -> dict[str, dict]:
    stats: dict[str, dict] = {}
    for h in hits:
        u = h.get("url") or ""
        if not u or u.startswith("item?"):
            continue
        host = (urlparse(u).netloc or "").lower()
        host = host[4:] if host.startswith("www.") else host.rstrip(".")
        if not host or "." not in host:
            continue
        if host in PLATFORMS or _registrable(host) in PLATFORMS:
            continue
        if host in cov_hosts:
            continue
        r = _registrable(host)
        if r in cov_regs:  # پوشش از راه زیردامنه‌ی فید (arstechnica و …)
            continue
        s = stats.setdefault(host, {"count": 0, "points": [], "titles": [], "latest": 0})
        s["count"] += 1
        pts = h.get("points") or 0
        s["points"].append(pts)
        s["latest"] = max(s["latest"], h.get("created_at_i") or 0)
        if h.get("title"):
            s["titles"].append((pts, h["title"]))
    return stats


def _label_for(host: str) -> str:
    first = host.split(".")[0]
    parts = [p for p in re.split(r"[-_]", first) if p]
    if not parts:
        return host
    return " ".join(p[:1].upper() + p[1:] for p in parts)


def _age_text(ts: int, now: datetime) -> str:
    if not ts:
        return "—"
    age_h = (now - datetime.fromtimestamp(ts, timezone.utc)).total_seconds() / 3600
    if age_h < 1:
        return f"{max(1, int(age_h * 60))} دقیقه پیش"
    if age_h < 48:
        return f"{int(age_h)} ساعت پیش"
    return f"{age_h / 24:.0f} روز پیش"


def _looks_like_feed(resp: httpx.Response) -> bool:
    ct = (resp.headers.get("content-type") or "").lower()
    if any(x in ct for x in ("rss+xml", "atom+xml", "xml", "json")):
        return True
    head = resp.content[:512].lstrip().lower()
    return head.startswith(b"<?xml") or head.startswith(b"<rss") or head.startswith(b"<feed")


def _homepage_feed(client: httpx.Client, host: str) -> str | None:
    """<link rel="alternate"> فید را از صفحه‌ی اصلی برمی‌دارد (اعلام خود سایت)."""
    try:
        r = client.get(f"https://{host}/", headers=BROWSER_HEADERS)
    except Exception:
        return None
    if r.status_code >= 400:
        return None
    head = r.content[:400_000].decode("utf-8", "ignore")
    for tag in re.findall(r"<link\b[^>]*>", head, re.IGNORECASE):
        tl = tag.lower()
        if "alternate" not in tl:
            continue
        if not ("rss+xml" in tl or "atom+xml" in tl or "application/json" in tl or "feed+json" in tl):
            continue
        m = re.search(r"href=[\"']([^\"']+)", tag, re.IGNORECASE)
        if m and m.group(1).strip():
            # hrefها می‌توانند entity داشته باشند (&amp; → &)؛ وگرنه URL خراب می‌شود.
            href = _html.unescape(m.group(1).strip())
            if href:
                return urljoin(str(r.url), href)
    return None


def _probe(client: httpx.Client, host: str, deadline: float) -> str | None:
    """آدرس فید RSS هاست را پیدا می‌کند یا None (کاوش نشد/یافت نشد)."""
    try:
        return _probe_inner(client, host, deadline)
    except Exception:
        return None


def _probe_inner(client: httpx.Client, host: str, deadline: float) -> str | None:
    if time.monotonic() > deadline:
        return None
    declared = _homepage_feed(client, host)
    if declared:
        try:
            r = client.get(declared)
            if (
                r.status_code < 400
                and _looks_like_feed(r)
                and feedparser.parse(r.content).entries
            ):
                return str(r.url)
        except Exception:
            pass
    for path in FEED_PATHS:
        if time.monotonic() > deadline:
            return None
        try:
            r = client.get(urljoin(f"https://{host}/", path))
        except Exception:
            continue
        if (
            r.status_code < 400
            and _looks_like_feed(r)
            and feedparser.parse(r.content).entries
        ):
            return str(r.url)
    return None


def discover(config_text: str) -> dict:
    """فهرست کاندیداهای منبع + وضعیت فید هرکدام. هیچ‌وقت throw نمی‌کند."""
    out: dict = {
        "ok": False,
        "error": None,
        "window_days": WINDOW_DAYS,
        "min_points": MIN_POINTS,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="minutes"),
        "radar_stories": 0,
        "suggestions": [],
    }
    try:
        with httpx.Client(headers=UA, timeout=PROBE_TIMEOUT_S, follow_redirects=True) as client:
            hits = _hn_hits(client)
            out["radar_stories"] = len(hits)
            cov_hosts, cov_regs = _covered(config_text)
            stats = _aggregate(hits, cov_hosts, cov_regs)
            ranked = sorted(
                stats.items(),
                key=lambda kv: (-kv[1]["count"], -max(kv[1]["points"] or [0])),
            )
            top = [host for host, _ in ranked[:TOP_N]]

            deadline = time.monotonic() + PROBE_DEADLINE_S
            with ThreadPoolExecutor(max_workers=PROBE_WORKERS) as ex:
                feeds = dict(zip(top, ex.map(lambda h: _probe(client, h, deadline), top)))

            now = datetime.now(timezone.utc)
            for host in top:
                s = stats[host]
                samples = [t for _, t in sorted(s["titles"], key=lambda x: -x[0])[:2]]
                out["suggestions"].append({
                    "domain": host,
                    "label": _label_for(host),
                    "stories": s["count"],
                    "max_points": max(s["points"]) if s["points"] else 0,
                    "age_text": _age_text(s["latest"], now),
                    "samples": [t[:110] + ("…" if len(t) > 110 else "") for t in samples],
                    "feed_url": feeds.get(host),
                    "authority": SUGGESTED_AUTHORITY,
                })
        out["ok"] = True
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
        log.warning("کشف منبع انجام نشد: %s", exc)
    return out
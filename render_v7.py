from __future__ import annotations

import concurrent.futures
import json
import re
import subprocess
import urllib.parse
import urllib.request
from html import escape as e, unescape
import shutil
from html.parser import HTMLParser

SECTION_META = {
    "一、AI 与科技前沿": {"short": "AI 科技", "en": "AI & FRONTIER", "color": "#2563eb"},
    "二、国内要闻与商业": {"short": "国内商业", "en": "CHINA & BUSINESS", "color": "#dc2626"},
    "三、国际要闻": {"short": "国际要闻", "en": "WORLD AFFAIRS", "color": "#0891b2"},
    "四、足球头条": {"short": "足球头条", "en": "FOOTBALL", "color": "#16a34a"},
    "五、深度长文": {"short": "深度长文", "en": "LONG READS", "color": "#d97706"},
}

SCORE_RE = re.compile(r"(\d+)\s*比\s*(\d+)")
META_PATTERNS = [
    re.compile(r'<meta[^>]+(?:property|name)=["\']og:image(?::secure_url)?["\'][^>]+content=["\']([^"\']+)["\']', re.I),
    re.compile(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']og:image(?::secure_url)?["\']', re.I),
    re.compile(r'<meta[^>]+(?:property|name)=["\']twitter:image(?::src)?["\'][^>]+content=["\']([^"\']+)["\']', re.I),
    re.compile(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']twitter:image(?::src)?["\']', re.I),
]
JSONLD_IMG_RE = re.compile(r'"image"\s*:\s*(?:\[\s*)?(?:\{\s*"[^"]*"\s*:\s*"[^"]*"\s*,\s*)?"(https?://[^"\s]+\.(?:jpg|jpeg|png|webp)[^"\s]*)"', re.I)
BAD_IMG_HINTS = ("logo", "favicon", "avatar", "icon", "placeholder", "default_share", "blank.", "qrcode", "weixin", "share_default")


def detect_lang_badge(item: dict) -> str:
    url = (item.get("url") or "").lower()
    if any(d in url for d in (".co.jp", ".jp/")):
        return "日文"
    if any(d in url for d in ("cadenaser.com", "as.com", "marca.com", "/es/")):
        return "西语"
    if any(d in url for d in ("legaseriea.it", "/it/", "gazzetta.it")):
        return "意语"
    if item.get("is_en"):
        return "EN"
    return ""


def extract_score(title: str) -> str:
    m = SCORE_RE.search(title)
    return f"{m.group(1)} : {m.group(2)}" if m else ""


def _clean_img_url(img: str, base_url: str) -> str:
    img = unescape(img.strip())
    if img.startswith("//"):
        img = "https:" + img
    elif img.startswith("/"):
        img = urllib.parse.urljoin(base_url, img)
    low = img.lower()
    if img.startswith(("http://", "https://")) and not any(b in low for b in BAD_IMG_HINTS):
        return img
    return ""


def _extract_image_from_html(text: str, base_url: str) -> str:
    for pat in META_PATTERNS:
        m = pat.search(text)
        if m:
            cleaned = _clean_img_url(m.group(1), base_url)
            if cleaned:
                return cleaned
    def images(obj):
        if isinstance(obj, list):
            for entry in obj:
                yield from images(entry)
        elif isinstance(obj, dict):
            value = obj.get("image", [])
            for img in value if isinstance(value, list) else [value]:
                if isinstance(img, dict):
                    img = img.get("url") or img.get("contentUrl")
                if isinstance(img, str):
                    yield img
            yield from images(obj.get("@graph"))

    for block in re.findall(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', text, re.I | re.S):
        try:
            for candidate in images(json.loads(block)):
                if img := _clean_img_url(candidate, base_url):
                    return img
        except ValueError:
            continue
    m_ld = JSONLD_IMG_RE.search(text)
    if m_ld:
        cleaned = _clean_img_url(m_ld.group(1), base_url)
        if cleaned:
            return cleaned
    return ""


def fetch_og_image(url: str) -> str:
    if not url or not url.startswith("http"):
        return ""
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    # 1) Try standard urllib reading up to 256KB (covers full <head> + JSON-LD)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": ua,
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            raw = resp.read(262144)
        img = _extract_image_from_html(raw.decode("utf-8", errors="ignore"), url)
        if img:
            return img
    except urllib.error.HTTPError as exc:
        if 400 <= exc.code < 500:
            return ""
    except Exception:
        pass

    # 2) Standard curl fallback for sites with stricter TLS/HTTP2 negotiation (e.g. Caixin)
    try:
        proc = subprocess.run(
            [shutil.which("curl.exe") or shutil.which("curl") or "curl", "-q", "-fsL", "--proto", "=http,https", "-g", "--max-time", "8", "-A", ua, url],
            capture_output=True,
            timeout=10,
        )
        if proc.returncode == 0 and proc.stdout:
            img = _extract_image_from_html(proc.stdout[:262144].decode("utf-8", errors="ignore"), url)
            if img:
                return img
    except urllib.error.HTTPError as exc:
        if 400 <= exc.code < 500:
            return ""
    except Exception:
        pass
    return ""


def enrich_images(data: dict) -> tuple[int, int]:
    all_items = [r for rows in data["sections"].values() for r in rows]
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        futs = {pool.submit(fetch_og_image, r["url"]): r for r in all_items}
        for fut in concurrent.futures.as_completed(futs):
            futs[fut]["image"] = fut.result() or ""
    hit = sum(1 for r in all_items if r.get("image"))
    return hit, len(all_items)


def detail_html(item: dict, is_deep: bool, lang_badge: str) -> str:
    paras = "".join(f"<p>{e(p.strip())}</p>" for p in item.get("detail", "").splitlines() if p.strip())
    char_cnt = len(re.sub(r"\s+", "", item.get("detail", "")))
    if is_deep:
        btn_text = f"展开中文精编（约 {char_cnt} 字）"
    elif lang_badge:
        btn_text = f"展开中文要点（免啃{lang_badge}原文）"
    else:
        btn_text = "展开核心逻辑与背景"
    orig_label = f"查看{lang_badge}原文" if lang_badge else "查看原文"
    return (
        f'<details class="drawer">'
        f'<summary><span>{btn_text}</span><span class="arrow">▾</span></summary>'
        f'<div class="drawer-body">{paras}'
        f'<div class="drawer-foot"><a class="orig-link" href="{e(item["url"])}" target="_blank" rel="noopener">{orig_label} ↗</a></div>'
        f"</div></details>"
    )


def render_magazine(data: dict, usage: dict, img_hit: int, img_total: int, dates, prefix="") -> str:
    sections = data["sections"]
    total_items = sum(len(v) for v in sections.values()) + (1 if data.get("archive") else 0)
    foreign_cnt = sum(1 for rows in sections.values() for r in rows if detect_lang_badge(r))

    # Pick a striking hero cover story ONLY from sections that have >= 2 imaged items
    # so we NEVER drain a single-image section down to 0 images.
    hero_item = None
    hero_sec = ""
    for pref_sec in ("三、国际要闻", "一、AI 与科技前沿", "二、国内要闻与商业", "四、足球头条", "五、深度长文"):
        imaged = [r for r in sections.get(pref_sec, []) if r.get("image")]
        if len(imaged) >= 2:
            hero_item = imaged[0]
            hero_sec = pref_sec
            break
    # Build top filter tabs
    tabs = [f'<button class="tab active" data-sec="all">全部精选 <em>{total_items}</em></button>']
    for i, (name, rows) in enumerate(sections.items()):
        m = SECTION_META[name]
        cnt = len(rows) + (1 if i == 4 and data.get("archive") else 0)
        tabs.append(
            f'<button class="tab" data-sec="s{i}" style="--acc:{m["color"]}">'
            f'<i class="dot"></i>{m["short"]} <em>{cnt}</em></button>'
        )

    # Hero HTML
    hero_html = ""
    if hero_item:
        hm = SECTION_META[hero_sec]
        h_lang = detect_lang_badge(hero_item)
        h_badge = f'<span class="pill pill-lang">{h_lang}</span>' if h_lang else ""
        hero_html = f"""
<section class="hero-cover" data-sec="s{list(sections).index(hero_sec)}" style="--acc:{hm['color']}">
  <div class="hero-img-wrap">
    <img src="{e(hero_item['image'])}" alt="{e(hero_item['title'])}" referrerpolicy="no-referrer"
         onerror="this.closest('.hero-cover').classList.add('no-img');this.remove()">
    <div class="hero-scrim"></div>
  </div>
  <div class="hero-overlay">
    <div class="hero-kicker">
      <span class="kicker-pill">今日封面 · {e(hm['short'])}</span>
      <span class="hero-src">{e(hero_item['source'])}</span>{h_badge}
      <span class="hero-date">{e(hero_item['date'])}</span>
    </div>
    <h2>{e(hero_item['title'])}</h2>
    <p class="hero-lead">{e(hero_item['summary'])}</p>
    {detail_html(hero_item, hero_sec == "五、深度长文", h_lang)}
  </div>
</section>
"""

    # Build sections
    sec_html_list = []
    for i, (name, rows) in enumerate(sections.items()):
        m = SECTION_META[name]
        is_football = i == 3
        is_deep = i == 4

        # Sort items with images slightly earlier so the lead card has an image if available
        ordered = [r for r in rows if r is not hero_item]
        if not ordered:
            ordered = list(rows)
        with_img = [r for r in ordered if r.get("image")]
        without_img = [r for r in ordered if not r.get("image")]
        # Put one imaged story first as feature lead, then interleave nicely
        display_rows = []
        if with_img:
            display_rows.append(with_img.pop(0))
        display_rows.extend(with_img)
        display_rows.extend(without_img)

        cards = []
        for idx, r in enumerate(display_rows):
            lang_badge = detect_lang_badge(r)
            score = extract_score(r["title"]) if is_football else ""
            img = r.get("image", "")
            is_feature = (idx == 0 and bool(img) and not is_deep)
            badge_html = f'<span class="pill pill-lang">{lang_badge}</span>' if lang_badge else ""
            score_overlay = f'<span class="score-float">{score}</span>' if (score and img) else ""
            score_inline = f'<span class="score-inline">{score}</span>' if (score and not img) else ""

            if is_feature:
                # Magazine horizontal split feature card (Image Left, Text Right)
                cards.append(
                    f'<article class="mag-card feature-split" style="--acc:{m["color"]}">'
                    f'<div class="media-box">'
                    f'<img src="{e(img)}" alt="" loading="lazy" referrerpolicy="no-referrer" '
                    f'onerror="this.closest(\'.mag-card\').classList.remove(\'feature-split\');this.parentElement.remove()">'
                    f'{score_overlay}'
                    f'</div>'
                    f'<div class="card-body">'
                    f'<div class="card-meta"><span class="pill pill-feat">板块头条</span>'
                    f'<span class="src">{e(r["source"])}</span>{badge_html}'
                    f'<span class="dt">{e(r["date"])}</span></div>'
                    f'<h3 class="card-title">{e(r["title"])}</h3>'
                    f'<p class="card-summary">{e(r["summary"])}</p>'
                    f'{detail_html(r, is_deep, lang_badge)}'
                    f'</div></article>'
                )
            elif img:
                # Visual magazine card with top 16:9 photo
                extra_cls = " deep-visual" if is_deep else ""
                cards.append(
                    f'<article class="mag-card visual-card{extra_cls}" style="--acc:{m["color"]}">'
                    f'<div class="media-box">'
                    f'<img src="{e(img)}" alt="" loading="lazy" referrerpolicy="no-referrer" '
                    f'onerror="this.closest(\'.mag-card\').classList.remove(\'visual-card\');this.parentElement.remove()">'
                    f'{score_overlay}'
                    f'</div>'
                    f'<div class="card-body">'
                    f'<div class="card-meta"><span class="src">{e(r["source"])}</span>{badge_html}'
                    f'<span class="dt">{e(r["date"])}</span></div>'
                    f'<h3 class="card-title">{e(r["title"])}</h3>'
                    f'<p class="card-summary">{e(r["summary"])}</p>'
                    f'{detail_html(r, is_deep, lang_badge)}'
                    f'</div></article>'
                )
            else:
                # Clean editorial typographic card (for sources without og:image)
                cards.append(
                    f'<article class="mag-card typo-card" style="--acc:{m["color"]}">'
                    f'<div class="card-body">'
                    f'<div class="card-meta"><span class="src">{e(r["source"])}</span>{badge_html}'
                    f'<span class="dt">{e(r["date"])}</span></div>'
                    f'<h3 class="card-title">{score_inline}{e(r["title"])}</h3>'
                    f'<p class="card-summary">{e(r["summary"])}</p>'
                    f'{detail_html(r, is_deep, lang_badge)}'
                    f'</div></article>'
                )

        if is_deep and data.get("archive"):
            a = data["archive"]
            cards.append(
                f'<article class="mag-card archive-banner">'
                f'<div class="archive-inner">'
                f'<div class="archive-kicker">老马家宝库 · 站内中文全文 · 原播 {e(a["date"])} · 第 {a["ep"]} 期</div>'
                f'<h3>{e(a["title"])}</h3>'
                f'<p>{e(a["summary"])}</p>'
                f'<div class="archive-actions">'
                f'<a class="btn-read" href="{prefix}{e(a["page"])}">打开站内中文全文 →</a>'
                f'<a class="btn-ghost" href="{e(a["url"])}" target="_blank" rel="noopener">GitHub 原稿 ↗</a>'
                f'</div></div></article>'
            )

        sec_html_list.append(
            f'<section class="sec-block" id="s{i}" data-sec="s{i}" style="--acc:{m["color"]}">'
            f'<div class="sec-head">'
            f'<div><span class="sec-en">{m["en"]}</span><h2>{e(name)}</h2></div>'
            f'<span class="sec-cnt">{len(rows) + (1 if is_deep and data.get("archive") else 0)} 篇</span>'
            f'</div>'
            f'<div class="mag-grid">{"".join(cards)}</div>'
            f'</section>'
        )

    tot_in = sum(s["input"] for s in usage["sections"].values())
    tot_out = sum(s["output"] for s in usage["sections"].values())
    tot_ws = sum(s["web_search"] for s in usage["sections"].values())

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(data['date'])} 每日早报</title>
<style>
:root {{
  --bg: #f4f3ef;
  --surface: #ffffff;
  --surface-2: #f8f7f4;
  --text: #141413;
  --muted: #52524e;
  --border: #e5e3dc;
  --shadow: 0 6px 24px rgba(20,20,19,.06);
  --shadow-hover: 0 12px 32px rgba(20,20,19,.10);
}}
:root.dark {{
  --bg: #0e1116;
  --surface: #161b22;
  --surface-2: #1e2530;
  --text: #eceef2;
  --muted: #98a2b3;
  --border: #283140;
  --shadow: 0 6px 24px rgba(0,0,0,.35);
  --shadow-hover: 0 12px 32px rgba(0,0,0,.5);
}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--text);font:15.5px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;-webkit-font-smoothing:antialiased}}
.shell{{max-width:1160px;margin:0 auto;padding:20px 20px 72px}}

/* Top Bar */
.topbar{{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;padding-bottom:14px;border-bottom:3px solid var(--text);margin-bottom:16px}}
.brand{{display:flex;align-items:baseline;gap:14px;flex-wrap:wrap}}
.brand h1{{margin:0;font-family:Georgia,"Songti SC","Noto Serif SC",serif;font-size:32px;letter-spacing:.03em;line-height:1}}
.brand-sub{{font-size:13px;color:var(--muted);font-weight:600}}
.controls{{display:flex;flex-wrap:wrap;gap:8px;align-items:center}}
.ctrl-btn{{background:var(--surface);border:1px solid var(--border);color:var(--text);padding:7px 13px;border-radius:999px;font-size:13px;font-weight:600;cursor:pointer;transition:.15s}}
.ctrl-btn:hover{{border-color:var(--text)}}

/* Filter Bar */
.filter-bar{{position:sticky;top:10px;z-index:30;display:flex;flex-wrap:wrap;gap:8px;padding:10px 14px;margin-bottom:24px;background:color-mix(in srgb,var(--surface) 88%,transparent);backdrop-filter:blur(12px);border:1px solid var(--border);border-radius:16px;box-shadow:var(--shadow)}}
.tab{{display:inline-flex;align-items:center;gap:6px;border:none;background:transparent;color:var(--muted);padding:7px 14px;border-radius:10px;font-size:13.5px;font-weight:700;cursor:pointer;transition:.15s}}
.tab:hover{{background:var(--surface-2);color:var(--text)}}
.tab.active{{background:var(--text);color:var(--bg)}}
.tab .dot{{width:8px;height:8px;border-radius:50%;background:var(--acc,#2563eb);display:inline-block}}
.tab em{{font-style:normal;opacity:.7;font-size:12px}}

/* Magazine Hero Cover */
.hero-cover{{position:relative;border-radius:20px;overflow:hidden;margin-bottom:34px;background:#18181b;color:#fff;box-shadow:var(--shadow);min-height:420px;display:flex;align-items:flex-end}}
.hero-img-wrap{{position:absolute;inset:0}}
.hero-img-wrap img{{width:100%;height:100%;object-fit:cover;display:block}}
.hero-scrim{{position:absolute;inset:0;background:linear-gradient(180deg,rgba(10,12,16,.12) 0%,rgba(10,12,16,.58) 48%,rgba(10,12,16,.93) 100%)}}
.hero-overlay{{position:relative;z-index:2;padding:34px 36px 28px;max-width:860px;width:100%}}
.hero-kicker{{display:flex;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:12px;font-size:13px}}
.kicker-pill{{background:var(--acc);color:#fff;padding:4px 11px;border-radius:999px;font-weight:800;font-size:12px;letter-spacing:.04em}}
.hero-src{{font-weight:700;color:#e2e8f0}}
.hero-date{{color:#cbd5e1;margin-left:auto}}
.hero-overlay h2{{margin:0 0 10px;font-family:Georgia,"Songti SC",serif;font-size:30px;line-height:1.3;color:#fff;text-shadow:0 2px 12px rgba(0,0,0,.35)}}
.hero-lead{{margin:0 0 16px;font-size:16px;line-height:1.68;color:#e2e8f0}}
.hero-overlay .drawer summary{{background:rgba(255,255,255,.15);color:#fff;border-color:rgba(255,255,255,.3);backdrop-filter:blur(6px)}}
.hero-overlay .drawer[open] summary{{background:#fff;color:#111}}
.hero-overlay .drawer-body{{background:rgba(15,23,42,.86);color:#f1f5f9;border:1px solid rgba(255,255,255,.15)}}
.hero-overlay .orig-link{{color:#7dd3fc}}

/* Sections */
.sec-block{{margin-bottom:44px}}
.sec-head{{display:flex;justify-content:space-between;align-items:flex-end;border-bottom:2px solid var(--acc);padding-bottom:8px;margin-bottom:20px}}
.sec-en{{display:block;font-size:11px;font-weight:800;letter-spacing:.18em;color:var(--acc);margin-bottom:2px}}
.sec-head h2{{margin:0;font-family:Georgia,"Songti SC",serif;font-size:24px;line-height:1.2}}
.sec-cnt{{font-size:12.5px;font-weight:700;color:var(--acc);background:color-mix(in srgb,var(--acc) 12%,var(--surface));padding:4px 12px;border-radius:999px}}

/* Magazine Grid */
.mag-grid{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:20px;align-items:start}}
.mag-card{{background:var(--surface);border:1px solid var(--border);border-radius:16px;overflow:hidden;box-shadow:var(--shadow);transition:transform .18s,box-shadow .18s}}
.mag-card:hover{{transform:translateY(-2px);box-shadow:var(--shadow-hover)}}

/* Horizontal Split Feature Card (Full Width) */
.feature-split{{grid-column:1 / -1;display:grid;grid-template-columns:1.1fr 1fr;align-items:stretch}}
.feature-split .media-box{{position:relative;min-height:270px;background:#1e293b}}
.feature-split .media-box img{{width:100%;height:100%;object-fit:cover;display:block}}
.feature-split .card-body{{padding:24px 26px;display:flex;flex-direction:column;justify-content:center}}
.feature-split .card-title{{font-size:22px;line-height:1.38}}

/* Visual Card (Top 16:9 Photo) */
.visual-card .media-box{{position:relative;aspect-ratio:16 / 9;background:#1e293b;overflow:hidden}}
.visual-card .media-box img{{width:100%;height:100%;object-fit:cover;display:block;transition:transform .35s ease}}
.visual-card:hover .media-box img{{transform:scale(1.03)}}
.card-body{{padding:18px 20px 20px}}

/* Typographic Card (No Image - Magazine Editorial Style) */
.typo-card{{border-top:4px solid var(--acc);background:linear-gradient(180deg,color-mix(in srgb,var(--acc) 4%,var(--surface)) 0%,var(--surface) 45%)}}

/* Meta & Badges */
.card-meta{{display:flex;align-items:center;flex-wrap:wrap;gap:7px;margin-bottom:10px;font-size:12px}}
.src{{font-weight:800;color:var(--acc)}}
.dt{{color:var(--muted);margin-left:auto;font-family:ui-monospace,Consolas,monospace}}
.pill{{padding:2px 8px;border-radius:5px;font-size:11px;font-weight:800}}
.pill-feat{{background:var(--acc);color:#fff}}
.pill-lang{{background:#e11d48;color:#fff}}
.score-float{{position:absolute;bottom:12px;left:12px;background:rgba(15,23,42,.88);color:#4ade80;border:1px solid rgba(74,222,128,.45);backdrop-filter:blur(6px);font-family:ui-monospace,Consolas,monospace;font-size:15px;font-weight:900;padding:4px 12px;border-radius:8px;letter-spacing:.05em}}
.score-inline{{display:inline-block;background:#15803d;color:#fff;font-family:ui-monospace,Consolas,monospace;font-size:13px;font-weight:800;padding:2px 8px;border-radius:6px;margin-right:8px;vertical-align:1px}}

.card-title{{margin:0 0 9px;font-family:Georgia,"Songti SC",serif;font-size:18.5px;line-height:1.42;color:var(--text)}}
.card-summary{{margin:0 0 14px;color:var(--muted);font-size:14.5px;line-height:1.68}}

/* Collapsible Chinese Brief */
.drawer summary{{list-style:none;cursor:pointer;display:inline-flex;align-items:center;gap:8px;font-size:13px;font-weight:700;color:var(--acc);background:var(--surface-2);border:1px solid var(--border);padding:6px 13px;border-radius:999px;user-select:none;transition:.15s}}
.drawer summary::-webkit-details-marker{{display:none}}
.drawer[open] summary{{background:var(--acc);color:#fff;border-color:var(--acc)}}
.drawer[open] .arrow{{transform:rotate(180deg)}}
.drawer-body{{margin-top:12px;padding:15px 17px;background:var(--surface-2);border-radius:12px;font-size:14.5px;line-height:1.82;color:var(--text)}}
.drawer-body p{{margin:0 0 10px}}
.drawer-body p:last-of-type{{margin-bottom:10px}}
.drawer-foot{{display:flex;justify-content:flex-end}}
.orig-link{{font-size:13px;font-weight:700;color:var(--acc);text-decoration:none}}
.orig-link:hover{{text-decoration:underline}}

/* Archive Banner */
.archive-banner{{grid-column:1 / -1;background:linear-gradient(125deg,#172554 0%,#0f172a 55%,#14532d 100%);color:#f8fafc;border:none;padding:28px 30px}}
.archive-kicker{{font-size:12px;font-weight:800;letter-spacing:.08em;color:#6ee7b7;margin-bottom:8px}}
.archive-banner h3{{margin:0 0 10px;font-family:Georgia,"Songti SC",serif;font-size:23px;line-height:1.35}}
.archive-banner p{{margin:0 0 18px;color:#cbd5e1;font-size:15px;max-width:760px}}
.archive-actions{{display:flex;gap:14px;flex-wrap:wrap;align-items:center}}
.btn-read{{background:#10b981;color:#052e16;font-weight:800;font-size:14px;padding:9px 18px;border-radius:10px;text-decoration:none}}
.btn-read:hover{{background:#34d399}}
.btn-ghost{{color:#93c5fd;font-weight:700;font-size:13.5px;text-decoration:none}}

.page-footer{{margin-top:36px;padding:18px 22px;background:var(--surface);border:1px solid var(--border);border-radius:14px;font-size:12.5px;color:var(--muted)}}

@media(max-width:820px){{
  .mag-grid,.feature-split{{grid-template-columns:1fr}}
  .hero-cover{{min-height:360px}}
  .hero-overlay{{padding:22px 20px}}
  .hero-overlay h2{{font-size:22px}}
  .brand h1{{font-size:25px}}
}}
</style>
</head>
<body>
<div class="shell">
  <header class="topbar">
    <div class="brand">
      <h1>每日晨读画报</h1>
      <span class="brand-sub">{e(data['date'])} · 共 {total_items} 篇 · 实抓原报道配图 {img_hit}/{img_total} 张 · {foreign_cnt} 篇外媒中文精编</span>
    </div>
    <div class="controls">{archive_menu(dates, prefix)}
      <button type="button" class="ctrl-btn" id="toggleAll">全部展开</button>
      <button type="button" class="ctrl-btn" id="toggleDark">夜间模式</button>
    </div>
  </header>

  <nav class="filter-bar">{"".join(tabs)}</nav>

  {hero_html}

  <main>{"".join(sec_html_list)}</main>

  <footer class="page-footer">
    原期生成耗时 {usage['total_seconds']}s · 输入 {tot_in:,} / 输出 {tot_out:,} tokens · 联网搜索 {tot_ws} 次
  </footer>
</div>
<script>
const toggleAll = document.getElementById('toggleAll');
const toggleDark = document.getElementById('toggleDark');
const drawers = [...document.querySelectorAll('details.drawer')];
const sync = () => toggleAll.textContent = (drawers.length && drawers.every(d => d.open)) ? '全部收起' : '全部展开';
drawers.forEach(d => d.addEventListener('toggle', sync));
toggleAll.onclick = () => {{ const n = !drawers.every(d => d.open); drawers.forEach(d => d.open = n); sync(); }};
toggleDark.onclick = () => {{
  const isDark = document.documentElement.classList.toggle('dark');
  toggleDark.textContent = isDark ? '日间模式' : '夜间模式';
}};
document.querySelectorAll('.tab').forEach(btn => {{
  btn.onclick = () => {{
    document.querySelectorAll('.tab').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    const t = btn.dataset.sec;
    const hero = document.querySelector('.hero-cover');
    if (hero) hero.style.display = (t === 'all' || t === hero.dataset.sec) ? '' : 'none';
    document.querySelectorAll('.sec-block').forEach(s => {{
      s.style.display = (t === 'all' || s.dataset.sec === t) ? '' : 'none';
    }});
    window.scrollTo({{ top: 0, behavior: 'smooth' }});
  }};
}});
</script>
</body>
</html>
"""


CSS="""*{box-sizing:border-box}body{margin:auto;max-width:740px;padding:24px 18px 64px;background:#faf9f5;color:#192c30;font:16px/1.78 system-ui,sans-serif;overflow-wrap:anywhere}
h1,h2,h3{line-height:1.4;margin:10px 0;font-family:Georgia,'Songti SC',serif}
h1{font-size:32px}h2{border-top:3px solid;padding-top:16px;margin-top:40px;font-size:23px}h3{font-size:20px}
a,summary,small{color:#00695f}a{text-underline-offset:4px}nav,header{display:flex;flex-wrap:wrap;gap:10px;align-items:center;justify-content:space-between}
button,nav a{background:#e4efeb;border:none;color:#00574e;padding:8px 12px;border-radius:8px;text-decoration:none;font-size:15px;cursor:pointer}
nav{justify-content:start;margin-top:16px;gap:6px}article{padding:22px 0;border-bottom:1px solid #d7dedc}p{margin:8px 0 12px}
span,b{padding:3px 7px;border-radius:5px;background:#e4efeb;margin-left:6px}b{background:#a63921;color:white}
summary{cursor:pointer;font-weight:600;font-size:15px}details[open]{background:white;padding:14px;border-left:3px solid #148276}
footer{margin-top:36px;font-size:13px;color:#526669}small{font-weight:600}main{line-height:1.95}"""
class Check(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack=[]
    def handle_starttag(self,t,attrs):
        if t not in ("meta","img","br","link","hr","input"):
            self.stack.append(t)
    def handle_endtag(self,t):
        if not self.stack or self.stack.pop()!=t:
            raise ValueError("HTML标签异常 "+t)

def page(title,body):
    html=f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(title)}</title><style>{CSS}</style></head><body>{body}</body></html>'
    return checked(html)

def checked(html):
    parser=Check()
    parser.feed(html)
    parser.close()
    if parser.stack:
        raise ValueError(parser.stack)
    return html

def link(url,label):
    return f'<a href="{e(url)}" target="_blank" rel="noopener">{label} ↗</a>'

def article(x,body):
    html='<a href="../index.html">← 返回早报首页</a>'
    html+=f'<h1>{e(x["title"])}</h1><small>{e(x["date"])} · 第{x["ep"]}期</small><main>'
    for line in body.splitlines():
        line=line.strip()
        if not line:
            continue
        tag="h3" if line.startswith("#") else "p"
        line=re.sub(r"!\[[^\]]*\]\([^)]+\)","",line)
        line=re.sub(r"\[([^\]]+)\]\(([^)]+)\)",r"\1 （\2）",line)
        line=line.lstrip("#> ").replace("**","")
        if line:
            html+=f"<{tag}>{e(line)}</{tag}>"
    return page(x["title"],html+"</main>"+link(x["url"],"GitHub 原文"))

def archive_menu(dates, prefix):
    options = ''.join(f'<option value="{prefix}archive/{d}.html">{d}</option>' for d in dates)
    return ('<select class="ctrl-btn" aria-label="往期归档" onchange="if(this.value)location.href=this.value">'
            '<option value="">往期归档</option>' + options + '</select>')

"""양민혁·이기혁·박승수 군면제 발언 논란 관련 뉴스 알림.

Google 뉴스 공개 RSS(한국어)만 읽는다. 새로 나온 관련 기사를 비슷한 제목끼리
묶어(여러 매체가 다룬 소식일수록 위로) 디스코드 웹후크(DISCORD_WEBHOOK)로 보낸다.
보낸 기사와 제목은 seen.json에 기록해 반복하지 않는다. 새 기사가 없으면 보내지 않는다.
"""
import difflib
import email.utils
import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

UA = "kfootball-military-news/1.0 (+https://github.com/5035als-ship-it/kfootball-military-news; RSS reader)"
SEEN_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seen.json")
PLAYERS = ["양민혁", "이기혁", "박승수"]
TOPIC = re.compile(r"군\s*면제|군면제|군대|병역|전역모|특례|입대|면제")
QUERIES = [
    "양민혁 OR 이기혁 OR 박승수 군면제",
    "양민혁 OR 이기혁 OR 박승수 병역특례",
    "양민혁 OR 이기혁 OR 박승수 전역모 OR 군대",
]
MAX_AGE_DAYS = 3          # 이보다 오래된 기사는 무시
KEEP_DAYS = 30            # 중복 기록 보관 기간
MAX_STORIES = 10          # 한 번에 보낼 최대 소식 수
SIMILAR = 0.55            # 제목 유사도 기준(같은 소식으로 묶음)
KST = timezone(timedelta(hours=9))


def gnews(q):
    return ("https://news.google.com/rss/search?q=" + urllib.parse.quote(q + " when:7d")
            + "&hl=ko&gl=KR&ceid=KR:ko")


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read()


def clean(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def norm(t):
    return re.sub(r"[\W_]+", "", t.lower())


def key(s):
    return hashlib.sha1(s.encode()).hexdigest()[:16]


def similar(a, b):
    return difflib.SequenceMatcher(None, a, b).ratio() >= SIMILAR


def load_seen():
    try:
        with open(SEEN_FILE, encoding="utf-8") as fp:
            d = json.load(fp)
    except (FileNotFoundError, json.JSONDecodeError):
        d = {}
    d.setdefault("links", {})
    d.setdefault("titles", {})
    return d


def save_seen(d):
    cutoff = time.time() - KEEP_DAYS * 86400
    for k in ("links", "titles"):
        d[k] = {x: t for x, t in d[k].items() if t >= cutoff}
    with open(SEEN_FILE, "w", encoding="utf-8") as fp:
        json.dump(d, fp, ensure_ascii=False, indent=0, sort_keys=True)


def collect():
    items, by_link = [], set()
    for i, q in enumerate(QUERIES):
        if i:
            time.sleep(3)
        root = ET.fromstring(fetch(gnews(q)))
        for el in root.iter("item"):
            link = (el.findtext("link") or "").strip()
            src = (el.findtext("source") or "").strip()
            title = clean(el.findtext("title"))
            if src:
                title = re.sub(r"\s+-\s+" + re.escape(src) + r"$", "", title)
            if not link or link in by_link:
                continue
            if not any(p in title for p in PLAYERS) or not TOPIC.search(title):
                continue
            try:
                date = email.utils.parsedate_to_datetime(el.findtext("pubDate"))
            except (TypeError, ValueError):
                date = datetime.now(timezone.utc)
            by_link.add(link)
            items.append({"title": title, "link": link, "source": src or "Google 뉴스",
                          "date": date, "nt": norm(title)})
    return items


def cluster(items):
    """비슷한 제목끼리 묶는다. 대표 기사는 가장 먼저 나온 기사."""
    clusters = []
    for it in sorted(items, key=lambda x: x["date"]):
        for c in clusters:
            if any(similar(it["nt"], o["nt"]) for o in c):
                c.append(it)
                break
        else:
            clusters.append([it])
    # 여러 매체가 다룬 소식일수록, 최근일수록 위로
    clusters.sort(key=lambda c: (len(c), max(x["date"] for x in c)), reverse=True)
    return clusters


def players_in(c):
    text = " ".join(x["title"] for x in c)
    return "·".join(p for p in PLAYERS if p in text)


def build_message(clusters):
    lines = []
    for c in clusters[:MAX_STORIES]:
        head = c[0]
        when = head["date"].astimezone(KST).strftime("%m/%d %H:%M")
        t = head["title"].replace("[", "(").replace("]", ")")
        line = f"**[{t}]({head['link']})**\n└ {head['source']} · {when}"
        if len(c) > 1:
            others = ", ".join(dict.fromkeys(x["source"] for x in c[1:]))
            line += f" · 같은 소식 {len(c) - 1}건 더 ({others[:80]}{'…' if len(others) > 80 else ''})"
        who = players_in(c)
        if who:
            line += f"\n└ 관련: {who}"
        nxt = "\n\n".join(lines + [line])
        if len(nxt) > 4000:
            break
        lines.append(line)
    return "\n\n".join(lines), len(lines)


def send(webhook, payload):
    req = urllib.request.Request(
        webhook, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status


def main():
    dry = "--dry-run" in sys.argv
    webhook = os.environ.get("DISCORD_WEBHOOK")
    if not webhook and not dry:
        sys.exit("DISCORD_WEBHOOK 환경변수가 없습니다.")
    seen = load_seen()
    now = datetime.now(timezone.utc)
    old_titles = list(seen["titles"])

    fresh = []
    for it in collect():
        if key(it["link"]) in seen["links"]:
            continue
        if now - it["date"] > timedelta(days=MAX_AGE_DAYS):
            continue
        if any(similar(it["nt"], t) for t in old_titles):  # 이미 알린 소식의 다른 매체 기사
            continue
        fresh.append(it)

    clusters = cluster(fresh)
    if not clusters:
        print("새 기사 없음")
        return
    desc, n = build_message(clusters)
    total = sum(len(c) for c in clusters[:n])
    payload = {
        "username": "군면제 논란 뉴스",
        "content": f"⚽ **양민혁·이기혁·박승수 군면제 발언 논란** 새 소식 {n}건 (기사 {total}개)",
        "embeds": [{"description": desc, "color": 0x1E88E5,
                    "footer": {"text": "출처: Google 뉴스 RSS · 비슷한 제목은 한 소식으로 묶음"}}],
    }
    if dry:
        print(json.dumps(payload, ensure_ascii=False, indent=1))
        return
    send(webhook, payload)
    ts = time.time()
    for c in clusters[:n]:
        for x in c:
            seen["links"][key(x["link"])] = ts
            seen["titles"][x["nt"]] = ts
    save_seen(seen)
    print(f"sent {n} stories / {total} articles")


if __name__ == "__main__":
    main()

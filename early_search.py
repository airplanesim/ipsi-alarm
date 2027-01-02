"""조기취업형 계약학과 글을 뉴스·커뮤니티에서 넓게 찾음.

자동 읽기를 막지 않는 곳만 씀: 구글 뉴스·빙 뉴스 구독 주소(RSS), 입시 신문 RSS, 디시인사이드, 오르비.
네이버(블로그·카페·지식인)는 화면을 긁지 않고 공식 검색 API만 씀(NAVER_ID/NAVER_SECRET이 있을 때).
"""
import concurrent.futures as cf
import datetime as dt
import os
import re
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, quote, unquote, urlparse

from bs4 import BeautifulSoup

KST = dt.timezone(dt.timedelta(hours=9))
UNIVS = ("한양대 ERICA", "한국공학대", "가천대", "전남대 여수", "경일대", "순천향대", "동의대", "국립목포대", "선문대", "호서대",
         "한서대", "상명대 천안", "청운대", "나사렛대", "국립공주대", "한국기술교육대", "단국대 천안", "백석대", "남서울대", "백석문화대",
         "신성대", "혜전대", "충남도립대", "명지전문대", "경기과기대", "동의과학대", "서울시립대", "건국대")
UNIV_RX = re.compile("|".join(sorted({re.sub("국립|한양대 ", "", u).split()[0][:-1] + "대" if not u.endswith("ERICA") else "ERICA|에리카" for u in UNIVS})))
KW = "조기취업형 계약학과"
MAIN_Q = (f'"{KW}"', f"{KW} 정시", "조기취업형 추가모집", "충남형 계약학과")                    # 매번
SUB_Q = (f"{KW} 경쟁률", f"{KW} 면접", f"{KW} 참여기업", f"{KW} 수시이월", f"{KW} 신설", f"{KW} 합격",
         "스마트융합공학부 조기취업형", "3년 학사 입학과 동시에 취업 계약학과") + tuple(f"{u} 조기취업형" for u in UNIVS)   # 돌아가며 1시간에 한 번
DC_Q = (KW, "조취계", "조기취업형", "에리카 조기취업", "한국공학대 조기취업", "전남대 조기취업")
FEEDS = (("유니메이트", "https://www.unimatea.co.kr/rss/allArticle.xml"), ("한입신문", "https://www.hanibnews.com/rss/allArticle.xml"),
         ("베리타스알파", "https://www.veritas-a.com/rss/allArticle.xml"), ("한국대학신문", "https://news.unn.net/rss/allArticle.xml"),
         ("교수신문", "https://www.kyosu.net/rss/allArticle.xml"), ("에듀뉴스온", "https://www.edunewson.com/rss/allArticle.xml"))
BLOCK = ("earlyuniv.kr",)          # 예전 종합포털 주소: 지금은 도박 사이트
EARLY = re.compile(r"조기\s?취업(?!\s?(?:수당|지원금|성공|률))|조취계|충남형\s?계약\s?학과")
NOISE = re.compile(r"실업\s?급여|구직\s?급여|토토|카지노|바카라|슬롯")
SCHOOL = re.compile(r"대학|대\b|학과|전형|정시|수시|면접|예비|추합|충원|에리카|ERICA|공대|등급|입시|계약", re.I)


def clean(s):
    return re.sub(r"\s+", " ", s or "").strip()


def plain(s):
    return clean(BeautifulSoup(s or "", "html.parser").get_text(" "))


def when(s):
    """여러 날짜 표기를 한국 날짜로. 모르면 빈칸."""
    try:
        d = parsedate_to_datetime(s)
        return (d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)).astimezone(KST).strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        m = re.search(r"(20\d\d)[-./년 ]+(\d{1,2})[-./월 ]+(\d{1,2})", s or "")
        return "%s-%02d-%02d" % (m[1], int(m[2]), int(m[3])) if m else ""


def rss(xml, src):
    out = []
    for i in BeautifulSoup(xml, "xml").find_all("item"):
        g = lambda k: i.find(k).get_text() if i.find(k) else ""
        title, link, who = plain(g("title")), clean(g("link")), clean(g("source") or g("Source"))
        if "bing.com/news/apiclick" in link:
            link = parse_qs(urlparse(link).query).get("url", [link])[0]
        if who and title.endswith(" - " + who):
            title = title[:-len(who) - 3]
        out.append({"src": src, "who": who or src, "title": title, "link": link, "date": when(g("pubDate")), "desc": "" if src == "뉴스" and "news.google" in link else plain(g("description"))})
    return out


def dc(html):
    out = []
    for li in BeautifulSoup(html, "lxml").select(".sch_result_list li"):
        a, d = li.select_one("a.tit_txt"), li.select_one(".date_time")
        if a and a.get("href"):
            g, p = li.select_one("a.sub_txt"), li.select_one("p.link_dsc_txt")
            out.append({"src": "디시", "who": clean(g.get_text()) + " 갤" if g else "디시", "title": clean(a.get_text()), "link": a["href"],
                        "date": when(d.get_text() if d else ""), "desc": clean(p.get_text()) if p else ""})
    return out


def orbi(html):
    out = {}
    for li in BeautifulSoup(html, "lxml").select("li[data-post-id]"):
        i, ab = li["data-post-id"], li.find("abbr")
        t = max((clean(a.get_text()) for a in li.select("a[href*='/000']")), key=len, default="")
        out[i] = {"src": "오르비", "who": "오르비", "title": t, "link": f"https://orbi.kr/000{i}", "date": when(ab.get("title") if ab else ""), "desc": clean(li.get_text(" "))[:300]}
    return list(out.values())


def naver(js, name):
    return [{"src": name, "who": plain(i.get("bloggername") or i.get("cafename") or name), "title": plain(i["title"]), "link": i["link"],
             "date": when(re.sub(r"^(\d{4})(\d\d)(\d\d)$", r"\1-\2-\3", i.get("postdate", "")) or i.get("pubDate", "")), "desc": plain(i.get("description"))}
            for i in js.get("items", [])]


def jobs(now, runner="gh"):
    """이번에 물어볼 곳들. 대학별 검색은 여섯 묶음으로 나눠 한 시간에 한 번씩만.
    구글 뉴스·오르비는 GitHub 접속을 막아서 집 PC가, 나머지는 GitHub이 맡음."""
    slot = now.minute // 10 % 6
    q = list(MAIN_Q) + [x for k, x in enumerate(SUB_Q) if k % 6 == slot]
    if runner == "pc":
        out = [("뉴스", f"https://news.google.com/rss/search?q={quote(x + ' when:30d')}&hl=ko&gl=KR&ceid=KR:ko", rss) for x in q]
        return out + ([("오르비", f"https://orbi.kr/search?q={quote(KW)}", lambda t, s: orbi(t))] if slot == 0 else [])
    out = [("뉴스", f"https://www.bing.com/news/search?q={quote(x)}&format=rss&setlang=ko&cc=KR&qft=sortbydate%3d%221%22", rss) for x in q]
    out += [(n, u, rss) for n, u in FEEDS]
    out += [("디시", "https://search.dcinside.com/post/q/" + quote(x).replace("%", "."), lambda t, s: dc(t)) for x in DC_Q[slot % 3::3]]
    if os.environ.get("NAVER_ID") and os.environ.get("NAVER_SECRET"):
        for k, n in (("blog", "블로그"), ("cafearticle", "카페"), ("kin", "지식인"), ("news", "뉴스")):
            for x in (KW, SUB_Q[now.hour * 6 % len(SUB_Q) + slot - len(SUB_Q)]):
                out.append((n, f"https://openapi.naver.com/v1/search/{k}.json?display=50&sort=date&query={quote(x)}", "naver"))
    return out


def collect(session, now, log=print, runner="gh"):
    """모두 물어보고 (글 목록, 성공한 곳, 실패한 곳)을 돌려줌."""
    def one(j):
        src, url, parse = j
        try:
            h = {"X-Naver-Client-Id": os.environ["NAVER_ID"], "X-Naver-Client-Secret": os.environ["NAVER_SECRET"]} if parse == "naver" else {}
            r = session.get(url, timeout=(8, 20), headers=h)
            r.raise_for_status()
            return naver(r.json(), src) if parse == "naver" else parse(r.content.decode("utf-8", "replace"), src)
        except Exception as e:
            return f"{src} {urlparse(url).netloc}: {type(e).__name__}"
    items, bad = [], []
    js = jobs(now, runner)
    with cf.ThreadPoolExecutor(6) as ex:
        for r in ex.map(one, js):
            bad.append(r) if isinstance(r, str) else items.extend(r)
    log(f"  넓게 찾기: {len(js)}번 물음 · 글 {len(items)}개 · 실패 {len(bad)}")
    for b in bad:
        log("   ", b)
    return items, len(js) - len(bad), bad


def words(t):
    return {w for w in re.findall(r"[가-힣A-Za-z0-9]{2,}", re.sub(r"[‘’“”'\"]", " ", t))}


def same(a, b):
    """제목이 거의 같은 기사(같은 보도자료를 여러 신문이 실은 것)."""
    a, b = words(a), words(b)
    n = len(a & b)
    return bool(a and b) and (n / len(a | b) >= .6 or (n >= 4 and n / min(len(a), len(b)) >= .6))


def grade(it, today, days=14):
    """now = 바로, day = 저녁 요약, no = 버림."""
    t, full = it["title"], it["title"] + " " + it["desc"]
    if NOISE.search(full) or any(b in it["link"] for b in BLOCK) or len(t) < 4:
        return "no"
    if it["date"] and it["date"] < (dt.date.fromisoformat(today) - dt.timedelta(days=days)).isoformat():
        return "no"
    if not it["date"]:
        return "no"
    if not EARLY.search(full):   # 조기취업으로 찾은 기사인데 제목엔 대학·정시만 있는 것(본문에 나옴)
        return "day" if it["src"] == "뉴스" and UNIV_RX.search(t) and re.search(r"정시|이월|추가\s?모집|경쟁률", t) else "no"
    if it["src"] in ("디시", "오르비", "카페", "블로그", "지식인") and not EARLY.search(t) and not SCHOOL.search(t):
        return "no"
    if re.search(r"성료|장관상|협약|맞손|수상|간담회|워크[숍샵]|캠프|개최", t) and not re.search(r"정시|추가\s?모집|이월|경쟁률", t):
        return "day"
    return "now"


def fresh(items, st, today, days=14):
    """처음 보는 글만 (등급, 글)로. st = {'seen': {주소: 날짜}, 'titles': [[날짜, 제목]]}"""
    seen, titles = st.setdefault("seen", {}), st.setdefault("titles", [])
    old = (dt.date.fromisoformat(today) - dt.timedelta(days=40)).isoformat()
    st["seen"] = seen = {k: v for k, v in seen.items() if v >= old}
    st["titles"] = titles = [x for x in titles if x[0] >= old][-400:]
    out = []
    for it in sorted(items, key=lambda i: i["date"], reverse=True):
        k = re.sub(r"^https?://(www\.|m\.)?", "", it["link"])[:180]
        if k in seen:
            continue
        g = grade(it, today, days)
        if g == "no":
            continue
        seen[k] = today
        if any(same(it["title"], t) for _, t in titles):
            continue
        titles.append([today, it["title"][:100]])
        out.append((g, it))
    return out


ICON = {"디시": "💬", "오르비": "💬", "카페": "💬", "지식인": "💬", "블로그": "📝"}
HOT = re.compile(r"ERICA|에리카|한국공학대|전남대|정시|추가\s?모집|이월|경쟁률", re.I)


def line(it, cut):
    d = f" ({int(it['date'][5:7])}/{int(it['date'][8:])})" if it["date"] else ""
    return f"{'⭐' if HOT.search(it['title']) else ICON.get(it['src'], '📰')} {cut(it['title'], 90)} — {cut(it['who'], 20)}{d}\n  <{it['link']}>"

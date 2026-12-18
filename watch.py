#!/usr/bin/env python3
"""입시 공지·경쟁률 감시 (GitHub Actions에서 10분마다 실행).

targets.txt 한 줄: 이름|주소|종류(notice 또는 ratio)[|kr]
  kr = 해외(GitHub) 접속이 막힌 곳 → 집 PC(RUNNER=pc)가 맡음. 진학어플라이 경쟁률도 PC.
웹후크: 환경 변수 DISCORD_WEBHOOK (없으면 메시지를 화면에만 찍고 state.json을 저장하지 않음)
MODE=test 이면 샘플 알림 1개만 보내고 끝.
"""
import datetime as dt
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import zipfile
from urllib.parse import urljoin, urlparse, unquote

import requests
from bs4 import BeautifulSoup

ROOT = os.path.dirname(os.path.abspath(__file__))
TARGETS = os.path.join(ROOT, "targets.txt")
RUNNER = (os.environ.get("RUNNER") or "gh").strip().lower()   # gh = GitHub Actions, pc = 집 PC
STATE = os.path.join(ROOT, "state_pc.json" if RUNNER == "pc" else "state.json")
REMOTE_STATE = "https://raw.githubusercontent.com/airplanesim/ipsi-alarm/main/state.json"
WEBHOOK = os.environ.get("DISCORD_WEBHOOK", "").strip()
if not WEBHOOK and os.path.exists(os.path.join(ROOT, "webhook.txt")):
    with open(os.path.join(ROOT, "webhook.txt"), encoding="utf-8-sig") as _f:
        WEBHOOK = _f.read().strip()
MODE = (os.environ.get("MODE") or "normal").strip().lower()
KST = dt.timezone(dt.timedelta(hours=9))
NOW = dt.datetime.now(KST)
TODAY = NOW.strftime("%Y-%m-%d")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
S = requests.Session()
S.headers.update({"User-Agent": UA, "Accept-Language": "ko-KR,ko;q=0.9"})

HOT = ["모집인원", "이월", "충원", "추가모집", "기회균형", "기초", "차상위", "조기취업형", "정시"]
PICK = ["기회균형", "기초생활", "차상위", "조기취업형", "스마트건축", "건축IT"]
RATIO_KEYS = ["기회균형", "기초", "차상위", "조기취업형"]
FILE_EXT = ("pdf", "xlsx", "xls", "hwp", "hwpx")
RATIO_LINK = re.compile(r"https?://[^\s\"'<>]*(?:jinhakapply\.com/RatioV1|uwayapply\.com)[^\s\"'<>]*", re.I)
VIEW_HINT = re.compile(r"view|read|detail|show|seq|idx|nttid|articleno|bbsno|boardno|[?&](no|num|uid|id)=", re.I)
MAX_SEEN = 600
MAX_NEW_DETAIL = 8
DISCORD_FILE_MAX = 10 * 1024 * 1024


def log(*a):
    print(f"[{dt.datetime.now(KST):%H:%M:%S}]", *a, flush=True)


# ---------------------------------------------------------------- 디스코드
def _chunks(text, n=2000):
    out, cur = [], ""
    for line in text.split("\n"):
        while len(line) > n:
            if cur:
                out.append(cur)
                cur = ""
            out.append(line[:n])
            line = line[n:]
        if len(cur) + len(line) + (1 if cur else 0) > n:
            out.append(cur)
            cur = line
        else:
            cur = cur + "\n" + line if cur else line
    if cur:
        out.append(cur)
    return out or [""]


def send(text, files=None):
    """text는 2000자 넘으면 나눠 보냄. files: [(이름, bytes)] 는 마지막 조각에 첨부."""
    parts = _chunks(text)
    if not WEBHOOK:
        log("(웹후크 없음 · 화면에만) ↓\n" + text + (f"\n[첨부 {len(files)}개]" if files else ""))
        return
    for i, part in enumerate(parts):
        last = i == len(parts) - 1
        for attempt in range(4):
            try:
                if last and files:
                    fs = {f"files[{k}]": (nm, data) for k, (nm, data) in enumerate(files)}
                    r = requests.post(WEBHOOK, data={"payload_json": json.dumps({"content": part}, ensure_ascii=False)},
                                      files=fs, timeout=60)
                else:
                    r = requests.post(WEBHOOK, data=json.dumps({"content": part}, ensure_ascii=False).encode("utf-8"),
                                      headers={"Content-Type": "application/json; charset=utf-8"}, timeout=30)
                if r.status_code == 429:
                    time.sleep(float(r.json().get("retry_after", 2)) + .5)
                    continue
                if r.status_code >= 400 and last and files:
                    log("첨부 전송 실패, 글만 다시 보냄:", r.status_code)
                    files = None
                    continue
                r.raise_for_status()
                break
            except requests.RequestException as e:
                log("디스코드 전송 오류:", e)
                time.sleep(2)
        time.sleep(.6)


def cut(s, n):
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


# ---------------------------------------------------------------- 받기
def decode(r):
    raw = r.content
    head = raw[:4096].decode("ascii", "ignore").lower()
    ct = r.headers.get("content-type", "").lower()
    if re.search(r"charset\s*=\s*[\"']?\s*(euc-kr|ks_c_5601|cp949|x-windows-949)", head + " " + ct):
        return raw.decode("cp949", "replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp949", "replace")


_LEG = {}


def legacy_session():
    """옛 암호 방식만 되는 학교 서버용(가천대 등): 보안 수준을 낮춘 연결."""
    if "s" not in _LEG:
        import ssl
        import urllib3
        from requests.adapters import HTTPAdapter
        urllib3.disable_warnings()

        class A(HTTPAdapter):
            def init_poolmanager(self, *a, **k):
                ctx = ssl.create_default_context()
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
                ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
                ctx.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
                try:
                    ctx.minimum_version = ssl.TLSVersion.TLSv1
                except Exception:
                    pass
                k["ssl_context"] = ctx
                return super().init_poolmanager(*a, **k)

        ss = requests.Session()
        ss.headers.update(S.headers)
        ss.mount("https://", A())
        _LEG["s"] = ss
    return _LEG["s"]


def fetch(url, timeout=40):
    last = None
    for attempt in range(2):
        try:
            r = S.get(url, timeout=(12, timeout), allow_redirects=True)
            r.raise_for_status()
            return r
        except requests.exceptions.SSLError as e:
            last = e  # 인증서 설정이 잘못된 학교 사이트(가천대·전남대 등): 검증 없이 다시
            try:
                r = legacy_session().get(url, timeout=(12, timeout), allow_redirects=True, verify=False)
                r.raise_for_status()
                return r
            except requests.RequestException as e2:
                last = e2
        except requests.RequestException as e:
            last = e
            time.sleep(3)
    raise last


_PW = {"ok": None}


def render(url):
    """requests로 글을 못 찾으면 브라우저로 그려서 HTML을 받음(필요할 때만 크로미움 설치)."""
    if RUNNER == "pc":
        return ""
    if _PW["ok"] is None:
        try:
            subprocess.run([sys.executable, "-m", "playwright", "install", "--with-deps", "chromium"],
                           check=True, capture_output=True, timeout=600)
            _PW["ok"] = True
        except Exception as e:
            log("Playwright 설치 실패:", e)
            _PW["ok"] = False
    if not _PW["ok"]:
        return ""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        try:
            pg = b.new_page(user_agent=UA, locale="ko-KR")
            pg.goto(url, wait_until="networkidle", timeout=60000)
            pg.wait_for_timeout(1500)
            return pg.content()
        finally:
            b.close()


# ---------------------------------------------------------------- 공지 목록
def clean(s):
    return re.sub(r"\s+", " ", s or "").strip()


def norm_link(link):
    """세션·페이지 번호 등 바뀌는 값은 빼고 비교."""
    link = re.sub(r";jsessionid=[^?#]*", "", link, flags=re.I)
    try:
        u = urlparse(link)
    except Exception:
        return link
    if not u.scheme.startswith("http"):
        return link
    q = [kv for kv in u.query.split("&") if kv and not re.match(r"(jsessionid|page|pageindex|pageno|cpage|currentpage|sid|_)=", kv, re.I)]
    return f"{u.netloc}{u.path}?{'&'.join(sorted(q))}"


# 글 번호가 onclick(자바스크립트)에 들어 있는 게시판: 목록 주소 → (번호 찾는 식, 상세 주소 틀, 제목 거르기)
RULES = [
    (r"admission\.gachon\.ac\.kr/admission/html/\w+/notice\.asp", r"viewData\('(\d+)'\)",
     "https://admission.gachon.ac.kr/admission/html/counsel/noticeView.asp?BOARD_IDX={id}", None),
    (r"(https?://[\w.]+)/bbs/board\.php\?bo_table=(\w+)", r"bo_table=\w+&(?:amp;)?wr_id=(\d+)",
     "{g1}/bbs/board.php?bo_table={g2}&wr_id={id}", None),
    (r"goerica\.hanyang\.ac\.kr/admission/html/(\w+)/notice\.asp", r"viewData\('(\d+)'\)",
     "https://goerica.hanyang.ac.kr/admission/html/{g1}/notice_view.asp?idx={id}", None),
    (r"kopo\.ac\.kr/(\w+)/board\.do\?menu=(\d+)", r"fn_board_detail\('(\d+)'\)",
     "https://www.kopo.ac.kr/{g1}/board.do?menu={g2}&mode=view&post={id}", r"\[입시\]"),
    (r"ipsi\.dju\.ac\.kr/enter/html/counsel/notice\.asp", r"viewBoardProcess\('(\d+)'\)",
     "https://ipsi.dju.ac.kr/enter/html/counsel/noticeView.asp?p_board_idx={id}", None),
    (r"ibsi\.hannam\.ac\.kr/adms5/intoschool/5_1\.asp", r"viewBoardProcess\('(\d+)'\)",
     "https://ibsi.hannam.ac.kr/adms5/intoschool/5_1_view.asp?p_board_idx={id}", None),
    (r"(https?://[^/]+/\w+/article/ATCL\w+)", r"article\.view\('(\d+)'\)", "{g1}/{id}", None),
    (r"(https?://www\.hanbat\.ac\.kr/bbs/BBSMSTR_\d+)/list\.do", r"fn_search_detail\('([A-Za-z0-9]+)'\)",
     "{g1}/view.do?nttId={id}", None),
]


def rule_posts(html, base):
    for pat, idre, tmpl, filt in RULES:
        m = re.search(pat, base)
        if not m:
            continue
        soup = BeautifulSoup(html, "lxml")
        for t in soup(["script", "style", "noscript"]):
            t.decompose()
        found = {}
        for el in soup.find_all(True):
            js = (el.get("onclick") or "") + " " + (el.get("href") or "")
            mm = re.search(idre, js)
            if not mm:
                continue
            title = clean(el.get_text(" ")) or clean(el.get("title"))
            title = re.sub(r"^(NEW|new|N)\s+|\s+(NEW|new|N)$", "", title)
            pid = mm.group(1)
            if len(title) > len(found.get(pid, "")):
                found[pid] = title
        g = {f"g{i}": v for i, v in enumerate(m.groups(), 1)}
        out = []
        for pid, title in found.items():
            if len(title) < 4 or (filt and not re.search(filt, title)):
                continue
            out.append({"title": title[:200], "link": tmpl.format(id=pid, **g)})
        return out, True
    if "BBS_SEQ" in html and "SUBJECT" in html:  # 경기과기대: 목록 JSON
        try:
            d = json.loads(html)
            lst = d.get("data", {}).get("list", [])
            m = re.search(r"MENU_ID=(\d+).*?SITE_NO=(\d+).*?BOARD_SEQ=(\d+)", base)
            root = re.match(r"https?://[^/]+", base).group(0)
            out = []
            for it in lst:
                t = clean(str(it.get("SUBJECT", "")))
                if it.get("LINK_URL_YN") == "Y" and it.get("LINK_URL"):
                    link = it["LINK_URL"]
                else:
                    link = (f"{root}/ipsi/cms/FrBoardCon/BoardView.do?MENU_ID={m.group(1)}&SITE_NO={m.group(2)}"
                            f"&BOARD_SEQ={m.group(3)}&BBS_SEQ={it.get('BBS_SEQ')}")
                if len(t) >= 4:
                    out.append({"title": t[:200], "link": link})
            if out:
                return out, True
        except Exception:
            pass
    if "__NEXT_DATA__" in html:  # 한국공학대 조기취업형(Next.js): 글 목록이 JSON으로 들어 있음
        root = base.split("?")[0].rstrip("/")
        out = [{"title": clean(t)[:200], "link": f"{root}/{i}"}
               for i, t in re.findall(r'"id":(\d+),"category":"\w+","title":"((?:[^"\\]|\\.)+)"', html)]
        if out:
            return out, True
    if "jf_viewArtcl" in html:  # K2Web 게시판(전남대·가천대·목포대 등)
        root = re.match(r"https?://[^/]+", base).group(0)
        soup = BeautifulSoup(html, "lxml")
        found = {}
        for el in soup.find_all(True):
            js = (el.get("onclick") or "") + " " + (el.get("href") or "")
            mm = re.search(r"jf_viewArtcl\(\s*'(\w+)'\s*,\s*'(\d+)'\s*,\s*'(\d+)'", js)
            if not mm:
                continue
            t = re.sub(r"\s*(새글|NEW|new)$", "", clean(el.get_text(" ")) or clean(el.get("title")))
            k = f"{root}/bbs/{mm.group(1)}/{mm.group(2)}/{mm.group(3)}/artclView.do"
            if len(t) > len(found.get(k, "")):
                found[k] = t
        out = [{"title": t[:200], "link": k} for k, t in found.items() if len(t) >= 4]
        if out:
            return out, True
    m = re.search(r"(https?://www\.ut\.ac\.kr/cop/bbs/BBSMSTR_\d+)/selectBoardList\.do", base)
    if m:  # 한국교통대: 보통 글은 <form>의 nttId + 제출 버튼 글자
        soup = BeautifulSoup(html, "lxml")
        found = {}
        for f in soup.find_all("form"):
            i = f.find("input", attrs={"name": "nttId"})
            s = f.find("input", attrs={"type": "submit"})
            if i and s and i.get("value") and clean(s.get("value")):
                found[i["value"]] = clean(s["value"])
        for a in soup.find_all("a", href=re.compile(r"nttId=\d+")):
            pid = re.search(r"nttId=(\d+)", a["href"]).group(1)
            t = clean(a.get_text(" "))
            if len(t) > len(found.get(pid, "")):
                found[pid] = t
        return [{"title": t[:200], "link": f"{m.group(1)}/selectBoardArticle.do?nttId={pid}"}
                for pid, t in found.items() if len(t) >= 4], True
    return [], False


def extract_posts(html, base):
    posts, ruled = rule_posts(html, base)
    if ruled:
        return posts
    soup = BeautifulSoup(html, "lxml")
    for t in soup(["script", "style", "noscript"]):
        t.decompose()
    groups = {}
    for a in soup.find_all("a"):
        title = clean(a.get_text(" ")) or clean(a.get("title"))
        title = re.sub(r"^(공지|NEW|new|N)\s+", "", title)
        if len(title) < 5:
            continue
        href = (a.get("href") or "").strip()
        oc = (a.get("onclick") or "").strip()
        if href.lower().startswith("javascript") or href in ("", "#"):
            js = href if href.lower().startswith("javascript") else oc
            if not re.search(r"\(\s*['\"]?\w", js):
                continue
            link = "js:" + re.sub(r"\s+", "", js)[:160]
            pattern = "js:" + re.sub(r"\(.*", "", js.split(":", 1)[-1]).strip()[:40]
        else:
            link = re.sub(r";jsessionid=[^?#]*", "", urljoin(base, href), flags=re.I)
            u = urlparse(link)
            pattern = u.netloc + u.path
            if not VIEW_HINT.search(href) and not VIEW_HINT.search(oc):
                continue
        anc = []
        p = a.parent
        while p is not None and len(anc) < 4 and p.name not in ("body", "[document]"):
            anc.append(p.name)
            p = p.parent
        sig = (tuple(anc), pattern)
        groups.setdefault(sig, []).append({"title": title[:200], "link": link})
    best = []
    for sig, items in groups.items():
        uniq = {norm_link(i["link"]) + "|" + i["title"]: i for i in items}
        items = list(uniq.values())
        if len(items) < 3:
            continue
        avg = sum(len(i["title"]) for i in items) / len(items)
        if avg < 8:
            continue
        if len(items) > len(best):
            best = items
    return best


def post_key(p):
    return p["title"] + "|" + norm_link(p["link"])


# ---------------------------------------------------------------- 본문·첨부
NAV_CLASS = re.compile(r"(gnb|lnb|snb|nav|menu|header|footer|quick|sitemap|breadcrumb|location|top_?banner)", re.I)


def body_text(soup, title):
    for t in soup(["script", "style", "noscript", "header", "footer", "nav", "aside"]):
        t.decompose()
    for t in soup.find_all(True, attrs={"class": NAV_CLASS}):
        t.decompose()
    for t in soup.find_all(True, attrs={"id": NAV_CLASS}):
        t.decompose()
    cand = None
    for el in soup.find_all(["div", "td", "article", "section"], attrs={"class": re.compile(r"view|cont|article|bbs|board|detail|txt", re.I)}):
        txt = el.get_text("\n")
        if len(clean(txt)) > 30 and (cand is None or len(txt) > len(cand)):
            cand = txt
    return cand if cand else soup.get_text("\n")


def fname_from(r, fallback):
    cd = r.headers.get("content-disposition", "")
    m = re.search(r"filename\*\s*=\s*[^']*''([^;]+)", cd, re.I)
    if m:
        return unquote(m.group(1))
    m = re.search(r'filename\s*=\s*"?([^";]+)"?', cd, re.I)
    if m:
        raw = m.group(1)
        for enc in ("utf-8", "cp949"):
            try:
                return unquote(raw.encode("latin-1").decode(enc))
            except (UnicodeDecodeError, UnicodeEncodeError):
                pass
        return unquote(raw)
    return fallback


def file_kind(name):
    m = re.search(r"\.(pdf|xlsx|xls|hwpx|hwp)\b", name.lower())
    return m.group(1) if m else ""


def file_lines(kind, data):
    text = ""
    try:
        if kind == "pdf":
            import pdfplumber
            with pdfplumber.open(io.BytesIO(data)) as pdf:
                out = []
                for pg in pdf.pages[:80]:
                    for tb in pg.extract_tables() or []:
                        for row in tb:
                            out.append(" | ".join(clean(c) for c in row if c))
                    out.append(pg.extract_text() or "")
                text = "\n".join(out)
        elif kind == "xlsx":
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
            out = []
            for ws in wb.worksheets:
                for row in ws.iter_rows(values_only=True):
                    out.append(" | ".join(str(c) for c in row if c not in (None, "")))
            text = "\n".join(out)
        elif kind == "xls":
            import xlrd
            wb = xlrd.open_workbook(file_contents=data)
            out = []
            for ws in wb.sheets():
                for i in range(ws.nrows):
                    out.append(" | ".join(str(c) for c in ws.row_values(i) if c not in (None, "")))
            text = "\n".join(out)
        elif kind == "hwp":
            with tempfile.NamedTemporaryFile(suffix=".hwp", delete=False) as f:
                f.write(data)
                path = f.name
            try:
                r = subprocess.run(["hwp5txt", path], capture_output=True, timeout=120)
                text = r.stdout.decode("utf-8", "replace")
            finally:
                os.unlink(path)
        elif kind == "hwpx":
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                out = []
                for n in sorted(z.namelist()):
                    if n.startswith("Contents/section") and n.endswith(".xml"):
                        xml = z.read(n).decode("utf-8", "replace")
                        out.append(re.sub(r"<[^>]+>", " ", re.sub(r"</hp:p>", "\n", xml)))
                text = "\n".join(out)
    except Exception as e:
        log("첨부 읽기 실패:", kind, e)
    return [clean(l) for l in text.split("\n") if clean(l)]


def pick_lines(lines, n=10):
    out = []
    for l in lines:
        if any(k in l for k in PICK) and l not in out:
            out.append(l)
            if len(out) >= n:
                break
    return out


def open_post(p, base):
    """새 글 본문: 🔥 판단용 본문, 첨부 [(이름,bytes,kind)], 경쟁률 링크."""
    info = {"body": "", "files": [], "ratio": [], "lines": []}
    if not p["link"].startswith("http"):
        return info
    r = fetch(p["link"])
    html = decode(r)
    info["ratio"] = sorted(set(m.group(0).replace("&amp;", "&") for m in RATIO_LINK.finditer(html)))
    soup = BeautifulSoup(html, "lxml")
    seen = set()
    for a in soup.find_all("a"):
        href = (a.get("href") or "").strip()
        txt = clean(a.get_text(" ")) or clean(a.get("title"))
        if not href or href.lower().startswith(("javascript", "#", "mailto")):
            continue
        hint = txt + " " + unquote(href)
        if not (file_kind(hint) or re.search(r"download|filedown|attach|getfile|fileid", href, re.I)):
            continue
        url = urljoin(p["link"], href)
        if url in seen or len(info["files"]) >= 5:
            continue
        seen.add(url)
        try:
            fr = S.get(url, timeout=60, stream=True, headers={"Referer": p["link"]})
            fr.raise_for_status()
            data = b""
            for chunk in fr.iter_content(65536):
                data += chunk
                if len(data) > 40 * 1024 * 1024:
                    break
            name = fname_from(fr, txt or os.path.basename(urlparse(url).path))
            kind = file_kind(name) or file_kind(txt)
            if not kind:
                continue
            if not file_kind(name):
                name = f"{name}.{kind}"
            info["files"].append((name, data, kind))
        except requests.RequestException as e:
            log("첨부 받기 실패:", url, e)
    info["body"] = body_text(soup, p["title"])
    lines = pick_lines([clean(l) for l in info["body"].split("\n") if clean(l)])
    for name, data, kind in info["files"]:
        for l in pick_lines(file_lines(kind, data)):
            if l not in lines:
                lines.append(l)
    info["lines"] = lines[:10]
    return info


# ---------------------------------------------------------------- 경쟁률
RATE = re.compile(r"(\d+(?:\.\d+)?)\s*:\s*1(?!\d)")


def num(s):
    s = re.sub(r"[^\d.]", "", s or "")
    try:
        return float(s) if s else None
    except ValueError:
        return None


def ratio_rows(html):
    soup = BeautifulSoup(html, "lxml")
    rows = {}
    page_ctx = clean(soup.title.get_text()) if soup.title else ""
    for tb in soup.find_all("table"):
        ctx = page_ctx + " " + (clean(tb.caption.get_text()) if tb.caption else "")
        for prev in tb.find_all_previous(string=True, limit=40):
            t = clean(prev)
            if 2 <= len(t) <= 80:
                ctx += " " + t
        table_hit = any(k in ctx for k in RATIO_KEYS)
        cols = {}
        for tr in tb.find_all("tr"):
            cells = [clean(c.get_text(" ")) for c in tr.find_all(["td", "th"])]
            if not cells:
                continue
            if any("경쟁률" in c for c in cells) and not RATE.search(" ".join(cells)):
                for i, c in enumerate(cells):
                    if "모집인원" in c or c in ("모집", "정원"):
                        cols["m"] = i
                    elif "지원" in c:
                        cols["a"] = i
                    elif "경쟁률" in c:
                        cols["r"] = i
                continue
            line = " | ".join(cells)
            if not (table_hit or any(k in line for k in RATIO_KEYS)):
                continue
            ri = None
            for i in range(len(cells) - 1, -1, -1):
                if RATE.search(cells[i]):
                    ri = i
                    break
            if ri is None:
                continue
            rate = float(RATE.search(cells[ri]).group(1))
            # 행 합치기(rowspan) 때문에 칸 위치가 어긋나므로 경쟁률 칸 바로 앞 숫자 칸 두 개 = 모집·지원
            ints = [num(c) for c in cells[:ri] if re.fullmatch(r"[\d,]+", c)]
            mo = ints[-2] if len(ints) >= 2 else None
            ap = ints[-1] if ints else None
            label = " ".join(c for c in cells if c and not re.fullmatch(r"[\d,.\s:]+", c) and not RATE.search(c))
            label = cut(label, 70) or f"행{len(rows) + 1}"
            key = label
            k = 2
            while key in rows:
                key = f"{label} ({k})"
                k += 1
            rows[key] = [mo, ap, rate]
    return rows


def fmt_ratio(label, v):
    mo, ap, rate = v
    mark = "🔥미달 " if rate < 1.0 else ("⚡근접 " if rate <= 1.5 else "")
    f = lambda x: "?" if x is None else (str(int(x)) if float(x).is_integer() else str(x))
    return f"- {mark}{cut(label, 40)}: {f(mo)}명/{f(ap)}명 {rate:.2f}:1"


# ---------------------------------------------------------------- 대상·상태
def read_targets():
    out = []
    with open(TARGETS, encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            p = [x.strip() for x in line.split("|")]
            if len(p) >= 2 and p[0] and p[1]:
                out.append({"name": p[0], "url": p[1], "kind": (p[2] if len(p) > 2 and p[2] else "notice").lower(),
                            "kr": len(p) > 3 and p[3].lower() == "kr"})
    return out


def is_kr(t):
    return bool(t.get("kr")) or "jinhakapply.com" in t["url"]


def remote_auto_ratio():
    """PC: GitHub 쪽이 공지에서 찾아 둔 경쟁률 주소를 가져옴."""
    try:
        r = requests.get(REMOTE_STATE, timeout=20)
        r.raise_for_status()
        return r.json().get("auto_ratio", [])
    except Exception as e:
        log("GitHub state.json 못 받음:", e)
        return []


def load_state():
    try:
        with open(STATE, encoding="utf-8") as f:
            s = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        s = {}
    s.setdefault("targets", {})
    s.setdefault("auto_ratio", [])
    s.setdefault("events", [])
    s.setdefault("daily", "")
    s.setdefault("init", False)
    return s


def save_state(s):
    if not WEBHOOK:
        log("웹후크가 없어 state.json은 저장하지 않습니다(시험 실행).")
        return
    s["events"] = [e for e in s["events"] if e > (NOW - dt.timedelta(days=2)).isoformat()]
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=1)


def tstate(s, name):
    t = s["targets"].setdefault(name, {})
    t.setdefault("seen", [])
    t.setdefault("fails", 0)
    t.setdefault("warned", "")
    t.setdefault("count", None)
    t.setdefault("rows", None)
    t.setdefault("err", "")
    return t


# ---------------------------------------------------------------- 실행
def check_notice(tg, st, s, first):
    html = decode(fetch(tg["url"]))
    posts = extract_posts(html, tg["url"])
    if not posts:
        log("  requests로 0개 → 브라우저로 다시:", tg["name"])
        rh = render(tg["url"])
        if rh:
            posts = extract_posts(rh, tg["url"])
    st["count"] = len(posts)
    log(f"  {tg['name']}: 글 {len(posts)}개")
    if not posts:
        raise RuntimeError("공지 글을 하나도 못 찾음")
    keys = [post_key(p) for p in posts]
    if not st["seen"] or first:
        st["seen"] = keys[:MAX_SEEN]
        return
    seen = set(st["seen"])
    new = [p for p, k in zip(posts, keys) if k not in seen]
    st["seen"] = (keys + [k for k in st["seen"] if k not in set(keys)])[:MAX_SEEN]
    if not new:
        return
    if len(new) > MAX_NEW_DETAIL:
        msg = f"🚨 [{tg['name']}] 새 글 {len(new)}개 (목록이 크게 바뀜)\n" + "\n".join(
            f"- {cut(p['title'], 60)}" for p in new[:15]) + f"\n{tg['url']}"
        send(msg)
        s["events"] += [NOW.isoformat()] * len(new)
        return
    for p in new:
        s["events"].append(NOW.isoformat())
        info = {"body": "", "files": [], "ratio": [], "lines": []}
        try:
            info = open_post(p, tg["url"])
        except Exception as e:
            log("  본문 열기 실패:", p["link"], e)
        hot = any(k in p["title"] or k in info["body"] for k in HOT)
        msg = f"{'🔥' if hot else '🚨'} [{tg['name']}] {cut(p['title'], 120)}"
        for l in info["lines"][:5]:
            msg += f"\n- {cut(l, 60)}"
        link = p["link"] if p["link"].startswith("http") else tg["url"]
        msg += f"\n{link}"
        files = [(n, d) for n, d, k in info["files"] if len(d) <= DISCORD_FILE_MAX][:5]
        send(msg, files)
        for ru in info["ratio"]:
            if ru not in [x["url"] for x in s["auto_ratio"]] and ru not in [t["url"] for t in read_targets()]:
                nm = f"{tg['name']} 경쟁률"
                if nm in [x["name"] for x in s["auto_ratio"]]:
                    nm = f"{nm} {len(s['auto_ratio']) + 1}"
                s["auto_ratio"].append({"name": nm, "url": ru, "kind": "ratio"})
                send(f"📊 [{tg['name']}] 경쟁률 페이지 발견 → 감시에 추가\n{ru}")


def check_ratio(tg, st, s, first):
    if "jinhakapply" in tg["url"]:
        time.sleep(5)  # 진학어플라이는 연속 요청하면 429로 막음
    rows = ratio_rows(decode(fetch(tg["url"])))
    st["count"] = len(rows)
    log(f"  {tg['name']}: 대상 행 {len(rows)}개")
    old = st["rows"]
    st["rows"] = rows
    if old is None or first:
        return
    changed = [k for k, v in rows.items() if old.get(k) != v]
    if not changed:
        return
    hot = any(rows[k][2] <= 1.5 for k in changed)
    msg = f"{'🔥' if hot else '🚨'} [{tg['name']}] 경쟁률 바뀜"
    for k in changed[:8]:
        msg += "\n" + fmt_ratio(k, rows[k])
    send(msg + f"\n{tg['url']}")


def sample():
    send("🔥 [테스트 대학교] 2027학년도 정시모집 추가모집(충원) 안내 — 샘플 알림\n"
         "- 기회균형전형 모집인원 이월 3명\n- 조기취업형 계약학과 스마트건축 2명 충원\n"
         "https://example.com/notice/view?id=123\n(이건 시험 메시지입니다. 정상이면 감시도 정상입니다.)")


def main():
    if MODE == "test":
        sample()
        return
    s = load_state()
    first = not s["init"]
    all_t = read_targets()
    auto = remote_auto_ratio() if RUNNER == "pc" else s["auto_ratio"]
    for a in auto:
        if a["url"] not in [t["url"] for t in all_t]:
            all_t.append(a)
    targets = [t for t in all_t if is_kr(t) == (RUNNER == "pc")]
    others = [t for t in all_t if is_kr(t) != (RUNNER == "pc")]
    report = []
    for tg in targets:
        st = tstate(s, tg["name"])
        fresh_target = (st["count"] is None)
        log("확인:", tg["name"], tg["url"])
        try:
            if tg["kind"] == "wait":
                # 아직 안 열린 경쟁률 페이지(주소를 미리 짐작해 둠): 404면 조용히, 열리면 한 번 알림
                r = S.get(tg["url"], timeout=(12, 40))
                if r.status_code == 404:
                    st["count"] = 0
                    log("  아직 안 열림")
                elif "정시" not in decode(r)[:3000]:
                    st["count"] = 0  # 열려 있지만 정시 페이지가 아님(편입학 등) → 무시
                    log("  정시 페이지 아님 → 무시")
                else:
                    r.raise_for_status()
                    if not st.get("open"):
                        st["open"] = True
                        send(f"📢 [{tg['name']}] 경쟁률 페이지가 열렸습니다\n{tg['url']}")
                    check_ratio(tg, st, s, False)
                if "jinhakapply" in tg["url"]:
                    time.sleep(5)
            elif tg["kind"] == "ratio":
                check_ratio(tg, st, s, first or fresh_target)
            else:
                check_notice(tg, st, s, first or fresh_target)
            st["fails"] = 0
            st["err"] = ""
        except Exception as e:
            st["fails"] += 1
            st["err"] = cut(str(e), 120)
            log("  실패:", tg["name"], st["err"])
        if tg["kind"] == "wait" and st["fails"] == 0:
            report.append(f"⏳ {tg['name']}: " + ("열림" if st.get("open") else "아직 안 열림(열리면 알림)"))
            continue
        ok = st["fails"] == 0 and (st["count"] or 0) > 0
        report.append(f"{'✅' if ok else '⚠️'} {tg['name']}: " +
                      (f"{st['count']}{'행' if tg['kind'] == 'ratio' else '개'}" if ok else f"0개 ({st['err'] or '못 읽음'})"))
        bad = st["fails"] >= 6 or (tg["kind"] == "notice" and st["count"] == 0)
        if bad and not first and st["warned"] != TODAY:
            st["warned"] = TODAY
            send(f"⚠️ [{tg['name']}] 못 읽는 중 (연속 실패 {st['fails']}회{' · ' + st['err'] if st['err'] else ''})\n{tg['url']}")
    names = {t["name"] for t in targets}
    s["targets"] = {k: v for k, v in s["targets"].items() if k in names}

    if first:
        where = "PC" if RUNNER == "pc" else "GitHub"
        other = "GitHub" if RUNNER == "pc" else "집 PC(켜져 있을 때)"
        send(f"📋 감시 목록 ({where} 담당)\n" + "\n".join(report) +
             ("\n" + "\n".join(f"{'☁️' if RUNNER == 'pc' else '🖥️'} {t['name']}: {other} 담당" for t in others) if others else ""))
        s["init"] = True
        s["daily"] = TODAY if NOW.hour >= 9 else ""
    elif NOW.hour >= 9 and s["daily"] != TODAY:
        s["daily"] = TODAY
        fails = sum(1 for t in targets if s["targets"][t["name"]]["fails"] > 0 or s["targets"][t["name"]]["count"] == 0)
        k = sum(1 for e in s["events"] if e > (NOW - dt.timedelta(hours=24)).isoformat())
        send(f"💚 {'PC 감시 ' if RUNNER == 'pc' else ''}정상 작동 — 대상 {len(targets)}개, 실패 {fails}개, 새 글 {k}개(24시간)")
    save_state(s)


if __name__ == "__main__":
    main()

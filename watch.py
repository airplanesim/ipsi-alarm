#!/usr/bin/env python3
"""입시 공지·경쟁률 감시 (GitHub Actions에서 10분마다 실행).

2027-01-03부터 조기취업형 계약학과만 알림(다른 전형·학교는 targets.txt에서 주석 처리, state의 기록은 그대로 둠).
targets.txt 한 줄: 이름|주소|종류[|kr]
  early = 조기취업형 전용 게시판 / notice = 입학처 게시판(제목·본문·첨부에 조기취업형이 있는 글만)
  page = 참여기업 현황 같은 한 쪽짜리(새로 생긴 줄을 알림) / find = 경쟁률 주소가 걸리는지 보는 첫 화면 / ratio, wait = 경쟁률
  kr = 해외(GitHub) 접속이 막힌 곳 → 집 PC(RUNNER=pc)가 맡음. 진학어플라이 경쟁률도 PC.
웹후크: 환경 변수 DISCORD_WEBHOOK (없으면 메시지를 화면에만 찍고 state.json을 저장하지 않음)
MODE=test 이면 샘플 알림 1개만 보내고 끝. MODE=probe 이면 모든 곳이 읽히는지 화면에만 찍고 끝(알림·저장 없음).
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

import early_search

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

PICK = ["조기취업", "계약학과", "참여기업", "스마트건축", "건축IT"]
RATIO_KEYS = ["조기취업", "계약학과"]
FILE_EXT = ("pdf", "xlsx", "xls", "hwp", "hwpx")
RATIO_LINK = re.compile(r"https?://[^\s\"'<>]*(?:jinhakapply\.com/RatioV1|uwayapply\.com)[^\s\"'<>]*", re.I)
VIEW_HINT = re.compile(r"view|read|detail|show|seq|idx|nttid|articleno|bbsno|boardno|[?&](no|num|uid|id)=", re.I)
# ---- 알림 등급(2026-12-18 개편): 바로 알림 / 하루 요약(저녁 8시) / 안 보냄
TIER1 = ("ERICA", "전남대", "한국공학대")   # 정시 지원할 곳: 자세히
WAITLIST = ()   # 수시 예비번호 학교(12-29 충원 끝)
TIER2 = ("가천대", "경일대", "순천향대", "선문대", "호서대", "한서대", "상명대", "청운대", "나사렛대", "명지전문대", "목포대", "동의대", "동의과학대", "한국기술교육대", "공주대", "남서울대", "백석", "혜전대", "충남도립대")
EARLY = re.compile(r"조기\s?취업|충남형\s?계약\s?학과|계약\s?학과")
# 전용 게시판에서 바로 알릴 글. 나머지(재학생 안내 등)는 저녁 요약
EARLY_HOT = re.compile(r"정시|모집|추가|이월|(참여|채용|협약)\s?기업|면접|합격|경쟁률|등록|설명회|입학|예비|요강|병역|서류|충원")
EARLY_IN = re.compile(r"재학생|기말|중간고사|수강|셔틀|통학|장학|자격증|학술제|수업|성적|여권|직무훈련|현장지도|휴학|복학|등록금")
NOT_MINE = re.compile(r"편입|대학원|전공\s?심화|교직원|입찰|위탁교육|시간제|유학생|고교\s?교사|교사\s?대상"
                      r"|복학|휴학|수강|기말|중간고사|재학생|자격증|셔틀|생활기록부|동의서|여권|역량강화|입학식|선행학습|입시비리")
FOREIGN = re.compile(r"재외국민|외국인")           # 신입학 일정과 같이 적힌 글(수시/재외국민 충원 일정)은 살림
KEYNEWS = re.compile(r"충원|추가\s?합격|추가\s?모집|자율\s?모집|미등록|이월|정시")
PROMO = re.compile(r"업무\s?협약|협약\s?체결|맞손|장관상|수상|성료|기자|언론|보도|캠프|체험|축제|박람회|견학|공모전|인터뷰|도전기|서포터즈|홍보대사|이벤트")
NEED = re.compile(r"기회\s?균[형등]|고른\s?기회|기초생활|차상위|사회\s?통합|사회\s?배려")   # 지원 가능한 전형
EXAM = re.compile(r"정시|추가\s?모집|자율\s?모집|이월|충원|추가\s?합격|미등록|예비\s?(번호|순위)|입시\s?결과|경쟁률|조기\s?취업|계약학과|참여\s?기업")
URGENT1 = re.compile(r"정시|추가\s?모집|자율\s?모집|이월|충원|추가\s?합격|미등록|모집\s?인원|선발\s?인원|참여\s?기업|기업\s?리스트")
URGENT_WL = re.compile(r"충원|추가\s?합격|예비|미등록|추가\s?모집|자율\s?모집|합격자\s?발표|정시")
URGENT2 = re.compile(r"추가\s?모집|자율\s?모집|이월")   # 12-24: 알림이 너무 많음 → 나머지 정시 글은 저녁 요약으로
# 이 두 학교는 전형 진행 소식(면접·합격·서류·등록)도 바로 알림. 수시·편입·대학원·외국인 글은 뺌
STEP_UNIV = ("ERICA", "전남대")
STEP_NEWS = re.compile(r"면접|1\s?단계|합격자\s?발표|(최종|추가|충원)\s?합격|서류\s?제출|등록\s?안내")
STEP_SKIP = re.compile(r"수시|편입|대학원|외국인|재외국민")
# 경쟁률 표에서 이 전공만 회사별로 보여 줌(적은 순서대로)
RATIO_DEPT = {"ERICA": ("건축IT융합전공", "스마트건축구조시공융합전공", "스마트ICT융합전공", "소재·부품융합전공", "로봇융합전공"),
              "전남대": ("스마트전기제어공학과", "스마트응용설계공학과", "스마트ICT융합공학과", "디지털융합정보학과"),
              "한국공학대": ("AI소프트웨어학과", "IT융합디자인공학과", "스마트전자공학과", "스마트그린소재공학과")}
# 수시 충원 합격자 조회(학교 공지 12-24 기준). 공주대·우송대는 게시판에 글을 안 올리고 조회 페이지만 바뀜 → 페이지의 'N차'를 봄
PASS_NEWS = re.compile(r"충원.*합격자?\s?발표|추가\s?합격자?\s?발표")
PASS_ROUND = re.compile(r"(\d+)\s*차\s*(?:충원|추가)|(?:충원|추가)\s*(?:합격자?)?\s*(\d+)\s*차|현재\s*차수\s*:?\s*(\d+)")
PASS_UNTIL = "2026-12-30"
PASS_INFO = {
    "공주대": {"see": "https://pims.jinhakapply.com/Pass/PassList.aspx?Code=A2C1C40ECB",
             "num": ("진학어플라이", "https://apply.jinhakapply.com/Common/ApplySuhum/1028108"),
             "due": {2: "12/27(일) 15:00", 3: "12/28(월) 20:00", 4: "12/29(화) 13:00", 5: "12/30(수) 16:00"}},
    "우송대": {"see": "https://trs02.uwayapply.com/038YK6BK4DVJVVVVVUKC54/login",
             "num": ("유웨이어플라이", "https://ipsi3.uwayapply.com/2027/susi2/woosong/1/service/applyer_print.htm"),
             "due": {2: "12/25(금) 13:00", 3: "12/26(토) 11:00", 4: "12/27(일) 11:00", 5: "12/28(월) 10:00", 6: "12/28(월) 16:00"}},
    "한밭대": {"see": "https://pims.jinhakapply.com/Pass/PassList.aspx?Code=219FD4D6EB",
             "num": ("진학어플라이", "https://apply.jinhakapply.com/Common/ApplySuhum/3004097"),
             "due": {2: "12/26(토) 16:00"}}}
DIGEST_HOUR = 20
APPLY_FROM, APPLY_LAST = "2027-01-04", "2027-01-07"   # 정시 원서 기간: 경쟁률을 자주 보냄
APPLY_FINAL = "2027-01-08"                         # 마감 다음 날까지는 최종 숫자가 바뀌면 바로 보냄
SUSI_UNTIL = "2027-01-29"                          # 이날 전의 충원 소식은 수시 것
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
    (r"ipsi\.dst\.ac\.kr/ipsi/CMS/Board/Board\.do\?mCode=(\w+)", r"mode=view&(?:amp;)?mgr_seq=\d+&(?:amp;)?board_seq=(\d+)",
     "https://ipsi.dst.ac.kr/ipsi/CMS/Board/Board.do?mCode={g1}&mode=view&mgr_seq=7&board_seq={id}", None),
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
    (r"ipsi\.deu\.ac\.kr/submenu\.do\?menuUrl=([^&]+)", r"pop_pass_open\('(\d+)'", "https://ipsi.deu.ac.kr/detail.do?menuUrl={g1}&board_seq={id}&pageNo=1", None),
    (r"(ipsi\.hoseo\.ac\.kr|www\.namseoul\.net)/submenu\.do\?menuurl=([^&]+)", r"pop_pass_open\('(\d+)'",
     "https://{g1}/detail.do?menuurl={g2}&board_seq={id}&pageNo=1", None),
    (r"(https://admission\.smu\.ac\.kr/_cheonan/board/bbs\.html)\?bbsid=(\w+)", r"mode=view&(?:amp;)?bltn_seq=(\d+)",
     "{g1}?bbsid={g2}&mode=view&bltn_seq={id}", None),
    (r"(https://www\.cnsu\.ac\.kr/entra/entrance-guide/notice)\.do", r"notice/(\d{4}-\d+)\.do", "{g1}/{id}.do", None),
    (r"(https?://[^/]+/\w+/na/ntt)/selectNttList\.do\?mi=(\d+)&bbsId=(\d+)", r"nttSn=(\d+)",
     "{g1}/selectNttInfo.do?nttSn={id}&bbsId={g3}&mi={g2}", None),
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
            if "nttInfoBtn" in (el.get("class") or []):   # 선문대·혜전대: 번호가 data-id에 있음
                js += f" nttSn={el.get('data-id')}"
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
            if "첨부물의 확장자" not in t and len(t) > len(found.get(pid, "")):
                found[pid] = t
        return [{"title": t[:200], "link": f"{m.group(1)}/selectBoardArticle.do?nttId={pid}"}
                for pid, t in found.items() if len(t) >= 4], True
    return [], False


def strip_views(t):
    """제목에 섞인 조회수를 뺌(볼 때마다 바뀌어 새 글로 착각함). 'Views 12 | 날짜 본문…'은 뒤를 통째로 자름."""
    m = re.search(r"\s+Views?\s*:?\s*[\d,]+(?=\s|$)", t)
    if m:
        return re.sub(r"^\d+\.\s+", "", t[:m.start()]).strip() or t
    return re.sub(r"\s*(?:조회수|조회|Hits?)\s*:?\s*[\d,]+(?=\s|$)", "", t).strip() or t


def extract_posts(html, base):
    posts = extract_posts0(html, base)
    for p in posts:
        p["title"] = strip_views(p["title"])
    return posts


def extract_posts0(html, base):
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


_FL = {}


def file_lines(kind, data):
    """첨부 글자 줄. 같은 파일을 두 번 읽지 않게 기억함."""
    k = (kind, hash(data))
    if k not in _FL:
        _FL[k] = file_lines0(kind, data)
    return _FL[k]


def file_lines0(kind, data):
    text = ""
    try:
        if kind == "pdf":
            import pdfplumber
            import pypdfium2
            doc = pypdfium2.PdfDocument(data)   # 글자는 빠른 방식으로, 표는 필요한 쪽만(느림)
            texts = []
            for i in range(min(len(doc), 120)):
                texts.append(doc[i].get_textpage().get_text_range())
            doc.close()
            want = [i for i, t in enumerate(texts) if len(texts) <= 3 or any(k in t for k in PICK)][:6]
            out = [l for t in texts for l in t.splitlines()]
            with pdfplumber.open(io.BytesIO(data), pages=[i + 1 for i in want] or [1]) as pdf:
                for pg in pdf.pages if want else []:
                    for tb in pg.extract_tables() or []:
                        for row in tb:
                            out.append(" | ".join(clean(c) for c in row if c))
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
        js = re.search(r"fn_egov_downFile\('(\w+)','(\d+)'\)", str(a))   # 한밭대 첨부
        if js:
            href = f"/cmm/fms/FileDown.do?atchFileId={js[1]}&fileSn={js[2]}"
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


def ratio_dept(name):
    """이 학교 경쟁률에서 볼 전공의 정규식(띄어쓰기 달라도 찾음). 없으면 None."""
    for univ, depts in RATIO_DEPT.items():
        if name.startswith(univ):
            return re.compile("|".join(map(dept_rx, depts)), re.I)
    return None


def dept_rx(dept):
    return r"\s*".join(map(re.escape, dept))


def span_cells(tr, spans):
    """세로로 합친 칸(rowspan)의 글자를 아래 줄에도 채움: 전공 이름이 첫 회사 줄에만 있는 표용."""
    out, col = [], 0
    def fill():
        nonlocal col
        while spans.get(col, (0, ""))[0] > 0:
            n, t = spans[col]
            spans[col] = (n - 1, t)
            out.append(t)
            col += 1
    for c in tr.find_all(["td", "th"]):
        fill()
        t = clean(c.get_text(" "))
        n = lambda k: int(c.get(k)) if str(c.get(k) or "").strip().isdigit() else 1
        out.append(t)
        for i in range(max(1, n("colspan"))):
            spans[col] = (n("rowspan") - 1, t if i == 0 else "")
            col += 1
    fill()
    return out


def ratio_rows(html, name=""):
    dept = ratio_dept(name)
    # 전남대(유웨이) 표는 lxml이 뒤쪽 표를 놓쳐서 html.parser로 읽음
    soup = BeautifulSoup(html, "html.parser" if dept else "lxml")
    rows = {}
    page_ctx = clean(soup.title.get_text()) if soup.title else ""
    for tb in soup.find_all("table"):
        if dept and tb.find("table"):
            continue  # 표 안에 표: 안쪽 표만 읽음(같은 줄이 두 번 나오지 않게)
        spans = {}
        ctx = page_ctx + " " + (clean(tb.caption.get_text()) if tb.caption else "")
        for prev in tb.find_all_previous(string=True, limit=40):
            t = clean(prev)
            if 2 <= len(t) <= 80:
                ctx += " " + t
        table_hit = any(k in ctx for k in RATIO_KEYS)
        cols = {}
        for tr in tb.find_all("tr"):
            cells = span_cells(tr, spans) if dept else [clean(c.get_text(" ")) for c in tr.find_all(["td", "th"])]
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
            if not (table_hit or any(k in line for k in RATIO_KEYS) or (dept and dept.search(line))):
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
            label = cut(label, 140 if dept else 70) or f"행{len(rows) + 1}"
            key = label
            k = 2
            while key in rows:
                key = f"{label} ({k})"
                k += 1
            rows[key] = [mo, ap, rate]
    return rows


def tier(name):
    if name.startswith(TIER1):
        return 1
    if name.startswith(WAITLIST):
        return "wl"
    return 2 if name.startswith(TIER2) else 3


def is_old(title):
    """지난 학년도 글인지."""
    return bool(re.search(r"20(?:1\d|2[0-6])\s?학년도|20(?:1\d|2[0-5])-\d", title)) and "2027" not in title


def is_step_news(name, title):
    """ERICA·전남대의 면접·합격자 발표·서류제출·등록 안내 글인지."""
    if not name.startswith(STEP_UNIV) or not STEP_NEWS.search(title):
        return False
    if is_old(title) or re.search(r"2028\s?학년도", title):
        return False
    if "정시" not in title and STEP_SKIP.search(re.sub(r"신[·,/\s]*편입", "", title)):
        return False
    # 생활기록부·동의서는 합격자 서류제출 안내에도 나오는 말이라 거르지 않음
    return "정시" in title or not NOT_MINE.search(re.sub(r"생활기록부|동의서|신[·,/\s]*편입", "", title))


def grade_of(name, title):
    """now = 바로 알림, day = 하루 요약, no = 안 보냄."""
    if is_step_news(name, title) and not (PROMO.search(title) and "합격" not in title):
        return "now"
    if "정시" not in title and re.search(r"신[·,/\s]*편입", title) is None and NOT_MINE.search(title):
        return "no"
    if (FOREIGN.search(title) and not KEYNEWS.search(title)) or (PROMO.search(title) and not re.search(r"모집\s?(요강|인원)|추가\s?모집|정시|합격", title)):
        return "no"
    t = tier(name)
    if t != "wl" and not re.search(r"정시|이월|추가\s?모집|자율\s?모집", title):
        # 수시는 끝남: WAITLIST 학교만 남김. 1월 말 전 '충원'은 수시 충원
        if "수시" in title or (TODAY < SUSI_UNTIL and re.search(r"충원\s?합격|추가\s?합격|미등록\s?충원|예비\s?(번호|순위)", title)):
            return "no"
    rx = {1: URGENT1, "wl": URGENT_WL, 2: URGENT2}.get(t)
    old = is_old(title)
    if rx and (rx.search(title) or (t in (1, 2) and NEED.search(title) and "수시" not in title)) and not old and not re.search(r"생활기록부|특기자|체육특기", title):
        return "now"
    if t == 1 and re.search(r"조기\s?취업|계약학과", title) and "수시" not in title and not old:
        return "now"  # 1순위 대학 조기취업형: 면접·서류 안내도 바로
    if old or re.search(r"2028\s?학년도", title):
        return "no"
    # 수시는 끝났으므로 충원·예비번호·경쟁률 소식만 남김(면접·실기·문서등록·장학·기숙사는 안 보냄)
    if re.search(r"면접|실기|논술|장학|기숙|박람회|설명회|예비대학|수험표|응시", title) and not KEYNEWS.search(title):
        return "no"
    return "day" if EXAM.search(title) or NEED.search(title) or (rx and rx.search(title)) else "no"


def early_grade(title):
    """조기취업형 전용 게시판 글: now = 바로, day = 저녁 요약, no = 지난 학년도."""
    if is_old(title) or re.search(r"2028\s?학년도", title):
        return "no"
    if (EARLY_IN.search(title) or PROMO.search(title)) and not re.search(r"정시|추가\s?모집|이월|경쟁률", title):
        return "day"
    if "수시" in title and not re.search(r"정시|이월|추가\s?모집", title):
        return "day"   # 수시는 끝남
    return "now" if EARLY_HOT.search(title) else "day"


def has_early(info):
    """본문·첨부에 조기취업형 이야기가 있는지. 메뉴에 걸린 '사업단' 링크 글자는 셈하지 않음."""
    rx = re.compile(r"조기\s?취업|충남형\s?계약|충남\s?RISE")
    lines = [clean(l) for l in info["body"].split("\n")]
    for n, d, k in info["files"]:
        lines += [n] + file_lines(k, d)
    return any(rx.search(l) and not re.search(r"^.{0,30}(사업단|홈페이지|바로가기|계약학과)$", l) for l in lines)


def unread(title, info):
    """정시 인원·요강·추가모집 글인데 첨부를 하나도 못 읽었으면 놓치지 않게 알림."""
    return bool(re.search(r"정시.*(인원|요강|이월)|추가\s?모집", title)) and not any(len(file_lines(k, d)) > 5 for _, d, k in info["files"])


def mixed_skip(title):
    """입학처 게시판 글 가운데 열어 볼 필요도 없는 것."""
    if is_old(title) or re.search(r"2028\s?학년도", title):
        return True
    if EARLY.search(title) or re.search(r"참여\s?기업", title):
        return False
    t = re.sub(r"신[·,/\s]*편입", "", title)
    return bool(NOT_MINE.search(t) or FOREIGN.search(t) or PROMO.search(t) or ("수시" in t and "정시" not in t and "이월" not in t))


def judge(cut_grade):
    """내 내신과 작년 합격 내신 비교(낮을수록 좋은 등급). 내 정보가 없으면 빈칸."""
    return _verdict(me_data().get("naesin"), cut_grade)


def _verdict(mine, cut_grade):
    try:
        d = float(mine) - float(cut_grade)
    except (TypeError, ValueError):
        return ""
    return " → " + ("🟢 여유" if d <= -.3 else "🟡 적정" if d <= .3 else "🟠 도전" if d <= 1 else "🔴 어려움")


def past_lines(name, text=""):
    """작년 입시 결과(grades.json: 공개 자료). 글에 학과 이름이 있으면 그 학과만."""
    try:
        with open(os.path.join(ROOT, "grades.json"), encoding="utf-8") as f:
            rows = [g for g in json.load(f) if name.startswith(g["univ"])]
    except (FileNotFoundError, json.JSONDecodeError, KeyError):
        return []
    flat = re.sub(r"[·\s]|학과|전공", "", text)
    hit = [g for g in rows if re.sub(r"[·\s]|학과|전공", "", g["dept"]) in flat]
    def v(g):
        if g.get("low"):
            return " → 🟢 작년 정시 미달"
        me = me_data()
        if g.get("sat") is not None:   # 정시 수능 등급 컷(대개 상위 2개 영역)과 내 상위 2개 영역 평균 등급
            return _verdict(me.get("sat2", me.get("suneung")), g["sat"])
        if g.get("pct") is not None and me.get("pct2") is not None:   # 백분위 컷과 내 추정 백분위(높을수록 좋음)
            d = float(g["pct"]) - float(me["pct2"])
            return " → " + ("🟢 여유" if d <= -5 else "🟡 적정" if d <= 3 else "🟠 도전" if d <= 10 else "🔴 어려움")
        return judge(g.get("grade"))
    return [f"- {g['dept']}: {g['text']}{v(g)}" for g in (hit or rows)[:8]]


def me_data():
    """내 정보(내신·수능·예비번호): GitHub는 비밀값 MINE_JSON, PC는 me.json. 코드·state·공개 로그엔 안 남김."""
    raw = os.environ.get("MINE_JSON", "").strip()
    try:
        if raw:
            d = json.loads(raw)
        else:
            with open(os.path.join(ROOT, "me.json"), encoding="utf-8") as f:
                d = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    return {"mine": d} if isinstance(d, list) else d


def my_waits():
    return me_data().get("mine", [])


def _flat(x):
    return re.sub(r"[·\s]", "", x or "")


def is_my_dept(m, line):
    """'도시공학'이 '도시공학과'·'도시공학전공' 줄에서도 찾아지게 끝말을 떼고 비교."""
    return re.sub(r"(학과|학부|전공|학|과)$", "", _flat(m["dept"])) in _flat(line)


YROW = re.compile(r"(20[12]\d)\D{0,6}?(\d{1,3})\D{1,6}?(\d{1,3})\s*$")


def my_head(m):
    """내 학과 한 줄. 번호가 줄었으면 처음 번호와 빠진 인원도."""
    f, n = m.get("first", m["no"]), m["no"]
    kind = " ".join(x for x in (m.get("type"), m.get("track")) if x)
    return f"📌 {m['dept']} {kind} · 내 예비 {n}번" + (f" (처음 {f}번 → {f - n}명 빠짐)" if f > n else "")


def hist_lines(m, yrs):
    """yrs: {연도: (모집, 예비 몇 번까지 합격)}. 학교 자료는 처음 받은 번호 기준이라 처음 번호와 비교."""
    f = m.get("first", m["no"])
    mx, mn = max(b for a, b in yrs.values()), min(b for a, b in yrs.values())
    n = len(yrs)
    v = (f"🟢 지난 {n}년 모두 {f}번까지 붙음" if f <= mn else f"🟡 해마다 다름(많이 돈 해는 {mx}번까지)" if f <= mx
         else (f"🔴 지난 {n}년 중 가장 많이 돈 해도 {mx}번" if n > 1 else f"🔴 작년엔 {mx}번까지") + " → 어려움")
    return "\n".join([f"- {k}학년도: 모집 {a}명 · 예비 {b}번까지 합격" for k, (a, b) in sorted(yrs.items())] + [v])


def mine_msg(univ, title, link, lines):
    """첨부·본문 줄 가운데 내 학과 줄만 골라 읽기 쉽게. 없으면 None."""
    out = []
    for m in [m for m in my_waits() if univ.startswith(m["univ"])]:
        hit = [l for l in lines if is_my_dept(m, l) and (not m.get("type") or m["type"] in l)]
        if not hit:
            continue
        yrs = {}
        for l in hit:
            y = YROW.search(l.replace("|", " "))
            if y and (not m.get("track") or m["track"] in l):
                yrs[y.group(1)] = (int(y.group(2)), int(y.group(3)))
        out.append(my_head(m) + "\n" + (hist_lines(m, yrs) if yrs else "\n".join(f"- {cut(l, 90)}" for l in hit[:6])))
    if not out:
        return None
    return f"🎯 [{univ}] 내 학과 소식 — {cut(title, 80)}\n" + "\n\n".join(out) + f"\n{link}"


def pass_info(name):
    return next((v for u, v in PASS_INFO.items() if name.startswith(u)), None)


def pass_msg(univ, rnd):
    """N차 충원 합격자 발표 알림: 조회·수험번호 링크 + 내 학과별 지난해 순위."""
    i = PASS_INFO[univ]
    out = [f"🔔 [{univ}] {rnd}차 충원 합격자 발표됨! 지금 확인", f"✅ 합격 조회: {i['see']}",
           f"🔎 수험번호 찾기({i['num'][0]}): <{i['num'][1]}>"]
    if rnd in i["due"]:
        out.append(f"⏰ 합격이면 {i['due'][rnd]}까지 등록")
    for m in [m for m in my_waits() if univ.startswith(m["univ"])]:
        out.append("\n" + my_head(m) + ("\n" + hist_lines(m, m["hist"]) if m.get("hist") else ""))
    return "\n".join(out)


def page_round(html):
    """조회 페이지에 적힌 가장 큰 충원 차수. 최초 합격만 있으면 0."""
    t = clean(BeautifulSoup(html, "lxml").get_text(" "))
    if "합격자" not in t:
        raise RuntimeError("합격자 조회 페이지가 아님")
    return max([int(next(g for g in m.groups() if g)) for m in PASS_ROUND.finditer(t)] or [0])


def check_pass(tg, st, first):
    """차수가 올라가면 한 번 알림. 처음 볼 때는 기억만 함."""
    rnd = page_round(decode(fetch(tg["url"])))
    st["count"] = 1
    log(f"  {tg['name']}: {rnd}차")
    old = st.get("round")
    if old is not None and not first and rnd > old:
        send(pass_msg(next(u for u in PASS_INFO if tg["name"].startswith(u)), rnd))
    st["round"] = max(rnd, old or 0)


def pass_covers(s, name, title):
    """'N차 충원 합격자 발표' 글은 조회 페이지 알림이 맡음(같은 소식 두 번 방지). 조회 페이지를 못 읽는 중이면 글로 알림."""
    st = s["targets"].get(f"{name.split()[0]} 충원 조회", {})
    return bool(PASS_NEWS.search(title)) and TODAY <= PASS_UNTIL and st.get("round") is not None and not st.get("fails")


def check_mine(tg, s, first):
    """PC: 예비번호가 있는 학교 게시판의 새 글에서 내 학과 줄을 찾아 따로 알림."""
    st = s.setdefault("mine", {}).setdefault(tg["name"], {"seen": []})
    html = decode(fetch(tg["url"]))
    posts = extract_posts(html, tg["url"])
    keys = [post_key(p) for p in posts]
    if not st["seen"] or first:
        st["seen"] = keys[:MAX_SEEN]
        return
    seen = set(st["seen"])
    new = [p for p, k in zip(posts, keys) if k not in seen][:MAX_NEW_DETAIL]
    st["seen"] = (keys + [k for k in st["seen"] if k not in set(keys)])[:MAX_SEEN]
    for p in new:
        g = grade_of(tg["name"], p["title"])
        if g == "no" or pass_covers(s, tg["name"], p["title"]):
            continue
        link = p["link"] if p["link"].startswith("http") else tg["url"]
        info = {"body": "", "files": []}
        try:
            info = open_post(p, tg["url"])
        except Exception as e:
            log("  내 학과: 본문 열기 실패", e)
        lines = [clean(l) for l in info["body"].split("\n") if clean(l)]
        for n, d, k in info["files"]:
            lines += file_lines(k, d)
        msg = mine_msg(tg["name"], p["title"], link, lines)
        if not msg and g == "now":   # 내 학과 줄이 없으면 제목만 짧게
            i = pass_info(tg["name"]) if re.search(r"충원|추가\s?합격|합격자", p["title"]) else None
            msg = f"🔴 [{tg['name']}] {cut(p['title'], 120)}\n{link}" + (f"\n✅ 합격 조회: <{i['see']}>\n🔎 수험번호 찾기({i['num'][0]}): <{i['num'][1]}>" if i else "")
        log("  내 학과:", "보냄" if msg else "없음", cut(p["title"], 50))
        if msg:
            send(msg)


# 학교가 발표한 공개 일정(12-21 기준). 내 예비번호는 me_data()에서 붙임
DDAY = [("2027-01-04", "전남대·한국공학대 정시 원서 접수 시작(전남대 9시)"),
        ("2027-01-04", "명지전문대 조취계 원서 접수 시작(1/20 21시까지)"),
        ("2027-01-05", "ERICA 원서 접수 시작 10시"),
        ("2027-01-07", "ERICA·전남대·한국공학대 원서 접수 마지막 날(18시) → 결제하면 취소 불가"),
        ("2027-01-08", "ERICA·전남대·한국공학대 서류 제출 마감(해당자만)"),
        ("2027-01-13", "한국공학대 면접 시간·장소 공고"),
        ("2027-01-15", "한국공학대 면접"),
        ("2027-01-15", "전남대 면접 시간·장소 안내 15시"),
        ("2027-01-20", "전남대 면접(여수캠퍼스)"),
        ("2027-01-20", "명지전문대 조취계 원서 마감 21시"),
        ("2027-01-22", "ERICA 1단계 합격자 발표 18시"),
        ("2027-01-28", "전남대 합격자 발표 15시"),
        ("2027-01-29", "ERICA 조취계 면접(하루만)"),
        ("2027-02-04", "ERICA 최종 합격자 발표 18시"),
        ("2027-02-05", "한국공학대 합격자 발표(이날 이전)"),
        ("2027-02-10", "합격자 등록(2/10~12)", "2027-02-12"),
        ("2027-02-13", "충원 합격 발표 시작 → 모르는 번호도 꼭 받기", "2027-02-18"),
        ("2027-02-19", "조취계 추가모집(2/19~26)", "2027-02-26")]   # (시작일, 내용[, 끝나는 날])


def dday_msg():
    """아침 한 번: 오늘 할 일 + 다음 일정까지 D-n. 12-22 ~ 2-26만."""
    if not ("2026-12-22" <= TODAY <= "2027-02-26"):
        return None
    d0 = dt.date.fromisoformat(TODAY)
    today = [t for d, t, *end in DDAY if d <= TODAY <= (end[0] if end else d)]
    days = sorted({x[0] for x in DDAY if x[0] > TODAY})[:2]      # 다음 이틀치(같은 날 일정이 둘이면 둘 다)
    nxt = [x[:2] for x in DDAY if x[0] in days]
    if not today and (not days or (dt.date.fromisoformat(days[0]) - d0).days > 1):
        return None   # 오늘·내일 일정이 없으면 안 보냄
    out = [f"🗓️ 조취계 할 일 {d0.month}/{d0.day}"]
    out += [f"📌 오늘: {t}" for t in today] or ["📌 오늘은 발표 일정 없음"]
    out += [f"⏳ D-{(dt.date.fromisoformat(d) - d0).days} {int(d[5:7])}/{int(d[8:])}: {t}" for d, t in nxt]
    w = my_waits()
    if w and TODAY <= "2026-12-29":
        out.append("🎫 내 예비: " + " · ".join(f"{m['univ']} {m['dept']} {(m.get('type', '') + ' ' + m.get('track', '')).strip()} {m['no']}번" for m in w))
        out.append("⚠️ 충원 합격하면 등록 안 해도 정시·추가모집 못 넣음")
    return "\n".join(out)


def gh_does_mine():
    """PC: GitHub 쪽 state에 'mine'이 있으면 GitHub가 내 학과 알림을 맡는 중 → PC는 kr 학교만(중복 방지)."""
    try:
        r = requests.get(REMOTE_STATE, timeout=20)
        return "mine" in r.json()
    except Exception:
        return False


def apply_gap():
    """원서 기간이면 경쟁률을 보낼 간격(분), 아니면 None. 0 = 바뀌면 바로."""
    if APPLY_FROM <= TODAY < APPLY_LAST:
        return 180
    if TODAY == APPLY_LAST:
        return 60 if NOW.hour < 13 else 10 if NOW.hour < 18 else 0
    return 0 if TODAY == APPLY_FINAL else None


def gap_passed(sent_at, gap):
    """보낸 지 gap분이 지났는지. 10분마다 도는 시각이 조금 흔들려도 한 번 건너뛰지 않게 여유를 둠(최대 5분, 짧은 간격은 20%)."""
    return (NOW - dt.datetime.fromisoformat(sent_at)).total_seconds() >= gap * 60 - min(300, gap * 60 * .2)


def dept_rows(name, rows):
    """ERICA·전남대: 정해 둔 전공의 회사 줄만(소계 빼고). 다른 학교이거나 못 찾으면 빈 목록."""
    rx = ratio_dept(name)
    return [k for k in rows if rx.search(k) and not re.search(r"소계|합계|총계", k)] if rx else []


def co_key(co):
    """회사 이름 비교용: (주)·띄어쓰기 빼고 이엔씨/이앤씨 표기를 하나로."""
    return re.sub(r"[(（][주유][)）]|㈜|주식회사|\s", "", co).replace("이엔씨", "이앤씨")


def co_name(name, label):
    m = ratio_dept(name).search(label)
    return re.sub(r"^\S*\s*", "", label[m.end():]) or label      # 전공 칸 뒤 = 회사 이름


def is_pick(co):
    return co_key(co) in map(co_key, me_data().get("picks", []))


def companies():
    """회사 이름 → [하는 일, 2027 수시 경쟁률]. 공개 자료만 담음."""
    with open(os.path.join(ROOT, "companies.json"), encoding="utf-8") as f:
        return {co_key(k): v for k, v in json.load(f).items()}


def fmt_company(name, label, v, info):
    mo, ap, rate = v
    co = co_name(name, label)
    f = lambda x: "?" if x is None else str(int(x))
    mark = ""
    if name.startswith("ERICA") and mo and ap is not None:
        mark = " ✅ 4배수 안" if ap <= mo * 4 else " ⚠️ 4배수 초과"
    job, early = info.get(co_key(co), ["", None])
    more = " · ".join(filter(None, [job, f"수시 {early:g}:1" if early is not None else ""]))
    return f"{'⭐' if is_pick(co) else '-'} {cut(co, 40)}: 모집 {f(mo)}명 · 지원 {f(ap)}명 · {rate:.2f}:1{mark}" + (f"\n  └ {more}" if more else "")


def ratio_msg(name, rows, keys, n=12):
    mine = dept_rows(name, rows)
    if mine:   # 바뀐 회사만이 아니라 전부, 고른 회사 먼저
        out, info = [], companies()
        for d in next(d for u, d in RATIO_DEPT.items() if name.startswith(u)):
            ks = sorted([k for k in mine if re.search(dept_rx(d), k, re.I)], key=lambda k: (not is_pick(co_name(name, k)), rows[k][2]))
            if ks:
                out += [f"🏢 {d} {len(ks)}곳"] + [fmt_company(name, k, rows[k], info) for k in ks]
        return "\n".join(out)
    keys = sorted(keys, key=lambda k: rows[k][2])
    out = [fmt_ratio(k, rows[k]) for k in keys[:n]]
    return "\n".join(out + ([f"- 그 밖에 {len(keys) - n}개"] if len(keys) > n else []))


def add_digest(s, name, title, link):
    if not any(d["n"].split()[0] == name.split()[0] and d["t"] == title for d in s["digest"]):
        s["digest"].append({"n": name, "t": title, "l": link})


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
                            "kr": len(p) > 3 and p[3].lower() == "kr",
                            "only": [w.strip() for w in p[4].split(",") if w.strip()] if len(p) > 4 else []})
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


def merge_auto(remote, own):
    """PC: GitHub이 찾은 경쟁률 주소 + PC가 찾은 주소(주소가 같으면 하나만). PC가 찾은 것은 PC가 감시(kr)."""
    for a in own:
        a["kr"] = True      # 예전에 kr 없이 저장된 것도 같이 고침
    out, urls = [], set()
    for a in remote + own:
        u = re.sub(r"^https?://", "", a["url"]).rstrip("/")
        if u in urls:
            continue
        urls.add(u)
        nm, k = a["name"], 2
        while nm in [x["name"] for x in out]:   # 상태를 이름으로 저장하므로 이름이 겹치면 안 됨
            nm = f"{a['name']} ({k})"
            k += 1
        out.append(dict(a, name=nm))
    return out


def load_state():
    try:
        with open(STATE, encoding="utf-8") as f:
            s = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        s = {}
    s.setdefault("targets", {})
    s.setdefault("auto_ratio", [])
    s.setdefault("digest", [])
    s.pop("events", None)
    s.setdefault("daily", "")
    s.setdefault("init", False)
    return s


def save_state(s):
    if not WEBHOOK:
        log("웹후크가 없어 state.json은 저장하지 않습니다(시험 실행).")
        return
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
        for p in posts:   # 새로 넣은 게시판: 이미 올라와 있는 이번 정시 글은 모아서 한 번 알려 줌
            if "2027" in p["title"] and re.search(r"정시|추가\s?모집|이월", p["title"]) and not mixed_skip(p["title"]) and (tg["kind"] == "early" or EARLY.search(p["title"]) or "참여기업" in p["title"]):
                s.setdefault("kick", []).append(f"- [{tg['name']}] {cut(p['title'], 80)}\n  <{p['link'] if p['link'].startswith('http') else tg['url']}>")
        return
    seen = set(st["seen"])
    new = [p for p, k in zip(posts, keys) if k not in seen]
    st["seen"] = (keys + [k for k in st["seen"] if k not in set(keys)])[:MAX_SEEN]
    if tg.get("only"):  # 홍보 기사가 섞인 게시판: 제목에 입시 단어가 있는 글만 알림
        for p in new:
            if not any(w in p["title"] for w in tg["only"]):
                log("  알림 안 함(입시 단어 없음):", cut(p["title"], 60))
        new = [p for p in new if any(w in p["title"] for w in tg["only"])]
    if not new:
        return
    burst = []
    for p in new:
        link = p["link"] if p["link"].startswith("http") else tg["url"]
        info = None
        if tg["kind"] == "early":
            g = early_grade(p["title"])
        elif mixed_skip(p["title"]):
            g = "no"
        else:   # 입학처 글: 제목에 없으면 본문·첨부까지 열어서 조기취업형이 있는지 봄
            hit = bool(EARLY.search(p["title"]) or re.search(r"참여\s?기업", p["title"]))
            if not hit and len(new) <= MAX_NEW_DETAIL:
                try:
                    info = open_post(p, tg["url"])
                    hit = has_early(info) or unread(p["title"], info)
                except Exception as e:
                    log("  본문 열기 실패:", p["link"], e)
                    hit = "정시" in p["title"] or "추가모집" in p["title"]   # 못 열었으면 놓치지 않게 알림
            g = "now" if hit else "no"
        if g == "now":   # 같은 학교가 같은 글을 게시판 두 곳(또는 위쪽 고정)에 올린 것은 한 번만
            told, k = s.setdefault("told", []), tg["name"].split()[0] + "|" + re.sub(r"^\[공지\]|\s|새글$", "", p["title"])[:80]
            if k in told:
                g = "no"
            else:
                s["told"] = (told + [k])[-300:]
        log("  새 글:", {"now": "바로", "day": "요약", "no": "안 보냄"}[g], cut(p["title"], 60))
        if g == "no":
            continue
        if g == "day":
            add_digest(s, tg["name"], cut(p["title"], 70), link)
        if g == "now" and WEBHOOK and any(tg["name"].startswith(m["univ"]) for m in my_waits()):
            g = "mine"   # 내 예비 학교는 check_mine이 한 번만 보냄
        if len(new) > MAX_NEW_DETAIL:  # 목록이 크게 바뀜: 하나씩 열지 않고 한 번에
            if g == "now":
                burst.append(f"- {cut(p['title'], 70)}\n  <{link}>")
            continue
        if info is None:
            info = {"body": "", "files": [], "ratio": [], "lines": []}
            try:
                info = open_post(p, tg["url"])
            except Exception as e:
                log("  본문 열기 실패:", p["link"], e)
        if g == "now":
            msg = f"🔴 [{tg['name']}] {cut(p['title'], 120)}"
            for l in [x for x in info["lines"] if " | " not in x and not re.search(r"ⓒ|Copyright|개인정보|담당자|사업단$|바로가기|\.(pdf|hwpx?|xlsx?)$", x, re.I)][:5]:
                if cut(l, 60) not in msg and p["title"][:25] not in l and len(l) > 9:
                    msg += f"\n- {cut(l, 60)}"
            past = past_lines(tg["name"], p["title"] + " " + info["body"]) if tier(tg["name"]) == 1 and re.search(r"모집|경쟁률", p["title"]) else []
            if past:
                msg += "\n📎 참고(내신·경쟁률)\n" + "\n".join(past)
            files = [(n, d) for n, d, k in info["files"] if len(d) <= DISCORD_FILE_MAX][:5]
            send(msg + f"\n{link}", files)
        for ru in info["ratio"]:
            if ru not in [x["url"] for x in s["auto_ratio"]] and ru not in [t["url"] for t in read_targets()]:
                nm = f"{tg['name']} 경쟁률"
                if nm in [x["name"] for x in s["auto_ratio"]]:
                    nm = f"{nm} {len(s['auto_ratio']) + 1}"
                s["auto_ratio"].append({"name": nm, "url": ru, "kind": "ratio", **({"kr": True} if RUNNER == "pc" else {})})
                log("  경쟁률 페이지 발견 → 감시에 추가:", ru)
    if burst:
        send(f"🔴 [{tg['name']}] 새 글 {len(burst)}개\n" + "\n".join(burst[:12]))


def check_ratio(tg, st, s, first):
    if "jinhakapply" in tg["url"]:
        time.sleep(5)  # 진학어플라이는 연속 요청하면 429로 막음
    rows = ratio_rows(decode(fetch(tg["url"])), tg["name"])
    st["count"] = len(rows)
    log(f"  {tg['name']}: 대상 행 {len(rows)}개")
    st["rows"] = rows
    if st.get("sent") is None or first:
        st["sent"], st["sent_at"] = rows, NOW.isoformat()
        return
    if not rows:
        return
    mine = dept_rows(tg["name"], rows)
    changed = [k for k in (mine or rows) if st["sent"].get(k) != rows[k]]
    gap = apply_gap()
    if not changed or gap is None:
        return  # 평소엔 저녁 요약에서 한 번에
    if not gap_passed(st["sent_at"], gap):
        return
    past = past_lines(tg["name"])
    send(f"📊 [{tg['name']}] 경쟁률 {NOW:%H:%M}\n" + ratio_msg(tg["name"], rows, *((rows, len(rows)) if ratio_dept(tg["name"]) else (changed,))) +
         ("\n📎 참고(내신·경쟁률)\n" + "\n".join(past) if past else "") + f"\n{tg['url']}")
    st["sent"], st["sent_at"] = rows, NOW.isoformat()


def page_lines(html):
    """참여기업 현황 같은 페이지의 글자 줄. 조회수·날짜·숫자만 있는 줄은 뺌."""
    soup = BeautifulSoup(html, "lxml")
    for t in soup(["script", "style", "noscript", "header", "footer", "nav", "aside"]):
        t.decompose()
    rows = [" · ".join(filter(None, (clean(c.get_text(" ")) for c in tr.find_all(["td", "th"])))) for tr in soup.find_all("tr")]
    for t in soup.find_all("table"):
        t.decompose()
    rows += [clean(x) for x in soup.get_text("\n").split("\n")]
    out = []
    for l in rows:
        if len(l) >= 4 and re.search(r"[가-힣]", l) and not re.search(r"조회|오늘|방문자|Copyright|접속", l) and l[:160] not in out:
            out.append(l[:160])
    return out[:1500]


def check_page(tg, st, s, first):
    """새로 생긴 줄만 알림. 같은 줄이 사라졌다 다시 나와도 또 알리지 않게 본 줄을 기억함."""
    import hashlib
    h = lambda l: hashlib.md5(re.sub(r"\s", "", l).encode()).hexdigest()[:10]
    lines = page_lines(decode(fetch(tg["url"])))
    st["count"] = len(lines)
    log(f"  {tg['name']}: 줄 {len(lines)}개")
    if len(lines) < 5:
        raise RuntimeError("페이지 내용이 너무 적음")
    seen = set(st["seen"])
    new = [l for l in lines if h(l) not in seen]
    st["seen"] = (st["seen"] + [h(l) for l in new])[-3000:]
    if first or not seen or not new:
        return
    send(f"🏢 [{tg['name']}] 내용이 바뀜 (새 줄 {len(new)}개)\n" + "\n".join(f"- {cut(l, 90)}" for l in new[:12]) + f"\n{tg['url']}")


def check_find(tg, st, s, first):
    """입학처 첫 화면에 '경쟁률·지원 현황' 링크가 걸리면 감시에 넣음."""
    html = decode(fetch(tg["url"]))
    soup = BeautifulSoup(html, "lxml")
    found = {}
    for a in soup.find_all("a"):
        m = RATIO_LINK.search((a.get("href") or "") + " " + (a.get("onclick") or ""))
        if m and re.search(r"경쟁률|지원\s?현황|Ratio", clean(a.get_text(" ")) + m.group(0)):
            found[m.group(0).replace("&amp;", "&")] = 1
    st["count"] = len(soup.find_all("a"))
    have = {x["url"] for x in s["auto_ratio"]} | {t["url"] for t in read_targets()}
    for u in [u for u in found if u not in have][:5]:
        try:
            if "jinhakapply" in u:
                time.sleep(5)
            html = decode(fetch(u))
            rows = ratio_rows(html, tg["name"])
        except Exception as e:
            log("  경쟁률 후보 못 읽음:", u, e)
            continue
        if not rows or "정시" not in html[:20000]:
            log("  경쟁률 후보지만 조기취업형 정시 줄 없음:", u)
            continue
        nm = f"{tg['name'].split()[0]} 정시 경쟁률 {len(s['auto_ratio']) + 1}"
        s["auto_ratio"].append({"name": nm, "url": u, "kind": "ratio", **({"kr": True} if RUNNER == "pc" else {})})
        send(f"📢 [{nm}] 조기취업형 경쟁률이 열렸습니다\n" + ratio_msg(tg["name"], rows, rows) + f"\n{u}")


def wide_search(s):
    """뉴스·커뮤니티 넓게 찾기(새벽 1~6시는 쉼). GitHub과 PC가 서로 다른 곳을 봄."""
    if 1 <= NOW.hour < 7:
        return
    st = s.setdefault("search", {})
    first = not st.get("seen")
    items, ok, bad = early_search.collect(S, NOW, log, RUNNER)
    if RUNNER == "pc":   # GitHub이 이미 알린 기사는 빼고
        try:
            st["titles"] = st.get("titles", []) + [x for x in requests.get(REMOTE_STATE, timeout=20).json().get("search", {}).get("titles", []) if x not in st.get("titles", [])]
        except Exception as e:
            log("  GitHub 기사 목록 못 받음:", e)
    st["bad"] = bad
    got = early_search.fresh(items, st, TODAY, 30 if first else 14)
    now_ = [early_search.line(i, cut) for g, i in got if g == "now"]
    for g, i in got:
        if g == "day":
            add_digest(s, i["who"], cut(i["title"], 70), i["link"])
    for l in now_[15:]:
        log("  많아서 뺌:", cut(l, 80))
    if now_:
        send(f"🔎 조취계 {'최근 글 모음' if first else '새 글'} {min(len(now_), 15)}개\n" + "\n".join(now_[:15]))


def probe():
    """모든 곳이 이 컴퓨터(GitHub 또는 PC)에서 읽히는지 화면에만 찍음."""
    def one(tg):
        t0 = time.time()
        try:
            html = decode(fetch(tg["url"], 15))
            n = len(page_lines(html)) if tg["kind"] == "page" else len(BeautifulSoup(html, "lxml").find_all("a")) if tg["kind"] == "find" else len(extract_posts(html, tg["url"]))
            return f"PROBE {'OK ' if n else 'ZERO'} {n:4d} {time.time() - t0:4.1f}s {tg['kind']} {tg['name']}"
        except Exception as e:
            return f"PROBE FAIL {time.time() - t0:4.1f}s {tg['kind']} {tg['name']} {type(e).__name__}"
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(6) as ex:
        for l in ex.map(one, [t for t in read_targets() if t["kind"] not in ("wait", "ratio")]):
            print(l, flush=True)
    early_search.collect(S, NOW, log, RUNNER)


def send_digest(s, targets):
    where = "PC 담당" if RUNNER == "pc" else "GitHub 담당"
    out = [f"📋 **오늘의 조취계 요약** ({NOW.month}/{NOW.day}, {where})"]
    order = {1: 0, "wl": 1, 2: 2, 3: 3}
    for d in sorted(s["digest"], key=lambda d: order[tier(d["n"])])[:25]:
        out.append(f"- [{d['n']}] {d['t']}\n  <{d['l']}>")
    for t in targets:
        st = s["targets"].get(t["name"], {})
        rows, sent = st.get("rows") or {}, st.get("sent")
        if sent is None or not rows:
            continue
        ch = [k for k in (dept_rows(t["name"], rows) or rows) if sent.get(k) != rows[k]]
        if ch:
            out.append(f"📊 {t['name']} 바뀜\n" + ratio_msg(t["name"], rows, ch, 6))
            st["sent"], st["sent_at"] = rows, NOW.isoformat()
    news = len(out) > 1
    bad = [t["name"] for t in targets if s["targets"].get(t["name"], {}).get("fails", 0) >= 6]
    out.append(f"⚠️ 못 읽는 곳: {', '.join(bad)}" if bad else f"✅ {len(targets)}곳 모두 정상 확인")
    if news:   # 새 소식이 없는 날은 안 보냄(못 읽는 곳은 따로 알림이 감)
        send("\n".join(out))
    s["digest"] = []
    s["digest_day"] = TODAY


def sample():
    send("🔥 [테스트 대학교] 2027학년도 정시모집 추가모집(충원) 안내 — 샘플 알림\n"
         "- 기회균형전형 모집인원 이월 3명\n- 조기취업형 계약학과 스마트건축 2명 충원\n"
         "https://example.com/notice/view?id=123\n(이건 시험 메시지입니다. 정상이면 감시도 정상입니다.)")


def main():
    if MODE == "test":
        sample()
        return
    if MODE == "probe":
        probe()
        return
    s = load_state()
    first = not s["init"]
    all_t = read_targets()
    auto = merge_auto(remote_auto_ratio(), s["auto_ratio"]) if RUNNER == "pc" else s["auto_ratio"]
    univs = {t["name"].split()[0] for t in all_t}
    for a in auto:
        if a["name"].split()[0] not in univs:
            continue      # 감시에서 뺀 학교(기록은 state에 그대로 둠)
        if a["url"] not in [t["url"] for t in all_t]:
            all_t.append(a)
    if TODAY <= PASS_UNTIL:
        all_t = [{"name": f"{u} 충원 조회", "url": i["see"], "kind": "pass"} for u, i in PASS_INFO.items()] + all_t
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
                        rows = ratio_rows(decode(r), tg["name"])
                        send(f"📢 [{tg['name'].split(' 후보')[0]}] 페이지가 열렸습니다\n" +
                             (ratio_msg(tg["name"], rows, rows) + "\n" if rows else "") + tg["url"])
                    check_ratio(tg, st, s, False)
                if "jinhakapply" in tg["url"]:
                    time.sleep(5)
            elif tg["kind"] == "pass":
                check_pass(tg, st, first)
            elif tg["kind"] == "page":
                check_page(tg, st, s, first or fresh_target)
            elif tg["kind"] == "find":
                check_find(tg, st, s, first or fresh_target)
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
        bad = st["fails"] >= 6 or (tg["kind"] in ("notice", "early") and st["count"] == 0)
        if bad and not first and st["warned"] != TODAY and tier(tg["name"]) in (1, "wl"):  # 나머지는 저녁 요약에 표시
            st["warned"] = TODAY
            send(f"⚠️ [{tg['name']}] 못 읽는 중 (연속 실패 {st['fails']}회{' · ' + st['err'] if st['err'] else ''})\n{tg['url']}")
    try:
        wide_search(s)
    except Exception as e:
        log("넓게 찾기 실패:", e)
    if s.get("kick"):
        send(f"🆕 새로 지켜보는 곳에 이미 올라온 정시 글 {len(s['kick'])}개\n" + "\n".join(s["kick"][:30]))
        s["kick"] = []
    if WEBHOOK and my_waits() and MODE != "test":   # 웹후크 없으면 메시지가 로그(공개)에 찍히므로 안 함
        for tg in [t for t in (all_t if RUNNER == "pc" and not gh_does_mine() else targets) if t["kind"] == "notice" and tier(t["name"]) == "wl"
                   and any(t["name"].startswith(m["univ"]) for m in my_waits())]:
            try:
                log("내 학과 확인:", tg["name"])
                check_mine(tg, s, first)
            except Exception as e:
                log("  내 학과 확인 실패:", tg["name"], e)
    if WEBHOOK and MODE != "test" and NOW.hour >= 8 and s.get("dday") != TODAY and (RUNNER != "pc" or not gh_does_mine()):
        msg = dday_msg()
        if msg:
            send(msg)
        s["dday"] = TODAY

    if first:
        where = "PC" if RUNNER == "pc" else "GitHub"
        other = "GitHub" if RUNNER == "pc" else "집 PC(켜져 있을 때)"
        send(f"📋 감시 목록 ({where} 담당)\n" + "\n".join(report) +
             ("\n" + "\n".join(f"{'☁️' if RUNNER == 'pc' else '🖥️'} {t['name']}: {other} 담당" for t in others) if others else ""))
        s["init"] = True
        s["digest_day"] = TODAY if NOW.hour >= DIGEST_HOUR else ""
    elif NOW.hour >= DIGEST_HOUR and s.get("digest_day") != TODAY:
        send_digest(s, targets)
    save_state(s)


if __name__ == "__main__":
    main()

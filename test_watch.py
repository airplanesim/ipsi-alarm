"""가짜 데이터 시험(디스코드로 안 보냄): python test_watch.py"""
import json, os
os.environ["DISCORD_WEBHOOK"] = "http://fake"
os.environ["MINE_JSON"] = json.dumps({"mine": [
    {"univ": "공주대", "dept": "가짜·교통", "type": "종합", "track": "일반", "no": 8, "first": 12, "hist": {"2025": [7, 18], "2026": [7, 8]}},
    {"univ": "한밭대", "dept": "가짜공학", "track": "교과", "no": 40, "hist": {"2026": [17, 28]}}]})
import watch as w

sent = []
w.send = lambda t, files=None: sent.append((t, files))
w.TODAY = "2026-12-24"
page = {}
w.fetch = lambda u, timeout=40: u
w.decode = lambda u: page[u]


def rounds():
    f = w.page_round
    assert f("합격자 발표 국립가짜대 2027학년도 수시모집 2차 충원합격자 조회") == 2
    assert f("수시모집 추가3차 합격자 발표") == 3
    assert f("합격자 발표 및 문서 등록 현재차수:04 성명") == 4
    assert f("2027학년도 최초 합격자 조회") == 0
    try:
        f("점검 중입니다")
        assert 0, "다른 페이지인데 통과"
    except RuntimeError:
        pass


def passes():
    tg = {"name": "공주대 충원 조회", "url": "P"}
    st = {}
    page["P"] = "합격자 1차 충원합격자 조회"
    w.check_pass(tg, st, False)
    w.check_pass(tg, st, False)
    assert not sent, "처음 보거나 그대로면 조용해야 함"
    page["P"] = "합격자 2차 충원합격자 조회"
    w.check_pass(tg, st, False)
    w.check_pass(tg, st, False)
    assert len(sent) == 1
    m = sent.pop()[0]
    print(m, "\n")
    for x in ("2차 충원 합격자 발표", "PassList", "ApplySuhum", "12/27(일) 15:00", "예비 8번 (처음 12번 → 4명 빠짐)", "🟡"):
        assert x in m, x
    page["P"] = "합격자 1차 충원합격자 조회"      # 잠깐 되돌아가도 다시 안 보냄
    w.check_pass(tg, st, False)
    page["P"] = "합격자 2차 충원합격자 조회"
    w.check_pass(tg, st, False)
    assert not sent
    u = w.pass_msg("우송대", 2)
    assert "유웨이어플라이" in u and "진학" not in u


def notices():
    u = "https://x.kr/list"
    html = lambda ts: "<ul>" + "".join(f'<li><a href="/view?no={i}">{t}</a></li>' for i, t in ts) + "</ul>"
    old = [(i, f"2027학년도 예전 공지 번호 {i}번 안내") for i in range(5)]
    opened = []
    def fake_open(p, b):
        opened.append(p["title"])
        return {"body": "조기취업형 계약학과 3명" if "모집인원" in p["title"] else "일반학과", "files": [], "ratio": [], "lines": []}
    w.open_post = fake_open
    s = {"targets": {}, "digest": [], "auto_ratio": []}

    def run(kind, ts):
        tg = {"name": "선문대 " + kind, "url": u, "kind": kind}
        page[u] = html(ts + old)
        w.check_notice(tg, w.tstate(s, tg["name"]), s, False)
    # 입학처 게시판: 조기취업형이 제목이나 본문에 있을 때만
    run("notice", [])
    run("notice", [(10, "2027학년도 정시모집 기숙사 신청 방법"), (11, "2027학년도 편입학 모집요강 공고"), (12, "2027학년도 수시 충원 합격자 발표")])
    assert not sent, sent
    assert w.early_grade("2027학년도 수시모집 면접 예상문항") == "day" and w.early_grade("2027학년도 수시 이월 정시 인원") == "now"
    assert not w.has_early({"body": "공지\n조기취업계약학과사업단\n끝", "files": []}) and w.has_early({"body": "조기취업형 계약학과 3명 모집", "files": []})
    assert opened == ["2027학년도 정시모집 기숙사 신청 방법"], opened
    run("notice", [(13, "2027학년도 정시 모집인원 확정"), (14, "2027학년도 충남형계약학과 참여기업 현황")])
    assert len(sent) == 2, sent
    sent.clear()
    # 전용 게시판: 모집 소식은 바로, 재학생 안내는 요약, 지난 학년도는 버림
    run("early", [])
    run("early", [(20, "2027학년도 추가모집 안내"), (23, "[공지] 2027학년도 추가모집 안내"), (21, "2학기 기말고사 일정 안내"), (22, "2026학년도 정시모집 안내")])
    assert len(sent) == 1 and "추가모집" in sent[0][0], sent
    assert [d["t"] for d in s["digest"]] == ["2학기 기말고사 일정 안내"], s["digest"]
    sent.clear()
    # 새로 넣은 게시판에 이미 있던 정시 글은 모아 둠
    page[u] = html([(30, "2027학년도 정시모집 참여기업 현황")] + old)
    w.check_notice({"name": "호서대 x", "url": u, "kind": "early"}, w.tstate(s, "호서대 x"), s, True)
    assert len(s["kick"]) == 1 and not sent


def pages():
    tg, st = {"name": "호서대 참여기업", "url": "G"}, {"seen": []}
    mk = lambda n: "<table>" + "".join(f"<tr><td>가짜기업{i}</td><td>모집 {i}명</td></tr>" for i in range(n)) + "</table><p>오늘 방문자 %d</p>" % n
    page["G"] = mk(6)
    w.check_page(tg, st, {}, True)
    w.check_page(tg, st, {}, False)
    assert not sent
    page["G"] = mk(7)
    w.check_page(tg, st, {}, False)
    w.check_page(tg, st, {}, False)
    assert len(sent) == 1 and "가짜기업6 · 모집 6명" in sent[0][0] and "새 줄 1개" in sent[0][0], sent
    sent.clear()
    page["G"] = "<p>점검 중</p>"
    try:
        w.check_page(tg, st, {}, False)
        assert 0
    except RuntimeError:
        pass


def search():
    e = w.early_search
    it = lambda t, src="뉴스", date="2027-01-02", link=None, desc="": {"src": src, "who": "가", "title": t, "link": link or "https://a.kr/" + t, "date": date, "desc": desc}
    g = lambda *a, **k: e.grade(it(*a, **k), "2027-01-03")
    assert g("가짜대 조기취업형 계약학과 정시 모집") == "now"
    assert g("조기취업수당 신청 방법 총정리") == "no"
    assert g("가짜대 조기취업형 계약학과 업무협약") == "day"
    assert g("가짜대 조기취업형 계약학과", date="2026-10-01") == "no"
    assert g("가짜대 조기취업형 계약학과", link="https://earlyuniv.kr/x") == "no"
    assert g("정책 생중계", src="디시", desc="조기취업형 계약학과") == "no"
    assert g("[2027정시] 상명대(천안) 수시이월 68명") == "day"
    st = {}
    r = e.fresh([it("가짜대 조기취업형 계약학과 정시 20명 모집 시작"), it("가짜대, 조기취업형 계약학과 정시 20명 모집 시작!", link="https://b.kr/1")], st, "2027-01-03")
    assert len(r) == 1, r
    assert not e.fresh([it("가짜대 조기취업형 계약학과 정시 20명 모집 시작")], st, "2027-01-03")


def ratio():
    row = lambda d, c, m, a: f"<tr><td>조기취업형</td><td>{d}</td><td>{c}</td><td>{m}</td><td>{a}</td><td>{a / m:.2f} : 1</td></tr>"
    h = ("<table><tr><th>전형</th><th>전공</th><th>회사</th><th>모집인원</th><th>지원인원</th><th>경쟁률</th></tr>" +
         row("스마트건축구조시공융합전공", "(주)가짜건설", 2, 3) + row("건축IT융합전공", "가짜비아이엠", 1, 5) +
         row("다른융합전공", "딴회사", 1, 1) + row("건축IT융합전공", "가짜설계", 2, 4) + "</table>")
    r = w.ratio_rows(h, "ERICA 정시")
    m = w.ratio_msg("ERICA 정시", r, r)
    print(m, "\n")
    assert m.index("건축IT융합전공 2곳") < m.index("가짜설계") < m.index("가짜비아이엠") < m.index("스마트건축구조시공융합전공 1곳") < m.index("가짜건설")
    assert "딴회사" not in m
    r = w.ratio_rows(h.replace("건축IT융합전공", "스마트전기제어공학과"), "전남대")
    assert "스마트전기제어공학과 2곳" in w.ratio_msg("전남대", r, r)
    old = w.companies, w.me_data
    w.companies = lambda: {w.co_key("가짜이앤씨"): ["가짜 설비 제조", 3.0]}
    w.me_data = lambda: {"picks": ["가짜이앤씨"]}
    r = w.ratio_rows("<table><tr><th>전형</th><th>전공</th><th>회사</th><th>모집인원</th><th>지원인원</th><th>경쟁률</th></tr>" +
                     row("건축IT융합전공", "가짜설계", 2, 2) + row("건축IT융합전공", "(주)가짜이엔씨", 1, 9) + "</table>", "ERICA 정시")
    m = w.ratio_msg("ERICA 정시", r, r)
    print(m, "\n")
    assert m.index("⭐ (주)가짜이엔씨") < m.index("└ 가짜 설비 제조 · 수시 3:1") < m.index("- 가짜설계")
    w.companies, w.me_data = old
    assert all(len(v) == 2 for v in w.companies().values())


def digest():
    s = {"digest": [], "targets": {}}
    w.send_digest(s, [])
    assert not sent and s["digest_day"] == w.TODAY
    s["digest"].append({"n": "선문대", "t": "가짜 소식", "l": "https://x"})
    w.send_digest(s, [])
    assert len(sent) == 1
    sent.clear()
    print(w.dday_msg())
    w.TODAY = "2027-01-11"
    assert w.dday_msg() is None


for f in (rounds, passes, notices, pages, search, ratio, digest):
    f()
    print("통과:", f.__name__)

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
    s = {"targets": {"한밭대 충원 조회": {"round": 1, "fails": 0}}, "digest": [], "auto_ratio": []}
    html = lambda ts: "<ul>" + "".join(f'<li><a href="/view?no={i}">{t}</a></li>' for i, t in ts) + "</ul>"
    old = [(i, f"2027학년도 예전 공지 번호 {i}번 안내") for i in range(5)]
    tg = {"name": "한밭대", "url": u}
    w.open_post = lambda p, b: {"body": "가짜공학과 | 교과 | 예비 자료" if "예비" in p["title"] else "", "files": [("a.pdf", b"1", "pdf")], "ratio": [], "lines": []}
    w.file_lines = lambda k, d: []

    def run(ts):
        page[u] = html(ts + old)
        w.check_notice(tg, w.tstate(s, "한밭대"), s, False)
        w.check_mine(tg, s, False)
    run([])
    run([(10, "2027학년도 신입생 수시모집 2차 충원 합격자 발표")])
    assert not sent, "조회 페이지 알림과 겹치면 안 됨"
    s["targets"]["한밭대 충원 조회"]["fails"] = 1
    run([(11, "2027학년도 신입생 수시모집 3차 충원 합격자 발표"), (12, "2027학년도 편입학 모집요강 공고")])
    assert len(sent) == 1 and "수험번호 찾기" in sent[0][0] and "참고(내신" not in sent[0][0] and not sent[0][1], sent
    sent.clear()
    run([(13, "최근 3년 수시모집 예비후보 순위 안내")])
    assert len(sent) == 1 and sent[0][0].startswith("🎯"), sent
    sent.clear()
    assert w.grade_of("선문대", "2027학년도 정시 모집요강 안내") == "day"
    assert w.grade_of("선문대", "2027학년도 추가모집 안내") == "now"
    assert w.grade_of("ERICA 정시 공지", "2027학년도 정시 모집요강 안내") == "now"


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


for f in (rounds, passes, notices, ratio, digest):
    f()
    print("통과:", f.__name__)

# -*- coding: utf-8 -*-
"""
test_recall.py — 샘플 사이트에 심은 개인정보로 재현율·오탐을 측정한다.

평가 항목(계획서 §10 대응)
  1) 재현율: 심은 주민번호(2020. 10. 이후 형식 포함), 게시판·사이트맵 숨은 글·EUC-KR 글의 휴대전화,
     명단 CSV·엑셀·backup.sql 이 모두 후보로 오르는가.
  2) 오탐: 대표번호(1588/080/02)와 학원 주소를 유출로 올리지 않는가. 이메일을 점수에 넣지 않는가.
     메뉴 글자 때문에 홈 화면 연락처가 '게시판 이용자'로 오분류되지 않는가.
  3) 윤리: 동의 없이 실행 불가, robots 금지 경로 미수집, 확인 전 점수 0,
     점검서에 주민번호·전화번호·이름 원문이 없음.
  4) 확인 후: '내려야 함' 확정분만 점수화, 최대 100. 처리 대장·처리방침 초안·사이트 점검이 나옴.
"""

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from noout.crawl import crawl
from noout.detect import KIND_ADDRESS, KIND_EMAIL, KIND_MOBILE, KIND_REPTEL, KIND_RRN
from noout.policy import WEAK, collected_fields, draft_policy, site_checks
from noout.report import render
from noout.score import (FALSE_POSITIVE, OURS_OK, TAKEDOWN, UNCONFIRMED,
                         aggregate)

from pathlib import Path
SITE = (Path(__file__).resolve().parents[1] / 'sample_site/index.html').as_uri()

# ── 정답셋 ───────────────────────────────────────────────────────────────
PLANTED_RRN = {"0305153123453", "0507124123451", "9911202123459", "8803031123457"}  # 체크섬 유효
PLANTED_RRN_NEW = {"2108154718260", "2203033529417"}   # 2020. 10. 이후 형식(체크섬 불일치)
PLANTED_RRN_CTX = {"8504121234560"}                    # 'jumin' 컬럼 문맥(체크섬 불일치)
PLANTED_BOARD_MOBILE = {"01023456789", "01034567890", "01087654321"}  # 게시글 작성자/댓글
PLANTED_HIDDEN_MOBILE = {"01045671234", "01024681357"}  # 사이트맵에만 있는 지난 이벤트 글
PLANTED_EUCKR_MOBILE = {"01050506060"}                  # EUC-KR 옛 공지
PLANTED_FILES = {"roster_2026.csv", "backup_members.csv", "attendance_2026.xlsx", "backup.sql"}
REP_NUMBERS = {"15880414", "0802221004", "025678900"}   # 대표/고객센터(유출 아님)
NOT_A_RRN = "9001011234567"                             # 형식만 맞고 체크섬·문맥 없음
ROBOTS_ONLY = "01099990000"                              # robots 금지 경로(admin/)에만 있는 번호

# 점검서에 절대 나오면 안 되는 원문
RAW_PII = ["030515-3123453", "050712-4123451", "991120-2123459", "880303-1123457",
           "210815-4718260", "220303-3529417", "850412-1234560",
           "010-2345-6789", "010-3456-7890", "010-8765-4321", "010-4567-1234", "010-5050-6060"]
RAW_NAMES = ["이서준", "김하윤", "박도윤", "최지우", "정하은", "김도윤", "오세윤", "최서연", "정민아"]


def run():
    results = {}

    # 1) 동의 게이트
    try:
        crawl(SITE, consent=False)
        results["consent_gate"] = False
    except PermissionError:
        results["consent_gate"] = True

    res = crawl(SITE, consent=True, max_seconds=20, delay=0)
    rep = aggregate(res.pages, res.file_pages)
    by_key = {(c.kind, c.normalized): c for c in rep.candidates}

    rrn_norms = {c.normalized for c in rep.candidates if c.kind == KIND_RRN}
    mobile_norms = {c.normalized for c in rep.candidates if c.kind == KIND_MOBILE}
    rep_norms = {c.normalized for c in rep.candidates if c.kind == KIND_REPTEL}
    file_names = {os.path.basename(fc.url) for fc in rep.files}

    # 2) 재현율
    results["rrn_recall"] = PLANTED_RRN.issubset(rrn_norms)
    results["rrn_new_recall"] = (PLANTED_RRN_NEW | PLANTED_RRN_CTX).issubset(rrn_norms)
    results["rrn_bad_rejected"] = NOT_A_RRN not in rrn_norms
    results["board_mobile_recall"] = PLANTED_BOARD_MOBILE.issubset(mobile_norms)
    results["file_recall"] = PLANTED_FILES.issubset(file_names)
    results["sitemap_hidden"] = (PLANTED_HIDDEN_MOBILE.issubset(mobile_norms)
                                 and any(u.endswith("event_2025.html") for u in res.sitemap_added))
    results["robots_respected"] = (ROBOTS_ONLY not in mobile_norms
                                   and any("/admin/" in u for u in res.robots_skipped))
    euckr = [c for c in rep.candidates if c.normalized in PLANTED_EUCKR_MOBILE]
    results["euckr_context"] = bool(euckr) and euckr[0].context == "board_user"

    # 출처: 명단 파일 안의 값은 파일 URL 이 출처로 붙는가
    rrn_merged = by_key.get((KIND_RRN, "0305153123453"))
    results["file_source"] = bool(rrn_merged) and {os.path.basename(u) for u in rrn_merged.sources} \
        == {"post_3.html", "roster_2026.csv"}
    # 명단 파일 휴대전화가 '확인 필요'로 남지 않는가
    file_mobiles = [c for c in rep.candidates if c.kind == KIND_MOBILE
                    and all(u.endswith((".csv", ".xlsx", ".sql")) for u in c.sources)]
    results["file_context"] = bool(file_mobiles) and all(c.context == "file" for c in file_mobiles)

    # 3) 오탐
    results["rep_not_mobile"] = rep_norms.isdisjoint(mobile_norms) and len(rep_norms) >= 3
    results["no_rep_in_leaks"] = REP_NUMBERS.isdisjoint(mobile_norms | rrn_norms)
    campus = [c for c in rep.candidates if c.kind == KIND_ADDRESS
              and any(u.endswith("index.html") for u in c.sources)]
    home_addr = [c for c in rep.candidates if c.kind == KIND_ADDRESS
                 and any(u.endswith(".csv") for u in c.sources)]
    results["campus_address_info"] = (bool(campus) and all(c.suggested_severity() == 0 for c in campus)
                                      and bool(home_addr) and all(c.suggested_severity() > 0 for c in home_addr))
    office_mail = [c for c in rep.candidates if c.kind == KIND_EMAIL and "hanbit-academy" in c.normalized]
    results["nav_not_board"] = bool(office_mail) and office_mail[0].context == "operator"
    results["email_not_scored"] = all(c.suggested_severity() == 0 for c in rep.candidates if c.kind == KIND_EMAIL)

    # 4) 사이트 점검(참고)
    checks = site_checks(SITE, res.pages, res.start_headers)
    weak = {k.item for k in checks if k.status == WEAK}
    results["site_checks"] = {"개인정보 처리방침", "개인정보 수집 서식"}.issubset(weak)

    # 5) 확인 전 점수 0
    results["score_zero_before_confirm"] = (rep.score() == 0)

    # 6) 점검서: 원문 없음 + 처리 대장·처리방침 초안 포함
    html = render(rep, target=SITE, consent=True, pages_scanned=len(res.pages),
                  stopped_reason=res.stopped_reason, checks=checks,
                  policy_draft=draft_policy(res.pages[0].title, collected_fields(res.pages)))
    leaked = [r for r in RAW_PII + RAW_NAMES if r in html] + re.findall(r"(?<!\d)\d{13}(?!\d)", html)
    results["report_no_raw_pii"] = not leaked
    results["report_sections"] = all(k in html for k in ("처리 대장", "처리방침 초안", "사이트 점검", "현장 체크리스트"))

    # 7) 확인 후: 주민번호·파일·게시판/명단 휴대전화를 '내려야 함', 대표번호는 '우리 정보'
    def decide(obj):
        kind = getattr(obj, "kind", None)
        if kind == KIND_RRN:
            return TAKEDOWN
        if kind == KIND_MOBILE and obj.context in ("board_user", "file"):
            return TAKEDOWN
        if kind == KIND_REPTEL:
            return OURS_OK
        if kind is None:  # FileCandidate
            return TAKEDOWN
        return UNCONFIRMED

    rep.confirm(decide)
    score = rep.score()
    results["score_after_confirm_positive"] = (score > 0)
    results["score_capped_100"] = (score <= 100)
    results["_score_value"] = score
    results["_counts"] = rep.counts()
    results["_pages"] = len(res.pages)
    results["_cands"] = (len(rep.candidates), len(rep.files))
    results["_leaked"] = leaked

    return results


LABELS = {
    "consent_gate": "동의 없이 실행 차단",
    "rrn_recall": "심은 주민번호(체크섬 유효) 4건 전부 검출",
    "rrn_new_recall": "2020.10 이후 형식·'주민' 문맥 주민번호 3건 검출",
    "rrn_bad_rejected": "형식만 맞는 번호(900101-1234567) 제외",
    "board_mobile_recall": "게시판 휴대전화 전부 검출",
    "file_recall": "명단 파일 4건(CSV 2·엑셀 1·backup.sql 1) 검출",
    "sitemap_hidden": "사이트맵에만 있는 숨은 글 수집·검출",
    "robots_respected": "robots.txt 금지 경로 미수집",
    "euckr_context": "EUC-KR 옛 글의 한글 맥락 판정",
    "file_source": "명단 파일 값의 출처를 파일 URL로 기록",
    "file_context": "명단 파일 휴대전화 '명단 파일 내부'로 분류",
    "rep_not_mobile": "대표번호를 휴대전화로 오분류 안 함",
    "no_rep_in_leaks": "대표번호가 유출 정답셋에 안 섞임",
    "campus_address_info": "학원 주소는 참고, 명단 주소는 후보",
    "nav_not_board": "메뉴 글자로 홈 화면 연락처 오분류 안 함",
    "email_not_scored": "이메일은 점수 미반영",
    "site_checks": "처리방침 미비·동의 없는 서식 검출(참고)",
    "score_zero_before_confirm": "확인 전 점수 0",
    "report_no_raw_pii": "점검서에 주민번호·전화·이름 원문 없음",
    "report_sections": "처리 대장·처리방침 초안·사이트 점검 포함",
    "score_after_confirm_positive": "확인 후 점수 산출됨",
    "score_capped_100": "점수 100 상한 유지",
}


def main():
    r = run()
    checks = [k for k in r if not k.startswith("_")]
    passed = sum(1 for k in checks if r[k] is True)
    print("=" * 60)
    print(" 노출리포트 — 재현율·오탐 자가평가")
    print("=" * 60)
    for k in checks:
        mark = "PASS" if r[k] else "FAIL"
        print(f"  [{mark}] {LABELS.get(k, k)}")
    print("-" * 60)
    print(f"  통과 {passed}/{len(checks)} | 수집 {r['_pages']}페이지 | 후보 항목 {r['_cands'][0]}·파일 "
          f"{r['_cands'][1]} | 확인 후 점수 {r['_score_value']}")
    print(f"  상태 분포: {r['_counts']}")
    if r["_leaked"]:
        print(f"  원문 노출: {r['_leaked']}")
    print("=" * 60)
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())

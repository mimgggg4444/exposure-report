# -*- coding: utf-8 -*-
"""
detect.py — 한국형 공개면 개인정보(PII) 후보 탐지 규칙.

이 모듈은 '찾기'만 한다. 위험 등급 확정은 사람이 확인(confirm) 단계에서 한다.
원문 전체 번호는 밖으로 내보내지 않는다. 증거는 끝자리만 남기는 마스킹을 거친다.

설계 원칙
  1) 대표번호(1588/15xx/16xx/18xx, 02~064 지역, 080)와 휴대전화(01X)를 구분한다.
  2) 주민등록번호는 실제 달력 날짜 + 가중치 체크섬이 맞을 때 후보로 올린다.
     2020. 10. 이후 부여 번호는 뒷자리가 임의번호라 검증식이 맞지 않을 수 있어,
     출생일이 2020. 10. 이후이거나 '주민번호' 문맥이 있으면 체크섬 없이도 올린다.
  3) 사업자등록번호도 체크섬이 맞을 때만 올린다.
  4) 같은 값이 여러 번 나와도 (종류, 정규화 값) 기준으로 묶는다.
  5) 문맥(운영자 푸터 / 게시판 작성자·댓글)은 호출부가 넘겨준 힌트로 판정한다.
"""

import re
from dataclasses import dataclass, field
from datetime import date
from typing import List, Optional


# ── 종류 상수 ────────────────────────────────────────────────────────────
KIND_MOBILE = "mobile"        # 휴대전화 01X — 개인 식별 가능성 높음
KIND_REPTEL = "rep_tel"       # 대표/고객센터 번호 — 참고(개인정보 아님이 기본)
KIND_RRN = "rrn"              # 주민등록번호 — 치명
KIND_BIZNO = "bizno"          # 사업자등록번호 — 참고/중간
KIND_EMAIL = "email"          # 이메일 — 참고(점수 미반영이 기본)
KIND_ACCOUNT = "account"      # 계좌번호 패턴 — 중간
KIND_ADDRESS = "address"      # 도로명/지번 주소 — 운영자 주소는 참고, 개인 주소는 중간


@dataclass
class Finding:
    kind: str                 # 위 KIND_*
    raw: str                  # 매칭된 원문 조각(내부 처리용, 리포트엔 마스킹본만)
    normalized: str           # 묶음 키로 쓰는 정규화 값
    masked: str               # 리포트에 노출되는 마스킹 증거
    context: str = "unknown"  # operator / board_user / unknown
    note: str = ""            # 분류 근거 한 줄

    def group_key(self):
        return (self.kind, self.normalized)


# ── 정규식 (공개면 한정, GET으로 받은 텍스트에 적용) ─────────────────────
# 휴대전화: 01X-(3~4)-4 = 10~11자리
_RE_MOBILE = re.compile(r"(?<!\d)(01[016789])[-.\s)]?(\d{3,4})[-.\s]?(\d{4})(?!\d)")
# 대표번호 1588류: 15xx/16xx/18xx + 4자리 = 8자리
_RE_REP15 = re.compile(r"(?<!\d)(1[568]\d{2})[-.\s]?(\d{4})(?!\d)")
# 지역번호/080 대표: 02 또는 0XX + (3~4)-4
_RE_REPAREA = re.compile(r"(?<!\d)(02|0[3-6]\d|070|080)[-.\s)]?(\d{3,4})[-.\s]?(\d{4})(?!\d)")
_RE_RRN = re.compile(r"(?<!\d)(\d{6})[-\s]?([1-4]\d{6})(?!\d)")
_RE_BIZNO = re.compile(r"(?<!\d)(\d{3})[-\s]?(\d{2})[-\s]?(\d{5})(?!\d)")
_RE_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_RE_ACCOUNT = re.compile(r"(?<!\d)\d{2,6}-\d{2,6}-\d{2,7}(?!\d)")
# 주소: 시·도 + 시·군·구(1~2단) + 동·읍·면·로·길 (+ 번지)
_SIDO = ("서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|충북|충남|전북|전남|경북|경남|제주"
         "|충청북|충청남|전라북|전라남|경상북|경상남")
_RE_ADDR = re.compile(
    r"(?:%s)[가-힣]{0,5}\s+(?:[가-힣]{1,6}(?:시|군|구)\s+){1,2}[가-힣0-9]{1,10}(?:동|읍|면|로|길|가)"
    r"(?:\s*\d{1,5}(?:-\d{1,5})?(?:번지|번길)?)?" % _SIDO)

# 운영자 연락처 맥락 키워드 vs 게시판 이용자 맥락 키워드
_CTX_OPERATOR = ("대표", "고객센터", "상담", "문의", "fax", "팩스", "본사", "지점",
                 "운영시간", "사업자등록", "대표전화", "tel", "전화", "오시는 길", "소재지")
# '님' 한 글자는 거의 모든 페이지에 나와 과대매칭되므로 호칭 단위로만 본다.
_CTX_BOARD_USER = ("작성자", "글쓴이", "댓글", "학부모", "회원", "학부모님", "회원님",
                   "어머님", "아버님", "작성일", "문의드립니다", "연락주세요", "환불",
                   "상담신청", "당첨자", "보호자")
# 체크섬 없이도 주민번호로 볼 문맥(파일 컬럼명 포함)
_CTX_RRN = ("주민", "jumin", "rrn", "resident", "외국인등록")


def _classify_context(surrounding: str) -> str:
    """주변 문장으로 운영자/게시판이용자 맥락을 추정한다."""
    s = surrounding.lower()
    board = sum(1 for k in _CTX_BOARD_USER if k.lower() in s)
    op = sum(1 for k in _CTX_OPERATOR if k.lower() in s)
    if board > op:
        return "board_user"
    if op > board:
        return "operator"
    return "unknown"


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s)


# ── 체크섬 검증 ──────────────────────────────────────────────────────────
_RRN_CENTURY = {1: 1900, 2: 1900, 5: 1900, 6: 1900, 3: 2000, 4: 2000, 7: 2000, 8: 2000}
# 2020. 10. 5. 부터 뒷자리 지역번호가 폐지되고 임의번호가 부여됨
_RRN_RANDOM_FROM = date(2020, 10, 1)


def rrn_birth(d13: str) -> Optional[date]:
    """앞 6자리 + 성별자리로 실제 출생일을 만든다. 없는 날짜(2월 31일 등)면 None."""
    if len(d13) != 13 or not d13.isdigit():
        return None
    century = _RRN_CENTURY.get(int(d13[6]))
    if century is None:
        return None
    try:
        return date(century + int(d13[:2]), int(d13[2:4]), int(d13[4:6]))
    except ValueError:
        return None


def rrn_checksum_ok(d13: str) -> bool:
    weights = [2, 3, 4, 5, 6, 7, 8, 9, 2, 3, 4, 5]
    total = sum(int(d13[i]) * weights[i] for i in range(12))
    return (11 - (total % 11)) % 10 == int(d13[12])


def valid_rrn(d13: str) -> bool:
    """주민등록번호 13자리(내국인 1~4): 실제 날짜 + 가중치 체크섬."""
    b = rrn_birth(d13)
    if b is None or b > date.today() or int(d13[6]) not in (1, 2, 3, 4):
        return False
    return rrn_checksum_ok(d13)


def rrn_reason(d13: str, near: str) -> Optional[str]:
    """후보로 올릴 근거 한 줄. 올리지 않으면 None.

    - 체크섬 통과(내국인 1~4)
    - 출생일 2020. 10. 이후: 임의번호 부여로 검증식이 맞지 않을 수 있음
    - 주변에 '주민·외국인등록' 문맥: 체크섬 불일치여도 확인 대상
    """
    b = rrn_birth(d13)
    if b is None or b > date.today():
        return None
    if valid_rrn(d13):
        return "생년월일·체크섬 통과"
    if b >= _RRN_RANDOM_FROM:
        return "출생일 기준 참고 후보 · 실제 번호 부여일은 확인 필요"
    low = near.lower()
    if any(k in low for k in _CTX_RRN):
        return "'주민번호' 문맥 + 실제 날짜(체크섬 불일치)"
    return None


def valid_bizno(d10: str) -> bool:
    """사업자등록번호 10자리 체크섬."""
    if len(d10) != 10 or not d10.isdigit():
        return False
    weights = [1, 3, 7, 1, 3, 7, 1, 3, 5]
    total = sum(int(d10[i]) * weights[i] for i in range(9))
    total += (int(d10[8]) * 5) // 10
    check = (10 - (total % 10)) % 10
    return check == int(d10[9])


# ── 마스킹 ───────────────────────────────────────────────────────────────
def mask_mobile(d: str) -> str:
    if len(d) >= 10:                       # 01X-XXXX-XXXX
        return d[:3] + "-****-" + d[-4:]
    if len(d) == 8:                        # 1588-XXXX 대표번호
        return d[:4] + "-****"
    return d[:2] + "-***-" + d[-4:] if len(d) >= 6 else "***"


def mask_rrn(d13: str) -> str:
    return "******-*****" + d13[-2:]


def mask_address(a: str) -> str:
    """시·도와 시·군·구, 그 다음 단어의 첫 글자만 남긴다(서울 강남구 역**)."""
    parts = a.split()
    if len(parts) <= 2:
        return parts[0] + " ***"
    return " ".join(parts[:2]) + " " + parts[2][0] + "**"


def mask_email(e: str) -> str:
    name, _, dom = e.partition("@")
    head = name[:2] if len(name) > 2 else name[:1]
    return head + "***@" + dom


def mask_generic(d: str) -> str:
    return d[:2] + "*" * (len(d) - 4) + d[-2:] if len(d) > 4 else "***"


def scan_text(text: str, window: int = 40) -> List[Finding]:
    """한 페이지(또는 파일)에서 뽑은 평문 텍스트를 훑어 후보를 만든다.

    window: 맥락 판정에 쓰는 좌우 문자 수. 호출부(크롤러)는 가급적
            블록(문단/셀/댓글)별로 잘라 넘겨 옆 블록 오염을 줄인다.
    """
    findings: List[Finding] = []
    claimed: List[tuple] = []  # 이미 더 구체적 규칙이 가져간 (start,end)

    def overlaps(s, e):
        return any(not (e <= cs or s >= ce) for cs, ce in claimed)

    def ctx_of(m):
        return _classify_context(text[max(0, m.start() - window): m.end() + window])

    # 1) 주민번호 — 전화/계좌보다 먼저, 날짜·체크섬(또는 2020.10 이후·문맥) 통과분만
    for m in _RE_RRN.finditer(text):
        d = _digits(m.group(0))
        reason = rrn_reason(d, text[max(0, m.start() - window): m.end() + window])
        if reason:
            findings.append(Finding(KIND_RRN, m.group(0), d, mask_rrn(d), ctx_of(m), reason))
            claimed.append((m.start(), m.end()))

    # 2) 휴대전화 01X
    for m in _RE_MOBILE.finditer(text):
        if overlaps(m.start(), m.end()):
            continue
        d = _digits(m.group(0))
        findings.append(Finding(KIND_MOBILE, m.group(0), d, mask_mobile(d), ctx_of(m),
                                "01X 휴대전화"))
        claimed.append((m.start(), m.end()))

    # 3) 대표번호(1588류 + 지역/080) — 참고 항목
    for rx in (_RE_REP15, _RE_REPAREA):
        for m in rx.finditer(text):
            if overlaps(m.start(), m.end()):
                continue
            d = _digits(m.group(0))
            findings.append(Finding(KIND_REPTEL, m.group(0), d, mask_mobile(d), ctx_of(m),
                                    "대표/고객센터 번호"))
            claimed.append((m.start(), m.end()))

    for m in _RE_BIZNO.finditer(text):
        if overlaps(m.start(), m.end()):
            continue
        d = _digits(m.group(0))
        if valid_bizno(d):
            findings.append(Finding(KIND_BIZNO, m.group(0), d, mask_generic(d), ctx_of(m),
                                    "사업자번호 체크섬 통과"))
            claimed.append((m.start(), m.end()))

    for m in _RE_EMAIL.finditer(text):
        e = m.group(0)
        findings.append(Finding(KIND_EMAIL, e, e.lower(), mask_email(e), ctx_of(m),
                                "이메일 패턴"))

    for m in _RE_ACCOUNT.finditer(text):
        if overlaps(m.start(), m.end()):
            continue
        near = text[max(0, m.start()-window):m.end()+window].lower()
        if not any(hint in near for hint in ("계좌", "은행", "예금주", "송금", "입금", "account", "bank")):
            continue
        d = _digits(m.group(0))
        if len(d) < 10:
            continue
        findings.append(Finding(KIND_ACCOUNT, m.group(0), d, mask_generic(d), ctx_of(m),
                                "계좌번호 형태"))

    for m in _RE_ADDR.finditer(text):
        a = re.sub(r"\s+", " ", m.group(0)).strip()
        findings.append(Finding(KIND_ADDRESS, m.group(0), a, mask_address(a), ctx_of(m),
                                "시·도 + 시·군·구 + 동·로·길 주소"))

    return findings


if __name__ == "__main__":
    # 간단 자가확인
    sample = "대표전화 1588-1234 / 학부모 홍길동 010-1234-5678 환불 문의드립니다"
    for f in scan_text(sample):
        print(f.kind, f.masked, f.context, "|", f.note)

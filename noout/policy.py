# -*- coding: utf-8 -*-
"""
policy.py — 사이트 단위 참고 점검(점수 미반영)과 처리방침 초안.

  - 개인정보 처리방침: 링크가 있는지, 필수 항목이 보이는지(제30조)
  - 개인정보 수집 서식: 이름·연락처를 받는 공개 서식에 수집·이용 동의 안내가 있는지(제15조·제22조)
  - 전송 구간: HTTPS 사용, HSTS 헤더(제29조 안전조치 참고)

모두 '참고' 항목이다. 점수에 넣지 않고, 원장이 고칠 목록과 처리방침 초안으로만 넘긴다.
"""

from dataclasses import dataclass
import re
from typing import Dict, List, Optional
from urllib.parse import urlparse

OK = "양호"
WEAK = "미흡"
CHECK = "확인 필요"
NA = "해당 없음"

_POLICY_LINK = ("개인정보처리방침", "개인정보 처리방침", "개인정보취급방침")
# (항목 이름, 본문에서 찾을 단어)
POLICY_ITEMS = (
    ("처리 목적", ("목적", "위해", "위하여")),
    ("보유·이용 기간", ("보유기간", "보유 기간", "이용기간", "이용 기간")),
    ("파기 절차·방법", ("파기",)),
    ("개인정보 보호책임자", ("보호책임자",)),
    ("정보주체 권리·행사 방법", ("열람", "정정", "삭제 요구", "처리정지")),
)
# 서식 필드가 개인정보를 받는지(이름·id·placeholder 기준)
_FIELD_KO = (
    ("이름", ("이름", "성명", "name")),
    ("연락처", ("연락처", "전화", "휴대", "phone", "tel", "mobile")),
    ("생년월일", ("생년월일", "birth")),
    ("주민등록번호", ("주민", "jumin", "rrn")),
    ("이메일", ("이메일", "email", "e-mail")),
    ("주소", ("주소", "address", "addr")),
)
_CONSENT = ("동의", "수집·이용", "수집 및 이용", "수집ㆍ이용")


@dataclass
class SiteCheck:
    item: str
    status: str
    detail: str
    law: str
    url: str = ""


def _form_fields(form: dict) -> List[str]:
    blob = " ".join(form.get("fields", [])).lower()
    return [ko for ko, keys in _FIELD_KO if any(k in blob for k in keys)]


def check_https(start: str, headers: Dict[str, str]) -> SiteCheck:
    scheme = urlparse(start).scheme
    law = "개인정보 보호법 제29조(안전조치) 참고"
    if scheme == "file":
        return SiteCheck("전송 구간 암호화(HTTPS·HSTS)", NA, "로컬 샘플(file://) 점검이라 판단하지 않음", law)
    if scheme == "http":
        return SiteCheck("전송 구간 암호화(HTTPS·HSTS)", WEAK,
                         "시작 페이지가 HTTP로 열림. 서식의 실제 제출 주소는 별도 확인", law, start)
    value = next((v for k, v in headers.items() if k.lower() == "strict-transport-security"), "")
    ages = [x.strip() for x in value.split(";") if x.strip().lower().split("=")[0].strip() == "max-age"]
    age = re.fullmatch(r'max-age\s*=\s*(?:"([0-9]+)"|([0-9]+))', ages[0], re.I) if len(ages) == 1 else None
    hsts = bool(age and (age[1] or age[2]).strip("0"))
    if hsts:
        return SiteCheck("전송 구간 암호화(HTTPS·HSTS)", OK, "HTTPS 사용, HSTS 헤더 있음", law, start)
    return SiteCheck("전송 구간 암호화(HTTPS·HSTS)", WEAK,
                     "응답에서 유효한 양의 HSTS 유지 기간을 확인하지 못함", law, start)


def check_policy(pages) -> SiteCheck:
    law = "개인정보 보호법 제30조(개인정보 처리방침의 수립 및 공개)"
    target: Optional[str] = None
    for p in pages:
        for href, text in getattr(p, "anchors", []):
            if any(k in text.replace(" ", "") for k in (x.replace(" ", "") for x in _POLICY_LINK)):
                target = href
                break
        if target:
            break
    if not target:
        return SiteCheck("개인정보 처리방침", CHECK, "점검한 페이지에서 처리방침 링크를 찾지 못함", law)
    page = next((p for p in pages if p.url == target), None)
    if page is None or page.status != 200:
        return SiteCheck("개인정보 처리방침", CHECK, "링크는 있으나 이번 점검에서 열지 못함", law, target)
    body = " ".join(page.blocks)
    missing = [name for name, keys in POLICY_ITEMS if not any(k in body for k in keys)]
    if missing:
        return SiteCheck("개인정보 처리방침", WEAK,
                         "다음 항목이 본문에서 보이지 않음: " + ", ".join(missing), law, target)
    return SiteCheck("개인정보 처리방침", OK, "필수 항목 단어가 모두 보임(내용 적정성은 사람이 확인)", law, target)


def check_forms(pages) -> List[SiteCheck]:
    law = "개인정보 보호법 제15조(수집·이용), 제22조(동의를 받는 방법)"
    out: List[SiteCheck] = []
    for p in pages:
        for form in getattr(p, "forms", []):
            fields = _form_fields(form)
            if not fields:
                continue
            notes = []
            if not any(k in form.get("text", "") for k in _CONSENT):
                notes.append("수집·이용 동의 안내가 없음")
            if form.get("method") == "get":
                notes.append("GET 전송이라 입력값이 주소창·서버 기록에 남음")
            status = WEAK if notes else OK
            detail = f"{'·'.join(fields)} 입력란이 있는 공개 서식 — " + (", ".join(notes) if notes else "동의 안내 있음")
            out.append(SiteCheck("개인정보 수집 서식", status, detail, law, p.url))
    if not out:
        out.append(SiteCheck("개인정보 수집 서식", NA, "개인정보를 받는 공개 서식이 보이지 않음", law))
    return out


def site_checks(start: str, pages, headers: Dict[str, str]) -> List[SiteCheck]:
    return [check_policy(pages)] + check_forms(pages) + [check_https(start, headers)]


def collected_fields(pages) -> List[str]:
    seen: List[str] = []
    for p in pages:
        for form in getattr(p, "forms", []):
            for f in _form_fields(form):
                if f not in seen:
                    seen.append(f)
    return seen


def draft_policy(org: str, fields: List[str]) -> str:
    """처리방침 초안. 【 】 칸은 원장이 채운다. 법률 자문이 아니다."""
    org = org or "【기관명】"
    items = ", ".join(fields) if fields else "【수집 항목: 예) 이름, 연락처】"
    return f"""{org} 개인정보 처리방침 작성용 메모

점검한 서식의 입력 항목 · {items}
운영자가 확인할 처리 목적 · 【실제 목적】
수집 근거와 보유 기간 · 【근거, 기간, 기산점】
파기 방법 · 【종이 및 전자 자료의 실제 처리 절차】
제공·위탁 · 【해당 여부, 상대 기관과 업무】
권리 행사 및 문의 · 【접수 방법, 담당 역할, 업무 연락처】
보호 조치와 시행일 · 【실제 운영 중인 조치, 시행일】

공개할 문안은 기관의 실제 처리 내역과 개인정보보호위원회 작성지침을 대조해 작성하세요."""

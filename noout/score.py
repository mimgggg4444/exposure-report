# -*- coding: utf-8 -*-
"""
score.py — 후보 집계 · 확인(confirm) · 점수.

핵심: 기계는 후보만 만든다. 점수는 사람이 '내려야 함'으로 확정한 것에만 붙는다.
  - 후보 상태 기본값 = UNCONFIRMED("확인 전") → 점수 0.
  - 사람이 TAKEDOWN("내려야 함")으로 바꾼 것만 심각도 가중치로 합산(최대 100).
  - OURS_OK("우리 정보/정상"), FALSE_POSITIVE("오탐")은 점수에 넣지 않는다.
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional
from urllib.parse import urlparse

from . import detect
from .detect import (KIND_ACCOUNT, KIND_ADDRESS, KIND_BIZNO, KIND_EMAIL,
                     KIND_MOBILE, KIND_REPTEL, KIND_RRN, Finding)

# 확인 상태
UNCONFIRMED = "확인 전"
TAKEDOWN = "내려야 함"
OURS_OK = "우리 정보/정상"
FALSE_POSITIVE = "오탐"

# 심각도(사람이 '내려야 함'으로 확정했을 때의 가중치)
SEV_CRITICAL = 34   # 치명
SEV_HIGH = 16       # 높음
SEV_MEDIUM = 8      # 중간
SEV_INFO = 0        # 참고(점수 미반영)

SEV_LABEL = {SEV_CRITICAL: "치명", SEV_HIGH: "높음", SEV_MEDIUM: "중간", SEV_INFO: "참고"}

# URL 경로 신호: 게시판/운영자 맥락 추정 보강
_BOARD_HINTS = ("board", "bbs", "post", "view", "comment", "qna", "community", "faq")
_OPERATOR_HINTS = ("index", "about", "contact", "intro", "home", "company", "footer")


@dataclass
class Candidate:
    kind: str
    normalized: str
    masked: str
    sources: List[str] = field(default_factory=list)   # 출처 URL(여러 개)
    contexts: List[str] = field(default_factory=list)   # 페이지별 맥락 추정
    note: str = ""
    status: str = UNCONFIRMED                           # 사람이 바꾸기 전 기본

    @property
    def context(self) -> str:
        """후보 전체의 대표 맥락: 게시판 이용자 > 명단 파일 내부 > 운영자 > 확인 필요."""
        for ctx in ("board_user", "file", "operator"):
            if ctx in self.contexts:
                return ctx
        return "unknown"

    def suggested_severity(self) -> int:
        """확인 전 '이 정도로 보입니다' 제안값. 확정 점수가 아니다."""
        if self.kind == KIND_RRN:
            return SEV_CRITICAL
        if self.kind == KIND_MOBILE:
            if self.context == "operator":
                return SEV_INFO
            return SEV_HIGH if self.context in ("board_user", "file") else SEV_MEDIUM
        if self.kind == KIND_ADDRESS:
            return SEV_INFO if self.context == "operator" else SEV_MEDIUM
        if self.kind == KIND_ACCOUNT:
            return SEV_HIGH
        if self.kind == KIND_BIZNO:
            return SEV_MEDIUM
        if self.kind in (KIND_REPTEL, KIND_EMAIL):
            return SEV_INFO
        return SEV_INFO


@dataclass
class FileCandidate:
    """명단 엑셀/CSV/SQL 링크, 민감 경로 200 — 내용을 확인한 파일 후보."""
    url: str
    reason: str
    status: str = UNCONFIRMED
    severity: int = SEV_CRITICAL


def _page_context_hint(url: str, blocks: List[str]) -> str:
    """페이지 단위 맥락 추정: URL 경로 + 본문의 작성자/댓글 흔적.

    blocks 에는 본문(main)만 넘긴다. 메뉴의 '학부모 상담게시판' 같은 글자가
    홈 화면 전체를 게시판으로 오인하게 만들지 않도록.
    """
    low = url.lower()
    parts = urlparse(low)
    path = parts.path.rsplit("/", 1)[-1] if parts.scheme == "file" else parts.path
    if any(h in path for h in _BOARD_HINTS) or "post_" in path:
        return "board_user"
    joined = " ".join(blocks)
    if any(k in joined for k in ("작성자", "글쓴이", "댓글", "학부모")):
        return "board_user"
    if any(h in path for h in _OPERATOR_HINTS):
        return "operator"
    return "unknown"


def aggregate(pages, file_pages=None) -> "Report":
    """수집 결과 → 후보 묶음. (crawl.CrawlResult.pages / file_pages 호환)

    맥락 판정 순서: 블록 키워드 → (꼬리말이면 운영자 / 파일이면 명단 파일 내부) → 페이지 신호.
    """
    cand: Dict[tuple, Candidate] = {}
    files: Dict[str, FileCandidate] = {}

    for page in list(pages) + list(file_pages or []):
        regions = getattr(page, "regions", None) or ["main"] * len(page.blocks)
        main_blocks = [b for b, r in zip(page.blocks, regions) if r == "main"]
        page_ctx = _page_context_hint(page.url, main_blocks)
        for block, region in zip(page.blocks, regions):
            found = detect.scan_text(block)
            for f in found:
                key = f.group_key()
                ctx = f.context
                if ctx == "unknown":
                    if region == "file":
                        ctx = "file"
                    elif region == "footer":
                        ctx = "operator"
                    else:
                        ctx = page_ctx
                if key not in cand:
                    cand[key] = Candidate(f.kind, f.normalized, f.masked, note=f.note)
                c = cand[key]
                if page.url not in c.sources:
                    c.sources.append(page.url)
                if ctx not in c.contexts:
                    c.contexts.append(ctx)

        if getattr(page, "is_file", False) and any(
            c.suggested_severity() > 0 and page.url in c.sources for c in cand.values()
        ):
            files[page.url] = FileCandidate(page.url, "파일 내용에서 확인할 개인정보 후보를 발견")

    return Report(list(cand.values()), list(files.values()))


@dataclass
class Report:
    candidates: List[Candidate]
    files: List[FileCandidate]

    def confirm(self, predicate):
        """predicate(obj) -> 상태 문자열. 후보/파일에 확인 결과를 적용."""
        for c in self.candidates:
            c.status = predicate(c)
        for fc in self.files:
            fc.status = predicate(fc)

    def score(self) -> int:
        """같은 파일 삭제로 해소되는 항목은 한 번만 합산한다."""
        files = {f.url for f in self.files if f.status == TAKEDOWN}
        total = sum(f.severity for f in self.files if f.url in files)
        for c in self.candidates:
            if c.status == TAKEDOWN and not (c.sources and set(c.sources).issubset(files)):
                total += c.suggested_severity()
        return min(total, 100)

    def counts(self) -> Dict[str, int]:
        from collections import Counter
        c = Counter(x.status for x in self.candidates)
        c.update(x.status for x in self.files)
        return dict(c)

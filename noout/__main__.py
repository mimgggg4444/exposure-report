"""노출리포트 명령행 진입점."""
import argparse
import http.client
import os
from pathlib import Path
import sys
import tempfile

from .crawl import crawl, local_path
from .policy import collected_fields, draft_policy, site_checks
from .report import Sources, render
from .score import aggregate


def main(argv=None):
    ap = argparse.ArgumentParser(description="운영자 지정 자료의 개인정보 점검")
    ap.add_argument("start", help="시작 HTML 파일, 로컬 폴더 또는 승인된 웹페이지")
    ap.add_argument("--consent", action="store_true", help="운영자 승인 또는 합성 샘플 사용 확인")
    ap.add_argument("--page", action="append", default=[], help="추가 승인 웹페이지 한 곳")
    ap.add_argument("--out", type=Path, default=Path("reports/점검서.html"))
    ap.add_argument("--max-pages", type=int, default=40)
    ap.add_argument("--max-seconds", type=float, default=40)
    ap.add_argument("--delay", type=float, default=.3)
    ap.add_argument("--sources", action="store_true", help="작업자 콘솔에서만 자료 번호와 원본 위치 대조")
    args = ap.parse_args(argv)
    if not args.consent:
        print("점검 중단 · 운영자 동의 또는 합성 샘플 사용 확인이 필요합니다.", file=sys.stderr)
        return 2
    try:
        res = crawl(args.start, True, args.max_pages, args.max_seconds, args.delay, args.page)
        web = args.start.lower().startswith(("https:", "http:"))
        entry = None if web else local_path(args.start)
        if entry is not None and entry.is_dir():
            entry = entry / "index.html"
        urls = [p.url for p in res.pages + res.file_pages]
        sources = Sources(urls, entry.parent if entry else None, args.out)
        if args.sources:
            for url in urls:
                print(sources.label(url), url if web else local_path(url).relative_to(entry.parent))
        report = aggregate(res.pages, res.file_pages)
        checks = site_checks(res.pages[0].url, res.pages, res.start_headers)
        body = render(report, res.pages[0].url, True, len(res.pages), res.stopped_reason,
                      checks=checks, policy_draft=draft_policy("", collected_fields(res.pages)),
                      robots_skipped=len(res.robots_skipped), sitemap_added=len(res.sitemap_added), sources=sources)
        if args.out.resolve() in {local_path(u) for u in urls if u.startswith("file:")}:
            raise ValueError("입력 파일과 결과 파일은 서로 다른 위치를 선택하세요")
        args.out.parent.mkdir(parents=True, exist_ok=True)
        tmp = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=args.out.parent, delete=False) as f:
                tmp = Path(f.name)
                f.write(body)
            os.replace(tmp, args.out)
        finally:
            if tmp:
                tmp.unlink(missing_ok=True)
    except (ValueError, OSError, http.client.HTTPException) as exc:
        reason = str(exc) if isinstance(exc, ValueError) and not isinstance(exc, UnicodeError) else "자료 접근 또는 결과 저장 오류"
        print("점검 실패 · " + reason, file=sys.stderr)
        return 1
    print(res.stopped_reason)
    print(f"읽은 HTML {len(res.pages)}개 · 첨부 자료 {len(res.file_pages)}개 · 접근 제한 {len(res.robots_skipped)}개")
    print(f"항목 후보 {len(report.candidates)}건 · 파일 후보 {len(report.files)}건 · 확인 전 점수 {report.score()}")
    print(f"저장 위치 {args.out}")
    return 3 if res.warnings else 0


if __name__ == "__main__":
    raise SystemExit(main())

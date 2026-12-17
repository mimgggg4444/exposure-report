"""제출본에서 수정한 실패 표시, 출처, 점수 및 이동성의 회귀 시험."""
from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import redirect_stdout, redirect_stderr
from html.parser import HTMLParser
from io import StringIO
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from noout.__main__ import main
from noout.crawl import crawl
from noout.report import Sources
from noout.score import aggregate, TAKEDOWN
from noout.detect import mask_rrn


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.refs = []
    def handle_starttag(self,t,attrs):
        href = dict(attrs).get("href", "")
        if t == "a" and href and not href.startswith("#"):
            self.refs.append(href)


class Release(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.site = self.root / "site"
        self.site.mkdir()
        self.start = self.site / "index.html"
        self.out = self.root / "reports/report.html"
        self.start.write_text("<p>일반 공지</p>", encoding="utf-8")

    def inspect(self, *args):
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            return main([str(self.start), "--consent", "--out", str(self.out), *args])

    def test_missing_start_keeps_previous_report(self):
        self.assertEqual(self.inspect(),0)
        original = self.out.read_bytes()
        self.start.unlink()
        self.assertEqual(self.inspect(),1)
        self.assertEqual(self.out.read_bytes(),original)

    def test_dynamic_shell_fails(self):
        self.start.write_text("<html><script>void 0</script></html>",encoding="utf-8")
        self.assertEqual(self.inspect(),1)
        self.assertFalse(self.out.exists())

    def test_optional_missing_is_partial(self):
        self.start.write_text('<a href="lost.html">링크</a>',encoding="utf-8")
        self.assertEqual(self.inspect(),3)
        self.assertIn("부분 점검",self.out.read_text(encoding="utf-8"))

    def test_windows_path_matches_file_uri(self):
        self.assertEqual(crawl(self.start,True).pages[0].url,crawl(self.start.as_uri(),True).pages[0].url)

    def test_timetable_is_not_critical(self):
        self.start.write_text('<a href="calendar.txt">시간표</a>',encoding="utf-8")
        (self.site/"calendar.txt").write_text("월요일 국어 수업",encoding="utf-8")
        r = crawl(self.start,True)
        self.assertEqual(aggregate(r.pages,r.file_pages).files,[])

    def test_sensitive_sources_emit_identifiers(self):
        s=Sources(root=self.site,output=self.out)
        for value in ["https://school.example/page?mail=a@example.invalid",
                      self.start.as_uri()+"?mail=a@example.invalid",
                      (self.site/"010-0000-0000.csv").as_uri()]:
            self.assertRegex(s.link(value),r"^자료 \d+$")

    def test_robots_applies_to_files(self):
        self.start.write_text('<a href="closed.csv">명단</a>',encoding="utf-8")
        (self.site/"closed.csv").write_text("010-0000-0000")
        (self.site/"robots.txt").write_text("User-agent: *\nDisallow: /closed.csv")
        r=crawl(self.start,True)
        self.assertEqual(len(r.file_pages),0)
        self.assertEqual(len(r.robots_skipped),1)

    def test_single_file_action_and_mask(self):
        self.start.write_text('<a href="list.csv">목록</a>',encoding="utf-8")
        (self.site/"list.csv").write_text("010-0000-0000")
        r=crawl(self.start,True)
        report=aggregate(r.pages,r.file_pages)
        report.confirm(lambda _:TAKEDOWN)
        self.assertEqual(report.score(),34)
        self.assertEqual(mask_rrn("0000000000000"),"******-*****00")

    def test_packaged_report_links_resolve(self):
        sample=Path(__file__).resolve().parents[1]/"reports/점검서.html"
        h=Links()
        h.feed(sample.read_text(encoding="utf-8"))
        self.assertGreater(len(h.refs),40)
        for ref in h.refs:
            self.assertFalse(":" in ref)
            self.assertTrue((sample.parent/ref).is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)

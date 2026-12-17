"""웹 입력 계약 시험. 승인된 HTML·robots 응답을 메모리에서 공급하며 네트워크에 연결하지 않는다."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from noout.crawl import crawl
from noout.webpage import _get
from noout.policy import check_https, OK, WEAK

START = "https://school.example/index.html"
SECOND = "https://school.example/notice.html"


class WebInput(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.code = 200
        self.ct = "text/html"
        def fixture(url, deadline):
            self.calls.append(url)
            if url.endswith("/robots.txt"):
                return 200, {}, b"User-agent: *\nDisallow: /closed/\n"
            return self.code, {"Content-Type": self.ct}, b'<p>sample</p><a href="other.html">link</a>'
        mock = patch("noout.webpage._get", side_effect=fixture)
        mock.start()
        self.addCleanup(mock.stop)

    def test_consent_before_read(self):
        with self.assertRaises(PermissionError): crawl(START, False)
        self.assertEqual(self.calls, [])

    def test_only_named_pages(self):
        r = crawl(START, True, approved=[SECOND, SECOND], delay=0)
        self.assertEqual([p.url for p in r.pages], [START, SECOND])
        self.assertEqual(len(self.calls), 3)

    def test_other_origin_rejected_before_read(self):
        with self.assertRaises(ValueError): crawl(START, True, approved=["https://other.example/"])
        self.assertEqual(self.calls, [])

    def test_disallowed_start(self):
        with self.assertRaises(ValueError): crawl("https://school.example/closed/start.html", True)
        self.assertEqual(len(self.calls), 1)

    def test_redirect_requires_new_approval(self):
        self.code = 302
        with self.assertRaises(ValueError): crawl(START, True)

    def test_non_html_is_not_scanned(self):
        self.ct = "text/plain"
        with self.assertRaises(ValueError): crawl(START, True)

    def test_page_limit_reports_partial(self):
        r = crawl(START, True, max_pages=1, approved=[SECOND])
        self.assertTrue(r.warnings)
        self.assertEqual(len(r.pages), 1)

    def test_private_host_blocked_before_connect(self):
        import time
        with self.assertRaises(ValueError): _get("https://127.0.0.1/", time.monotonic()+2)

    def test_hsts_effective_value(self):
        for value, expected in (("max-age=0", WEAK), ("max-age=3600", OK), ("max-age=xyz", WEAK)):
            self.assertEqual(check_https(START, {"Strict-Transport-Security":value}).status, expected)


if __name__ == "__main__":
    unittest.main(verbosity=2)

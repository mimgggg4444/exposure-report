"""운영자가 지정한 웹페이지와 직접 제공한 로컬 사본을 읽는다."""
import io
import re
import time
import zipfile
from collections import deque
from dataclasses import dataclass, field
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlsplit, urldefrag, unquote
from urllib.request import url2pathname
from xml.etree import ElementTree

HTML_EXT = (".html", ".htm")
FILE_EXT = (".csv", ".tsv", ".txt", ".json", ".sql", ".xlsx")
USER_AGENT = "NooutReport"
_MAX_FILE_LINES = 5000
_MAX_XLSX_PART = 5_000_000
MAX_BYTES = 2_000_000

@dataclass
class Page:
    url: str
    status: int
    blocks: List[str] = field(default_factory=list)   # 블록 단위 평문
    regions: List[str] = field(default_factory=list)  # 블록별 위치: main/nav/header/footer/file
    links: List[str] = field(default_factory=list)     # 같은 도메인 내부 링크
    file_links: List[str] = field(default_factory=list)  # 명단/백업 후보 링크
    anchors: List[Tuple[str, str]] = field(default_factory=list)  # (절대 URL, 링크 글자)
    forms: List[dict] = field(default_factory=list)    # 공개 서식(필드·안내문)
    title: str = ""
    content_type: str = ""
    is_file: bool = False                              # 명단/백업 파일 내용이면 True


class _Extractor(HTMLParser):
    """HTML을 블록(문단/셀/리스트/댓글) 단위 평문으로 쪼개고, 메뉴·머리말·꼬리말을 구분한다."""
    _BLOCK_TAGS = {"p", "li", "td", "th", "div", "section", "article",
                   "h1", "h2", "h3", "h4", "br", "dd", "dt", "blockquote",
                   "label", "tr"}
    _CHROME_TAGS = {"nav", "header", "footer"}
    _FIELD_TAGS = {"input", "select", "textarea"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks: List[str] = []
        self.regions: List[str] = []
        self.hrefs: List[str] = []
        self.anchors: List[Tuple[str, str]] = []
        self.forms: List[dict] = []
        self.title = ""
        self._buf: List[str] = []
        self._skip = 0           # script/style 내부 깊이
        self._chrome: List[str] = []
        self._form: Optional[dict] = None
        self._a_href: Optional[str] = None
        self._a_text: List[str] = []
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("script", "style"):
            self._skip += 1
        if tag == "title":
            self._in_title = True
        if tag == "a" and a.get("href"):
            self.hrefs.append(a["href"])
            self._a_href, self._a_text = a["href"], []
        if tag == "form":
            self._flush()
            self._form = {"action": a.get("action") or "", "method": (a.get("method") or "get").lower(),
                          "fields": [], "text": []}
        if tag in self._FIELD_TAGS and self._form is not None and a.get("type") not in ("hidden", "submit"):
            desc = " ".join(v for k, v in attrs if k in ("name", "id", "placeholder", "aria-label", "type") and v)
            self._form["fields"].append(desc)
        if tag in self._CHROME_TAGS:
            self._flush()
            self._chrome.append(tag)
        if tag in self._BLOCK_TAGS:
            self._flush()

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1
        if tag == "title":
            self._in_title = False
        if tag == "a" and self._a_href is not None:
            self.anchors.append((self._a_href, " ".join(self._a_text).strip()))
            self._a_href = None
        if tag in self._BLOCK_TAGS:
            self._flush()
        if tag == "form" and self._form is not None:
            self._flush()
            self._form["text"] = " ".join(self._form["text"])
            self.forms.append(self._form)
            self._form = None
        if tag in self._CHROME_TAGS and self._chrome:
            self._flush()
            self._chrome.pop()

    def handle_data(self, data):
        if self._skip:
            return
        t = data.strip()
        if not t:
            if self._buf:
                self._buf.append(" ")
            return
        if self._in_title:
            self.title += t
            return
        if self._a_href is not None:
            self._a_text.append(t)
        if self._form is not None:
            self._form["text"].append(t)
        self._buf.append(data)

    def _flush(self):
        if self._buf:
            text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
            if text:
                self.blocks.append(text)
                self.regions.append(self._chrome[-1] if self._chrome else "main")
            self._buf = []

    def close(self):
        self._flush()
        super().close()


_META_CHARSET = re.compile(rb"<meta[^>]+charset\s*=\s*[\"']?([A-Za-z0-9_\-]+)", re.I)
_CHARSET_ALIAS = {"euc-kr": "cp949", "euckr": "cp949", "ks_c_5601-1987": "cp949", "x-windows-949": "cp949"}
def _decode(raw: bytes, header_charset: Optional[str]) -> str:
    """헤더 → <meta charset> → UTF-8 → CP949 순으로 판단해 디코딩한다(구형 EUC-KR 사이트 대응)."""
    enc = header_charset
    if not enc:
        m = _META_CHARSET.search(raw[:4096])
        enc = m.group(1).decode("ascii") if m else None
    if not enc:
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            enc = "cp949"
    enc = _CHARSET_ALIAS.get(enc.lower(), enc)
    try:
        return raw.decode(enc, errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


def _xlsx_rows(raw: bytes) -> List[str]:
    """xlsx(zip+xml)에서 시트 행을 'a,b,c' 문자열로 꺼낸다. 표준 라이브러리만 사용."""
    try:
        z = zipfile.ZipFile(io.BytesIO(raw))
    except (zipfile.BadZipFile, ValueError):
        raise ValueError("엑셀 형식을 읽을 수 없음")
    with z:
        names = z.namelist()
        if len(names) > 1500 or sum(t.file_size for t in z.infolist()) > 16_000_000:
            raise ValueError("엑셀 압축 해제 한도 초과")
        if not any(n.startswith("xl/worksheets/sheet") for n in names):
            raise ValueError("엑셀 시트를 찾을 수 없음")

        def part(name):
            if z.getinfo(name).file_size > _MAX_XLSX_PART:
                raise ValueError("엑셀 시트 크기 한도 초과")
            return z.read(name).decode("utf-8", errors="replace")

        shared: List[str] = []
        if "xl/sharedStrings.xml" in names:
            for si in re.findall(r"<si>(.*?)</si>", part("xl/sharedStrings.xml"), re.S):
                shared.append("".join(re.findall(r"<t[^>]*>(.*?)</t>", si, re.S)))
        rows: List[str] = []
        sheets = sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
        for name in sheets:
            for row in re.findall(r"<row[^>]*>(.*?)</row>", part(name), re.S):
                cells = []
                for attrs, body in re.findall(r"<c([^>]*?)(?:/>|>(.*?)</c>)", row, re.S):
                    v = re.search(r"<v>(.*?)</v>", body or "", re.S)
                    t = re.search(r"<t[^>]*>(.*?)</t>", body or "", re.S)
                    if 't="s"' in attrs and v and v.group(1).isdigit() and int(v.group(1)) < len(shared):
                        cells.append(shared[int(v.group(1))])
                    elif t:
                        cells.append(t.group(1))
                    elif v:
                        cells.append(v.group(1))
                rows.append(",".join(unescape(c) for c in cells))
                if len(rows) > _MAX_FILE_LINES:
                    raise ValueError("엑셀 행 수 한도 초과")
    return rows




@dataclass
class CrawlResult:
    pages: List[Page] = field(default_factory=list)
    file_pages: List[Page] = field(default_factory=list)
    frontier_left: List[str] = field(default_factory=list)
    robots_skipped: List[str] = field(default_factory=list)
    sitemap_added: List[str] = field(default_factory=list)
    start_headers: Dict[str, str] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    stopped_reason: str = ""


def local_path(value):
    if str(value).lower().startswith("file:"):
        parts = urlsplit(str(value))
        if parts.netloc or parts.query or parts.fragment:
            raise ValueError("로컬 파일 주소 형식을 확인하세요")
        value = url2pathname(parts.path)
    if str(value).replace("\\", "/").startswith("//"):
        raise ValueError("공유 경로는 로컬 폴더에 복사한 뒤 선택하세요")
    return Path(value).resolve()


def _html_page(url, raw, charset=None):
    if not raw.strip():
        raise ValueError("빈 페이지")
    ext = _Extractor()
    ext.feed(_decode(raw, charset))
    ext.close()
    if not (ext.blocks or ext.anchors or ext.forms):
        raise ValueError("읽을 수 있는 정적 본문이 없음")
    page = Page(url, 200, blocks=ext.blocks, regions=ext.regions, forms=ext.forms,
                title=ext.title, content_type="text/html")
    for addr, label in ext.anchors:
        try:
            dest = urldefrag(urljoin(url, addr))[0]
        except ValueError:
            continue
        page.anchors.append((dest, label))
        page.links.append(dest)
    return page


def _bytes(path):
    with path.open("rb") as inp:
        raw = inp.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("파일 크기 한도 초과")
    return raw


def robots_rules(lines):
    """적용 그룹의 금지 규칙을 보수적으로 합친다. Allow 예외는 자동 허가하지 않는다."""
    groups = []
    agents = []
    directives = []
    for line in lines:
        key, sep, value = line.split("#", 1)[0].partition(":")
        if not sep:
            continue
        key, value = key.strip().lower(), value.strip()
        if key == "user-agent":
            if directives:
                groups.append((agents, directives))
                agents, directives = [], []
            agents.append(value.lower())
        elif agents:
            directives.append((key, value))
    groups.append((agents, directives))
    patterns = []
    for names, entries in groups:
        if not any(name == "*" or (name and name in USER_AGENT.lower()) for name in names):
            continue
        for key, value in entries:
            if key != "disallow" or not value:
                continue
            end = value.endswith("$")
            value = value[:-1] if end else value
            patterns.append(re.compile("^" + ".*".join(re.escape(unquote(x)) for x in value.split("*")) + ("$" if end else "")))
    def permitted(url):
        p = urlsplit(url)
        path = unquote(p.path) + ("?" + unquote(p.query) if p.query else "")
        return not any(pattern.search(path) for pattern in patterns)
    return permitted


def _local(start, max_pages, deadline):
    entry = local_path(start)
    if entry.is_dir():
        entry = entry / "index.html"
    if entry.suffix.lower() not in HTML_EXT or not entry.is_file():
        raise ValueError("시작 HTML 파일을 열 수 없습니다")
    root = entry.parent
    result = CrawlResult()
    robots = root / "robots.txt"
    rules = robots_rules(_decode(_bytes(robots), None).splitlines() if robots.resolve().is_relative_to(root) and robots.is_file() else [])

    def source_path(url):
        parts = urlsplit(url)
        if parts.scheme != "file" or parts.netloc or parts.query:
            return None
        p = local_path(url)
        return p if p.is_relative_to(root) else None

    def allowed(path):
        return rules("/" + path.relative_to(root).as_posix())

    listed = []
    sm = root / "sitemap.xml"
    if sm.resolve().is_relative_to(root) and sm.is_file() and allowed(sm):
        try:
            for loc in ElementTree.fromstring(_bytes(sm)).iterfind(".//{*}url/{*}loc"):
                if loc.text and loc.text.strip():
                    listed.append(urljoin(sm.as_uri(), loc.text.strip()))
        except (ValueError, ElementTree.ParseError, OSError):
            result.warnings.append("사이트맵을 읽지 못함")
    queue = deque([entry.as_uri(), *listed])
    visited = set()
    linked = {entry.as_uri()}
    attempts = 0
    while queue:
        addr = queue.popleft()
        try:
            path = source_path(addr)
        except (OSError, ValueError):
            continue
        if path is None or path in visited or path.suffix.lower() not in HTML_EXT + FILE_EXT:
            continue
        if not allowed(path):
            visited.add(path)
            result.robots_skipped.append(path.as_uri())
            continue
        if attempts >= max_pages or time.monotonic() >= deadline:
            result.frontier_left = [addr, *queue]
            result.warnings.append("파일 수 또는 시간 한도에 도달")
            break
        visited.add(path)
        attempts += 1
        try:
            raw = _bytes(path)
            url = path.as_uri()
            if path.suffix.lower() in HTML_EXT:
                page = _html_page(url, raw)
                result.pages.append(page)
                for href in page.links:
                    linked.add(href)
                    queue.append(href)
            else:
                rows = _xlsx_rows(raw) if path.suffix.lower() == ".xlsx" else _decode(raw, None).splitlines()
                if len(rows) > _MAX_FILE_LINES:
                    raise ValueError("행 수 한도 초과")
                result.file_pages.append(Page(url, 200, blocks=rows, regions=["file"]*len(rows), is_file=True))
        except (OSError, ValueError, KeyError, RuntimeError, zipfile.BadZipFile):
            if path == entry:
                raise ValueError("시작 HTML 파일을 읽지 못했습니다") from None
            result.warnings.append("일부 자료를 읽지 못함")
    if not result.pages:
        raise ValueError("허용된 시작 페이지를 읽지 못했습니다")
    result.sitemap_added = [p.url for p in result.pages if p.url not in linked]
    return result


def crawl(start_url, consent, max_pages=40, max_seconds=40, delay=0.3, approved=()):
    if not consent:
        raise PermissionError("운영자 동의가 필요합니다")
    if not 1 <= max_pages <= 200 or not 0 < max_seconds <= 300 or not 0 <= delay <= 5:
        raise ValueError("수량은 1~200, 시간은 0초 초과 300초 이하, 간격은 0~5초로 지정하세요")
    deadline = time.monotonic() + max_seconds
    if str(start_url).lower().startswith(("http:", "https:")):
        from .webpage import approved_pages
        result = approved_pages(str(start_url), approved, max_pages, deadline, delay)
    else:
        if approved:
            raise ValueError("추가 공개 주소는 웹 점검에서만 사용합니다")
        result = _local(start_url, max_pages, deadline)
    result.stopped_reason = "부분 점검 · " + ", ".join(dict.fromkeys(result.warnings)) if result.warnings else "지정 범위 점검 완료"
    return result

"""운영자가 열거한 동일 출처의 HTML만 읽는다. 응답이 가리키는 주소로 이동하지 않는다."""
import http.client
import ipaddress
import socket
import ssl
import time
from email.message import Message
from urllib.parse import quote, urldefrag, urlsplit

from .crawl import CrawlResult, MAX_BYTES, USER_AGENT, _html_page, _decode, robots_rules


def _origin(url):
    p = urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname or p.username is not None or p.password is not None:
        raise ValueError("인증 정보가 없는 공개 웹 주소를 입력하세요")
    port = p.port or (443 if p.scheme == "https" else 80)
    if port != (443 if p.scheme == "https" else 80):
        raise ValueError("표준 웹 포트만 지원합니다")
    return p.scheme, p.hostname.encode("idna").decode("ascii"), port


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("점검 시간 초과")
    return min(remaining, 5)


def _get(url, deadline):
    scheme, host, port = _origin(url)
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not infos or any(not ipaddress.ip_address(i[4][0]).is_global or
                        ipaddress.ip_address(i[4][0]).is_multicast for i in infos):
        raise ValueError("공개 주소를 확인할 수 없습니다")
    family, typ, proto, _, addr = infos[0]
    target = urlsplit(url)
    path = quote(target.path or "/", safe="/%:@!$&()*+,;=-._~")
    if target.query:
        path += "?" + quote(target.query, safe="/%?:@!$&()*+,;=-._~")
    conn = http.client.HTTPConnection(host, port, timeout=_remaining(deadline))
    try:
        sock = socket.socket(family, typ, proto)
        conn.sock = sock
        sock.settimeout(_remaining(deadline))
        sock.connect(addr)
        if scheme == "https":
            conn.sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
        stream = conn.sock
        conn.request("GET", path, headers={"User-Agent": USER_AGENT, "Connection": "close"})
        stream.settimeout(_remaining(deadline))
        with conn.getresponse() as reply:
            headers = dict(reply.getheaders())
            if reply.status != 200:
                return reply.status, headers, b""
            chunks = bytearray()
            while len(chunks) <= MAX_BYTES:
                if reply.isclosed():
                    return reply.status, headers, bytes(chunks)
                stream.settimeout(_remaining(deadline))
                part = reply.read1(min(32_768, MAX_BYTES + 1 - len(chunks)))
                if not part:
                    return reply.status, headers, bytes(chunks)
                chunks.extend(part)
            raise ValueError("응답 크기 한도 초과")
    finally:
        conn.close()


def approved_pages(start, extra, limit, deadline, delay):
    pages = list(dict.fromkeys(urldefrag(u)[0] for u in (start, *extra)))
    origin = _origin(pages[0])
    if any(_origin(u) != origin for u in pages):
        raise ValueError("추가 페이지의 출처가 다릅니다")
    p = urlsplit(pages[0])
    status, _, raw = _get(f"{p.scheme}://{p.netloc}/robots.txt", deadline)
    if status not in (200, 404, 410):
        raise ValueError("운영자의 접근 규칙을 확인할 수 없습니다")
    rules = robots_rules(_decode(raw, None).splitlines())
    result = CrawlResult()
    for i, url in enumerate(pages):
        if i >= limit or time.monotonic() >= deadline:
            result.frontier_left = pages[i:]
            result.warnings.append("페이지 수 또는 시간 한도에 도달")
            break
        if not rules(url):
            if i == 0:
                raise ValueError("시작 페이지 접근이 제한됨")
            result.robots_skipped.append(url)
            continue
        try:
            if i and delay:
                time.sleep(min(delay, _remaining(deadline)))
            status, headers, raw = _get(url, deadline)
            ct = Message()
            for k,v in headers.items():
                ct[k] = v
            if status != 200 or ct.get_content_type() not in ("text/html", "application/xhtml+xml"):
                raise ValueError("정상 HTML 응답이 아님")
            page = _html_page(url, raw, ct.get_content_charset())
        except (OSError, ValueError, http.client.HTTPException):
            if i == 0:
                raise ValueError("지정한 시작 페이지에서 HTML을 확인하지 못했습니다") from None
            result.warnings.append("일부 지정 웹페이지를 읽지 못함")
            continue
        if i == 0:
            result.start_headers = headers
        result.pages.append(page)
    if not result.pages:
        raise ValueError("점검한 웹페이지가 없습니다")
    return result

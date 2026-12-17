# -*- coding: utf-8 -*-
"""
report.py — 한글 점검서(HTML) 생성.

읽는 사람은 보안 전공자가 아니라 학원 원장·소상공인 사장이다.
  - 영문 기술용어 대신 '어느 글을 내릴지'가 바로 읽히는 문장.
  - 후보마다 자료 번호, 가린 증거, 문맥 분류, 조치 안내를 표시한다.
  - 점수는 운영자가 '내려야 함'을 고른 뒤에만 계산된다(브라우저에서 즉시 반영).
  - '내려야 함'으로 고른 줄은 처리 대장으로 옮겨져 조치 내용·담당 역할·날짜를 적고 CSV로 내려받는다.
  - 사이트 점검(처리방침·수집 서식·HTTPS)은 참고 항목이고, 처리방침 초안을 함께 붙인다.
  - 전체 번호·주민번호 원문은 넣지 않는다. 확인은 출처 페이지를 직접 여는 것.
"""

import html
import json
import re
import uuid
from pathlib import Path
from urllib.parse import urlsplit
from .crawl import local_path
from datetime import datetime
from typing import List

from .policy import NA, OK, WEAK, SiteCheck
from .score import (Candidate, FileCandidate, Report, SEV_CRITICAL, SEV_HIGH,
                    SEV_LABEL, SEV_MEDIUM, KIND_RRN, KIND_MOBILE, KIND_REPTEL,
                    KIND_EMAIL, KIND_BIZNO, KIND_ACCOUNT, KIND_ADDRESS)

# 종류별 사람이 읽을 이름
KIND_KO = {
    KIND_RRN: "주민등록번호",
    KIND_MOBILE: "휴대전화번호",
    KIND_REPTEL: "대표/고객센터 번호",
    KIND_EMAIL: "이메일 주소",
    KIND_BIZNO: "사업자등록번호",
    KIND_ACCOUNT: "계좌번호",
    KIND_ADDRESS: "주소",
}
CTX_KO = {"board_user": "게시판 이용자", "file": "명단 파일 내부", "operator": "운영자", "unknown": "확인 필요"}

# 종류·맥락별 조치 문장과 조문 매핑(해당 '가능성'; 법률자문 아님)
def _advice(c: Candidate) -> str:
    if c.kind == KIND_RRN:
        return "원본에서 실제 주민번호와 공개 여부를 확인하세요. 공개할 근거가 없으면 비공개 조치하세요."
    if c.kind == KIND_MOBILE and c.context == "board_user":
        return "게시판 이용자 연락처로 추정됩니다. 원본을 확인하세요. 해당 글/댓글을 가리거나 번호만 지우세요."
    if c.kind == KIND_MOBILE and c.context == "file":
        return "제공된 명단 파일의 휴대전화 후보입니다. 공개된 사본이 있는지 확인하세요."
    if c.kind == KIND_MOBILE and c.context == "operator":
        return "운영자 연락처로 추정됩니다. 공식 번호면 우리 정보로 표시하세요."
    if c.kind == KIND_MOBILE:
        return "휴대전화번호입니다. 운영자 번호가 아니라면 노출 글을 확인해 내리세요."
    if c.kind == KIND_ADDRESS and c.context == "operator":
        return "학원 소재지 주소로 보입니다. 공개가 정상이면 '우리 정보'로 두세요."
    if c.kind == KIND_ADDRESS:
        return "주소로 보입니다. 명단·글에서 주소를 지우거나 해당 글/파일을 내리세요."
    if c.kind == KIND_ACCOUNT:
        return "계좌번호로 보입니다. 공개가 필요 없으면 가리세요."
    if c.kind == KIND_BIZNO:
        return "사업자등록번호입니다. 보통 공개해도 되지만, 의도치 않은 위치면 확인하세요."
    if c.kind == KIND_REPTEL:
        return "대표/고객센터 번호로 보입니다. 공개가 정상이면 '우리 정보'로 두세요."
    if c.kind == KIND_EMAIL:
        return "이메일 주소입니다. 운영자 대표주소면 정상, 개인 주소면 확인하세요."
    return "원본 페이지를 열어 확인하세요."


def _law(c: Candidate) -> str:
    if c.kind == KIND_RRN:
        return "개인정보 보호법 제24조의2(주민등록번호 처리 제한), 제34조(유출 통지·신고)"
    if c.kind in (KIND_MOBILE, KIND_ACCOUNT, KIND_ADDRESS):
        return "개인정보 보호법 제29조(안전조치), 제34조(유출 통지)"
    return "개인정보 보호법 제30조(처리방침) 참고"


def _esc(s: str) -> str:
    return html.escape(s or "")


def _sev_class(sev: int) -> str:
    return {SEV_CRITICAL: "crit", SEV_HIGH: "high", SEV_MEDIUM: "mid"}.get(sev, "info")


class Sources:
    def __init__(self, urls=(), root=None, output=None):
        self.ids = {}
        self.root = Path(root).resolve() if root else None
        self.output = Path(output).resolve() if output else None
        for url in urls:
            self.label(url)

    def label(self, url):
        if url not in self.ids:
            self.ids[url] = f"자료 {len(self.ids)+1:02d}"
        return self.ids[url]

    def link(self, url):
        label = self.label(url)
        sample = (Path(__file__).resolve().parents[1] / "sample_site").resolve()
        if self.root != sample or not self.output or not url.startswith("file:"):
            return label
        parsed = urlsplit(url)
        if parsed.query or parsed.fragment or parsed.netloc:
            return label
        try:
            path = local_path(url)
            example_name = re.fullmatch(r"(?:index|notice(?:_[1-3])?|post_[1-3]|board|data|syllabus|privacy|event_2025)\.html|roster_2026\.csv|backup_members\.csv|attendance_2026\.xlsx|backup\.sql", path.name)
            if path.parent != sample or not example_name or not path.is_file():
                return label
            # 원본의 사용자 계정·상위 경로가 제출물에 섞이지 않도록 제한한다.
            import os
            rel = Path(os.path.relpath(path, self.output.parent)).as_posix()
        except (ValueError, OSError):
            return label
        if rel.count("../") > 1 or not re.fullmatch(r"[A-Za-z0-9_./-]+", rel) or re.search(r"\d{5,}",rel) or sum(ch.isdigit() for ch in rel) >= 7:
            return label
        return f'<a href="{_esc(rel)}" target="_blank" rel="noopener">{label} · {_esc(path.name)}</a>'


def render(report: Report, target: str, consent: bool,
           pages_scanned: int, stopped_reason: str,
           frontier_left: int = 0, checks: List[SiteCheck] = (),
           policy_draft: str = "", robots_skipped: int = 0,
           sitemap_added: int = 0, sources=None) -> str:
    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    sources = sources if sources is not None else Sources()
    # 후보를 심각도 내림차순으로
    cands = sorted(report.candidates, key=lambda c: -c.suggested_severity())
    files = report.files

    rows = []
    # 파일 후보(치명)를 맨 위에
    for i, fc in enumerate(files):
        rid = f"f{i}"
        rows.append(f"""
        <tr class="crit" data-sev="{SEV_CRITICAL}" data-id="{rid}" data-kind="명단/백업 파일"
            data-ev="{sources.label(fc.url)}" data-src="{sources.label(fc.url)}">
          <td>치명</td>
          <td>명단/백업 파일</td>
          <td class="ev">{sources.link(fc.url)}</td>
          <td>{_esc(fc.reason)}<br><b>조치:</b> 실제 공개 여부와 내용을 확인하고 필요하면 게시 위치를 변경하세요.</td>
          <td>개인정보 보호법 제29조(안전조치)</td>
          <td>{_radio(rid)}</td>
        </tr>""")

    for i, c in enumerate(cands):
        sev = c.suggested_severity()
        rid = f"c{i}"
        src = "<br>".join(sources.link(u) for u in c.sources)
        ctx_ko = CTX_KO[c.context]
        rows.append(f"""
        <tr class="{_sev_class(sev)}" data-sev="{sev}" data-id="{rid}"
            data-kind="{_esc(KIND_KO.get(c.kind, c.kind))}" data-ev="{_esc(c.masked)}"
            data-src="{_esc(', '.join(sources.label(u) for u in c.sources))}">
          <td>{SEV_LABEL[sev]}</td>
          <td>{KIND_KO.get(c.kind, c.kind)}<br><small>{ctx_ko}</small></td>
          <td class="ev"><b>{_esc(c.masked)}</b><br><small class="why">{_esc(c.note)}</small><br>{src}</td>
          <td>{_esc(_advice(c))}</td>
          <td>{_esc(_law(c))}</td>
          <td>{_radio(rid)}</td>
        </tr>""")

    total_rows = len(rows)
    max_possible = sum(c.suggested_severity() for c in cands) + SEV_CRITICAL * len(files)

    st_cls = {OK: "ok", WEAK: "weak", NA: "na"}
    check_rows = "".join(
        f"<tr><td>{_esc(k.item)}</td><td class='st {st_cls.get(k.status, 'chk')}'>{_esc(k.status)}</td>"
        f"<td>{_esc(k.detail)}"
        + ("<br>" + sources.link(k.url) if k.url else "")
        + f"</td><td>{_esc(k.law)}</td></tr>"
        for k in checks) or "<tr><td colspan='4'>사이트 점검 항목 없음</td></tr>"
    n_weak = sum(1 for k in checks if k.status == WEAK)

    return _TEMPLATE.format(
        now=now, target="운영자 지정 웹페이지" if target.startswith(("https:", "http:")) else "운영자 제공 로컬 사본",
        consent="예" if consent else "아니오",
        pages=pages_scanned, stopped=_esc(stopped_reason),
        frontier=frontier_left,
        sitemap_added=sitemap_added, robots_skipped=robots_skipped,
        n_cand=len(cands), n_file=len(files),
        rows="".join(rows),
        total_rows=total_rows,
        max_possible=min(max_possible, 100),
        check_rows=check_rows, n_weak=n_weak,
        policy_draft=_esc(policy_draft),
        store_key=json.dumps("noout:" + uuid.uuid4().hex),
    )


def _radio(rid: str) -> str:
    return (
        f'<label><input type="radio" name="{rid}" value="0" checked onchange="recalc()"> 확인 전</label><br>'
        f'<label><input type="radio" name="{rid}" value="take" onchange="recalc()"> 내려야 함</label><br>'
        f'<label><input type="radio" name="{rid}" value="ok" onchange="recalc()"> 우리 정보</label><br>'
        f'<label><input type="radio" name="{rid}" value="fp" onchange="recalc()"> 오탐</label>'
    )


_TEMPLATE = """<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta http-equiv="X-UA-Compatible" content="IE=edge">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>노출리포트 점검서</title>
<style>
  body{{font-family:-apple-system,"Apple SD Gothic Neo","Malgun Gothic",sans-serif;
       margin:0;padding:0;color:#1a1a1a;background:#f6f7f9;}}
  .wrap{{max-width:980px;margin:0 auto;padding:16px;}}
  h1{{font-size:22px;margin:8px 0;}}
  .banner{{background:#fff3cd;border:1px solid #ffe08a;padding:10px 14px;border-radius:8px;
           font-size:13px;margin:10px 0;}}
  .meta{{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 14px;font-size:14px;}}
  .meta b{{display:inline-block;min-width:92px;color:#555;}}
  .scorebox{{display:flex;gap:16px;align-items:center;background:#fff;border:1px solid #e3e6ea;
             border-radius:8px;padding:14px;margin:12px 0;}}
  .score{{font-size:40px;font-weight:700;}}
  .score small{{font-size:14px;font-weight:400;color:#777;}}
  table{{width:100%;border-collapse:collapse;background:#fff;font-size:13px;margin-top:8px;}}
  th,td{{border:1px solid #e3e6ea;padding:8px;vertical-align:top;text-align:left;}}
  th{{background:#f0f2f5;position:sticky;top:0;}}
  td.ev b{{font-family:ui-monospace,Menlo,monospace;}}
  .snip{{color:#666;font-size:12px;}}
  tr.crit td:first-child{{color:#b00020;font-weight:700;}}
  tr.high td:first-child{{color:#d35400;font-weight:700;}}
  tr.mid  td:first-child{{color:#9a7d0a;font-weight:700;}}
  tr.info td:first-child{{color:#888;}}
  label{{font-size:12px;white-space:nowrap;}}
  .foot{{font-size:12px;color:#777;margin:16px 0;line-height:1.6;}}
  a{{color:#1558d6;}}
  h2{{font-size:17px;margin:26px 0 6px;}}
  .sub{{font-size:13px;color:#666;margin:0 0 6px;}}
  .why{{color:#8a6d00;}}
  td.st{{font-weight:700;white-space:nowrap;}}
  td.ok{{color:#1e7d32;}} td.weak{{color:#c0392b;}} td.na{{color:#888;}} td.chk{{color:#9a7d0a;}}
  #ledger input[type=text]{{width:100%;box-sizing:border-box;font-size:12px;padding:3px;}}
  #ledger input[type=date]{{font-size:12px;}}
  .btn{{font-size:13px;padding:6px 12px;border:1px solid #1558d6;background:#fff;color:#1558d6;
        border-radius:6px;cursor:pointer;margin:6px 6px 0 0;}}
  pre.draft{{white-space:pre-wrap;background:#fff;border:1px solid #e3e6ea;border-radius:8px;
             padding:12px 14px;font-size:13px;line-height:1.6;font-family:inherit;}}
</style></head>
<body><div class="wrap">
  <h1>공개면 개인정보 노출 점검서 <small style="font-size:13px;color:#888;">— 노출리포트</small></h1>
  <div class="banner">
    이 점검은 <b>운영자 동의</b> 아래 <b>지정한 자료</b>를 확인했습니다.
    로그인·비밀번호·우회는 쓰지 않았고, 주민번호는 끝 두 자리만 표시합니다.
    아래 점수는 <b>운영자 확인 항목의 우선순위</b>를 나타내는 참고값이며 과징금 고지나 법률 자문이 아닙니다.
  </div>
  <div class="meta">
    <p><b>대상</b> {target}</p><p>출처 링크가 생략된 자료는 실행 시 --sources로 표시한 자료 번호와 대조하세요.</p>
    <p><b>점검일시</b> {now}</p>
    <p><b>운영자 동의</b> {consent}</p>
    <p><b>점검 범위</b> 확인한 HTML {pages}페이지 — {stopped}
       · 접근 제한 및 읽기 실패 자료는 점검 범위에서 제외</p>
    <p><b>사이트맵·robots</b> 링크 없이 사이트맵에서만 찾은 페이지 {sitemap_added}개 ·
       robots.txt 금지 경로라 열지 않은 주소 {robots_skipped}개</p>
    <p><b>발견 후보</b> 항목 {n_cand}건 · 파일 {n_file}건 (모두 '확인 전' 상태로 시작)</p>
  </div>

  <div class="scorebox">
    <div class="score"><span id="scoreVal">0</span><small> / 100 점</small></div>
    <div>
      <div><b>점수는 '내려야 함'으로 고른 항목만 합산됩니다.</b></div>
      <div style="font-size:13px;color:#666;">파일을 내리면 그 파일에서만 나온 항목은 점수와 대장에 한 번만 반영됩니다. 완료 표시는 조치 기록이며 공개 상태를 다시 확인해야 합니다.</div>
      <div id="progress" style="font-size:12px;color:#888;margin-top:4px;"></div>
    </div>
  </div>

  <p><a href="#ledger-title">처리 대장</a> · <a href="#field-check">현장 체크리스트</a></p>\n  <table id="tbl">
    <thead><tr>
      <th>심각도</th><th>종류</th><th>증거(마스킹)·출처</th><th>조치 안내</th>
      <th>관련 조문(가능성)</th><th>운영자 확인</th>
    </tr></thead>
    <tbody>{rows}</tbody>
  </table>

  <details><summary>사이트 점검·처리방침 참고자료</summary><h2>사이트 점검 (참고 항목 · 점수 미반영) — 미흡 {n_weak}건</h2>
  <p class="sub">처리방침·개인정보 수집 서식·전송 구간 암호화를 확인했습니다. 고칠 목록으로만 씁니다.</p>
  <table>
    <thead><tr><th>항목</th><th>판정</th><th>내용</th><th>관련 조문(가능성)</th></tr></thead>
    <tbody>{check_rows}</tbody>
  </table>

  </details><h2 id="ledger-title">처리 대장</h2>
  <p class="sub">위 표에서 선택한 조치가 모입니다. 조치 내용·담당 역할·날짜를 적고
     CSV로 내려받아 보관하세요. 입력 내용은 이 탭에 임시 저장됩니다.</p>
  <table id="ledger">
    <thead><tr><th>번호</th><th>종류</th><th>증거(마스킹)</th><th>출처</th>
      <th>조치 내용</th><th>담당</th><th>조치일</th><th>완료</th></tr></thead>
    <tbody><tr class="empty"><td colspan="8">아직 '내려야 함'으로 고른 항목이 없습니다.</td></tr></tbody>
  </table>
  <button class="btn" type="button" onclick="downloadLedger()">처리 대장 CSV 내려받기</button>

  <details><summary>학원용 개인정보 처리방침 초안</summary><h2>개인정보 처리방침 초안</h2>
  <p class="sub">점검 결과로 만든 참고 문안입니다. 【 】 칸을 채우고 게시 전에 작성지침과 대조하세요.</p>
  <pre class="draft" id="draft">{policy_draft}</pre>
  <button class="btn" type="button" onclick="copyDraft()">초안 복사</button>

  </details><div class="foot" id="field-check">
    <p><b>현장 체크리스트(자동 도구가 못 보는 범위)</b></p>
    <p><a href="#ledger-title">처리 대장으로 이동</a></p>\n    <label><input type="checkbox" class="field-task"> 운영자가 로그인 뒤에 보이는 명단의 공개 범위를 확인했다.</label><br>
    <label><input type="checkbox" class="field-task"> 이미지 명단과 동적으로 표시되는 게시글을 직접 확인했다.</label><br>
    <label><input type="checkbox" class="field-task"> 조치한 원본을 다시 열어 공개 상태를 확인하고 처리 대장을 보관했다.</label>
    <p>본 점검서는 이 기기 세션에서 생성되었으며, 자동 생성 칸에는 가린 증거와 자료 번호를 저장합니다. 자유 메모에는 원문 개인정보를 적지 마세요.</p>
  </div>
</div>

<script>
var KEY = {store_key};
function load(){{ try{{ return JSON.parse(sessionStorage.getItem(KEY) || '{{}}'); }}catch(e){{ return {{}}; }} }}
function save(st){{ try{{ sessionStorage.setItem(KEY, JSON.stringify(st)); }}catch(e){{}} }}
var state = load();  // {{ radio: {{id: value}}, ledger: {{id: {{act, who, day, done}}}} }}
state.radio = state.radio || {{}}; state.ledger = state.ledger || {{}};

// '내려야 함'으로 고른 항목의 data-sev 합(최대 100)
function recalc(){{
  var rows = document.querySelectorAll('#tbl tbody tr');
  var total = 0, taken = 0, decided = 0, picked = [];
  var files = new Set();
  Array.prototype.forEach.call(rows,function(tr){{
    var choice = tr.querySelector('input[type=radio]:checked');
    if(tr.dataset.id.charAt(0) === 'f' && choice && choice.value === 'take') files.add(tr.dataset.src);
  }});
  Array.prototype.forEach.call(rows,function(tr){{
    var sel = tr.querySelector('input[type=radio]:checked');
    if(!sel) return;
    state.radio[tr.dataset.id] = sel.value;
    if(sel.value !== '0') decided++;
    if(sel.value === 'take'){{
      taken++;
      var covered = tr.dataset.id.charAt(0) === 'c' && tr.dataset.src.split(', ').every(function(s){{ return files.has(s); }});
      if(!covered){{ total += Number(tr.dataset.sev); picked.push(tr); }}
    }}
  }});
  if(total>100) total=100;
  document.getElementById('scoreVal').textContent = total;
  document.getElementById('progress').textContent =
    '확인 완료 ' + decided + '/' + rows.length + ' · 내려야 함 ' + taken + '건 · 처리 대장 ' + picked.length + '건';
  drawLedger(picked);
  save(state);
}}

function esc(s){{ var d=document.createElement('div'); d.textContent=s==null?'':s; return d.innerHTML.replace(/\x22/g,'&quot;').replace(/'/g,'&#39;'); }}

function drawLedger(picked){{
  var body = document.querySelector('#ledger tbody');
  if(!picked.length){{ body.innerHTML = '<tr class="empty"><td colspan="8">아직 &#39;내려야 함&#39;으로 고른 항목이 없습니다.</td></tr>'; return; }}
  body.innerHTML = picked.map(function(tr, i){{
    var id = tr.dataset.id, v = state.ledger[id] || {{}};
    var src = tr.dataset.src || '';
    return '<tr data-id="'+id+'"><td>'+(i+1)+'</td><td>'+esc(tr.dataset.kind)+'</td><td>'+esc(tr.dataset.ev)+'</td>'+
      '<td>'+esc(src)+'</td>'+
      '<td><input type="text" data-f="act" value="'+esc(v.act)+'" placeholder="예) 글 비공개 전환"></td>'+
      '<td><input type="text" data-f="who" value="'+esc(v.who)+'" placeholder="담당"></td>'+
      '<td><input type="date" data-f="day" value="'+esc(v.day)+'"></td>'+
      '<td><input type="checkbox" data-f="done"'+(v.done?' checked':'')+'></td></tr>';
  }}).join('');
}}

document.addEventListener('input', function(e){{
  var tr = e.target.parentNode; while(tr && tr.tagName !== 'TR') tr = tr.parentNode;\n  if(!tr || !tr.dataset || !tr.dataset.id || !e.target.dataset.f) return;
  var v = state.ledger[tr.dataset.id] = state.ledger[tr.dataset.id] || {{}};
  v[e.target.dataset.f] = e.target.type === 'checkbox' ? e.target.checked : e.target.value;
  save(state);
}});

function csvCell(s){{ s = s==null?'':String(s); if (/^\\s*[=+@-]/.test(s)) s="'"+s; return /[",\\r\\n]/.test(s) ? '"'+s.replace(/"/g,'""')+'"' : s; }}
function ledgerCsv(){{
  var lines = [['번호','종류','증거(마스킹)','출처','조치 내용','담당','조치일','완료']];
  Array.prototype.forEach.call(document.querySelectorAll('#ledger tr[data-id]'),function(tr, i){{
    var src = document.querySelector('#tbl tr[data-id="'+tr.dataset.id+'"]');
    var v = state.ledger[tr.dataset.id] || {{}};
    lines.push([i+1, src.dataset.kind, src.dataset.ev, src.dataset.src, v.act, v.who, v.day, v.done?'완료':'']);
  }});
  return '\\ufeff' + lines.map(function(r){{ return r.map(csvCell).join(','); }}).join('\\r\\n');
}}
function downloadLedger(){{
  var csv = ledgerCsv();
  var blob = new Blob([csv], {{type:'text/csv;charset=utf-8'}});
  if(navigator.msSaveOrOpenBlob){{ navigator.msSaveOrOpenBlob(blob, '처리대장.csv'); return; }}
  var a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = '처리대장.csv'; document.body.appendChild(a); a.click(); document.body.removeChild(a); window.setTimeout(function(){{ URL.revokeObjectURL(a.href); }},1500);
}}

function copyDraft(){{
  var t = document.getElementById('draft').textContent;
  if(navigator.clipboard) navigator.clipboard.writeText(t);\n  else if(window.clipboardData) window.clipboardData.setData("Text", t);
}}

var fieldTasks = document.querySelectorAll('.field-task');
Array.prototype.forEach.call(fieldTasks, function(el,i){{
  el.checked = Boolean((state.field || {{}})[i]);
  el.addEventListener('change',function(){{
    state.field = state.field || {{}};
    state.field[i] = el.checked;
    save(state);
  }});
}});

// 저장된 선택 복원
Object.keys(state.radio).forEach(function(id){{
  var r = document.querySelector('input[name="'+id+'"][value="'+state.radio[id]+'"]');
  if(r) r.checked = true;
}});
recalc();
</script>
</body></html>
"""

"""운영자 조치 검토가 필요한 문구인가. 자료 예제는 모두 합성이며 단위는 문구 1개."""
from pathlib import Path
import csv
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from noout.crawl import _html_page
from noout.score import aggregate

# 예상 판정은 검출 전에 사람이 지정한 레이블이다. 빈칸/태그 분리 등 어려운 예도 포함한다.
CASES = [
    ("게시글 연락처",1,"학부모 작성자 010-0000-0011"),
    ("문의 댓글",1,"댓글 연락주세요 010 0000 0012"),
    ("휴대전화 점 구분",1,"작성자 010.0000.0013"),
    ("지난 행사 당첨자",1,"당첨자 연락처 01000000014"),
    ("구형 번호",1,"학부모 011-000-0015"),
    ("문단 분리 번호",1,"작성자 010-<span>0000</span>-0016"),
    ("가정 주소",1,"학부모 주소 서울특별시 강남구 가상로 11"),
    ("두 사람 연락처",1,"회원 연락주세요 010-0000-0017 / 010-0000-0018"),
    ("주민번호 열",1,"jumin 850412-1234560"),
    ("신규 형식 예시",1,"아동 210815-4718260"),
    ("학부모 환불",1,"환불 계좌 123-0000-0001"),
    ("글자로 풀어 쓴 연락처",1,"학부모 연락 공일공-공공공공-공공이공"),
    ("국번 대표번호",0,"대표전화 1588-0000"),
    ("학원 소재지",0,"오시는 길 서울특별시 강남구 가상로 21"),
    ("학원 이메일",0,"학원 대표 office@example.invalid"),
    ("일정",0,"설명회 2026년 12월 2일"),
    ("학교 안내 전화",0,"고객센터 전화 02-000-0010"),
    ("공식 업무용 휴대전화",0,"학원 대표전화 010-0000-0031"),
    ("수업 시간표",0,"월요일 14시 국어 수업"),
    ("주문 참조번호",0,"주문 식별코드 123-0000-0002"),
    ("공지 접수번호",0,"접수번호 42"),
    ("대표 무료전화",0,"문의 대표전화 080-000-0010"),
    ("자료실 버전",0,"자료실 2026 개정 3판"),
    ("공시 이메일",0,"담당 부서 contact@example.invalid"),
]


def evaluate():
    rows=[]
    for i,(label,truth,body) in enumerate(CASES,1):
        p=_html_page("https://fixture.invalid/review.html",("<p>"+body+"</p>").encode())
        positive=any(c.suggested_severity()>0 for c in aggregate([p]).candidates)
        verdict=("TP" if positive else "FN") if truth else ("FP" if positive else "TN")
        rows.append((i,label,truth,int(positive),verdict))
    return rows


if __name__=="__main__":
    from collections import Counter
    rows=evaluate()
    if "--save" in sys.argv:
        out=Path(__file__).resolve().parents[1]/"평가자료/합성문구_판정결과.csv"
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w",encoding="utf-8-sig",newline="") as f:
            w=csv.writer(f);w.writerow(["번호","문구 유형","정답","실측","분류"]);w.writerows(rows)
    c=Counter(i[-1] for i in rows)
    print(dict(c))
    print("정밀도 %.1f%% · 재현율 %.1f%% · 오탐률 %.1f%%" %
          (100*c['TP']/(c['TP']+c['FP']),100*c['TP']/(c['TP']+c['FN']),100*c['FP']/(c['FP']+c['TN'])))
    for _,label,_,_,v in rows:
        if v in ("FP","FN"):print(v,label)

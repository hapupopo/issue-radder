#!/usr/bin/env python3
"""텔레그램용 'A4 1장 요약' HTML 생성 (이미지는 scripts/render_a4.js 가 만든다).

입력: data/DAY/*.json (+ 선택: data/DAY/a4.json {"key": [{"head": "...", "body": "..."}] } — '오늘의 핵심' 3줄)
출력: telegram/a4/latest.html
사용: python3 telegram/a4.py [YYYY-MM-DD]
"""
import json, re, sys, html, datetime as dt
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from build import DATA, FILES, SITE, d, fmt, diff, load, in_window  # noqa: E402

e = lambda s: html.escape(str(s or ''), quote=True)
WD = '월화수목금토일'


def cut(s, n):
    s = (s or '').strip()
    return s if len(s) <= n else s[:n - 1].rstrip() + '…'


def _majors():
    p = ROOT / 'config' / 'major_outlets.json'
    return json.load(open(p, encoding='utf-8')).get('outlets', []) if p.exists() else []


def is_major(r):
    o = r.get('outlet') or ''
    return any(m in o for m in _majors())


def prefer_major(rows, n):
    """주요기사는 가급적 주요매체에서(2026-11-24 KIM). rows 는 이미 우선순위대로 정렬된 상태.
    주요매체 기사를 먼저 n건까지, 모자라면 비주요매체로 채우되 주요매체 기사와 같은 issue 는 건너뛴다."""
    major = [r for r in rows if is_major(r)]
    sel = major[:n]
    covered = {r.get('issue') for r in sel}
    for r in rows:
        if len(sel) >= n:
            break
        if r in sel or r.get('issue') in covered:
            continue
        sel.append(r)
        covered.add(r.get('issue'))
    return sel


def diverse(rows, per):
    """같은 키워드가 한쪽에 몰리지 않도록 키워드별 per건까지만 먼저 고르고, 남는 자리는 나머지로 채운다."""
    cnt, first, rest = {}, [], []
    for r in rows:
        k = r.get('keyword')
        (first if cnt.get(k, 0) < per else rest).append(r)
        cnt[k] = cnt.get(k, 0) + 1
    return first + rest


def _norm(t):
    """괄호 속 부가설명·기호·공백을 뺀 행사 이름."""
    t = re.sub(r'[(\[（【][^)\]）】]*[)\]）】]', '', t or '')
    return re.sub(r'[^0-9A-Za-z가-힣]', '', t).lower()


def same_event(a, b):
    """두 일정 제목이 같은 행사인지(한쪽 이름이 다른 쪽에 통째로 들어 있거나 글자쌍이 70% 이상 겹침)."""
    x, y = _norm(a), _norm(b)
    if not x or not y:
        return False
    if min(len(x), len(y)) >= 5 and (x in y or y in x):
        return True
    bx, by = {x[i:i + 2] for i in range(len(x) - 1)}, {y[i:i + 2] for i in range(len(y) - 1)}
    return bool(bx and by) and len(bx & by) / len(bx | by) >= 0.7


PREVIEW = ('예정', '예고', '앞두', '앞둔', '개최', '열린다', '돌입')


def is_past(r, day):
    """집중이슈 중 이미 지나간 일정 예고 기사인지 (KIM 요청 2026-11-15).
    ① 제목에 적힌 날짜(11/9, 11/9~10, 16일 등)가 모두 오늘 이전이면 지나간 일정, 하나라도 오늘 이후면 남김
    ② 날짜가 없고 제목이 '예정·예고·개최' 같은 예고 기사인데 기사 날짜가 오늘 이전이면 이미 열린 일정"""
    y = int(day[:4])
    ds = []
    for m, a, b in re.findall(r'(?<!\d)(1[0-2]|[1-9])/(3[01]|[12]\d|[1-9])(?:\s*~\s*(?:(?:1[0-2]|[1-9])/)?(3[01]|[12]\d|[1-9]))?(?!\d)', r.get('title') or ''):
        try:
            ds.append(dt.date(y, int(m), int(b or a)).isoformat())
        except ValueError:
            pass
    # 'N일'(같은 달) 표기도 날짜로 본다. 오늘 이후 날짜가 하나라도 있으면 앞으로의 일정이라 남긴다.
    md = (r.get('date') or day)[:8]
    ds += [f'{md}{int(n):02d}' for n in re.findall(r'(?<![\d/~])(3[01]|[12]\d|[1-9])일(?!차|간)', r.get('title') or '')]
    if ds and max(ds) >= day:
        return False
    if ds:
        return True
    return (r.get('date') or day) < day and any(w in (r.get('title') or '') for w in PREVIEW)


# ── 카드뉴스·A4 정렬·배제 규칙(2026-12-13 KIM 요청) — 단어 목록은 config/card_rules.json ──
def _rules():
    p = ROOT / 'config' / 'card_rules.json'
    return json.load(open(p, encoding='utf-8')) if p.exists() else {}


RULES = _rules()
_has = lambda t, ws: any(w in t for w in ws)


def is_gossip(r):
    """회장·오너일가 가십성 기사인지(2026-12-13 KIM: 이미지에서 배제). 판단 순서는 config/card_rules.json '_규칙' 참조.
    제목에 오너 이름·오너 표현이 있을 때 ① 대통령·정부·국회 공식 행사면 남김 ② 승계·지분·상속·사생활 등 단어가 있으면 제외
    ③ 비전·매출·투자·수출 등 사업 단어가 있으면 남김 ④ 그 밖의 오너 중심 기사(제사·근황·평판 등)는 제외.
    오너 이름 없이 '회장'만 있으면 사생활·지배구조 단어가 함께 있을 때만 제외."""
    t = (r.get('title') or r.get('head') or '')
    owner = _has(t, RULES.get('owner_names', [])) or _has(t, RULES.get('owner_terms', []))
    if not owner:
        return '회장' in t and _has(t, RULES.get('gossip_words', []))
    if _has(t, RULES.get('official_ctx', [])):
        return False
    if _has(t, RULES.get('gossip_words', [])):
        return True
    return not _has(t, RULES.get('business_ctx', []))


def tier(r):
    """정렬 순위: 0 = CJ(당사·그룹) 관련, 1 = 정부·국회 관련, 2 = 산업계 일반.
    CJ 판단은 제목·요약 속 회사·브랜드 이름 또는 기사 분류(scope CJ·그룹). 'CJ제일제당' 키워드여도 본문에 당사가 없으면(CPTPP 등) CJ로 보지 않는다."""
    t = (r.get('title') or '') + ' ' + (r.get('summary') or '')
    if r.get('scope') in ('CJ', '그룹') or _has(t, RULES.get('cj_words', [])):
        return 0
    if r.get('keyword') in RULES.get('gov_keywords', []) or _has(t, RULES.get('gov_words', [])):
        return 1
    return 2


def by_tier(rows):
    """CJ → 정부 → 산업계 순으로 다시 세운다(같은 순위 안에서는 원래 순서 유지)."""
    return sorted(rows, key=tier)


def upcoming(D, day, today_rows, n_week, n_later=3):
    """'향후일정'(2026-12-13 KIM): 이번 주(내일~6일 뒤) 주요일정 + 그 뒤 30일 안의 '확정된 중요 일정'.
    이번 주 고르는 기준은 그대로(CJ관련·필수 → 국회 → 농식품부 → 기타 부처, 금일 일정·겹친 행사는 한 번만).
    이번 주 뒤 일정은 cj·must·important 표시가 있고, 제목·설명에 '예정·검토·추진·전망·예상·공고 전' 같은 미확정 표현이 없으며
    날짜가 YYYY-MM-DD 로 정해진 것만, 최대 n_later 건. 반환값 각 항목에 later=True 표시."""
    x = d(day)
    end = (x + dt.timedelta(days=6)).isoformat()
    far = (x + dt.timedelta(days=RULES.get('upcoming_days', 30))).isoformat()
    rows = [dict(r, who=r['org'], src='m') for r in D['ministry'] if day < (r.get('date') or '') <= far]
    rows += [dict(r, who='국회', src='a') for r in D['assembly'] if day < (r.get('date') or '') <= far]
    rows = [r for r in rows if len(r['date']) == 10 and not any(same_event(r['title'], t['title']) for t in today_rows)]
    prio = lambda r: (0 if (r.get('cj') or r.get('must')) else 1 if r['src'] == 'a' else 2 if r['who'] == '농식품부' else 3)
    unconf = RULES.get('unconfirmed_words', [])
    later_ok = lambda r: ((r.get('cj') or r.get('must') or r.get('important')) and r.get('confirmed') is not False
                          and not _has(' '.join(str(r.get(f) or '') for f in ('title', 'detail', 'note')), unconf))
    sel = []
    for r in sorted(rows, key=lambda r: (prio(r), r['date'], r.get('time') or '99')):
        if any(p['date'] == r['date'] and same_event(p['title'], r['title']) for p in sel):
            continue
        sel.append(r)
    later = [dict(r, later=True) for r in sel if r['date'] > end and later_ok(r)][:n_later]
    week = [r for r in sel if r['date'] <= end][:max(0, n_week - len(later))]
    key = lambda r: (r['date'], r.get('time') or '99')
    return sorted(week, key=key) + sorted(later, key=key)


def latest_day():
    return sorted(p.name for p in DATA.iterdir() if p.is_dir() and all((p / f'{f}.json').exists() for f in FILES))[-1]


def make(day):
    D = load(day)
    x = d(day)
    sig_cls = {'유의': 'y', '기회': 'g', '관찰': 'o'}
    rank = {'유의': 0, '기회': 1, '관찰': 2}

    # 오늘의 핵심: a4.json 이 있으면 그것, 없으면 최근 집중이슈(유의·기회 우선) 3건
    kp = DATA / day / 'a4.json'
    a4cfg = json.load(open(kp, encoding='utf-8')) if kp.exists() else {}
    key = a4cfg.get('key', [])
    # a4.json "exclude": 이미지 집중이슈·주요기사에서 뺄 focus/news id 목록(반복 노출·확인 필요 건, 사이트에는 그대로)
    skip = set(a4cfg.get('exclude', []))
    # 집중이슈는 시각이 없어 같은 기사(URL)의 기사 날짜·시각을 붙여 발행 기준을 판단한다
    nmap = {r['url']: r for r in D['news'] if r.get('url')}
    D['focus'] = [dict(r, date=nmap[r['url']]['date'], time=nmap[r['url']].get('time')) if r.get('url') in nmap else r for r in D['focus']]
    focus = [r for r in D['focus'] if r.get('date') and in_window(r, day) and not is_past(r, day) and not is_gossip(r) and r.get('id') not in skip]
    if not key:
        pick = diverse(sorted(focus, key=lambda r: (rank.get(r['signal'], 9), -d(r['date']).toordinal())), 1)[:3]
        key = [{'head': r['title'], 'body': cut(r.get('summary'), 60)} for r in pick]
    s_key = ''.join(f'<li><span class="n">{i + 1}</span><span><b>{e(k["head"])}</b>{(" — " + e(k["body"])) if k.get("body") else ""}</span></li>' for i, k in enumerate(key[:3]))

    # 금일 일정: 대통령 → 총리 → 국회 → 부처 순, 같은 구분 안에서는 시간순 (KIM 요청 2026-11-15)
    cat_rank = {'대통령': 0, '총리': 1, '국회': 2, '부처': 3}
    tkey = lambda r: (cat_rank.get(r.get('cat'), 4), r.get('time') or '99:99')
    today = sorted(D['today'], key=tkey)[:12]
    s_today = ''.join(f'<tr><td class="t">{("<b>" + e(r["time"]) + "</b>") if r.get("time") else "종일"}</td><td><span class="who">{e(r["org"])}</span> {e(cut(r["title"], 48))}{(" (" + e(r["place"]) + ")") if r.get("place") else ""}</td></tr>' for r in today)

    # 향후일정(2026-12-13 KIM): 이번 주 주요일정 + 이후 30일 안의 확정된 중요 일정(upcoming 참조), 최대 10건
    wk = upcoming(D, day, D['today'], 10)
    s_wk = ''.join(f'<tr><td class="t"><b>{fmt(r["date"])}</b></td><td>{"<span class=must>확정</span>" if r.get("later") else ""}{"<span class=cj>그룹사</span>" if r.get("cj") else ""}<span class="who">{e(r["who"])}</span> {e(cut(r["title"], 46))}{"<span class=must>필수</span>" if r.get("must") else ""}</td></tr>' for r in wk)

    # 집중이슈: 직전 발행 이후(월요일은 금요일 발행 이후·주말), 당일 조간 우선 → 유의·기회 우선
    fx = by_tier(diverse(sorted(focus, key=lambda r: (r['date'] != day, rank.get(r['signal'], 9), -d(r['date']).toordinal())), 2)[:6])  # CJ→정부→산업계
    s_focus = ''.join(f'<div class="iss"><span class="tag {sig_cls.get(r["signal"], "o")}">{e(r["signal"])}</span><b>{e(cut(r["title"], 42))}</b><p>{e(cut(r.get("summary"), 80))}</p></div>' for r in fx)

    # 오늘 기사
    # 집중이슈·주요기사 통합(KIM 요청 2026-11-16): 위 집중이슈에 이미 나온 기사(같은 URL·제목)는 다시 싣지 않는다
    shown = {r.get('url') for r in fx} | {_norm(r['title']) for r in fx} | {_norm(k.get('head')) for k in key[:3]}
    news = sorted([r for r in D['news'] if in_window(r, day) and r.get('id') not in skip and not is_gossip(r) and r.get('url') not in shown and _norm(r['title']) not in shown], key=lambda r: (r['date'] == day, r['date'] + (r.get('time') or '')), reverse=True)
    news = by_tier(prefer_major(news, 5))  # CJ→정부→산업계
    s_news = ''.join(f'<li>{e(cut(r["title"], 52))} <em>{e(r["outlet"])}</em></li>' for r in news) or '<li>오늘 기사 없음</li>'

    # 지원사업·R&D: 마감 남은 것 + 예정
    def nxt(r):
        c, o = r.get('close'), r.get('open')
        if c and len(c) == 10 and day <= c <= (x + dt.timedelta(days=90)).isoformat():  # 다년 사업 종료일 등 먼 기한은 제외
            return c, fmt(c)
        if o and o > day[:len(o)]:
            return (o + '-99')[:10], (fmt(o) + (' 예상' if len(o) == 7 else '')).replace('월 중 예상', '월 예상')
        return None
    # '예상'(추정 일정)은 이미지에서 뺀다 (KIM 요청 2026-11-03)
    est = lambda r: any(len(r.get(f) or '') == 7 for f in ('open', 'close')) or '예상' in (r.get('note') or '') or '예정' in r['name']
    sup = sorted([(k, r) for r in D['support'] if not est(r) and (k := nxt(r))], key=lambda kr: kr[0][0])[:3]
    s_sup = ''.join(f'<tr><td class="t"><b>{e(k[1])}</b></td><td>{e(cut(r["name"], 44))}</td></tr>' for k, r in sup) or '<tr><td>다가오는 일정 없음</td></tr>'

    date_txt = f'{x.year}. {x.month}. {x.day}.({WD[x.weekday()]})'
    box = lambda t, sub, body, tbl=True: f'<div class="box"><h3>{t} <span>{sub}</span></h3>{"<table>" + body + "</table>" if tbl else body}</div>' if body else ''
    return f'''<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>이슈레이더 A4 {day}</title><style>{CSS}</style></head><body>
<header><h1>전략지원 이슈레이더<small>데일리 1장 요약</small></h1><div class="date"><b>{date_txt}</b>정부·국회·언론 공개자료 기준</div></header>
{f'<section class="key"><h2>오늘의 핵심</h2><ol>{s_key}</ol></section>' if s_key else ''}
<div class="cols"><div class="col">
{box('금일 정부·국회 일정', fmt(day), s_today)}
{box('향후일정', '이번 주 + 확정된 중요 일정 · <span class="must">필수</span> 꼭 챙길 일정', s_wk)}
</div><div class="col">
{box('집중이슈', '유의 · 기회 · 관찰', s_focus, False)}
{box('오늘의 주요 기사', '당일 조간 우선', '<ul class="news">' + s_news + '</ul>', False)}
</div></div>
<footer><span>전략지원 · 공개자료를 요약한 참고용 자료입니다.</span><span>전체 리포트 {SITE.replace("https://", "")}</span></footer>
<script>/* A4 한 장에 맞을 때까지 글자 크기를 줄인다 */
(function(){{var s=12.2;var b=document.body;function over(){{return [].some.call(document.querySelectorAll('.col'),function(c){{return c.scrollHeight>c.clientHeight+1}})||b.scrollHeight>1123}}
while(over()&&s>8.5){{s-=0.2;b.style.fontSize=s+'px'}}document.documentElement.dataset.fit=s}})();</script>
</body></html>'''


CSS = '''
@page{size:A4;margin:0}
:root{--fg:#1f1e1b;--mut:#6b6862;--line:#e4e1d8;--warn:#b26b00;--ok:#1d7a46;--cj:#6a3fb5;--navy:#1f2a44}
*{box-sizing:border-box;margin:0;padding:0}
html,body{background:#fff}
body{width:794px;height:1123px;overflow:hidden;color:var(--fg);font-family:"Noto Sans CJK KR","Noto Sans KR","Pretendard",sans-serif;font-size:12.2px;line-height:1.5;padding:30px 34px 22px;display:flex;flex-direction:column;gap:1em}
header{display:flex;justify-content:space-between;align-items:flex-end;border-bottom:2.5px solid var(--navy);padding-bottom:8px}
h1{font-size:22px;font-weight:800;color:var(--navy);letter-spacing:-.5px}h1 small{font-size:12px;font-weight:500;color:var(--mut);margin-left:8px}
.date{text-align:right;font-size:11px;color:var(--mut)}.date b{display:block;font-size:17px;color:var(--fg)}
.key{background:var(--navy);color:#fff;border-radius:8px;padding:.9em 1.2em}
.key h2{font-size:.9em;letter-spacing:1px;opacity:.75;margin-bottom:.4em;font-weight:600}
.key ol{list-style:none;display:flex;flex-direction:column;gap:.4em}
.key li{display:flex;gap:.6em;font-size:1.06em}.key li b{font-weight:700}
.key .n{flex:none;width:1.4em;height:1.4em;border-radius:50%;background:#fff;color:var(--navy);font-weight:800;font-size:.8em;display:flex;align-items:center;justify-content:center;margin-top:.15em}
.cols{display:grid;grid-template-columns:1fr 1fr;gap:12px;flex:1;min-height:0}
.col{display:flex;flex-direction:column;gap:.85em;min-height:0;overflow:hidden}
.box{border:1px solid var(--line);border-radius:8px;padding:.75em .95em}
.box h3{font-size:1.1em;font-weight:800;color:var(--navy);margin-bottom:.4em;display:flex;justify-content:space-between;align-items:baseline}
.box h3>span{font-size:.72em;font-weight:500;color:var(--mut)}
table{width:100%;border-collapse:collapse}td{padding:.38em 0;border-top:1px solid var(--line);vertical-align:top}tr:first-child td{border-top:0}
td.t{width:6.3em;color:var(--mut);font-variant-numeric:tabular-nums;white-space:nowrap;padding-right:.5em}td.t b{color:var(--fg)}
.who{font-weight:700}
.dd{display:inline-block;font-size:.75em;font-weight:700;color:#b3261e;margin-left:.25em}
.must,.cj{display:inline-block;font-size:.72em;font-weight:700;color:#fff;background:var(--warn);border-radius:3px;padding:0 .35em;margin-left:.3em;vertical-align:.1em}
.cj{background:var(--cj);margin:0 .3em 0 0}
.iss{padding:.5em 0;border-top:1px solid var(--line)}.iss:first-of-type{border-top:0}
.tag{display:inline-block;font-size:.75em;font-weight:700;border-radius:3px;padding:0 .4em;margin-right:.35em;color:#fff;vertical-align:.1em}
.y{background:var(--warn)}.g{background:var(--ok)}.o{background:#8a877f}
.iss b{font-weight:700}.iss p{color:var(--mut);font-size:.9em;margin-top:.1em}
.news li{list-style:none;padding:.38em 0;border-top:1px solid var(--line)}.news li:first-child{border-top:0}.news em{font-style:normal;color:var(--mut);font-size:.8em}
footer{display:flex;justify-content:space-between;font-size:9px;color:var(--mut);border-top:1px solid var(--line);padding-top:6px}
'''


def main(day=None):
    day = day or latest_day()
    out = ROOT / 'telegram' / 'a4'
    out.mkdir(parents=True, exist_ok=True)
    (out / 'latest.html').write_text(make(day), encoding='utf-8')
    print('a4 html for', day)


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else None)

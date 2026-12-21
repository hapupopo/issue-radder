#!/usr/bin/env python3
"""당사 관련 인사·부고를 텔레그램 '전략지원 알리미' 채널로 알림(정책브리핑 보도자료 알림과 같은 방식·시간대).
- 구글 뉴스 검색 RSS(공개 기사)에서 '기관명 + 인사/부고'를 찾아 제목으로 판별 — 기준: alerts/people-keywords.txt
  (이슈레이더 '주요 인사·부고' 기준과 같음: 관련 부처·상임위 + CJ그룹, 국회의원 부고)
- .state/people-seen.json 으로 중복 방지(같은 기사, 같은 사람 부고·같은 기관 인사 제목은 한 번만, 30일 보관)
- 첫 실행은 기존 기사를 '본 것'으로만 기록하고 보내지 않음
- 환경변수 DRY_RUN=yes 이면 전송 없이 결과만 출력
- (12/21) 구글 뉴스가 옛 기사(예: 2010년 CJ 인사)를 '오늘 날짜'로 다시 올리는 경우가 있어,
  보내기 전 원문 기사를 열어 실제 작성일을 확인하고 오래된 기사는 뺀다(작성일을 못 찾으면 그대로 보냄)"""
import json, os, sys, html, re, time, urllib.request, urllib.parse
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone, timedelta

RSS = 'https://news.google.com/rss/search?q={}&hl=ko&gl=KR&ceid=KR:ko'
KW_FILE = 'alerts/people-keywords.txt'
OFFICIALS = 'config/officials.json'
STATE = '.state/people-seen.json'
MAX_PER_RUN, MAX_AGE_H = 15, 96   # 96시간: 금요일 오후~주말 기사를 월요일 아침에 보낼 수 있게
KST = timezone(timedelta(hours=9))
token = (os.environ.get('TELEGRAM_BOT_TOKEN') or '').strip()
token = token[3:] if token.lower().startswith('bot') else token
chat = (os.environ.get('TELEGRAM_CHAT_ID') or '').strip()   # 채널만(보도자료 알림과 동일)
DRY = (os.environ.get('DRY_RUN') or '').lower() in ('yes', 'true', '1')

# 제목이 '인사 소식'인지(인사말·인사차 같은 뜻 제외)
PERSONNEL_RE = re.compile(r'\[\s*인사\s*\]|인사\s*발령|정기\s*인사|임원\s*인사|간부\s*인사|고위직\s*인사|국장급\s*인사|과장급\s*인사|실장급\s*인사|'
                          r'인사\s*단행|승진|전보|임명|내정|발탁|선임|신임\s*\S+(장|관|차관)')
OBIT_RE = re.compile(r'\[\s*부고\s*\]|부고|별세|모친상|부친상|빙모상|빙부상|시모상|시부상|본인상|장인상|장모상')
LAWMAKER_RE = re.compile(r'국회의원|의원\s*[(\[]|의원\)|의원\s*(모친|부친|빙모|빙부|시모|시부|장인|장모|본인)|\S+\s*의원\s*(별세|부고)')

def squash(t):
    return re.sub(r'\s+', '', t or '').lower()

def has(text, part):
    if re.fullmatch(r'[a-z0-9&\-]+', part):   # CJ 같은 영문 약어는 다른 영단어 일부로 잡히지 않게
        return re.search(r'(?<![a-z])' + re.escape(part) + r'(?![a-z])', text) is not None
    return part in text

def load_rules():
    orgs, names, excl, lawmaker = [], [], [], False
    for line in open(KW_FILE, encoding='utf-8'):
        line = line.strip()
        if not line or line.startswith('#') or ':' not in line:
            continue
        key, rest = [x.strip() for x in line.split(':', 1)]
        terms = [t.strip() for t in rest.split(',') if t.strip()]
        if key == '기관':
            for t in terms:
                label, _, alts = t.partition('=')
                alts = [a.strip() for a in (alts or label).split('|') if a.strip()]
                orgs.append((label.strip(), alts))
        elif key == '인물':
            names += terms
        elif key == '의원부고':
            lawmaker = rest.lower() in ('yes', 'y', 'true', '예')
        elif key == '제외':
            excl += [squash(t) for t in terms]
    try:   # 장관 등 현직자 이름(예: '송미령 농식품부 장관' → 송미령)
        for k, v in json.load(open(OFFICIALS, encoding='utf-8')).items():
            if not k.startswith('_') and v:
                names.append(v.split()[0])
    except Exception:
        pass
    return orgs, list(dict.fromkeys(n for n in names if len(n) >= 2)), excl, lawmaker

def queries(orgs, names, lawmaker):
    """기관 이름을 OR 로 묶어 검색 횟수를 줄인다(1회 실행에 10번 안팎)."""
    first = [f'"{alts[0]}"' for _, alts in orgs]
    out = []
    for i in range(0, len(first), 6):
        grp = ' OR '.join(first[i:i + 6])
        out += [f'({grp}) 인사', f'({grp}) 부고']
    if names:
        for i in range(0, len(names), 6):
            out.append('(' + ' OR '.join(f'"{n}"' for n in names[i:i + 6]) + ') (부고 OR 별세 OR 모친상 OR 부친상)')
    if lawmaker:
        out.append('국회의원 부고')
    return [q + ' when:4d' for q in out]

def fetch(q):
    req = urllib.request.Request(RSS.format(urllib.parse.quote(q)), headers={'User-Agent': 'Mozilla/5.0 (issue-radder people alerts)'})
    with urllib.request.urlopen(req, timeout=30) as r:
        root = ET.fromstring(r.read())
    for it in root.iter('item'):
        title = html.unescape(it.findtext('title') or '').strip()
        src = (it.findtext('source') or '').strip()
        if src and title.endswith(' - ' + src):
            title = title[:-len(src) - 3].strip()
        try:
            ts = parsedate_to_datetime(it.findtext('pubDate'))
        except Exception:
            continue
        yield {'title': title, 'src': src, 'link': (it.findtext('link') or '').strip(),
               'id': (it.findtext('guid') or it.findtext('link') or title).strip(), 'ts': ts}

def classify(a, orgs, names, excl, lawmaker):
    """(종류, 관련 대상) 또는 None. 제목만 본다(구글 뉴스 요약은 제목 반복이라)."""
    t = squash(a['title'])
    if any(x and x in t for x in excl):
        return None
    hit = [label for label, alts in orgs if any(has(t, squash(x)) for x in alts)]
    hit += [n for n in names if n in t]
    if OBIT_RE.search(a['title']):
        if hit:
            return '부고', hit
        if lawmaker and LAWMAKER_RE.search(a['title']):
            return '부고', ['국회의원']
        return None
    if PERSONNEL_RE.search(a['title']) and hit:
        return '인사', hit
    return None

def dedup_key(kind, a, hit):
    """여러 언론사가 같은 소식을 쓰는 경우를 하나로 — 부고는 고인/상주 이름, 인사는 기관+제목 핵심."""
    t = re.sub(r'\[[^\]]*\]', '', a['title'])
    if kind == '부고':
        m = re.search(r'([가-힣]{2,4})\s*(?:\(|씨|의원|전\s|前)', t)
        return '부고:' + (m.group(1) if m else squash(t)[:12])
    # 같은 부처 인사를 언론사마다 하루 이틀 걸쳐 '[인사] 산업통상부'로 따로 싣는 경우가 많아 기관+직급으로 48시간 묶음
    lv = re.search(r'장관|차관|본부장|실장급|국장급|과장급|고위|임원|사장|대표', t)
    return '인사:' + hit[0] + ':' + (lv.group(0) if lv else '일반')

DATE_META = [r'article:published_time', r'datePublished', r'og:regDate', r'pubdate', r'publish[-_]?date', r'article:published', r'dable:published_time']
DATE_TXT = re.compile(r'(?:입력|등록|기사입력|발행|게재|작성)\s*(?:일|일시|시간)?\s*[:：]?\s*(20\d\d|19\d\d)[.\-/년 ]\s*(\d{1,2})[.\-/월 ]\s*(\d{1,2})')
URL_DATE = re.compile(r'(?<!\d)(20\d\d|19\d\d)[/\-]?(0[1-9]|1[0-2])[/\-]?(0[1-9]|[12]\d|3[01])')

def real_url(gn_link):
    """구글 뉴스 링크 → 언론사 원문 주소(googlenewsdecoder 가 없거나 실패하면 None)."""
    try:
        from googlenewsdecoder import gnewsdecoder
        r = gnewsdecoder(gn_link, interval=1)
        return r.get('decoded_url') if r.get('success', r.get('status')) else None
    except Exception as e:
        print('  원문 주소 확인 실패:', str(e)[:80]); return None

def to_date(y, m, d):
    try:
        return datetime(int(y), int(m), int(d), tzinfo=KST)
    except ValueError:
        return None

def article_date(url):
    """원문 기사의 작성일(날짜만). 주소 속 날짜 → 메타태그 → 본문 '입력 2010.10.31' 순. 못 찾으면 None."""
    m = URL_DATE.search(urllib.parse.urlparse(url).path)   # 주소 경로의 날짜만(쿼리의 기사번호는 날짜로 오인할 수 있어 제외)
    if m and (d := to_date(*m.groups())):
        return d, 'url'
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (issue-radder people alerts)'})
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read(600000)
        page = raw.decode('utf-8', 'ignore')
        if '\ufffd' in page[:3000] or 'euc-kr' in page[:3000].lower():
            page = raw.decode('cp949', 'ignore')
    except Exception as e:
        print('  원문 열기 실패:', str(e)[:80]); return None, ''
    for key in DATE_META:
        m = re.search(r'(?:property|name|itemprop)=["\']' + key + r'["\'][^>]*?content=["\']\s*(\d{4})[-./]?(\d{1,2})[-./]?(\d{1,2})', page, re.I) \
            or re.search(r'content=["\']\s*(\d{4})[-./]?(\d{1,2})[-./]?(\d{1,2})[^"\']*["\'][^>]*?(?:property|name|itemprop)=["\']' + key + r'["\']', page, re.I) \
            or re.search(r'["\']' + key + r'["\']\s*:\s*["\']\s*(\d{4})[-./](\d{1,2})[-./](\d{1,2})', page, re.I)
        if m and (d := to_date(*m.groups())):
            return d, key
    m = DATE_TXT.search(re.sub(r'<[^>]+>', ' ', page))
    if m and (d := to_date(*m.groups())):
        return d, '본문'
    return None, ''

def is_stale(a, now):
    """원문 작성일이 검색 기간(MAX_AGE_H)보다 하루 이상 앞서면 옛 기사로 본다."""
    url = real_url(a['link'])
    if not url:
        return False
    d, how = article_date(url)
    if not d:
        print('  작성일 못 찾음 — 그대로 보냄:', url[:100]); return False
    old = now - d > timedelta(hours=MAX_AGE_H + 24)
    if old:
        print(f"  옛 기사 제외: 원문 작성일 {d:%Y-%m-%d}({how}) · 구글 표시 {a['ts'].astimezone(KST):%m/%d} | {a['title']} | {url[:100]}")
    return old

def send(text):
    for target in [x.strip() for x in chat.split(',') if x.strip()]:
        req = urllib.request.Request(f'https://api.telegram.org/bot{token}/sendMessage',
            data=json.dumps({'chat_id': target, 'text': text, 'parse_mode': 'HTML', 'disable_web_page_preview': True}).encode(),
            headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=20) as r:
            if not json.load(r).get('ok'):
                raise RuntimeError('telegram send failed')

def fmt(kind, a, hit):
    icon = '🎗' if kind == '부고' else '👤'
    meta = ' · '.join(x for x in [html.escape(a['src']), a['ts'].astimezone(KST).strftime('%m/%d %H:%M')] if x)
    return (f"{icon} <b>[{kind}]</b> {html.escape(' · '.join(dict.fromkeys(hit)))}\n<b>{html.escape(a['title'])}</b>\n{meta}\n"
            f"<a href=\"{html.escape(a['link'], quote=True)}\">기사 보기</a>")

def main():
    orgs, names, excl, lawmaker = load_rules()
    first = not os.path.exists(STATE)
    seen = {} if (first or DRY) else json.load(open(STATE, encoding='utf-8'))
    items, ids, ok = [], set(), 0
    for q in queries(orgs, names, lawmaker):
        try:
            got = [a for a in fetch(q) if a['id'] not in ids]
            ok += 1
        except Exception as e:
            print(f'검색 실패({q[:40]}…): {e}'); continue
        ids.update(a['id'] for a in got); items += got
        time.sleep(1.5)
    if not ok:
        sys.exit('구글 뉴스 검색을 읽지 못했습니다(접속 차단 여부 확인 필요).')
    now = datetime.now(timezone.utc)
    new, keys = [], {}
    for a in sorted(items, key=lambda x: x['ts']):
        c = classify(a, orgs, names, excl, lawmaker)
        if not c or now - a['ts'] > timedelta(hours=MAX_AGE_H):
            continue
        kind, hit = c
        k = dedup_key(kind, a, hit)
        win = timedelta(days=7) if kind == '부고' else timedelta(hours=48)   # 같은 이름 부고 7일, 같은 기관·직급 인사 48시간
        recent = (k in seen and seen[k] >= (now - win).isoformat()) or (k in keys and keys[k] >= a['ts'] - win)
        if a['id'] in seen:
            continue
        if recent:   # 이미 보낸 소식의 다른 언론사 기사 — 나중에 다시 나오지 않게 기록만
            if not DRY:
                seen[a['id']] = now.isoformat()
            continue
        if (DRY or not first) and is_stale(a, now):   # 구글이 옛 기사를 새 날짜로 올린 경우 — 기록만 하고 안 보냄
            if not DRY:
                seen[a['id']] = now.isoformat()
            continue
        keys[k] = a['ts']
        if not DRY:
            seen[a['id']] = seen[k] = now.isoformat()
        new.append((kind, a, hit))
    print(f'검색 {ok}회, 기사 {len(items)}건 중 관련 새 소식 {len(new)}건')
    if DRY:
        print('[미리보기] 전송 안 함')
        for kind, a, hit in new:
            print('-', a['ts'].astimezone(KST).strftime('%m/%d %H:%M'), kind, hit, '|', a['title'], '|', a['src'])
        return
    cutoff = (now - timedelta(days=30)).isoformat()
    seen = {k: v for k, v in seen.items() if v >= cutoff}
    os.makedirs('.state', exist_ok=True)
    json.dump(seen, open(STATE, 'w', encoding='utf-8'), ensure_ascii=False)
    if first:
        print(f'첫 실행: 기존 기사 {len(new)}건을 기록만 했습니다(전송 안 함).'); return
    if not new:
        print('새 인사·부고 없음'); return
    if not token or not chat:
        sys.exit('TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID 시크릿이 없습니다.')
    for kind, a, hit in new[:MAX_PER_RUN]:
        send(fmt(kind, a, hit)); time.sleep(1.2)
    if len(new) > MAX_PER_RUN:
        send(f'…관련 인사·부고 {len(new) - MAX_PER_RUN}건은 생략했습니다.')
    print(f'sent {min(len(new), MAX_PER_RUN)} / {len(new)}')

if __name__ == '__main__':
    main()

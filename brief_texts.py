"""
brief_texts.py — 마감 브리핑 두 글과 주간 랭킹의 문구
──────────────────────────────────────────────────────
숫자는 stock_api가 모으고 여기서는 글로만 엮는다(조회 없음 → tests/test_brief_texts.py로 문구를 그대로 시험).

문구 원칙(2026-12-24 가독성 점검)
  · 첫 줄이 결론이다. 인사말·'전광판' 같은 겹친 제목을 두지 않는다.
  · 날짜는 첫 줄에 한 번. 다른 날 숫자가 섞이면 그 칸에만 날짜를 붙인다.
  · 기간은 말로 적는다('최근 5일'). 빠뜨리면 그날 숫자와 반대로 읽힌다.
  · 🔴 오름·산 쪽 / 🔵 내림·판 쪽은 줄마다 붙이지 않고 묶음 앞에 한 번만.
"""
import datetime
import html

from format_utils import fmt_net

_WEEKDAY = "월화수목금토일"


def _esc(t) -> str:
    return html.escape(str(t or ''), quote=False)


def pct(v) -> str:
    """등락률 한 자리 — '+1.0%' / '-0.5%' / '0.0%'."""
    v = round(v or 0, 1)
    return f"{v:+.1f}%" if v else "0.0%"


def won(v) -> str:
    """순매수 대금(원) — '+4,096억' / '-1.2조'."""
    return fmt_net((v or 0) / 1_000_000)


def _moved(v) -> str:
    v = round(v or 0, 1)
    return f"{abs(v):.1f}% {'올랐습니다' if v > 0 else '내렸습니다'}" if v else "제자리였습니다"


def _join(items) -> str:
    return " · ".join(items)


def _split(rates):
    """[(이름, 등락률)] → 오른 쪽(큰 순), 내린 쪽(많이 내린 순), 제자리. 적히는 한 자리 값으로 가른다."""
    rows = [(n, round(r or 0, 1)) for n, r in rates]
    up = sorted((x for x in rows if x[1] > 0), key=lambda x: -x[1])
    down = sorted((x for x in rows if x[1] < 0), key=lambda x: x[1])
    return up, down, [x for x in rows if not x[1]]


def _rate_lines(rates, what: str, top: int = None) -> list:
    up, down, flat = _split(rates)
    text = lambda rows: _join(f"{_esc(n)} {pct(r)}" for n, r in rows[:top])   # noqa: E731
    lines = []
    if up:
        lines.append(f"🔴 <b>오른 {what}:</b> {text(up)}")
    if down:
        lines.append(f"🔵 <b>내린 {what}:</b> {text(down)}")
    if flat and top is None:
        lines.append(f"➖ <b>제자리 {what}:</b> {_join(_esc(n) for n, _ in flat)}")
    return lines


def _on(day: str, other: str) -> str:
    """머리글 날짜와 다른 날 숫자일 때만 ' (12/22)'."""
    return f" ({other})" if other and other != day[:5] else ""


def _flow_lines(day: str, flow: dict, note: str = "") -> list:
    """많이 산/판 종목. '모두' 줄에 나온 종목은 아래 줄에서 빠져 있어 '그 밖에'라고 적는다."""
    if not flow:
        return []
    text = lambda rows: _join(f"{_esc(n)} {won(v)}" for n, v in rows)   # noqa: E731
    both, more = flow.get('both'), "그 밖에 " if flow.get('both') else ""
    tail = _on(day, flow.get('day')) + (f" <i>{note}</i>" if note else "")
    buy = [f"{label}: {text(rows)}" for label, rows in (
        ("외국인·기관 모두", both), (f"{more}외국인", flow.get('f_buy')), (f"{more}기관", flow.get('i_buy'))) if rows]
    sell = [f"{label}: {text(rows)}" for label, rows in (
        ("외국인", flow.get('f_sell')), ("기관", flow.get('i_sell'))) if rows]
    lines = []
    if buy:
        lines += ["", f"🔴 <b>많이 산 종목</b>{tail}"] + buy
    if sell:
        lines += ["", f"🔵 <b>많이 판 종목</b>{'' if buy else tail}"] + sell
    if lines and flow.get('note'):
        lines.append(f"<i>{_esc(flow['note'])}</i>")
    return lines


def _headline(day: str, kospi: dict, investors: dict) -> str:
    """'코스피 +1.0%, 기관이 9,548억 샀습니다' — 오른 날은 가장 많이 산 쪽, 내린 날은 가장 많이 판 쪽."""
    if not kospi:
        return "마감 시황"
    text, rate = f"코스피 {pct(kospi['rate'])}", round(kospi['rate'] or 0, 1)
    rows = (investors or {}).get('코스피')
    if rows and rate and investors.get('day') == day[:5]:
        who = (max if rate > 0 else min)(rows, key=rows.get)
        if rows[who] * rate > 0:
            text += f", {who}이 {won(rows[who])[1:]} {'샀습니다' if rate > 0 else '팔았습니다'}"
    return text


def market_close_text(day: str, kospi: dict, kosdaq: dict, breadth: dict = None, investors: dict = None,
                      sectors: list = None, outlook: dict = None, flow: dict = None) -> str:
    """마감 브리핑 ① 시장 전체. day='12/23' — 종가가 아직 없으면 '12/23 18:31 기준'."""
    outlook, investors = outlook or {}, investors or {}
    lines = [f"🏁 <b>{_headline(day, kospi, investors)}</b> {day}"]
    second = [f"코스닥은 {_moved(kosdaq['rate'])}."] if kosdaq else []
    if outlook.get('note'):
        second.append(_esc(outlook['note']))
    if second:
        lines.append(" ".join(second))
    if rates := _rate_lines(sectors or [], "섹터", top=2):
        lines += ["", *rates, "<i>섹터는 관심종목 평균입니다</i>"]
    watch = [_esc(w) for w in outlook.get('watch') or []][:3]
    if len(watch) == 1:
        lines += ["", f"<b>내일 볼 것:</b> {watch[0]}"]
    elif watch:
        lines += ["", "<b>내일 볼 것</b>"] + [f"• {w}" for w in watch]

    levels = _join(f"{n} {d['price']:,.2f}" for n, d in (("코스피", kospi), ("코스닥", kosdaq)) if d)
    if levels or breadth:
        lines += ["", "📊 <b>시장</b>"]
        if levels:
            lines.append(levels)
        if breadth:
            lines.append(f"오른 종목 {breadth['up']:,} · 내린 종목 {breadth['down']:,} · 보합 {breadth['flat']:,} · "
                         f"거래대금 {breadth['value'] / 1e12:.1f}조{_on(day, breadth.get('day'))}")
    rows = [f"{m}: " + _join(f"{who} {won(v)}" for who, v in investors[m].items())
            for m in ("코스피", "코스닥") if investors.get(m)]
    if rows:
        lines += ["", f"💰 <b>누가 샀나</b>{_on(day, investors.get('day'))}"] + rows
    return "\n".join(lines + _flow_lines(day, flow))


def watchlist_close_text(day: str, rates: list, tags: dict = None, sectors: list = None,
                         leaders: dict = None, flow: dict = None, top: int = 5) -> str:
    """마감 브리핑 ② 관심종목. rates = [(코드, 이름, 등락률)]."""
    tags = tags or {}
    rose = sum(1 for *_, r in rates if r > 0)
    lines = [f"🎯 <b>관심종목 {len(rates)}개 중 {rose}개가 올랐습니다</b> {day}"]
    if sector_lines := _rate_lines(sectors or [], "섹터"):
        lines += ["", *sector_lines]

    def movers(title, rows):
        if rows:
            lines.extend(["", title] + [
                f"<b>{_esc(n)}</b> {pct(r)}" + (f" · {_esc(tags[c])}" if tags.get(c) else "") for c, n, r in rows[:top]])

    movers("🔴 <b>많이 오른 종목</b>", sorted((x for x in rates if x[2] > 0), key=lambda x: -x[2]))
    movers("🔵 <b>많이 내린 종목</b>", sorted((x for x in rates if x[2] < 0), key=lambda x: x[2]))
    if leaders and leaders.get('rows'):
        lines += ["", f"🔥 <b>주도주</b>{_on(day, leaders.get('day'))} <i>괄호는 최근 5일 등락률</i>",
                  _join(_esc(n) + (f"({pct(r)})" if r is not None else "") for n, r in leaders['rows'])]
    return "\n".join(lines + _flow_lines(
        day, flow, "시황 글에 나온 종목은 뺐습니다" if (flow or {}).get('excluded') else ""))


def weekly_text(icon: str, title: str, unit: str, last_day: str, groups: list, stocks: list, top: int = 5) -> str:
    """주간 랭킹(메인방 '섹터'·산업방 '테마').
    last_day = 마지막 거래일 'YYYYMMDD' — 토요일에 보내므로 보낸 날을 적으면 틀린다(12-19 글이 '12월 19일 기준')."""
    d = datetime.datetime.strptime(last_day, '%Y%m%d')
    ranked = sorted(groups, key=lambda x: -x[1])
    head = f"{title} 1위 {unit}는 {_esc(ranked[0][0])} {pct(ranked[0][1])}"
    lines = [f"{icon} <b>{head}</b>", f"{d:%m/%d}({_WEEKDAY[d.weekday()]}) 종가까지 1주일 등락률입니다.", "",
             *_rate_lines(ranked, unit)]

    def movers(label, rows):
        if rows:
            lines.extend(["", label] + [f"<b>{_esc(s['name'])}</b> {s['r_1w']} · 1달 {s['r_1m']} · 3달 {s['r_3m']}"
                                        for s in rows[:top]])

    movers("🔴 <b>많이 오른 종목</b>", sorted((s for s in stocks if s['rate'] > 0), key=lambda s: -s['rate']))
    movers("🔵 <b>많이 내린 종목</b>", sorted((s for s in stocks if s['rate'] < 0), key=lambda s: s['rate']))
    lines += ["", "<i>1주일은 5거래일, 1달은 20거래일, 3달은 60거래일입니다</i>"]
    return "\n".join(lines)

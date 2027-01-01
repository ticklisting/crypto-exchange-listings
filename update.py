#!/usr/bin/env python3
"""Fetches both files from ticklisting.com and writes data/archive.csv, data/moves.csv, the three lists made from them (Upbit's listings,
Binance's delistings, Binance's new listings) and the tables of every README. Standard library only.

    python3 update.py            fetch and write
    python3 update.py archive.csv moves.csv   take these files instead (for a try)
"""
import csv
import io
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

HERE = Path(__file__).parent
SITE = "https://ticklisting.com/listings/"
COLUMNS = ["id", "venue", "kind", "market", "tickers", "announced_at", "official_url", "page_url"]
MOVES = ["post_id", "exchange", "kind", "coin", "announced_at", "extreme_1m_pct", "change_24h_pct"]
VENUES = {"upbit": "Upbit", "bithumb": "Bithumb", "binance": "Binance", "binance-alpha": "Binance Alpha", "coinbase": "Coinbase", "robinhood": "Robinhood",
          "hyperliquid": "Hyperliquid"}
SHOWN = 20


# not for this copy: a column about our own machines, and a kind that is no announcement of an exchange
DROP_COLUMNS, DROP_KINDS = {"detected_at"}, {"api-sighting"}


def tidy(text: str) -> str:
    """No field may start a formula in a spreadsheet, and a link is a link: coins and links come out of posts somebody else wrote."""
    reader = csv.DictReader(io.StringIO(text))
    keep_ = [c for c in reader.fieldnames or [] if c not in DROP_COLUMNS]
    out = io.StringIO(newline="")
    w = csv.writer(out, lineterminator="\n")
    w.writerow(keep_)
    for r in reader:
        if r.get("kind") in DROP_KINDS:
            continue
        row = []
        for c in keep_:
            v = r[c] or ""
            if c.endswith("_url") and not re.fullmatch(r"https://[\w.-]+/[^\s\"'<>]*", v):
                v = ""
            elif v and v[0] in "=+@\t" or (v[:1] == "-" and not re.fullmatch(r"-\d+(?:\.\d+)?", v)):
                v = "'" + v
            row.append(v)
        w.writerow(row)
    return out.getvalue()


def rows_of(text: str, columns: list[str] = COLUMNS) -> list[dict]:
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows or any(c not in rows[0] for c in columns):
        raise SystemExit(f"not the archive: columns {list(rows[0]) if rows else 'none'}")
    return rows


def cell(s: str) -> str:
    """Nothing in a table can end the cell or start a tag: coins come out of posts somebody else wrote."""
    return re.sub(r"[|<>`\[\]\r\n]", " ", s).strip()


def table(rows: list[dict], kind: str) -> str:
    out = ["| Time (UTC) | Exchange | Coins | Market | Details |", "|---|---|---|---|---|"]
    for r in sorted((r for r in rows if r["kind"] == kind), key=lambda r: r["announced_at"], reverse=True)[:SHOWN]:
        coins = r["tickers"].split()
        names = ", ".join(coins[:4]) + (f" and {len(coins) - 4} more" if len(coins) > 4 else "")
        page = r["page_url"] if re.fullmatch(r"https://ticklisting\.com/[a-z0-9/-]+", r["page_url"]) else "https://ticklisting.com/listings/"
        out.append(f"| {r['announced_at'][:16].replace('T', ' ')} | {VENUES.get(r['venue'], cell(r['venue']))} | {cell(names)} | {cell(r['market'])} | [page]({page}) |")
    return "\n".join(out)


def counts(rows: list[dict]) -> str:
    out = ["| Exchange | Listings | Delistings | All posts | First post |", "|---|---|---|---|---|"]
    for v, name in VENUES.items():
        mine = [r for r in rows if r["venue"] == v]
        if mine:
            n = lambda k: sum(r["kind"] == k for r in mine)  # noqa: E731
            out.append(f"| {name} | {n('listing'):,} | {n('delisting'):,} | {len(mine):,} | {min(r['announced_at'] for r in mine)[:10]} |")
    return "\n".join(out)


# which rows make one line of the price table: name, exchange, market, only coins that got a Korean won market
GROUPS = [("Upbit, Korean won market", "upbit", None, True), ("Bithumb", "bithumb", None, None), ("Binance spot", "binance", "spot", None), ("Binance futures", "binance", "perp", None),
          ("Coinbase", "coinbase", None, None), ("Robinhood", "robinhood", None, None), ("Binance Alpha", "binance-alpha", None, None), ("Hyperliquid", "hyperliquid", None, None)]
SPANS = [("extreme_1m_pct", "Highest in the first minute"), ("change_1m_pct", "After a minute"), ("change_1h_pct", "After an hour"), ("change_24h_pct", "After a day")]


def price_table(rows: list[dict]) -> str:
    """The median move after a listing, one line per exchange: only coins that had a price before the notice."""
    out = ["| Exchange | Coins | " + " | ".join(n for _, n in SPANS) + " |", "|---|---|" + "---|" * len(SPANS)]
    for name, venue, market, won in GROUPS:
        mine = [r for r in rows if r["kind"] == "listing" and r["exchange"] == venue and (market is None or r["market"] == market)
                and (not won or r["won_market"] in ("1", "true", "yes")) and r["counted_from"] == "last_price_before" and r["extreme_1m_pct"] != ""]
        if len(mine) < 10:
            continue
        cells = []
        for c, _ in SPANS:
            v = [float(r[c]) for r in mine if r[c] != ""]
            cells.append(f"{round(median(v), 1) + 0.0:+.1f}%" if len(v) >= 10 else "")
        out.append(f"| {name} | {len(mine)} | " + " | ".join(cells) + " |")
    return "\n".join(out)


# the lists people ask for by name, a file each: file, exchange, kind, place in the README
LISTS = [("upbit-listings.csv", "upbit", "listing", "upbit"), ("binance-delistings.csv", "binance", "delisting", "binance"),
         ("binance-listings.csv", "binance", "listing", "new")]
PRICES = ["extreme_1m_pct", "change_1h_pct", "change_24h_pct"]


def coins_of(archive: list[dict], moves: list[dict], venue: str, kind: str) -> list[dict]:
    """One row per coin, the newest first; prices where there was one before the notice, empty where not. "1000BOB" beside "BOB" is one coin."""
    priced = {(m["post_id"], m["coin"]): m for m in moves}
    out = []
    for r in sorted((r for r in archive if r["venue"] == venue and r["kind"] == kind), key=lambda r: r["announced_at"], reverse=True):
        names = r["tickers"].split()
        for coin in names:
            if re.fullmatch(r"10+[A-Z].*", coin) and re.sub(r"^10+", "", coin) in names:
                continue
            m = priced.get((r["id"], coin), {})
            seen = m.get("counted_from") == "last_price_before"
            out.append({"announced_at": r["announced_at"], "coin": coin, "market": r["market"], "won_market": m.get("won_market", ""),
                        **{c: m.get(c, "") if seen else "" for c in PRICES}, "official_url": r["official_url"], "page_url": r["page_url"]})
    return out


def list_csv(rows: list[dict]) -> str:
    """Upbit's won market is a column of Upbit's list only."""
    columns = [c for c in rows[0] if c != "won_market" or any(r[c] for r in rows)]
    out = io.StringIO(newline="")
    w = csv.DictWriter(out, columns, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return out.getvalue()


# the words of the tables in every README's language; "" is README.md. `pct`: how the language writes +29.5%
WORDS = {
    "": dict(state="**{n} posts**, the newest of {newest} UTC. Updated {today}.", date="Date (UTC)", coin="Coin", market="Market", won="Won market", yes="yes", no="no",
             up=("Highest in the first minute", "After an hour", "After a day"), down=("Lowest in the first minute", "After an hour", "After a day")),
    "ru": dict(state="**Записей: {n}**, последняя от {newest} UTC. Обновлено {today}.", date="Дата (UTC)", coin="Монета", market="Рынок", won="Рынок к воне", yes="да", no="нет", up=("Максимум за первую минуту", "Через час", "Через сутки"), down=("Минимум за первую минуту", "Через час", "Через сутки")),
    "zh-CN": dict(state="**共 {n} 条公告**，最新一条为 {newest} UTC。更新于 {today}。", date="日期（UTC）", coin="币", market="市场", won="韩元市场", yes="是", no="否",
                  up=("第一分钟最高", "一小时后", "一天后"), down=("第一分钟最低", "一小时后", "一天后")),
    "es": dict(state="**{n} anuncios**, el más reciente del {newest} UTC. Actualizado el {today}.", date="Fecha (UTC)", coin="Moneda", market="Mercado", won="Mercado en wones", yes="sí", no="no",
               up=("Máximo en el primer minuto", "Tras una hora", "Tras un día"), down=("Mínimo en el primer minuto", "Tras una hora", "Tras un día")),
    "tr": dict(state="**{n} duyuru**, en yenisi {newest} UTC. Güncelleme: {today}.", date="Tarih (UTC)", coin="Coin", market="Piyasa", won="Won piyasası", yes="evet", no="hayır",
               up=("İlk dakikada en yüksek", "Bir saat sonra", "Bir gün sonra"), down=("İlk dakikada en düşük", "Bir saat sonra", "Bir gün sonra")),
    "id": dict(state="**{n} pengumuman**, yang terbaru {newest} UTC. Diperbarui {today}.", date="Tanggal (UTC)", coin="Koin", market="Pasar", won="Pasar won", yes="ya", no="tidak",
               up=("Tertinggi di menit pertama", "Setelah satu jam", "Setelah satu hari"), down=("Terendah di menit pertama", "Setelah satu jam", "Setelah satu hari")),
    "vi": dict(state="**{n} thông báo**, mới nhất lúc {newest} UTC. Cập nhật {today}.", date="Ngày (UTC)", coin="Coin", market="Thị trường", won="Cặp KRW", yes="có", no="không",
               up=("Cao nhất trong phút đầu", "Sau một giờ", "Sau một ngày"), down=("Thấp nhất trong phút đầu", "Sau một giờ", "Sau một ngày")),
    "ko": dict(state="**공지 {n}건**, 최신 공지 {newest} UTC. {today} 갱신.", date="날짜 (UTC)", coin="코인", market="마켓", won="원화 마켓", yes="예", no="아니요",
               up=("첫 1분 최고", "1시간 후", "하루 후"), down=("첫 1분 최저", "1시간 후", "하루 후")),
}


# what became of the coins Upbit put under caution, in every README's language. {list} only where some are open
CAUTION = {
    "": ("Upbit under caution", "In the last twelve months Upbit put {n} coins under caution. For {ended} of them it has announced the end of trading, for {lifted} it lifted the caution; still under review: {open}{list}.", "What happens after Upbit puts a coin under caution"),
    "ru": ("Предупреждения Upbit", "Монет, получивших предупреждение Upbit за последние двенадцать месяцев: {n}. Из них объявлен конец торгов: {ended}, предупреждение снято: {lifted}, ещё на проверке: {open}{list}.", "Что бывает после предупреждения Upbit"),
    "zh-CN": ("Upbit 警示币种", "最近十二个月，Upbit 对 {n} 个币发出了警示：其中 {ended} 个已宣布终止交易，{lifted} 个已解除警示，{open} 个仍在审查中{list}。", "Upbit 发出警示之后会怎样"),
    "es": ("Monedas con aviso en Upbit", "En los últimos doce meses, Upbit puso un aviso a {n} monedas. Fin de la negociación anunciado: {ended}; aviso retirado: {lifted}; aún en revisión: {open}{list}.", "Qué pasa después de un aviso de Upbit"),
    "tr": ("Upbit uyarıları", "Son on iki ayda Upbit {n} coin için uyarı yayımladı. İşlemin sona ereceği duyurulan: {ended}; uyarısı kaldırılan: {lifted}; hâlâ incelenen: {open}{list}.", "Upbit uyarısından sonra ne olur"),
    "id": ("Peringatan Upbit", "Dalam dua belas bulan terakhir, Upbit memberi peringatan pada {n} koin. Akhir trading sudah diumumkan: {ended}; peringatan dicabut: {lifted}; masih ditinjau: {open}{list}.", "Apa yang terjadi setelah peringatan Upbit"),
    "vi": ("Cảnh báo của Upbit", "Trong mười hai tháng qua, Upbit đã đưa {n} coin vào diện cảnh báo. Đã thông báo ngừng giao dịch: {ended}; đã gỡ cảnh báo: {lifted}; vẫn đang xem xét: {open}{list}.", "Điều gì xảy ra sau cảnh báo của Upbit"),
    "ko": ("업비트 거래 유의 종목", "최근 12개월 동안 업비트가 거래 유의 종목으로 지정한 코인은 {n}개입니다. 거래지원 종료 공지: {ended}개, 유의 지정 해제: {lifted}개, 심사 중: {open}개{list}.", "업비트 유의 종목 지정 후에는 어떻게 되나요"),
}


def cautions(rows: list[dict]) -> dict:
    """Each coin once, with its first caution of the twelve months before the newest post; a delisting announced later counts before a lifted caution."""
    mine = sorted((r for r in rows if r["venue"] == "upbit"), key=lambda r: r["announced_at"])
    day = lambda r: datetime.fromisoformat(r["announced_at"].replace("Z", "+00:00"))  # noqa: E731
    newest = max((day(r) for r in rows), default=None)
    first: dict[str, datetime] = {}
    for r in mine:
        if r["kind"] == "delisting-watch" and day(r) > newest - timedelta(days=365):
            for coin in r["tickers"].split():
                first.setdefault(coin, day(r))
    has = lambda coin, kind: any(r["kind"] == kind and coin in r["tickers"].split() and day(r) > first[coin] for r in mine)  # noqa: E731
    ended = {c for c in first if has(c, "delisting")}
    lifted = {c for c in first if c not in ended and has(c, "watch-lifted")}
    return {"n": len(first), "ended": len(ended), "lifted": len(lifted), "open": sorted((c for c in first if c not in ended | lifted), key=lambda c: first[c], reverse=True)}


def caution_line(c: dict, lang: str) -> str:
    """One paragraph with the link to the page that keeps the list."""
    head, text, more = CAUTION[lang]
    names = "、".join(c["open"]) if lang == "zh-CN" else ", ".join(c["open"])
    listed = "" if not c["open"] or len(c["open"]) > 12 else f"（{cell(names)}）" if lang == "zh-CN" else f"{'' if lang == 'ko' else ' '}({cell(names)})"
    page = f"https://ticklisting.com/{lang[:2] + '/' if lang else ''}answers/upbit-caution/?src=github"
    colon, gap = ("：", "") if lang == "zh-CN" else (":", " ")
    said = text.format(n=c["n"], ended=c["ended"], lifted=c["lifted"], open=len(c["open"]), list=listed)
    return f"**{head}**{colon}{gap}{said}{gap}[{more}]({page})"


def pct(v: str, lang: str) -> str:
    """+29.5%; Turkish +%29,5; Indonesian and Vietnamese +29,5%. Never "minus zero"."""
    if v == "":
        return ""
    s = f"{round(float(v), 1) + 0.0:+.1f}"
    if lang in ("tr", "id", "vi"):
        s = s.replace(".", ",")
    return f"{s[0]}%{s[1:]}" if lang == "tr" else f"{s}%"


def coin_table(rows: list[dict], kind: str, lang: str) -> str:
    """The newest coins of a list, each date leading to its page."""
    w, won = WORDS[lang], any(r["won_market"] for r in rows)
    out = [f"| {w['date']} | {w['coin']} | {w['won'] if won else w['market']} | " + " | ".join(w["up" if kind == "listing" else "down"]) + " |", "|---|---|---|---|---|---|"]
    for r in rows[:SHOWN]:
        m = re.fullmatch(r"https://ticklisting\.com/(listings/[a-z0-9-]+/)", r["page_url"])
        day = r["announced_at"][:10]
        date = f"[{day}](https://ticklisting.com/{lang[:2] + '/' if lang else ''}{m.group(1)})" if m else day
        third = {"yes": w["yes"], "no": w["no"]}.get(r["won_market"], "") if won else cell(r["market"])
        out.append(f"| {date} | {cell(r['coin'])} | {third} | " + " | ".join(pct(r[c], lang) for c in PRICES) + " |")
    return "\n".join(out)


def put(readme: str, name: str, body: str) -> str:
    new, n = re.subn(rf"(<!-- {name} -->\n).*?(<!-- /{name} -->)", lambda m: f"{m.group(1)}{body}\n{m.group(2)}", readme, flags=re.S)
    if n != 1:
        raise SystemExit(f"README has no place for {name}")
    return new


def fetch(name: str, place: int) -> str:
    if len(sys.argv) > 1:
        return Path(sys.argv[place]).read_bytes().decode("utf-8")
    with urllib.request.urlopen(urllib.request.Request(SITE + name, headers={"User-Agent": "ticklisting-data-repo/1.0"}), timeout=60) as r:
        return r.read().decode("utf-8")


def keep(name: str, text: str, columns: list[str], least: int, share: float) -> tuple[list[dict], int]:
    """Writes the file, unless it is only a part of what was there: a half answer must not replace it."""
    text = tidy(text)
    rows = rows_of(text, columns)
    file = HERE / "data" / name
    before = len(rows_of(file.read_text(encoding="utf-8"), columns)) if file.exists() else 0
    if len(rows) < max(least, before * share):
        raise SystemExit(f"{name}: only {len(rows)} rows, there were {before}: nothing written")
    file.parent.mkdir(exist_ok=True)
    file.write_text(text, encoding="utf-8", newline="")
    return rows, before


def main() -> None:
    archive = fetch("archive.csv", 1)
    try:
        moves = fetch("moves.csv", 2)
    except urllib.error.HTTPError as e:
        if e.code != 404 or not (HERE / "data" / "moves.csv").exists():
            raise
        moves = None  # not served at the moment: the one we have stays
    rows, before = keep("archive.csv", archive, COLUMNS, 1000, 0.98)
    if moves is not None:
        keep("moves.csv", moves, MOVES, 300, 0.8)  # twelve months: a busy month may leave it
    priced = rows_of((HERE / "data" / "moves.csv").read_text(encoding="utf-8"), MOVES)
    lists = {place: (kind, coins_of(rows, priced, venue, kind)) for _, venue, kind, place in LISTS}
    for name, _, _, place in LISTS:
        (HERE / "data" / name).write_text(list_csv(lists[place][1]), encoding="utf-8", newline="")
    caution = cautions(rows)
    now = datetime.now(timezone.utc)
    newest = max(r["announced_at"] for r in rows)[:16].replace("T", " ")
    for readme in sorted(HERE.glob("README*.md")):
        lang = readme.name[len("README"):-len(".md")].lstrip(".")
        s = readme.read_text(encoding="utf-8")
        s = put(s, "state", WORDS[lang]["state"].format(n=f"{len(rows):,}" if not lang else len(rows), newest=newest, today=now.date().isoformat() if lang else f"{now.day} {now:%B %Y}"))
        for place, (kind, coins) in lists.items():
            s = put(s, place, coin_table(coins, kind, lang))
        s = put(s, "caution", caution_line(caution, lang))
        if not lang:
            s = put(s, "prices", price_table(priced))
            s = put(s, "listings", table(rows, "listing"))
            s = put(s, "delistings", table(rows, "delisting"))
            s = put(s, "counts", counts(rows))
        readme.write_text(s, encoding="utf-8")
    print(f"{len(rows)} rows, {before} before")


if __name__ == "__main__":
    main()

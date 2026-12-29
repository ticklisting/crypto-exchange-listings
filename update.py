#!/usr/bin/env python3
"""Fetches both files from ticklisting.com and writes data/archive.csv, data/moves.csv and the tables of the README. Standard library only.

    python3 update.py            fetch and write
    python3 update.py archive.csv moves.csv   take these files instead (for a try)
"""
import csv
import io
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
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
    readme = HERE / "README.md"
    s = readme.read_text(encoding="utf-8")
    now = datetime.now(timezone.utc)
    newest = max(r["announced_at"] for r in rows)
    s = put(s, "state", f"**{len(rows):,} posts**, the newest of {newest[:16].replace('T', ' ')} UTC. Updated {now.day} {now:%B %Y}.")
    s = put(s, "prices", price_table(priced))
    s = put(s, "listings", table(rows, "listing"))
    s = put(s, "delistings", table(rows, "delisting"))
    s = put(s, "counts", counts(rows))
    readme.write_text(s, encoding="utf-8")
    print(f"{len(rows)} rows, {before} before")


if __name__ == "__main__":
    main()

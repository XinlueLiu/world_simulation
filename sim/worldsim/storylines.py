"""Story lines: group the event log into threads a reader can follow (two families and their debt,
one family across births and deaths, a rumour, a famine year, an outsider), score them, and pick
their turning points. The chronicle is built from these, compressed in layers by period."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field

from . import cal
from .state import World

# How much an event can change someone's fate. Events below 2 never become turning points.
WEIGHTS = {
    "death": 5, "marriage": 3, "birth": 1, "inherit": 4, "split": 2, "press": 3, "expose": 4, "levy": 3,
    "hoard": 3, "default": 2, "extend": 1, "borrow": 1, "lend": 2, "debt_paid": 2, "repay": 1, "help": 1,
    "give": 1, "relief": 2, "unrest": 3, "epidemic": 4, "outsider": 5, "leave": 3, "immortal": 6, "spread": 1,
    "tell": 1, "refused": 1, "marriage_delay": 2, "orphan_care": 2, "hunger": 1, "sick": 1, "treat": 1,
    "harvest": 1, "market": 1, "move": 1, "granary": 1,
}
FIRST_KINDS = {
    "death": "第一个死去的人", "marriage": "第一桩婚事", "birth": "第一个出生的孩子", "press": "第一次上门逼债",
    "expose": "第一次当众揭短", "levy": "第一次摊派", "hoard": "第一次囤粮", "unrest": "第一次民怨",
    "epidemic": "第一次时疫", "outsider": "第一个外来者", "immortal": "第一次仙人踪迹", "inherit": "第一次绝户",
    "split": "第一次分家", "relief": "第一次施粥", "starve": "第一个饿死的人",
}


@dataclass
class Line:
    key: tuple
    title: str
    kind: str
    events: list = field(default_factory=list)  # (id, turn, kind, summary, weight)

    @property
    def score(self) -> int:
        if not self.events:
            return 0
        s = sum(e[4] for e in self.events if e[4] >= 2)
        years = {cal.year_of(e[1]) for e in self.events if e[4] >= 2}
        return s + 2 * max(0, len(years) - 1)

    def turning_points(self, lo: int | None = None, hi: int | None = None, cap: int = 3) -> list:
        evs = [e for e in self.events if e[4] >= 2 and (lo is None or lo <= e[1] <= hi)]
        seen, out = set(), []
        for e in sorted(evs, key=lambda e: (-e[4], e[0])):
            sig = (e[2], e[1])
            if sig in seen:
                continue
            seen.add(sig)
            out.append(e)
            if len(out) >= cap:
                break
        return sorted(out, key=lambda e: e[0])

    def span(self) -> tuple[int, int]:
        evs = [e for e in self.events if e[4] >= 2] or self.events
        return min(e[1] for e in evs), max(e[1] for e in evs)


def clean_name(name: str) -> str:
    return re.sub(r"（.*?）", "", name)


def period_years(total_years: int) -> int:
    if total_years <= 10:
        return 1
    if total_years <= 40:
        return 5
    return 10


def periods(total_years: int) -> list[tuple[int, int, str]]:
    """(first turn, last turn, title) for each period of the run."""
    step = period_years(total_years)
    out = []
    for y0 in range(1, total_years + 1, step):
        y1 = min(total_years, y0 + step - 1)
        title = cal.year_name(y0) if y0 == y1 else f"{cal.year_name(y0)}至{cal.year_name(y1)}"
        out.append((cal.abs_turn(y0, 1), cal.abs_turn(y1, cal.TURNS_PER_YEAR), title))
    return out


def build_lines(w: World) -> dict[tuple, Line]:
    lines: dict[tuple, Line] = {}
    hh_name = {r["id"]: clean_name(r["name"]) for r in w.con.execute("SELECT id, name FROM accounts")}
    debt = {r["id"]: r for r in w.con.execute("SELECT * FROM debts")}
    debt_by_origin = {r["origin_event"]: r for r in debt.values()}
    parent_of: dict[str, str] = {}  # split households keep their parent's family line

    def family(hh: str) -> str:
        while hh in parent_of:
            hh = parent_of[hh]
        return hh

    def add(key, title, kind, e, weight):
        line = lines.get(key)
        if line is None:
            line = lines[key] = Line(key, title, kind)
        if not line.events or line.events[-1][0] != e["id"]:
            summary = e["summary"]
            if len(summary) > 40 and "。" in summary[:-1]:
                summary = summary.split("。")[0] + "。"
            line.events.append((e["id"], e["turn"], e["kind"], summary, weight))

    def pair(a, b, e, weight):
        if not a or not b or a == b or a.startswith("g_") or b.startswith("g_"):
            return
        a, b = family(a), family(b)
        if a == b:
            return
        x, y = sorted((a, b))
        add(("pair", x, y), f"{hh_name.get(x, x)}与{hh_name.get(y, y)}", "pair", e, weight)

    def fam(hh, e, weight):
        if hh and not hh.startswith("g_") and hh not in ("h_yicang",):
            f = family(hh)
            add(("family", f), hh_name.get(f, f), "family", e, weight)

    rows = w.con.execute("SELECT * FROM events WHERE kind NOT IN ('turn', 'income', 'age', 'recover', 'weather', "
                         "'price', 'village_year', 'of_age', 'gossip', 'funeral', 'rejected', 'work', 'buy', 'sell', "
                         "'pray') ORDER BY id").fetchall()
    recent_pairs: dict[str, list] = defaultdict(list)  # household -> [(turn, pair key)] for debts
    pressed: set = set()
    for e in rows:
        kind = e["kind"]
        data = json.loads(e["data"])
        actors = json.loads(e["actors"])
        hh = data.get("hh", {})
        weight = WEIGHTS.get(kind, 0)
        if kind == "death" and data.get("cause") == "饿死":
            weight = 6
        if kind in ("default", "extend", "press", "orphan_care", "hunger") and not e["important"]:
            weight = min(weight, 1)
        if kind == "press":
            key = data.get("debt")
            if key in pressed and "清了" not in e["summary"]:
                weight = 1
            pressed.add(key)
        if kind == "borrow" and "借" in e["summary"] and "千" in e["summary"]:
            weight = 2
        if kind == "split":
            parent_of[data["new"]] = data["parent"]
        # debts: lender and borrower families
        d = None
        if "debt" in data:
            d = debt.get(data["debt"])
        elif e["id"] in debt_by_origin:
            d = debt_by_origin[e["id"]]
        if d is not None:
            pair(d["lender"], d["borrower"], e, weight)
            recent_pairs[d["borrower"]].append((e["turn"], d["lender"]))
        elif kind == "seed" and data.get("lender"):
            pair(data["lender"], data["borrower"], e, 2)
            recent_pairs[data["borrower"]].append((0, data["lender"]))
        # hostile acts and kindness between families
        if kind in ("expose", "levy", "help", "give", "tell") and len(actors) >= 2:
            pair(hh.get(actors[0]), hh.get(actors[1]), e, weight)
        if kind == "spread" and len(actors) >= 2:
            pair(hh.get(actors[0]), hh.get(actors[1]), e, max(weight, 2))
        if kind == "marriage":
            pair(data.get("groom_hh"), data.get("bride_from"), e, weight)
        if kind in ("expose", "spread", "tell") and data.get("fact"):
            f = w.fact(data["fact"])
            if f and (f["kind"] in ("rumor", "secret") or f["harm_to"]):
                add(("rumor", f["id"]), f"传闻：{f['text']}", "rumor", e, weight)
        # family lines
        if kind in ("birth", "marriage", "death", "inherit", "split", "orphan_care", "sick", "treat", "hunger"):
            for a in actors[:1] if kind != "marriage" else actors:
                fam(hh.get(a) or data.get("household"), e, weight if kind != "sick" else 1)
            if kind == "hunger":
                fam(data.get("household"), e, weight)
        if kind == "death":
            dead_hh = hh.get(actors[0])
            for t, lender in recent_pairs.get(dead_hh, []):
                if e["turn"] - t <= 18:
                    pair(lender, dead_hh, e, weight)
                    break
        # famine years
        year = cal.year_of(e["turn"]) if e["turn"] > 0 else 1
        if kind in ("unrest", "relief", "hoard", "market") or (kind == "death" and data.get("cause") == "饿死"):
            add(("famine", year), f"{cal.year_name(year)}的饥荒", "famine", e, weight)
        if kind in ("harvest",) and data.get("condition", 1) < 0.7:
            add(("famine", year), f"{cal.year_name(year)}的饥荒", "famine", e, 3)
        # rare events
        if kind in ("outsider", "leave"):
            add(("outsider", actors[0]), f"外来者{w.name(actors[0])}", "outsider", e, weight)
        if kind == "immortal":
            add(("immortal", e["id"]), "仙人踪迹", "immortal", e, weight)
        if kind == "epidemic":
            add(("epidemic", year), f"{cal.year_name(year)}的时疫", "epidemic", e, weight)
    # A famine line only counts as one if people actually went hungry or rose up.
    for key in [k for k in lines if k[0] == "famine"]:
        if not any(ev[2] in ("unrest", "death", "hoard") for ev in lines[key].events):
            del lines[key]
    return lines


def firsts(w: World) -> list[tuple[str, dict]]:
    out = []
    seen = set()
    for e in w.con.execute("SELECT * FROM events WHERE turn > 0 AND kind IN (%s) ORDER BY id" %
                           ",".join(f"'{k}'" for k in FIRST_KINDS if k != "starve")):
        if e["kind"] not in seen:
            seen.add(e["kind"])
            out.append((FIRST_KINDS[e["kind"]], dict(e)))
    starve = w.con.execute("SELECT * FROM events WHERE kind = 'death' AND data LIKE '%饿死%' ORDER BY id LIMIT 1").fetchone()
    if starve:
        out.append((FIRST_KINDS["starve"], dict(starve)))
    return sorted(out, key=lambda x: x[1]["id"])


def routine(w: World, lo: int, hi: int) -> str:
    q = lambda sql, *a: w.con.execute(sql, a).fetchone()[0]
    births = q("SELECT COUNT(*) FROM events WHERE kind = 'birth' AND turn BETWEEN ? AND ?", lo, hi)
    deaths = q("SELECT COUNT(*) FROM events WHERE kind = 'death' AND turn BETWEEN ? AND ?", lo, hi)
    marriages = q("SELECT COUNT(*) FROM events WHERE kind = 'marriage' AND turn BETWEEN ? AND ?", lo, hi)
    pmin = q("SELECT MIN(price) FROM prices WHERE turn BETWEEN ? AND ?", lo, hi)
    pmax = q("SELECT MAX(price) FROM prices WHERE turn BETWEEN ? AND ?", lo, hi)
    conds = [json.loads(r[0])["condition"] for r in w.con.execute(
        "SELECT data FROM events WHERE kind = 'harvest' AND turn BETWEEN ? AND ?", (lo, hi))]
    avg = sum(conds) / len(conds) if conds else 0
    hungry = q("SELECT COUNT(DISTINCT json_extract(data, '$.household')) FROM events WHERE kind = 'hunger' AND turn BETWEEN ? AND ?", lo, hi)
    size = w.con.execute("SELECT size FROM village WHERE turn <= ? ORDER BY turn DESC LIMIT 1", (hi,)).fetchone()
    parts = [f"年景平均{int(avg * 100)}分", f"米价每斗{cal.cn_num(pmin or 0)}到{cal.cn_num(pmax or 0)}文"]
    if hungry:
        parts.append(f"{cal.cn_num(hungry)}户断过粮")
    parts.append(f"添丁{cal.cn_num(births)}口，故去{cal.cn_num(deaths)}人，婚嫁{cal.cn_num(marriages)}桩")
    if size:
        parts.append(f"其余村民{cal.cn_num(size[0])}口")
    return "，".join(parts) + "。"

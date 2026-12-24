"""Time at several scales. The village runs turn by turn (one xun, ten days); the neighbouring village,
the market town and the county town are kept as coarse numbers updated each season (nine turns); the
world trend moves once a year (trend.py, worldwill.py). Places far away are only numbers until the
story goes there: `focus` marks a place for detail, the hook for running it turn by turn later.
"""
from __future__ import annotations

from . import cal
from .state import World


def tun(w: World) -> dict:
    t = {"season_turns": 9, "regions": []}
    t.update(w.cfg.get("tunables", {}).get("scales", {}))
    return t


def init(w: World) -> None:
    for r in tun(w)["regions"]:
        w.con.execute("INSERT INTO regions (id, name, kind, population, price, mood, detail, updated)"
                      " VALUES (?,?,?,?,?,?,?,0)",
                      (r["id"], r["name"], r["kind"], r["population"], w.cfg["base_price"], 60, r.get("detail", "coarse")))


def tick(w: World) -> None:
    """Each season, the coarse places move with the world trend and the harvests."""
    if w.turn % tun(w)["season_turns"]:
        return
    from .trend import stage
    s = stage(w)
    unrest = s["bandits"] * 1000 + (s["refugees"] - 1) * 5 if s else 0
    mult = w.ws("price_mult", 1.0) or 1.0
    for r in w.con.execute("SELECT * FROM regions WHERE detail = 'coarse'").fetchall():
        rng = w.rng("region", r["id"], w.turn)
        cond = w.con.execute("SELECT AVG(rain) FROM weather WHERE turn > ?", (w.turn - 9,)).fetchone()[0] or 2
        dry = 1.0 + max(0.0, 1.5 - cond) * 0.4
        price = int(w.cfg["base_price"] * mult * dry * rng.uniform(0.85, 1.15) * (1.0 + unrest / 100))
        mood = max(0, min(100, int(70 - unrest - (price - w.cfg["base_price"]) / 5 + rng.randint(-5, 5))))
        pop = int(r["population"] * (1 + rng.uniform(-0.01, 0.01) - unrest / 2000))
        w.con.execute("UPDATE regions SET price = ?, mood = ?, population = ?, updated = ? WHERE id = ?",
                      (price, mood, pop, w.turn, r["id"]))


def focus(w: World, region_id: str) -> None:
    """Mark a place for detail (the protagonist has gone there). Running it turn by turn is for later."""
    w.con.execute("UPDATE regions SET detail = 'focus' WHERE id = ?", (region_id,))


def outside_text(w: World) -> str:
    rows = w.con.execute("SELECT * FROM regions WHERE kind = '集镇' AND updated > 0").fetchall()
    if not rows:
        return ""
    r = rows[0]
    stage = w.ws("stage_name")
    return (f"【山外】听说{r['name'].split('（')[0]}米价每斗约{r['price']}文（{cal.label(r['updated'], False)}的行情）"
            + (f"；山外的大势：{stage}" if stage else "") + "。")

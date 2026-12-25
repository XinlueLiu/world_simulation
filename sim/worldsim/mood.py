"""How each household, and each group of the other villagers, feels.

The village used to have one mood. With the mood tunables, every household and every group keeps its own,
pulled down by what happens to it (hunger, overdue debts, a punishment, a death in the family, a raided
store, neighbours going hungry) and drifting back toward ordinary otherwise. The village mood, which the
prompt calls the other villagers' mood, is the groups' average, weighted by heads.
A crowd for a raid comes from the households and groups in the worst mood."""

from __future__ import annotations

import json

from .state import World

ORDINARY = 60


def tun(w: World) -> dict:
    return w.cfg.get("tunables", {}).get("mood") or {}


def enabled(w: World) -> bool:
    return bool(tun(w))


def moods(w: World) -> dict:
    return w.ws("moods", {}) or {}


def of(w: World, acc_id: str) -> int:
    return int(moods(w).get(acc_id, ORDINARY))


def _since(w: World, kind: str, acc_ids: set[str], turns: int) -> set[str]:
    """Households with a member named in an event of this kind in the last few turns."""
    hit = set()
    for r in w.con.execute("SELECT actors FROM events WHERE kind = ? AND turn > ?", (kind, w.turn - turns)):
        for pid in json.loads(r["actors"]):
            if w.is_person(pid):
                hit.add(w.person(pid)["household"])
    return hit & acc_ids


def update(w: World, price: int, unmet: float) -> int:
    """Move every household's and group's mood for this turn; returns the village mood."""
    from . import villagers
    t = tun(w)
    m = moods(w)
    drought = w.weather()["rain"] == 0
    dear = price > t.get("dear_price", 150)
    cheap = price < t.get("cheap_price", 110)
    accs = {a["id"]: a for a in w.con.execute(
        "SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 AND id != 'h_yicang' ORDER BY id")}
    ids = set(accs)
    punished = set()
    for r in w.con.execute("SELECT actors, kind, data FROM events WHERE kind IN ('punish', 'gov_press') AND turn = ?",
                           (w.turn,)):
        if r["kind"] == "punish":
            first = json.loads(r["actors"])[0]
            if w.is_person(first):
                punished.add(w.person(first)["household"])
        else:
            punished |= set(json.loads(r["data"]).get("households", []))
    punished &= ids
    drafted = set()
    for r in w.con.execute("SELECT data FROM events WHERE kind = 'corvee' AND turn = ?", (w.turn,)):
        drafted |= set(json.loads(r["data"]).get("sent", []))
    bereaved = _since(w, "death", ids, 1)
    raided = {json.loads(r["data"]).get("household") for r in w.con.execute(
        "SELECT data FROM events WHERE kind IN ('seize', 'theft') AND turn = ?", (w.turn,))} & ids
    overdue = {r[0] for r in w.con.execute("SELECT DISTINCT borrower FROM debts WHERE status = 'overdue'")}
    no_credit = set(w.ws("credit_cut", []) or [])  # owes the shops too much to get anything more on credit
    weights, group_weights = [], []
    # Neighbours going hungry weigh on everyone.
    hungry_homes = sum(1 for aid in accs if any(x["hunger"] for x in w.members(aid)))
    worry = round(t.get("neighbours", 15) * hungry_homes / max(1, len(accs)))
    # The worry is a level, not a blow each turn: last turn's worry is given back before this turn's is taken.
    before = w.ws("mood_worry", 0) or 0
    w.set_ws("mood_worry", worry)
    for aid in accs:
        members = w.members(aid)
        if not members:
            m.pop(aid, None)
            continue
        v = m[aid] + before if aid in m else ORDINARY
        v += round((ORDINARY - v) * t.get("drift", 0.1))
        worst = max(x["hunger"] for x in members)
        if worst >= 2:
            v -= t.get("starving", 15)
        elif worst == 1:
            v -= t.get("hungry", 8)
        if aid in overdue:
            v -= t.get("overdue", 4)
        if aid in no_credit:
            v -= t.get("no_credit", 4)
        if aid in punished:
            v -= t.get("punished", 12)
        if aid in drafted:
            v -= t.get("corvee", 5)
        if aid in bereaved:
            v -= t.get("bereaved", 10)
        if aid in raided:
            v -= t.get("raided", 10)
        if dear:
            v -= t.get("dear", 3)
        if drought:
            v -= t.get("drought", 2)
        if cheap and not worst:
            v += t.get("good", 3)
        v -= worry
        m[aid] = max(0, min(100, int(v)))
        weights.append((m[aid], len(members)))
    hunger = w.ws("group_hunger", {}) or {}
    deaths = {}
    for r in w.con.execute("SELECT data FROM events WHERE kind = 'vgroup_hunger' AND turn = ?", (w.turn,)):
        d = json.loads(r["data"])
        deaths[d["group"]] = d.get("died", 0) + d.get("fled", 0)
    for g in villagers.groups(w):
        v = m[g["id"]] + before if g["id"] in m else ORDINARY
        v += round((ORDINARY - v) * t.get("drift", 0.1))
        if hunger.get(g["id"], 0):
            v -= t.get("starving", 15) if hunger[g["id"]] >= 2 else t.get("hungry", 8)
        if deaths.get(g["id"]):
            v -= t.get("bereaved", 10)
        if dear:
            v -= t.get("dear", 3) + (2 if g["id"] in ("gv_poor", "gv_tenant") else 0)
        if drought:
            v -= t.get("drought", 2)
        if cheap and not hunger.get(g["id"], 0):
            v += t.get("good", 3)
        v -= worry
        m[g["id"]] = max(0, min(100, int(v)))
        group_weights.append((m[g["id"]], max(0, g["size"])))
    w.set_ws("moods", m)
    # The village's mood is the other villagers' (as the prompt calls it), each group by its heads.
    weights = group_weights or weights
    heads = sum(n for _, n in weights)
    return round(sum(v * n for v, n in weights) / heads) if heads else ORDINARY


def shift_all(w: World, delta: int) -> None:
    """A village-wide lift or blow (relief from the granary, a festival, a raised price)."""
    m = moods(w)
    w.set_ws("moods", {k: max(0, min(100, v + delta)) for k, v in m.items()})


def grim(w: World, acc_id: str) -> bool:
    return of(w, acc_id) < tun(w).get("grim", 25)


def willing_share(w: World, gid: str) -> float:
    """What share of a group's able men would join a raid: none while content, half at the worst."""
    v = of(w, gid)
    return max(0.0, (tun(w).get("join_below", 45) - v) / tun(w).get("join_below", 45)) * 0.5

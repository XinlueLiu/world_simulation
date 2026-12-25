"""Labour and tenancy. A household can only farm as much land as its people (and hired hands, and anyone
working off a debt for it) can work; the rest it rents out, half the crop as rent by default. Someone who
has sold or lost land to a household that cannot work it is the first to rent it back. Numbers live in the
world's tunables.json under "labour"."""
from __future__ import annotations

from . import cal
from .state import World


def tun(w: World) -> dict:
    t = {"mu_per_man": 10.0, "woman_share": 0.5, "youth_share": 0.3, "rent_share": 0.5}
    t.update(w.cfg.get("tunables", {}).get("labour", {}))
    return t


def labour(w: World, aid: str) -> float:
    """Working hands of a household over a season, in full-man units. A few sick days or a short errand do
    not leave the fields unworked; only someone gone for a long stretch (working outside) is missing."""
    t = tun(w)
    units = 0.0
    for m in w.members(aid):
        if m["away_until"] > w.turn + 9:
            continue
        if 16 <= m["age"] <= 60:
            units += 1.0 if m["gender"] == "M" else t["woman_share"]
        elif 12 <= m["age"] < 16:
            units += t["youth_share"]
    units += w.con.execute("SELECT COUNT(*) FROM jobs WHERE employer = ? AND ended IS NULL", (aid,)).fetchone()[0]
    bonded = w.ws("bonded", {}) or {}
    for b in bonded.values():
        d = w.con.execute("SELECT lender FROM debts WHERE id = ?", (b["debt"],)).fetchone()
        if d and d["lender"] == aid:
            units += 1.0
    return units


def capacity(w: World, aid: str) -> float:
    return labour(w, aid) * tun(w)["mu_per_man"]


def rented_out(w: World, aid: str) -> float:
    return w.con.execute("SELECT COALESCE(SUM(mu), 0) FROM tenancies WHERE landlord = ? AND ended IS NULL",
                         (aid,)).fetchone()[0]


def rented_in(w: World, aid: str) -> list:
    return w.con.execute("SELECT * FROM tenancies WHERE tenant = ? AND ended IS NULL ORDER BY id", (aid,)).fetchall()


def farmed(w: World, acc, col: str, young: float) -> tuple[float, list[tuple]]:
    """Mu actually worked this season, and for rented land (tenancy row, mu worked) to pay rent on."""
    own = acc[col] - (rented_out(w, acc["id"]) if col == "rice_mu" else 0) + young
    rows = rented_in(w, acc["id"]) if col == "rice_mu" else []
    cap = capacity(w, acc["id"])
    work_own = max(0.0, min(own, cap))
    left = cap - work_own
    rent = []
    for r in rows:
        take = max(0.0, min(r["mu"], left))
        left -= take
        if take > 0:
            rent.append((r, take))
    return work_own + sum(t for _, t in rent), rent


def rent_back(w: World, landlord: str, tenant: str, mu: float, cause: int | None) -> int | None:
    """Land that changed hands is rented back to the household it came from, if the new owner cannot work it."""
    spare = capacity(w, landlord) - (w.account(landlord)["rice_mu"] - rented_out(w, landlord))
    if spare >= 0 or not w.members(tenant) or not w.members(landlord):
        return None
    mu = min(mu, round(-spare * 2) / 2)
    if mu < 0.5:
        return None
    share = tun(w)["rent_share"]
    w.con.execute("INSERT INTO tenancies (landlord, tenant, mu, rent_share, start, origin_event) VALUES (?,?,?,?,?,?)",
                  (landlord, tenant, mu, share, w.turn, cause))
    return w.event("tenancy", f"{w.account(landlord)['name']}种不过来，把{mu:g}亩田佃给{w.account(tenant)['name']}，"
                   f"收成{int(share * 10)}成交租。", causes=[cause] if cause else [w.turn_event()],
                   actors=[m["id"] for m in w.members(tenant)][:2], important=True)


def year_start(w: World) -> None:
    """At the start of the year, land a household cannot work is rented to households short of land."""
    if cal.tiy(w.turn) != 2:
        return
    for r in w.con.execute("SELECT * FROM tenancies WHERE ended IS NULL").fetchall():
        if not w.members(r["landlord"]) or not w.members(r["tenant"]):
            w.con.execute("UPDATE tenancies SET ended = ? WHERE id = ?", (w.turn, r["id"]))
    for acc in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 ORDER BY rice_mu DESC, id"
                             ).fetchall():
        excess = acc["rice_mu"] - rented_out(w, acc["id"]) - capacity(w, acc["id"])
        if excess < 1 or not w.members(acc["id"]):
            continue
        sellers = [r[0] for r in w.con.execute(
            "SELECT DISTINCT json_extract(data, '$.from') FROM events WHERE kind IN ('land_sale','land_for_debt') "
            "AND json_extract(data, '$.to') = ?", (acc["id"],)).fetchall() if r[0]]
        others = [h["id"] for h in w.con.execute(
            "SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 AND id != ? ORDER BY money, id",
            (acc["id"],)).fetchall()]
        for tid in sellers + [o for o in others if o not in sellers]:
            if excess < 1:
                break
            t = w.account(tid)
            room = capacity(w, tid) - (t["rice_mu"] - rented_out(w, tid)) - sum(r["mu"] for r in rented_in(w, tid))
            mu = min(excess, float(int(room)))
            if mu < 1 or not w.members(tid):
                continue
            rent_back(w, acc["id"], tid, mu, w.turn_event())
            excess -= mu

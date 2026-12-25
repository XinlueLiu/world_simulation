"""The other villagers, the two hundred or so without names, as a few groups of households: well-off
freeholders, small holders, tenants and the landless poor. Each group has its people, land, food and money.
They harvest their own fields (tenants pay half to the well-off), earn wages from the village's work, eat,
and buy rice at the market in turn with everyone else; in a famine the poor go hungry first, and a hungry
group loses people to death and to flight over the pass. Someone from a group can be "promoted" to a named
person when the story needs them: a crowd leader, a man taken by soldiers, a bride or groom.
Numbers live in the world's tunables.json under "village_groups"."""
from __future__ import annotations

import itertools
import json

from . import cal
from .state import World, floor1


def tun(w: World) -> dict:
    return w.cfg.get("tunables", {}).get("village_groups") or {}


def enabled(w: World) -> bool:
    return bool(tun(w).get("groups")) and bool(w.con.execute(
        "SELECT 1 FROM accounts WHERE kind = 'vgroup' LIMIT 1").fetchone())


def groups(w: World) -> list:
    return w.con.execute("SELECT * FROM accounts WHERE kind = 'vgroup' AND closed = 0 ORDER BY id").fetchall()


def spec(w: World, gid: str) -> dict:
    return next(g for g in tun(w)["groups"] if g["id"] == gid)


def per_head(w: World) -> float:
    return tun(w).get("food_per_head", 0.5)


def init(w: World) -> None:
    """Split the other villagers into groups, with the valley's other paddy shared by their means."""
    t = tun(w)
    if not t.get("groups"):
        return
    from . import land
    village = w.account("g_village")
    total = village["size"]
    for g in t["groups"]:
        size = round(total * g["share"])
        mu = round(t.get("land_total", land.OTHER_PADDY) * g["land_share"], 1)
        w.con.execute("INSERT INTO accounts (id, name, kind, food, money, rice_mu, wheat_mu, size) VALUES (?,?,?,0,0,?,?,?)",
                      (g["id"], g["name"], "vgroup", mu, round(mu * t.get("wheat_per_rice", 0.25), 1), size))
        w.transfer("g_outside", g["id"], money=int(size * g["money_per_head"]),
                   food=round(size * per_head(w) * g["food_turns"], 1))
    sync(w)


def sync(w: World) -> None:
    """The village's head count is the sum of its groups."""
    if enabled(w):
        total = sum(g["size"] for g in groups(w))
        w.con.execute("UPDATE accounts SET size = ? WHERE id = 'g_village'", (total,))


def wages(w: World) -> None:
    """The village's work (farming for the big houses, building, carrying, crafts) pays the groups' people,
    out of what the village economy took in, the poorer groups doing most of the day labour."""
    if not enabled(w):
        return
    t = tun(w)
    weights = {g["id"]: g["size"] * spec(w, g["id"])["wage_weight"] for g in groups(w)}
    total = sum(weights.values())
    # Pay at the going rate per head, as far as the village's purse allows.
    pool = min(int(w.account("g_village")["money"] * t.get("wage_share_of_pool", 0.5)),
               int(total * t.get("wage_per_head", 30)))
    if pool <= 0 or total <= 0:
        return
    for gid in sorted(weights):
        pay = int(pool * weights[gid] / total)
        if pay > 0:
            w.transfer("g_village", gid, money=pay)
    # Salt, oil, cloth, tools, the odd feast: everyday costs go back into the village, as far as each group can;
    # a group with money to spare spends more (the well-off build, marry their children grandly, buy land).
    for g in groups(w):
        cost = int(g["size"] * t.get("living_cost_per_head", 12))
        spare = g["money"] - g["size"] * t.get("savings_per_head", 400)
        if spare > 0:
            cost += int(spare * t.get("spend_share_per_turn", 0.01))
        cost = min(cost, w.account(g["id"])["money"])
        if cost > 0:
            w.transfer(g["id"], "g_village", money=cost)


def need(w: World, g, price: int) -> float:
    """What a group eats this turn: less when rice is dear (wild greens, thinner gruel)."""
    belt = min(1.0, w.cfg["base_price"] / max(price, 1)) ** tun(w).get("belt_tightening", 0.3)
    return round(max(0, g["size"]) * per_head(w) * belt, 1)


def buy_pass(w: World, price: int, offered: dict, share: float, buy) -> float:
    """Each group buys toward what it lacks for the turn; called twice, before and after the named households,
    so nobody is always first in line."""
    got = 0.0
    for g in groups(w):
        lack = need(w, w.account(g["id"]), price) * (1 + tun(w).get("stock_turns", 1)) - w.account(g["id"])["food"]
        lack = min(lack, w.account(g["id"])["money"] * 0.8 / max(price, 1))
        if lack <= 0:
            continue
        got += buy(w, g["id"], round(lack * share, 1), price, offered) or 0
    return round(got, 1)


def eat(w: World, price: int) -> float:
    """Groups eat; what they cannot eat is hunger, and a group hungry for long loses people."""
    t = tun(w)
    hunger = w.ws("group_hunger", {}) or {}
    unmet_total = 0.0
    for g in groups(w):
        want = need(w, g, price)
        have = w.account(g["id"])["food"]
        eaten = min(want, have)
        if eaten > 0:
            w.consume(g["id"], eaten)
        unmet = round(want - eaten, 1)
        unmet_total += unmet
        short = unmet / want if want else 0
        h = hunger.get(g["id"], 0)
        h = h + 1 if short > t.get("hungry_share", 0.25) else max(0, h - 1)
        hunger[g["id"]] = h
        s = spec(w, g["id"])
        if h >= 3 and g["size"] > 0:
            rng = w.rng("vgroup", w.turn, g["id"])
            died = min(g["size"], int(g["size"] * s["death_rate"] * short + rng.random()))
            fled = 0
            if w.weather()["pass_open"]:
                fled = min(g["size"] - died, int(g["size"] * s["flee_rate"] * short + rng.random()))
            if died or fled:
                if fled:
                    share = fled / max(1, g["size"])
                    acc = w.account(g["id"])
                    w.transfer(g["id"], "g_outside", money=int(acc["money"] * share), food=floor1(acc["food"] * share))
                w.con.execute("UPDATE accounts SET size = size - ? WHERE id = ?", (died + fled, g["id"]))
                parts = ([f"饿死{cal.cn_num(died)}口"] if died else []) + ([f"逃荒出山{cal.cn_num(fled)}口"] if fled else [])
                w.event("vgroup_hunger", f"{g['name']}断粮{cal.cn_num(h)}旬，" + "、".join(parts) + "。",
                        causes=[w.turn_event(), w.price_event() or w.turn_event()], important=died + fled >= 3,
                        data={"group": g["id"], "died": died, "fled": fled})
    w.set_ws("group_hunger", hunger)
    sync(w)
    return round(unmet_total, 1)


def demand(w: World, turns: int) -> float:
    """What the groups will need to buy over the coming turns (for the price)."""
    price = w.price()
    return sum(max(0.0, need(w, g, price) * turns - g["food"]) for g in groups(w))


def harvest(w: World, col: str, unit: float, sell) -> tuple[float, float]:
    """Groups bring in their own crop; tenants pay rent to the well-off; surplus beyond the stores they keep
    goes to the grain sellers. Returns (harvested, sold)."""
    t = tun(w)
    got = sold = 0.0
    landlord = next((g["id"] for g in t["groups"] if g.get("landlord")), None)
    for g in groups(w):
        amount = round(g[col] * unit, 1)
        if amount <= 0:
            continue
        from .systems import produce
        produce(w, g["id"], amount)
        got += amount
        share = spec(w, g["id"]).get("rent_share", 0)
        if share and landlord and landlord != g["id"]:
            w.transfer(g["id"], landlord, food=floor1(amount * share))
    if col == "rice_mu":
        from . import granary
        granary.collect_groups(w)
    for g in groups(w):
        keep = need(w, g, w.cfg["base_price"]) * spec(w, g["id"]).get("keep_turns", t.get("keep_turns", 20))
        extra = floor1(min(w.account(g["id"])["food"], w.account(g["id"])["food"] - keep))
        if extra > 0:
            sold += sell(w, g["id"], extra, int(min(w.price(), w.cfg["base_price"]) * 0.7))
    return round(got, 1), round(sold, 1)


def _fall(w: World) -> None:
    """Hard years push families down: a share of a group that went hungry or ran out of money this year
    sinks into the next poorer group, taking only their share of the group's money and food."""
    t = tun(w)
    order = [g["id"] for g in t["groups"]]
    year_start = w.turn - cal.TURNS_PER_YEAR
    for upper, lower in itertools.pairwise(order):
        g = w.account(upper)
        if g["size"] <= 0:
            continue
        hungry = w.con.execute("SELECT COUNT(*) FROM events WHERE kind = 'vgroup_hunger' AND turn > ? AND "
                               "json_extract(data, '$.group') = ?", (year_start, upper)).fetchone()[0]
        broke = g["money"] < g["size"] * t.get("broke_per_head", 20)
        if not hungry and not broke:
            continue
        n = max(1, int(g["size"] * t.get("fall_share", 0.05)))
        share = n / g["size"]
        w.transfer(upper, lower, money=int(g["money"] * share), food=floor1(g["food"] * share))
        w.con.execute("UPDATE accounts SET size = size - ? WHERE id = ?", (n, upper))
        w.con.execute("UPDATE accounts SET size = size + ? WHERE id = ?", (n, lower))
        w.event("vgroup_fall", f"这一年有{cal.cn_num(n)}口{g['name']}家道中落，成了{w.account(lower)['name']}。",
                causes=[w.turn_event()], data={"from": upper, "to": lower, "n": n})


def year(w: World) -> tuple[int, int]:
    """A year's births and ordinary deaths in the groups; hunger already took its own toll."""
    _fall(w)
    born = died = 0
    hunger = w.ws("group_hunger", {}) or {}
    for g in groups(w):
        rng = w.rng("vgroup_year", w.turn, g["id"])
        b = int(g["size"] * w.cfg["village_birth_rate"] * (0.5 if hunger.get(g["id"], 0) else 1) + rng.random())
        d = int(g["size"] * w.cfg["village_death_rate"] + rng.random())
        w.con.execute("UPDATE accounts SET size = max(0, size + ? - ?) WHERE id = ?", (b, d, g["id"]))
        born += b
        died += d
    sync(w)
    return born, died


def take_one(w: World, prefer: tuple = ()) -> str | None:
    """Take one person out of a group (for a marriage or a promotion); the group that has them."""
    rows = sorted(groups(w), key=lambda g: (g["id"] not in prefer, -g["size"], g["id"]))
    for g in rows:
        if g["size"] > 0:
            w.con.execute("UPDATE accounts SET size = size - 1 WHERE id = ?", (g["id"],))
            sync(w)
            return g["id"]
    return None


def hungry_poor(w: World) -> list:
    hunger = w.ws("group_hunger", {}) or {}
    return [g for g in groups(w) if hunger.get(g["id"], 0) >= 2]


def promote(w: World, gid: str, rng, *, gender: str, age: tuple, job: str, why: str, traits_extra=(),
            family: str | None = None, into: str | None = None) -> str:
    """Bring one of a group's people into the story as a named person with a household of their own (or,
    with into, joining that household, as a boy adopted to carry on a line)."""
    from . import psyche
    from .life import (
        CHILD_FEAR,
        CHILD_WANT,
        SURNAMES,
        adult_profile,
        grown_background,
        new_person,
        pick_traits,
        unique_name,
    )
    g = w.account(gid)
    if g["size"] <= 0:  # nobody left in that group: take from the largest one
        g = max(groups(w), key=lambda x: (x["size"], x["id"]))
        gid = g["id"]
    w.con.execute("UPDATE accounts SET size = max(0, size - 1) WHERE id = ?", (gid,))
    family = family or rng.choice(SURNAMES)
    name = unique_name(w, rng, family, gender)
    if into:
        aid = into
    else:
        n = w.con.execute("SELECT COUNT(*) FROM accounts WHERE id LIKE 'h_vp%'").fetchone()[0]
        aid = f"h_vp{n + 1}"
        w.con.execute("INSERT INTO accounts (id, name, kind, food, money) VALUES (?,?,?,0,0)",
                      (aid, f"{name}家", "household"))
        size = max(1, g["size"] + 1)
        w.transfer(gid, aid, money=int(g["money"] / size), food=floor1(g["food"] / size))
    traits = list(dict.fromkeys(list(traits_extra) + pick_traits(rng, avoid_clash=w.cfg.get("architecture", 1) >= 2)))[:3]
    if w.cfg.get("architecture", 1) >= 2:
        from .life import clashes
        kept = []
        for t in traits:
            if not clashes(t, kept):
                kept.append(t)
        traits = kept
    home = w.con.execute("SELECT home FROM people WHERE household = ? ORDER BY alive DESC, died_turn DESC LIMIT 1",
                         (aid,)).fetchone() if into else None
    pid = new_person(w, name=name, gender=gender, age=rng.randint(*age), household=aid,
                     home=home[0] if home else "cundong", work_place="cundong", job=job, income=60 if gender == "M" else 40, traits=traits,
                     want=CHILD_WANT, fear=CHILD_FEAR, origin="promoted")
    if w.is_child(w.person(pid)):
        want, fear, secret = CHILD_WANT, CHILD_FEAR, w.person(pid)["secret"]
    else:
        _, fear, secret = adult_profile(w, rng, pid)
        want = psyche.fitting_want(w, w.person(pid), rng, exclude=("love",))
    w.con.execute("UPDATE people SET want = ?, fear = ?, secret = ? WHERE id = ?", (json.dumps(want, ensure_ascii=False),
                  json.dumps(fear, ensure_ascii=False), secret, pid))
    w.con.execute("UPDATE people SET background = ? WHERE id = ?", (json.dumps(grown_background(
        w, pid, f"村里{g['name']}出身，" + (why.replace("{year}", cal.year_name(cal.year_of(w.turn))) if "{year}" in why
                                           else f"{cal.year_name(cal.year_of(w.turn))}{why}"), "家里人都在村里其余人家里"),
        ensure_ascii=False), pid))
    sync(w)
    w.event("promoted", f"{g['name']}里的{name}{why.replace('{year}', cal.year_name(cal.year_of(w.turn)))}。", causes=[w.turn_event()], actors=[pid], important=True,
            data={"group": gid})
    return pid

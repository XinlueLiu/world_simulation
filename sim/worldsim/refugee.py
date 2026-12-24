"""Refugees at the pass: the village decides whether to take them in, and the refugees decide what to do.

A band arrives and waits at the pass. The person who runs the clan granary gets the choice (a fork, so
the model decides in a real run). Then the band chooses by code, from how hungry they are and how many
able-bodied men the village has: settle if taken in, otherwise move on, or, when they cannot go on,
band together and raid the stores at night. Rich families fleeing trouble never raid; refused, they leave.
"""
from __future__ import annotations

from . import cal
from .state import World

WAIT_TURNS = 2          # how long a band waits at the pass for an answer
HUNGER_TEXT = {1: "面有菜色", 2: "饿得厉害", 3: "快饿死了"}
T: dict = {}            # the numbers from the world's tunables.json


def configure(t: dict) -> None:
    global WAIT_TURNS
    T.clear()
    T.update({"families_light": [1, 1, 2, 2, 3], "families_heavy": [1, 2, 2, 3, 4], "people_per_family": [3, 5],
              "raid_chance_by_hunger": {"1": 0.0, "2": 0.12, "3": 0.45}, "raid_success_base": 0.35,
              "raid_success_per_ratio": 3, "raid_success_cap": 0.8, "village_able_share": 0.25,
              "band_able_share": 0.3})
    T.update({k: v for k, v in t.items() if not k.startswith("_")})
    WAIT_TURNS = t.get("wait_turns", 2)


def pending(w: World) -> dict | None:
    return w.ws("refugees")


def headman(w: World) -> str | None:
    """Who answers for the village: the first living controller of the clan granary."""
    import json
    ctrl = json.loads(w.account("h_yicang")["controllers"])
    for pid in ctrl:
        if w.is_person(pid) and w.person(pid)["alive"]:
            return pid
    # Everyone who ran the clan hall is dead: the eldest man of the first one's house takes it over,
    # or else the eldest man in the village.
    first = w.person(ctrl[0]) if ctrl and w.is_person(ctrl[0]) else None
    men = [p for p in w.people() if p["gender"] == "M" and p["age"] >= 30 and p["origin"] != "outsider"]
    house = [p for p in men if first and p["household"] == first["household"]]
    pick = max(house or men, key=lambda p: (p["age"], p["id"]), default=None)
    if pick is None:
        return None
    w.con.execute("UPDATE accounts SET controllers = ? WHERE id = 'h_yicang'", (json.dumps([pick["id"]]),))
    w.event("headman", f"管祠堂义仓的人都不在了，{pick['name']}接过了祠堂的事。", causes=[w.turn_event()],
            actors=[pick["id"]], place="citang", important=True)
    return pick["id"]


def arrive(w: World, rng, *, rich: bool = False, causes=None) -> None:
    """A band reaches the pass and asks to settle."""
    if pending(w):
        return  # one band at a time waits at the pass
    from .life import SURNAMES, unique_name
    from .trend import stage
    s = stage(w)
    level = s["refugees"] if s else 1.0
    families = 1 if rich else rng.choice(T["families_light"] if level < 3 else T["families_heavy"])
    people = families * rng.randint(*T["people_per_family"])
    hunger = 1 if rich else min(3, 1 + int(level >= 3) + int(rng.random() < 0.35)
                                + int(cal.season(w.turn) in ("winter", "spring") and rng.random() < 0.4))
    leader = unique_name(w, rng, rng.choice(SURNAMES), "M")
    kind = "带着家财进山避乱的大户" if rich else "逃荒的流民"
    ev = w.event("refugees_arrive",
                 f"山口来了一伙{kind}，领头的叫{leader}，{families}户{people}口，{HUNGER_TEXT[hunger]}，求在村里落户。",
                 causes=causes or [w.turn_event()], place="shankou", important=True,
                 data={"families": families, "people": people, "hunger": hunger, "rich": rich})
    w.set_ws("refugees", {"turn": w.turn, "families": families, "people": people, "hunger": hunger,
                          "rich": rich, "leader": leader, "kind": kind, "event": ev, "answer": None})


def fork_text(w: World) -> str:
    r = pending(w)
    yc = w.account("h_yicang")
    return (f"山口来了一伙{r['kind']}（领头的{r['leader']}，{r['families']}户{r['people']}口，{HUNGER_TEXT[r['hunger']]}），"
            f"求在村里落户。收还是不收，由你替村里拿主意。义仓现有存粮{cal.cn_dou(yc['food'])}、钱{cal.cn_num(yc['money'])}文，"
            f"村里能动手的青壮约{able_men(w)}人；能开的荒地还有{_land_left(w)}亩")


def _land_left(w: World):
    from . import land
    return land.land_left(w)


def able_men(w: World) -> int:
    named = sum(1 for p in w.people() if p["gender"] == "M" and 16 <= p["age"] <= 55 and not p["sick"]
                and p["away_until"] <= w.turn)
    return named + int(w.account("g_village")["size"] * T["village_able_share"])


def answer(w: World, pid: str, accept: bool, d=None, causes=None) -> int:
    r = pending(w)
    r["answer"] = {"accept": bool(accept), "by": pid}
    w.set_ws("refugees", r)
    text = (f"{w.name(pid)}替村里拿了主意：收下山口那伙人，让他们落户。" if accept
            else f"{w.name(pid)}替村里拿了主意：不收山口那伙人，请他们另找去处。")
    return w.event("refugees_answer", text, causes=(causes or []) + [r["event"]], decision=d, actors=[pid],
                   place="citang", important=True, data={"accept": bool(accept)})


def resolve(w: World) -> None:
    """Once answered, or after waiting long enough, the band makes its own choice."""
    r = pending(w)
    if not r:
        return
    if r["answer"] is None and w.turn - r["turn"] < WAIT_TURNS:
        return
    w.set_ws("refugees", None)
    rng = w.rng("refugees", r["turn"])
    causes = [r["event"]]
    ans = w.con.execute("SELECT id FROM events WHERE kind = 'refugees_answer' AND turn >= ? ORDER BY id DESC LIMIT 1",
                        (r["turn"],)).fetchone()
    if ans:
        causes.append(ans[0])
    if r["answer"] and r["answer"]["accept"]:
        _settle(w, r, rng, causes)
        return
    why = "村里不收" if r["answer"] else "等了两旬没人出来答话"
    if r["rich"]:
        w.event("refugees_leave", f"{why}，{r['leader']}一家带着家财另寻去处，出山去了。", causes=causes,
                place="shankou", important=True)
        return
    # The band's own choice, by code: hunger against the village's strength.
    band = max(1, round(r["people"] * T["band_able_share"]))
    village = max(1, able_men(w))
    ratio = band / village
    winter = cal.season(w.turn) in ("winter", "spring")
    raid_chance = T["raid_chance_by_hunger"][str(r["hunger"])] * min(1.6, 0.6 + 8 * ratio) * (1.3 if winter else 1.0)
    if rng.random() < raid_chance:
        _raid(w, r, rng, causes, why, band, village)
    else:
        w.event("refugees_leave", f"{why}，{r['leader']}领着{r['people']}口人往山外别处去了。", causes=causes,
                place="shankou", important=True, data={"hunger": r["hunger"], "band": band, "village_men": village})


def _settle(w: World, r: dict, rng, causes) -> None:
    from .life import outsider_family
    heads = []
    for i in range(r["families"]):
        heads.append(outsider_family(w, rng, rich=r["rich"], name=r["leader"] if i == 0 else None))
    names = "、".join(w.name(h) for h in heads)
    w.event("settle", f"{r['leader']}这伙人在村里落了户：{names}各成一家，住在村东。", causes=causes, actors=heads,
            place="cundong", important=True)


def _raid(w: World, r: dict, rng, causes, why, band, village) -> None:
    """Night raid on the biggest grain stores. Success depends on numbers; the village may drive them off."""
    success = rng.random() < min(T["raid_success_cap"], T["raid_success_base"] + T["raid_success_per_ratio"] * band / village)
    stores = sorted((a for a in w.con.execute(
        "SELECT * FROM accounts WHERE closed = 0 AND food > 5 AND kind IN ('household','group') "
        "AND id NOT IN ('g_village','g_outside')").fetchall()), key=lambda a: -a["food"])[:2]
    if not success or not stores:
        dead = rng.randint(0, 2)
        w.event("refugees_raid", f"{why}，{r['leader']}那伙人饿急了，夜里摸进村抢粮，被村里青壮打了出去"
                + (f"，流民死了{dead}个" if dead else "") + "。", causes=causes, place="cundong", important=True,
                data={"success": False, "band": band, "village_men": village})
        return
    want = r["people"] * 2.0
    taken = []
    for a in stores:
        qty = round(min(a["food"] * 0.3, want), 1)
        if qty <= 0:
            continue
        w.transfer(a["id"], "g_outside", food=qty)
        want -= qty
        taken.append(f"{a['name']}{cal.cn_dou(qty)}")
    hurt = None
    defenders = [p for p in w.people() if p["gender"] == "M" and 16 <= p["age"] <= 55 and not p["sick"]
                 and p["away_until"] <= w.turn]
    if defenders and rng.random() < 0.4:
        hurt = rng.choice(defenders)
        w.con.execute("UPDATE people SET sick = 1 WHERE id = ?", (hurt["id"],))
    text = (f"{why}，{r['leader']}那伙人饿急了，夜里摸进村抢粮，抢走" + "、".join(taken) + "，翻山跑了"
            + (f"；{hurt['name']}出来拦，挨了一闷棍，躺下了" if hurt else "") + "。")
    w.event("refugees_raid", text, causes=causes, actors=[hurt["id"]] if hurt else [], place="cundong",
            important=True, data={"success": True, "band": band, "village_men": village})

"""吃大户: in a famine, hungry people and the households still sitting on grain.

When several households are going hungry, rice is dear and a household still has a full store, the village
talks about it (a fact many people learn). A hungry person who knows can try to steal from that store at
night, or gather the hungry to force it open; both are hostile acts and pass the 降智 test. The household
that is talked about can open its store, or hire 乡勇 (young men of the village, paid by the xun) to guard
it. Guards and the household's own able men make a theft likelier to be caught and a crowd likelier to be
driven off. Numbers live in the world's tunables.json, under "unrest".
"""
from __future__ import annotations

import json

from . import cal
from .state import World


def tun(w: World) -> dict:
    t = {"hungry_households": 3, "famine_price": 1.5, "hoard_turns": 30, "hoard_min": 40,
         "steal_max": 2.0, "steal_success": 0.65, "catch_per_guard": 0.12, "catch_per_man": 0.05,
         "rally_take": 0.3, "defender_weight": 1.5, "guard_weight": 2.5, "hurt_chance": 0.3,
         "guard_money": 40, "guard_food": 0.3, "guard_season": 9, "max_guards": 6,
         "talk_every": 6, "spirited": ["胆大", "强硬", "泼辣", "倔强", "心野", "记仇"]}
    t.update(w.cfg.get("tunables", {}).get("unrest", {}))
    return t


def hungry_households(w: World) -> list[str]:
    rows = w.con.execute("SELECT DISTINCT household FROM people WHERE alive = 1 AND hunger > 0").fetchall()
    return [r[0] for r in rows]


def famine(w: World) -> bool:
    t = tun(w)
    if t.get("hunger_famine"):
        # A famine is households going without food for turns on end, whatever rice costs: cheap rice is no
        # use to a family with no money.
        return (w.ws("hunger_streak", 0) or 0) >= t.get("hunger_turns", 3) \
            and len(hungry_households(w)) >= t["hungry_households"]
    return w.price() >= w.cfg["base_price"] * t["famine_price"] and len(hungry_households(w)) >= t["hungry_households"]


def hoarders(w: World) -> list:
    t = tun(w)
    out = []
    from . import shop
    for acc in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 AND id != 'h_yicang'"
                             " ORDER BY food DESC, id").fetchall():
        if acc["seller"] and shop.enabled(w) and shop.helped_lately(w, acc["id"]):
            continue  # a shop that has been feeding the hungry is not the one the village turns on
        need = w.household_need(acc["id"])
        if acc["food"] >= max(t["hoard_min"], need * t["hoard_turns"]) and w.members(acc["id"]):
            out.append(acc)
    return out


def guards(w: World, aid: str) -> int:
    g = (w.ws("guards", {}) or {}).get(aid)
    return g["count"] if g and g["until"] >= w.turn else 0


def able_men(w: World, aid: str) -> int:
    own = sum(1 for m in w.members(aid) if m["gender"] == "M" and 16 <= m["age"] <= 55 and not m["sick"]
              and m["away_until"] <= w.turn)
    hands = w.con.execute("SELECT COUNT(*) FROM jobs WHERE employer = ? AND ended IS NULL", (aid,)).fetchone()[0]
    return own + hands


def hoard_fact(w: World, aid: str) -> str | None:
    year = cal.year_of(w.turn)
    talk = (w.ws("hoard_talk", {}) or {}).get(aid)
    return talk["fact"] if talk and talk["year"] == year else None


def tick(w: World) -> None:
    """Pay the guards; in a famine, let the village talk about whoever still has a full store."""
    t = tun(w)
    g = w.ws("guards", {}) or {}
    for aid in sorted(g):
        if g[aid]["until"] < w.turn or not w.members(aid):
            g.pop(aid)
            continue
        acc = w.account(aid)
        money, food = g[aid]["count"] * t["guard_money"], round(g[aid]["count"] * t["guard_food"], 2)
        if acc["money"] < money or acc["food"] < food:
            g.pop(aid)
            w.event("guards_leave", f"{acc['name']}付不起乡勇的工钱，乡勇散了。", causes=[w.turn_event()],
                    actors=[m["id"] for m in w.members(aid)][:2])
            continue
        w.transfer(aid, "g_village", money=money, food=food)
    w.set_ws("guards", g)
    if t.get("hunger_famine"):
        many = len(hungry_households(w)) >= t["hungry_households"]
        w.set_ws("hunger_streak", (w.ws("hunger_streak", 0) or 0) + 1 if many else 0)
    if not famine(w) or w.turn % t["talk_every"]:
        return
    talk = w.ws("hoard_talk", {}) or {}
    hungry = set(hungry_households(w))
    _crowd_leader(w)
    for acc in hoarders(w)[:2]:
        if hoard_fact(w, acc["id"]):
            continue
        head = acc_head(w, acc["id"])
        ev = w.event("hoard_talk", f"荒年里挨饿的人家多了，村里都在议论{acc['name']}仓里还堆着粮。",
                     causes=[w.turn_event()], actors=[head], important=True,
                     data={"household": acc["id"], "food": round(acc["food"], 1)})
        fid = w.new_fact("rumor", f"{acc['name']}仓里还堆着不少粮", subject=head, spread=0.8, source_event=ev)
        for p in w.people():
            if p["household"] in hungry and not w.is_child(p):
                w.learn(p["id"], fid, None, ev)
        w.learn(head, fid, None, ev)
        talk[acc["id"]] = {"year": cal.year_of(w.turn), "fact": fid, "turn": w.turn}
    w.set_ws("hoard_talk", talk)


def _crowd_leader(w: World) -> None:
    """When a group of the other villagers has gone hungry for long and a full store is talked about, one of
    them may step forward: promoted to a named person, hungry and knowing of the store, who then has to choose."""
    from . import villagers
    t = tun(w)
    starving = [g for g in villagers.hungry_poor(w) if (w.ws("group_hunger", {}) or {}).get(g["id"], 0) >= 3]
    talk = w.ws("hoard_talk", {}) or {}
    year = cal.year_of(w.turn)
    if not starving or not any(v["year"] == year for v in talk.values()) or w.ws("leader_year") == year:
        return
    rng = w.rng("crowd_leader", w.turn)
    if rng.random() >= t.get("leader_chance", 0.3):
        return
    from . import mood
    g = (min(starving, key=lambda x: (mood.of(w, x["id"]), -x["size"], x["id"])) if mood.enabled(w)
         else max(starving, key=lambda x: (x["size"], x["id"])))
    pid = villagers.promote(w, g["id"], rng, gender="M", age=(20, 45), job="打短工",
                            why="饿得没了活路，在人前说要去讨个说法", traits_extra=(rng.choice(t["spirited"]),))
    w.con.execute("UPDATE people SET hunger = 3 WHERE id = ?", (pid,))
    for v in talk.values():
        if v["year"] == year:
            w.learn(pid, v["fact"], None, None)
    w.set_ws("leader_year", year)


def acc_head(w: World, aid: str) -> str:
    adults = sorted((m for m in w.members(aid) if not w.is_child(m)), key=lambda m: (-m["age"], m["id"]))
    return adults[0]["id"] if adults else w.members(aid)[0]["id"]


def target_for(w: World, p) -> tuple | None:
    """The talked-about store this hungry person knows of, as (account, fact id), or None."""
    for aid, talk in sorted((w.ws("hoard_talk", {}) or {}).items()):
        if aid == p["household"] or talk["year"] != cal.year_of(w.turn) or not w.members(aid):
            continue
        if w.knows(p["id"], talk["fact"]):
            return w.account(aid), talk["fact"]
    return None


def fork_hungry(w: World, p) -> str | None:
    if not p["hunger"] or w.is_child(p) or p["sick"] or not famine(w):
        return None
    t = tun(w)
    from . import mood
    spirited = set(json.loads(p["traits"])) & set(t["spirited"])
    if not spirited and p["hunger"] < 3 and not (mood.enabled(w) and mood.grim(w, p["household"])):
        return None
    found = target_for(w, p)
    if not found:
        return None
    acc, _ = found
    return (f"饿急了，{acc['name']}仓里还堆着粮：村里挨饿的有{len(hungry_households(w))}户，"
            f"{acc['name']}家能动手的男人和长工{able_men(w, acc['id'])}个，雇着乡勇{guards(w, acc['id'])}个")


def fork_hoarder(w: World, p) -> str | None:
    if not famine(w) or w.turn % tun(w)["talk_every"]:
        return None
    if not hoard_fact(w, p["household"]) or acc_head(w, p["household"]) != p["id"]:
        return None
    return (f"村里饿的人多，有人在议论你家的粮：挨饿的有{len(hungry_households(w))}户，"
            f"你家能动手的男人和长工{able_men(w, p['household'])}个，雇着乡勇{guards(w, p['household'])}个")

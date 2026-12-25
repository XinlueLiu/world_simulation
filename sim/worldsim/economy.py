"""Where money goes round: hired hands, rich households' spending, the clan granary's rules, and the
outside world as a backdrop. The outside is not simulated: things go out through the pass and come
back by simple rules."""

from __future__ import annotations

import json

from . import cal
from .db import jdump
from .state import World, floor1

WAGE = 60            # a hired hand's pay per turn, in 文
RICH_BASE = 8000     # a household counts as well off above this plus RICH_PER_HEAD per member
RICH_PER_HEAD = 3000

VENTURES = {
    # kind: (label, cost, turns away or until the answer comes, needs the pass open)
    "捐官": ("托人到县里捐个虚衔", 5000, 6, True),
    "赶考": ("出山赶考", 1500, 9, True),
    "请道士": ("托行商请山外的道士来做法求丹", 800, 6, True),
    "外出做工": ("出山做工", 0, 36, True),
}


def rich(w: World, acc) -> bool:
    members = w.members(acc["id"])
    return bool(members) and acc["money"] > RICH_BASE + RICH_PER_HEAD * len(members)


def present(w: World, p) -> bool:
    return p["away_until"] <= w.turn


# ---- hired hands ---------------------------------------------------------------------------

def wages(w: World) -> None:
    """Employers pay their hired hands each turn; a job ends when the employer cannot pay or the hand is gone."""
    te = w.turn_event()
    for j in w.con.execute("SELECT * FROM jobs WHERE ended IS NULL ORDER BY id").fetchall():
        worker = w.person(j["worker"])
        emp = w.account(j["employer"])
        gone = not worker["alive"] or not present(w, worker) or emp["closed"]
        if gone or emp["money"] < j["wage"]:
            w.con.execute("UPDATE jobs SET ended = ? WHERE id = ?", (w.turn, j["id"]))
            why = "人不在了" if gone else "东家拿不出工钱了"
            w.event("job_end", f"{worker['name']}不再给{emp['name']}做长工（{why}）。", causes=[te],
                    actors=[worker["id"]], data={"job": j["id"]})
            continue
        if not worker["sick"]:
            w.transfer(j["employer"], worker["household"], money=j["wage"])


def hire(w: World) -> None:
    """At the start of the year, well-off households take on hired hands from the poorest households."""
    te = w.turn_event()
    employed = {r["worker"] for r in w.con.execute("SELECT worker FROM jobs WHERE ended IS NULL")}
    for acc in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 ORDER BY money DESC,"
                             " id").fetchall():
        if not rich(w, acc):
            continue
        have = w.con.execute("SELECT COUNT(*) FROM jobs WHERE employer = ? AND ended IS NULL",
                             (acc["id"],)).fetchone()[0]
        want = min(3, 1 + acc["money"] // 30000)
        while have < want:
            pool = []
            for p in w.people():
                if p["id"] in employed or p["household"] == acc["id"] or w.is_child(p) or p["sick"]:
                    continue
                if not (15 <= p["age"] <= 55) or not present(w, p):
                    continue
                h = w.account(p["household"])
                if h["money"] >= 1500 or rich(w, h):
                    continue
                # The poorest first, then those the household gets on with.
                pool.append((h["money"] + 200 * h["food"] - 3 * w.trust(acc_head(w, acc["id"]), p["id"]), p["id"]))
            if not pool:
                return
            pool.sort()
            pid = pool[0][1]
            w.con.execute("INSERT INTO jobs (employer, worker, wage, start) VALUES (?,?,?,?)",
                          (acc["id"], pid, WAGE, w.turn))
            employed.add(pid)
            have += 1
            first = not w.con.execute("SELECT 1 FROM events WHERE kind = 'hire'").fetchone()
            w.event("hire", f"{acc['name']}雇{w.name(pid)}做长工，每旬工钱{cal.cn_num(WAGE)}文。", causes=[te],
                    actors=[pid], place=w.person(pid)["home"], important=first,
                    data={"employer": acc["id"]})


def acc_head(w: World, aid: str) -> str:
    members = w.members(aid)
    adults = [m for m in members if not w.is_child(m)] or members
    return sorted(adults, key=lambda m: (-m["age"], m["id"]))[0]["id"] if adults else ""


# ---- rich households' spending ------------------------------------------------------------

def rich_spending(w: World) -> None:
    t = cal.tiy(w.turn)
    if t == 2:
        hire(w)
    elif t == 4:
        school(w)
    elif t == 33:
        build(w)


def rich_tun(w: World) -> dict:
    t = {"threshold": 20000, "share_per_year": 0.2, "helper_share": 0.3, "helper_cap": 3000, "outside_share": 0.3}
    t.update(w.cfg.get("tunables", {}).get("rich", {}))
    return t


def build(w: World) -> None:
    """A rich household mends or enlarges its compound; the work pays craftsmen and poor neighbours."""
    te = w.turn_event()
    for acc in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 AND money > 10000"
                             " ORDER BY id").fetchall():
        t = rich_tun(w)
        if acc["id"] == "h_yicang":
            spend = (acc["money"] - 10000) * 3 // 10  # the clan puts its money into canals, roads and the school
        elif acc["money"] > t["threshold"]:
            # A big house spends in step with its fortune: the richer, the more it builds, keeps and buys.
            spend = int((acc["money"] - t["threshold"]) * t["share_per_year"])
        else:
            continue
        if spend < 500:
            continue
        helpers = [h for h in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0"
                                            " AND money < 1500 AND id != ? ORDER BY money, id", (acc["id"],))
                   if any(not w.is_child(m) and not m["sick"] for m in w.members(h["id"]))][:8 if acc["id"] == "h_yicang" else 4]
        share = int(spend * t["helper_share"]) // max(1, len(helpers)) if helpers else 0
        share = min(share, t["helper_cap"])
        outside = int(spend * t["outside_share"]) if acc["id"] != "h_yicang" else 0
        for h in helpers:
            w.transfer(acc["id"], h["id"], money=share)
        if outside:
            w.transfer(acc["id"], "g_outside", money=outside)  # silk, tea and furniture from beyond the pass
        w.transfer(acc["id"], "g_village", money=spend - share * len(helpers) - outside)
        names = "、".join(h["name"] for h in helpers)
        what = "出钱修渠修路" if acc["id"] == "h_yicang" else "修院子"
        w.event("build", f"{acc['name']}{what}，花了{cal.cn_num(spend)}文" +
                (f"，{names}去帮工，各得{cal.cn_num(share)}文。" if helpers else "。"),
                causes=[te], actors=[m["id"] for m in w.members(acc["id"])], important=spend >= 3000,
                data={"spend": spend, "helpers": [h["id"] for h in helpers]})


def school(w: World) -> None:
    """Households that can afford it send their children (six to thirteen) to the village school."""
    te = w.turn_event()
    teacher = next((p for p in w.people() if "教书" in p["job"]), None)
    for p in w.people():
        if not (6 <= p["age"] <= 13):
            continue
        acc = w.account(p["household"])
        fee = 600
        if acc["money"] < fee + 2000:
            continue
        w.transfer(acc["id"], teacher["household"] if teacher else "g_village", money=fee)
        w.event("school", f"{acc['name']}送{p['name']}进私塾读书，交束脩{cal.cn_num(fee)}文。", causes=[te],
                actors=[p["id"]], data={"fee": fee})


def wedding_feast(w: World, aid: str) -> int:
    """Well-off families spend more on weddings and funerals; the money goes to the other villagers."""
    acc = w.account(aid)
    extra = min(3000, max(0, acc["money"] - RICH_BASE) // 30)
    if extra > 0:
        w.transfer(aid, "g_village", money=extra)
    return extra


# ---- the clan granary's rules --------------------------------------------------------------

def granary_relief(w: World) -> None:
    """By clan rule the granary opens when grain is dear or several named households have gone hungry,
    and after the autumn harvest it restocks with its money while grain is cheap."""
    te = w.turn_event()
    yc = w.account("h_yicang")
    price = w.price()
    if cal.tiy(w.turn) == 27 and yc["money"] > 2000 and price <= w.cfg["base_price"]:
        from .systems import buy, offered_stock
        got = buy(w, "h_yicang", floor1((yc["money"] - 2000) / 2 / price), price, offered_stock(w, w.turn))
        if got:
            w.event("granary_buy", f"秋后米贱，祠堂用义仓的钱买进{cal.cn_dou(got)}米存着。", causes=[te, w.price_event()],
                    place="citang", data={"qty": got})
    hungry = []
    for acc in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 AND seller = 0"
                             " ORDER BY id").fetchall():
        members = [m for m in w.members(acc["id"]) if present(w, m)]
        if members and any(m["hunger"] for m in members) and acc["food"] < w.household_need(acc["id"]):
            hungry.append(acc)
    if yc["food"] < 5 or not (price >= w.cfg["base_price"] * 1.5 or len(hungry) >= 3):
        return
    budget = floor1(yc["food"] * 0.2)
    given = []
    def old_only(a):  # in a famine the families with children and workers are fed before the old alone
        return w.cfg.get("architecture", 1) >= 2 and all(m["age"] >= 60 for m in w.members(a["id"]))
    for acc in sorted(hungry, key=lambda a: (old_only(a), a["food"], a["id"])):
        qty = floor1(min(w.household_need(acc["id"]) * 2, budget))
        if qty < 0.5:
            break
        w.transfer("h_yicang", acc["id"], food=qty)
        budget = round(budget - qty, 1)
        given.append((acc, qty))
    if not given:
        return
    head = next((p for p in w.people() if p["id"] == "sun_dehou"), None) or \
        next((p for p in w.people() if "族长" in p["job"]), None)
    who = f"{head['name']}按族规" if head else "祠堂按族规"
    text = "、".join(f"{a['name']}{cal.cn_dou(q)}" for a, q in given)
    first_this_year = not w.con.execute("SELECT 1 FROM events WHERE kind = 'granary_open' AND turn > ?",
                                        (w.turn - 12,)).fetchone()
    w.event("granary_open", f"{who}开义仓接济断粮的人家：{text}。", causes=[te, w.price_event()],
            actors=([head["id"]] if head else []) + [m["id"] for a, _ in given for m in w.members(a["id"])][:6],
            place="citang", important=first_this_year, data={"given": {a["id"]: q for a, q in given}})


# ---- the outside world ---------------------------------------------------------------------

def outside(w: World) -> None:
    peddler(w)
    remittances(w)
    resolve_ventures(w)


def peddler(w: World) -> None:
    """Each autumn, if the pass is open, a trader comes in and buys mountain goods from hunters and herb gatherers."""
    t = cal.tiy(w.turn)
    if t not in (26, 27, 28) or not w.weather()["pass_open"]:
        return
    if w.con.execute("SELECT 1 FROM events WHERE kind = 'peddler' AND turn > ?", (w.turn - 10,)).fetchone():
        return
    rng = w.rng("peddler", w.turn)
    if t < 28 and rng.random() < 0.5:
        return  # comes some turn in the window
    te = w.turn_event()
    year = cal.year_of(w.turn)
    if w.ws("trader_cut_year") == year:
        return  # traders did not dare come in this year
    from .trend import stage
    s = stage(w)
    mult = (s["trader"] if s else 1.0) * (1.5 if w.ws("goods_boom_year") == year else 1.0)
    sellers = [p for p in w.people() if any(k in p["job"] for k in ("猎", "药", "砍柴", "货郎")) and not p["sick"]]
    if w.ws("beast_year") == year:
        sellers = [p for p in sellers if "猎" not in p["job"]]  # nobody hunts with a beast in the deep hills
    paid = []
    for p in sellers:
        amount = int(rng.randint(200, 700) * mult)
        w.transfer("g_outside", p["household"], money=amount)
        paid.append((p, amount))
    text = "；".join(f"{p['name']}卖得{cal.cn_num(a)}文" for p, a in paid) or "没收到什么"
    from .life import OUTSIDE_NEWS
    news, truth = rng.choice(OUTSIDE_NEWS)
    ev = w.event("peddler", f"山外的行商进山收山货：{text}。", causes=[te, w.weather()["event"]],
                 actors=[p["id"] for p, _ in paid], place="cunkou", data={"paid": {p["id"]: a for p, a in paid}})
    fid = w.new_fact("rumor", news, truth=truth, spread=0.4, source_event=ev)
    for p, _ in paid[:2]:
        w.learn(p["id"], fid, None, ev)


def remittances(w: World) -> None:
    """People working outside send money home each 腊月, and come back when their term is up (or don't)."""
    te = w.turn_event()
    for p in w.con.execute("SELECT * FROM people WHERE alive = 1 AND away_until > ? ORDER BY id",
                           (w.turn - 1,)).fetchall():
        v = w.con.execute("SELECT * FROM ventures WHERE person = ? AND kind = '外出做工' AND status = 'away'",
                          (p["id"],)).fetchone()
        if not v:
            continue
        rng = w.rng("migrant", w.turn, p["id"])
        if cal.tiy(w.turn) == 35:
            amount = rng.randint(300, 1200)
            w.transfer("g_outside", p["household"], money=amount)
            w.event("remit", f"在山外做工的{p['name']}托行商捎回{cal.cn_num(amount)}文。", causes=[te, v["origin_event"]],
                    actors=[p["id"]], data={"amount": amount})
        if w.turn >= v["due"] and not _term_first(w):
            _term_up(w, p, v, rng, te)


def _term_first(w: World) -> bool:
    return bool(w.cfg.get("tunables", {}).get("routine", {}).get("term_first"))


def term_ends(w: World) -> None:
    """With routine.term_first: whoever's term outside is up decides at the start of the turn whether to come back,
    stay another year or is lost, before anyone in the village makes a choice, so nobody is both away and home."""
    if not _term_first(w):
        return
    te = w.turn_event()
    for p in w.con.execute("SELECT * FROM people WHERE alive = 1 AND away_until > ? ORDER BY id",
                           (w.turn - 1,)).fetchall():
        v = w.con.execute("SELECT * FROM ventures WHERE person = ? AND kind = '外出做工' AND status = 'away'",
                          (p["id"],)).fetchone()
        if v and w.turn >= v["due"]:
            _term_up(w, p, v, w.rng("migrant_term", w.turn, p["id"]), te)


def _term_up(w: World, p, v, rng, te) -> None:
    """Back home, another year outside, or lost on the road."""
    r = rng.random()
    if r < 0.1:
        from .life import die
        w.con.execute("UPDATE ventures SET status = 'lost' WHERE id = ?", (v["id"],))
        w.con.execute("UPDATE people SET away_until = 0 WHERE id = ?", (p["id"],))
        die(w, p["id"], "客死他乡", [te, v["origin_event"]])
    elif r < 0.25:
        w.con.execute("UPDATE ventures SET due = due + 36 WHERE id = ?", (v["id"],))
        w.con.execute("UPDATE people SET away_until = away_until + 36 WHERE id = ?", (p["id"],))
        w.event("remit", f"{p['name']}捎信回来，说在山外再做一年。", causes=[te, v["origin_event"]],
                actors=[p["id"]])
    else:
        w.con.execute("UPDATE ventures SET status = 'back' WHERE id = ?", (v["id"],))
        w.con.execute("UPDATE people SET away_until = 0, location = home WHERE id = ?", (p["id"],))
        w.event("return", f"{p['name']}从山外做工回来了。", causes=[te, v["origin_event"]],
                actors=[p["id"]], place=p["home"], important=True)


def resolve_ventures(w: World) -> None:
    te = w.turn_event()
    for v in w.con.execute("SELECT * FROM ventures WHERE status = 'waiting' AND due <= ? ORDER BY id",
                           (w.turn,)).fetchall():
        p = w.person(v["person"])
        rng = w.rng("venture", v["id"])
        causes = [te, v["origin_event"]]
        if not p["alive"]:
            w.con.execute("UPDATE ventures SET status = 'void' WHERE id = ?", (v["id"],))
            continue
        if v["kind"] == "捐官":
            ok = rng.random() < 0.7
            text = (f"{p['name']}托人捐的虚衔下来了，是个九品的空名头，村里人见了都客气几分。" if ok else
                    f"{p['name']}托人捐官的五千文打了水漂，中间人卷了钱不见了。")
            if ok:
                _add_trait(w, p["id"], "有虚衔")
            ev = w.event("venture", text, causes=causes, actors=[p["id"]], important=True, data={"ok": ok})
            w.new_fact("deed", text.rstrip("。"), subject=p["id"], spread=0.6, source_event=ev)
        elif v["kind"] == "赶考":
            ok = rng.random() < (0.12 if "识字" in json.loads(p["traits"]) else 0.02) * \
                (1.5 if w.ws("exam_year") == cal.year_of(v["start"]) else 1.0)
            text = f"{p['name']}赶考回来，{'中了秀才！' if ok else '没有考中。'}"
            if ok:
                _add_trait(w, p["id"], "秀才")
            w.con.execute("UPDATE people SET away_until = 0, location = home WHERE id = ?", (p["id"],))
            ev = w.event("venture", text, causes=causes, actors=[p["id"]], place=p["home"], important=True,
                         data={"ok": ok})
            w.new_fact("deed", text.rstrip("。！"), subject=p["id"], spread=0.6, source_event=ev)
        elif v["kind"] == "出山买粮":
            _back_from_town(w, v, p, rng, causes)
            continue
        elif v["kind"] == "请道士":
            real = rng.random() < 0.25
            members = w.members(p["household"])
            if real:
                for m in members:
                    if m["sick"]:
                        w.con.execute("UPDATE people SET sick = 0 WHERE id = ?", (m["id"],))
                text = f"{p['name']}请来的道士真有几分本事，做了三天法，家里病人都好了。"
            else:
                text = f"{p['name']}请来的道士是个骗子，吃喝了几天，留下几颗泥丸子走了。"
            ev = w.event("venture", text, causes=causes, actors=[p["id"]], place=p["home"], important=True,
                         data={"real": real})
            w.new_fact("rumor", text.rstrip("。"), subject=p["id"], spread=0.6, truth=1, source_event=ev)
        w.con.execute("UPDATE ventures SET status = 'done' WHERE id = ?", (v["id"],))


def _back_from_town(w: World, v, p, rng, causes) -> None:
    """Someone who went out to buy rice comes back with it, or, in bad times, robbed on the road."""
    from .actions import outside_buy_tun
    from .trend import stage
    t = outside_buy_tun(w)
    qty = json.loads(w.con.execute("SELECT data FROM events WHERE id = ?", (v["origin_event"],)).fetchone()[0])["qty"]
    s = stage(w)
    rob = t["rob_base"] + (s["bandits"] if s else 0) * t["rob_per_bandits"]
    w.con.execute("UPDATE people SET away_until = 0, location = home WHERE id = ?", (p["id"],))
    if rng.random() < rob:
        hurt = rng.random() < t["hurt_chance"]
        if hurt:
            w.con.execute("UPDATE people SET sick = 1 WHERE id = ?", (p["id"],))
        text = (f"{p['name']}出山买的{qty:g}斗米在半路上被人抢了，{cal.cn_num(v['cost'])}文打了水漂"
                + ("，人也挨了打，病倒在家。" if hurt else "，好歹人回来了。"))
        ev = w.event("venture", text, causes=causes, actors=[p["id"]], place=p["home"], important=True,
                     data={"ok": False, "kind": "出山买粮", "hurt": hurt})
        w.new_fact("deed", text.rstrip("。"), subject=p["id"], spread=0.6, source_event=ev)
    else:
        w.transfer("g_outside", p["household"], food=qty)
        w.event("venture", f"{p['name']}从青石镇背回{qty:g}斗米。", causes=causes, actors=[p["id"]], place=p["home"],
                important=True, data={"ok": True, "kind": "出山买粮", "qty": qty})
    w.con.execute("UPDATE ventures SET status = 'done' WHERE id = ?", (v["id"],))


def _add_trait(w: World, pid: str, trait: str) -> None:
    traits = json.loads(w.person(pid)["traits"])
    if trait not in traits:
        traits.append(trait)
        w.con.execute("UPDATE people SET traits = ? WHERE id = ?", (jdump(traits), pid))

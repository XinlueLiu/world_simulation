"""The outside world's trend (docs/世界大势.md): chosen at the start, it moves through stages and only
changes conditions outside the mountains (tax, traders, refugees, bandits, immortal doings). Once a
year the world's will picks that year's outside events from the stage's pool; without an AI that
answers, the pick is made by code at random, weighted. Events land in the village by fixed rules."""

from __future__ import annotations

import json
from pathlib import Path

from . import cal
from .state import World, floor1

NAMES = {
    "survey": "官府派人进山丈量田亩、登记户口", "refugee_family": "一家流民翻过山口求落户",
    "road_labor": "县里招民夫修路，管饭给工钱", "amnesty": "新皇大赦，免了今年的田赋",
    "gentry_buyer": "山外豪族的管事进村放贷买田", "remnant_raid": "前朝溃兵的余部在山外流窜，抢了进山的货",
    "road": "官道修到了山口", "exam": "县学开科，招童生应考", "goods_boom": "山外山货大涨价",
    "tax_rise": "朝廷加征新税", "cheap_office": "捐纳开例，虚衔减价", "locusts": "山外起了蝗灾，飞进山来",
    "corvee": "征发徭役，每户出一丁或出钱", "conscription": "官兵进山拉壮丁", "deserters": "溃兵过境抢粮",
    "rich_refugees": "山外的大户带着家财进山避乱", "pass_blocked": "山口被土匪占了", "debasement": "铜钱贬值",
    "plague": "逃难的人带进来瘟疫", "lights": "后山夜里又有异光", "wandering_daoist": "游方道人路过，说山里有灵气",
    "herb_buyer": "有人进山高价收灵药", "root_test": "宗门弟子下山，给孩子摸骨看灵根",
    "beast": "深山里出了怪兽，猎户不敢进山", "sect_fight": "修士在深山斗法，山石滚落", "porters": "修士雇村里人进深山背东西",
}


def load_trends(world_dir) -> dict:
    p = Path(world_dir) / "trends.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def init(w: World, trends: dict) -> None:
    w.set_ws("trends", trends)
    name = w.cfg.get("trend")
    if name and name in trends.get("trends", {}):
        w.set_ws("trend", name)
        w.set_ws("price_mult", 1.0)
        w.set_ws("tax_extra", 0)


def stage(w: World) -> dict | None:
    name = w.ws("trend")
    if not name:
        return None
    stages = w.ws("trends")["trends"][name]["stages"]
    year = cal.year_of(max(w.turn, 1))
    for s in stages:
        if year <= s["years"]:
            return s
        year -= s["years"]
    return stages[-1]


def each_turn(w: World) -> None:
    s = stage(w)
    if not s:
        return
    t = cal.tiy(w.turn)
    if cal.tiy(w.turn) == 1 and cal.year_of(w.turn) > 1:
        prev = w.ws("stage_name")
        if prev != s["name"]:
            w.event("trend", f"山外的大势变了：{s['name']}。", causes=[w.turn_event()], important=True)
    w.set_ws("stage_name", s["name"])
    if t == 34:
        _tax(w, s)
    if s["bandits"] and w.weather()["pass_open"] and w.rng("bandit", w.turn).random() < s["bandits"]:
        _bandits(w)


def _tax(w: World, s: dict) -> None:
    """Land tax each 腊月, per mu; new fields are free for a few years in some times."""
    if w.ws("amnesty_year") == cal.year_of(w.turn):
        return
    rate = s["tax_per_mu"] + (w.ws("tax_extra", 0) or 0)
    total, short, owed = 0, [], {}
    for acc in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 ORDER BY id").fetchall():
        mu = acc["rice_mu"] + acc["wheat_mu"] * 0.5
        if acc["young_mu"] and (w.turn - acc["young_turn"]) // cal.TURNS_PER_YEAR >= s["reclaim_free_years"]:
            mu += acc["young_mu"]
        due = int(mu * rate)
        if due <= 0:
            continue
        pay = min(due, acc["money"])
        if pay:
            w.transfer(acc["id"], "g_outside", money=pay)
        if pay < due:
            grain = floor1(min(acc["food"], (due - pay) / max(w.price(), 1)))
            if grain > 0:
                w.transfer(acc["id"], "g_outside", food=grain)
            if grain * w.price() + pay < due * 0.9:
                short.append(acc["name"])
                owed[acc["id"]] = int(due - pay - grain * w.price())
        total += due
    text = f"官府收田赋，每亩{cal.cn_num(rate)}文，全村有名有姓的人家共{cal.cn_num(total)}文。"
    if short:
        text += f"{'、'.join(short[:5])}{'等' if len(short) > 5 else ''}家交不齐。"
    ev = w.event("tax", text, causes=[w.turn_event()], data={"rate": rate, "total": total})
    from . import gov
    gov.tax_arrears(w, {k: v for k, v in owed.items() if v > 0 and k != "h_yicang"}, ev)


def _bandits(w: World) -> None:
    acc = w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 ORDER BY money + food * 100"
                        " DESC LIMIT 1").fetchone()
    if not acc:
        return
    money, food = acc["money"] * 3 // 10, floor1(acc["food"] * 0.3)
    w.transfer(acc["id"], "g_outside", money=money, food=food)
    w.event("bandits", f"一伙土匪夜里摸进村，抢了{acc['name']}{cal.cn_num(money)}文钱、{cal.cn_dou(food)}粮。",
            causes=[w.turn_event()], actors=[m["id"] for m in w.members(acc["id"])], important=True)


# ---- the yearly pick ------------------------------------------------------------------------

def pool(w: World) -> list[tuple[str, int]]:
    s = stage(w)
    if not s:
        return []
    out = list(map(tuple, s["events"]))
    level = str(s.get("immortal", 0))
    out += list(map(tuple, w.ws("trends").get("immortal_events", {}).get(level, [])))
    return out


def code_pick(w: World) -> list[str]:
    """Without an AI to choose, pick zero to two events at random, weighted."""
    rng = w.rng("worldwill", w.turn)
    items = pool(w)
    picks = []
    for _ in range(2):
        if not items or rng.random() < 0.35:
            continue
        total = sum(wt for _, wt in items)
        r = rng.random() * total
        for name, wt in items:
            r -= wt
            if r <= 0:
                picks.append(name)
                items = [x for x in items if x[0] != name]
                break
    return picks


def apply(w: World, name: str, reason: str = "") -> None:
    te = w.turn_event()
    rng = w.rng("trend_event", w.turn, name)
    title = NAMES.get(name, name)
    extra = ""
    actors: list[str] = []
    if name in ("refugee_family", "rich_refugees"):
        from . import refugee
        if refugee.pending(w):
            return  # a band is already waiting at the pass
        refugee.arrive(w, rng, rich=name == "rich_refugees", causes=[te])
        return
    elif name == "road_labor":
        paid = _pay_poor(w, 300, 6)
        extra = f"，{paid}户人家去做了民夫，各得三百文"
    elif name == "amnesty":
        w.set_ws("amnesty_year", cal.year_of(w.turn) + 1)
    elif name == "gentry_buyer":
        sold = _land_sale(w, rng)
        extra = ("：" + "、".join(sold) + "卖了田") if sold else "，没人卖田"
    elif name in ("remnant_raid",):
        w.set_ws("trader_cut_year", cal.year_of(w.turn) + 1)
    elif name == "road":
        w.set_ws("road", True)
    elif name == "exam":
        w.set_ws("exam_year", cal.year_of(w.turn) + 1)
    elif name == "goods_boom":
        w.set_ws("goods_boom_year", cal.year_of(w.turn) + 1)
    elif name == "tax_rise":
        w.set_ws("tax_extra", (w.ws("tax_extra", 0) or 0) + 20)
    elif name == "cheap_office":
        w.set_ws("cheap_office", True)
    elif name == "locusts":
        w.set_ws("harvest_mult", 0.6)
    elif name == "corvee":
        extra = _corvee(w)
    elif name in ("conscription", "deserters") and w.cfg.get("architecture", 1) >= 2:
        from . import troops
        if not troops.pending(w):
            troops.coming(w, "官兵" if name == "conscription" else "溃兵", rng, [te])
        return  # the village gets a say: see troops.py
    elif name == "conscription":
        taken = _conscript(w, rng)
        actors = taken
        extra = ("：" + "、".join(w.name(x) for x in taken) + "被带走") if taken else "，没拉到人"
    elif name == "deserters":
        lost = []
        for acc in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 AND food > 10"
                                 " ORDER BY food DESC LIMIT 3").fetchall():
            q = floor1(acc["food"] * 0.25)
            w.transfer(acc["id"], "g_outside", food=q)
            lost.append(f"{acc['name']}{cal.cn_dou(q)}")
        extra = "，抢走" + "、".join(lost) if lost else ""
    elif name == "pass_blocked":
        w.set_ws("pass_blocked_until", w.turn + 18)
    elif name == "debasement":
        w.set_ws("price_mult", round((w.ws("price_mult", 1.0) or 1.0) * 1.3, 2))
    elif name == "plague":
        from .life import start_epidemic
        start_epidemic(w)
    elif name in ("lights", "wandering_daoist"):
        fid = w.new_fact("rumor", title, truth=None, spread=0.6, source_event=te)
        for p in w.people()[:3]:
            w.learn(p["id"], fid, None, te)
    elif name == "herb_buyer":
        paid = []
        for p in w.people():
            if any(k in p["job"] for k in ("药", "猎")) and not p["sick"]:
                amount = rng.randint(1000, 3000)
                w.transfer("g_outside", p["household"], money=amount)
                paid.append(f"{p['name']}{cal.cn_num(amount)}文")
        extra = ("：" + "、".join(paid)) if paid else "，村里没人认得灵药"
    elif name == "root_test":
        taken = _root_test(w, rng)
        if taken:
            actors = [taken]
            extra = f"，{w.name(taken)}被看中，随宗门进山去了，家里得了二千文"
        else:
            extra = "，没有一个孩子被看中"
    elif name == "beast":
        w.set_ws("beast_year", cal.year_of(w.turn) + 1)
    elif name == "sect_fight":
        w.set_ws("harvest_mult", 0.85)
        extra = "，梯田边上冲坏了几块"
    elif name == "porters":
        paid = _pay_poor(w, 500, 3)
        extra = f"，{paid}户人家去背东西，各得五百文"
    w.event("outside", f"山外大事：{title}{extra}。" + (f"（{reason}）" if reason else ""), causes=[te],
            actors=actors, important=True, data={"event": name, "stage": w.ws("stage_name")})


def _pay_poor(w: World, amount: int, n: int) -> int:
    rows = [a for a in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 AND money < 2000"
                                     " ORDER BY money, id").fetchall()
            if any(not w.is_child(m) and not m["sick"] for m in w.members(a["id"]))][:n]
    for a in rows:
        w.transfer("g_outside", a["id"], money=amount)
    return len(rows)


def _land_sale(w: World, rng) -> list[str]:
    """Households deep in debt or short of grain sell a mu to the outside gentry and keep farming it as tenants."""
    sold = []
    for acc in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 AND rice_mu >= 1"
                             " ORDER BY money, id").fetchall():
        if len(sold) >= 2:
            break
        indebted = w.con.execute("SELECT 1 FROM debts WHERE borrower = ? AND status = 'overdue'", (acc["id"],)).fetchone()
        if not indebted and acc["money"] > 300:
            continue
        w.con.execute("UPDATE accounts SET rice_mu = rice_mu - 1, landlord = COALESCE(landlord, 'g_outside'),"
                      " rent_share = max(rent_share, 0.3) WHERE id = ?", (acc["id"],))
        w.transfer("g_outside", acc["id"], money=3000)
        sold.append(acc["name"])
    return sold


def _corvee(w: World) -> str:
    paid, sent = 0, 0
    for acc in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 ORDER BY id").fetchall():
        if acc["money"] >= 500:
            w.transfer(acc["id"], "g_outside", money=500)
            paid += 1
        else:
            men = [m for m in w.members(acc["id"]) if m["gender"] == "M" and 16 <= m["age"] <= 50 and m["away_until"] <= w.turn]
            if men:
                w.con.execute("UPDATE people SET away_until = ? WHERE id = ?", (w.turn + 6, men[0]["id"]))
                sent += 1
    return f"，{paid}户出钱五百文，{sent}户出了人（两个月后回来）"


def _conscript(w: World, rng) -> list[str]:
    men = [m for m in w.people() if m["gender"] == "M" and 16 <= m["age"] <= 35 and m["away_until"] <= w.turn
           and not m["sick"]]
    rng.shuffle(men)
    taken = []
    for m in men[:2]:
        years = rng.choice([1, 2, 3])
        w.con.execute("UPDATE people SET away_until = ?, location = 'shankou' WHERE id = ?",
                      (w.turn + years * cal.TURNS_PER_YEAR, m["id"]))
        w.con.execute("INSERT INTO ventures (person, household, kind, cost, start, due, status, origin_event)"
                      " VALUES (?,?,?,?,?,?,?,?)", (m["id"], m["household"], "外出做工", 0, w.turn,
                                                     w.turn + years * cal.TURNS_PER_YEAR, "away", w.turn_event()))
        taken.append(m["id"])
    return taken


def _root_test(w: World, rng) -> str | None:
    kids = [p for p in w.people() if 6 <= p["age"] <= 14]
    if not kids or rng.random() > 0.5:
        return None
    kid = rng.choice(kids)
    w.transfer("g_outside", kid["household"], money=2000)
    w.con.execute("UPDATE people SET alive = 0, died_turn = ?, death_cause = '随仙门而去' WHERE id = ?",
                  (w.turn, kid["id"]))
    return kid["id"]

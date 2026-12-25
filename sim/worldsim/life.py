"""Life and death: marriage, birth, illness, death, funerals, inheritance, splitting households,
coming of age, the other villagers as a group, and the rare outsider or immortal sighting.
All of it is code; the model never decides who lives or dies."""

from __future__ import annotations

import json

from . import cal
from .db import jdump
from .state import World, floor1

SURNAMES = "李王张刘陈杨赵黄周吴徐孙胡朱高林何郭马罗梁宋郑谢韩唐冯于董萧程曹袁邓许傅沈曾彭吕苏卢蒋蔡贾丁魏薛叶阎余潘杜戴夏钟汪田任姜范方石姚谭廖邹熊金陆郝孔白崔康毛邱秦江史顾侯邵孟龙万段雷钱汤尹黎易常武乔贺赖龚文"
MALE_NAMES = ["大山", "石生", "长根", "守田", "春生", "秋实", "有福", "来顺", "青松", "明远", "怀安", "永年", "宝成",
              "树德", "云生", "满仓", "铁柱", "冬生", "水生", "建业", "振声", "德胜", "广田", "小虎", "二狗", "金锁",
              "栓柱", "山娃", "远志", "承业", "思齐", "立本", "茂林", "世昌", "恒心", "鹤年", "岱宗", "雨亭"]
FEMALE_NAMES = ["春花", "秀兰", "小翠", "月娥", "杏儿", "桂英", "素琴", "巧云", "玉兰", "冬梅", "荷香", "采薇", "金凤",
                "银杏", "小满", "招娣", "凤仙", "灵芝", "彩霞", "芳草", "如意", "雪梅", "翠屏", "水仙", "兰芝", "细妹",
                "小燕", "绣娥", "云英", "宝珠", "春燕", "秋菊", "梨花", "惜春", "若兰", "婉清"]
TRAITS = ["勤快", "老实", "心软", "倔强", "节俭", "直爽", "温和", "好客", "胆大", "怕事", "机灵", "沉默", "爱说笑",
          "重义", "好强", "心细", "精明", "嘴快", "记仇", "好面子", "贪财", "强硬", "泼辣", "吝啬"]
TRAIT_WEIGHTS = [6, 6, 5, 5, 5, 5, 5, 4, 4, 4, 4, 4, 4, 4, 3, 3, 2, 2, 2, 2, 1, 1, 1, 1]

WANTS = [
    ("攒钱盖一间自己的房子", "money", {"type": "money_at_least", "value": 3000}),
    ("娶（嫁）个知冷知热的人", "love", {"type": "married"}),
    ("一家人吃饱过冬", "food", {"type": "food_secure"}),
    ("还清家里的债", "safety", {"type": "debt_free"}),
    ("走出山口，看看外面", "freedom", {"type": "went_out"}),
    ("让村里人高看一眼", "status", {"type": "respected"}),
    ("学一门手艺", "knowledge", {"type": "none"}),
    ("把爹娘照顾到老", "family", {"type": "parents_cared"}),
]
FEARS = [
    ("荒年断粮", "food"), ("被人看不起", "status"), ("家里有人病倒", "family"), ("欠债还不上", "money"),
    ("一辈子困在山里", "freedom"), ("孤零零一个人", "safety"),
]
SECRETS = [
    ("{name}偷偷攒了一小罐铜钱，谁也没告诉", None),
    ("{name}其实很怕走夜路", None),
    ("{name}心里一直想走出山口，不再回来", None),
    ("{name}小时候偷过{other}家的鸡", "self"),
    ("{name}暗暗喜欢{other}", None),
    ("{name}背地里说过族长的坏话", "self"),
]
OUTSIDERS = [
    ("迷路的采药人", "M", ["胆大", "独来独往"], ("采到好药材再出山", "money", {"type": "money_at_least", "value": 1500})),
    ("逃荒进山的妇人", "F", ["坚韧", "心细"], ("找个能落脚的地方", "safety", {"type": "food_secure"})),
    ("游方郎中", "M", ["温和", "精明"], ("攒些盘缠继续云游", "money", {"type": "money_at_least", "value": 1000})),
    ("收山货的货郎", "M", ["精明", "嘴快"], ("收一担好山货出山", "money", {"type": "money_at_least", "value": 2000})),
]
OUTSIDE_NEWS = [
    ("山外今年也闹旱，粮价翻了一番", 1),
    ("山外的县城换了新县令", 1),
    ("山外有人说，往西三百里的仙山上住着神仙", None),
    ("山外在打仗，不少人往山里逃", 0),
]

CHILD_WANT = {"text": "吃饱长大", "category": "food", "goal": {"type": "child"}}
CHILD_FEAR = {"text": "天黑和山里的野兽", "category": "safety"}


def per_turn(p_year: float) -> float:
    p_year = min(max(p_year, 0.0), 0.95)
    return 1 - (1 - p_year) ** (1 / cal.TURNS_PER_YEAR)


def life_cfg(w: World) -> dict:
    return w.cfg["life"]


# ---- people -------------------------------------------------------------------------------

def surname(p) -> str:
    name = p["name"]
    return name[0] if len(name) >= 2 and name[0] in SURNAMES else ""


def unique_name(w: World, rng, family: str, gender: str) -> str:
    pool = MALE_NAMES if gender == "M" else FEMALE_NAMES
    used = {r["name"] for r in w.con.execute("SELECT name FROM people WHERE alive = 1")}
    for _ in range(40):
        name = family + rng.choice(pool)
        if name not in used:
            return name
    n = 2
    while f"{family}{pool[0]}{n}" in used:
        n += 1
    return f"{family}{pool[0]}{n}"


# Tempers that cannot sit in one person (used under architecture 2).
CLASHES = [{"沉默", "爱说笑"}, {"沉默", "嘴快"}, {"怕事", "胆大"}, {"温和", "泼辣"}, {"温和", "强硬"},
           {"节俭", "好客"}, {"吝啬", "好客"}, {"老实", "精明"}, {"心软", "强硬"}, {"直爽", "心细"}]


def clashes(t: str, have) -> bool:
    return any({t, x} in CLASHES for x in have)


def pick_traits(rng, parents=(), avoid_clash: bool = False) -> list[str]:
    out = []
    inherited = [t for p in parents if p is not None for t in json.loads(p["traits"]) if t in TRAITS]
    if inherited and rng.random() < 0.5:
        out.append(rng.choice(sorted(inherited)))
    while len(out) < 2:
        t = rng.choices(TRAITS, weights=TRAIT_WEIGHTS)[0]
        if t not in out and not (avoid_clash and clashes(t, out)):
            out.append(t)
    return out


def new_person(w: World, *, name, gender, age, household, home, work_place, job, income, traits,
               want, fear, secret=None, father=None, mother=None, origin="born", location=None,
               background=None) -> str:
    n = w.con.execute("SELECT COUNT(*) FROM people WHERE id LIKE 'n%'").fetchone()[0]
    pid = f"n{n + 1:03d}"
    w.con.execute(
        "INSERT INTO people (id, name, age, birth_month, job, home, work_place, location, household, income,"
        " faction, public, traits, want, fear, secret, gender, father, mother, born_turn, origin, background)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (pid, name, age, cal.month_of(w.turn), job, home, work_place, location or home, household, income,
         None, 0, jdump(traits), jdump(want), jdump(fear), secret, gender, father, mother,
         w.turn - age * cal.TURNS_PER_YEAR, origin, jdump(background or {})))
    return pid


def grown_background(w: World, pid: str, past: str, ties: str) -> dict:
    """Background for someone generated during the run: what happened to them, from the log, not invented."""
    p = w.person(pid)
    want = json.loads(p["want"])
    return {"past": past, "temper": "、".join(json.loads(p["traits"])),
            "values": want.get("text", ""), "ties": ties}


def childhood(w: World, pid: str) -> str:
    """What the log says happened around a child while growing up."""
    p = w.person(pid)
    parts = [f"{cal.year_name(cal.year_of(max(p['born_turn'], 1)))}生在{w.name(p['household'])}"]
    for k, word in (("father", "父亲"), ("mother", "母亲")):
        if p[k]:
            q = w.person(p[k])
            if not q["alive"] and q["died_turn"] and q["died_turn"] > p["born_turn"]:
                parts.append(f"{cal.year_name(cal.year_of(q['died_turn']))}{word}{q['name']}{q['death_cause']}")
    hungry = w.con.execute("SELECT COUNT(*) FROM events WHERE kind = 'hunger' AND actors LIKE ?",
                           (f'%"{pid}"%',)).fetchone()[0]
    if hungry >= 6:
        parts.append(f"小时候挨饿{cal.cn_num(hungry)}旬")
    return "，".join(parts)


def adult_profile(w: World, rng, pid: str) -> tuple[dict, dict, str]:
    """Want, fear and a secret for someone who has just come of age (or arrived grown)."""
    p = w.person(pid)
    text, cat, goal = rng.choice(WANTS)
    fear_text, fear_cat = rng.choice(FEARS)
    template, harm = rng.choice(SECRETS)
    # The other person in a secret has to make sense: a crush is on someone unmarried of the other sex
    # and near in age, not family; a childhood theft is from an older neighbour's household.
    if "喜欢" in template:
        others = [q for q in w.people() if q["id"] != pid and q["gender"] != p["gender"] and not q["spouse"]
                  and not w.is_child(q) and abs(q["age"] - p["age"]) <= 10 and not _close_kin(p, q)
                  and not p["spouse"]]
    else:
        others = [q for q in w.people() if q["id"] != pid and not w.is_child(q) and q["age"] > p["age"]
                  and q["household"] != p["household"]]
    other = rng.choice(others) if others else None
    if "{other}" in template and other is None:
        template, harm = SECRETS[0]
    secret_text = template.format(name=p["name"], other=other["name"] if other else "")
    fid = w.new_fact("secret", secret_text, subject=pid, harm_to=pid if harm == "self" else None, spread=0.0)
    w.learn(pid, fid, None, None)
    return {"text": text, "category": cat, "goal": goal}, {"text": fear_text, "category": fear_cat}, fid


def relate(w: World, a: str, b: str, kind: str, ab: int, ba: int) -> None:
    for x, y, t in ((a, b, ab), (b, a, ba)):
        row = w.con.execute("SELECT trust FROM relationships WHERE a = ? AND b = ?", (x, y)).fetchone()
        if row:
            w.con.execute("UPDATE relationships SET kind = ?, trust = max(trust, ?) WHERE a = ? AND b = ?",
                          (kind, t, x, y))
        else:
            w.con.execute("INSERT INTO relationships VALUES (?,?,?,?)", (x, y, kind, t))


def kin(w: World, pid: str) -> dict[str, list[str]]:
    """Living close family by kind, worked out from parent and spouse links plus seeded family ties."""
    p = w.person(pid)
    alive = {r["id"]: r for r in w.people()}
    children = [q for q in alive if pid in (alive[q]["father"], alive[q]["mother"])]
    parents = [x for x in (p["father"], p["mother"]) if x in alive]
    siblings = [q for q in alive if q != pid and (
        (p["father"] and alive[q]["father"] == p["father"]) or (p["mother"] and alive[q]["mother"] == p["mother"]))]
    spouse = [p["spouse"]] if p["spouse"] in alive else []
    return {"children": sorted(children, key=lambda q: (-alive[q]["age"], q)), "spouse": spouse,
            "parents": parents, "siblings": sorted(siblings, key=lambda q: (-alive[q]["age"], q))}


# ---- marriage -----------------------------------------------------------------------------

def _eligible(w: World, p) -> bool:
    lo, hi = life_cfg(w)["marriage_age_f" if p["gender"] == "F" else "marriage_age_m"]
    return bool(p["alive"]) and p["spouse"] is None and lo <= p["age"] <= hi and "道" not in p["job"]


def _close_kin(a, b) -> bool:
    return (a["id"] in (b["father"], b["mother"]) or b["id"] in (a["father"], a["mother"])
            or (a["father"] and a["father"] == b["father"]) or (a["mother"] and a["mother"] == b["mother"]))


def marriage_tun(w: World) -> dict:
    """The marriage customs section (architecture 2): daughters marry out, sonless families take in a son-in-law."""
    if w.cfg.get("architecture", 1) < 2:
        return {}
    return w.cfg.get("tunables", {}).get("marriage") or {}


def marry(w: World, groom: str, bride: str, causes, *, decision=None, how="说媒", price=None) -> int:
    g, b = w.person(groom), w.person(bride)
    price = life_cfg(w)["bride_price"] if price is None else price
    gacc, bacc = g["household"], b["household"]
    paid = min(price, w.account(gacc)["money"])
    if paid and gacc != bacc:
        w.transfer(gacc, bacc, money=paid)
    dowry = 0
    mt = marriage_tun(w)
    if mt and gacc != bacc:
        # The bride's family sends a dowry with her, as much as it can spare.
        dowry = int(min(price * mt.get("dowry_share", 0.5), w.account(bacc)["money"] * mt.get("dowry_cap", 0.3)))
        if dowry > 0:
            w.transfer(bacc, gacc, money=dowry)
    alone = len(w.members(bacc)) == 1
    w.con.execute("UPDATE people SET spouse = ? WHERE id = ?", (bride, groom))
    w.con.execute("UPDATE people SET spouse = ?, household = ?, home = ?, location = ? WHERE id = ?",
                  (groom, gacc, g["home"], g["home"], bride))
    if b["work_place"] == b["home"]:
        w.con.execute("UPDATE people SET work_place = ? WHERE id = ?", (g["home"], bride))
    relate(w, groom, bride, "夫妻", 60, 60)
    for x in (groom, bride):
        settle_love_want(w, x)
        _drop_widowhood(w, x)
    from .economy import wedding_feast
    wedding_feast(w, gacc)
    gifts = f"男家出彩礼{cal.cn_num(paid)}文" if paid else "没有彩礼"
    if dowry:
        gifts += f"，女家陪嫁{cal.cn_num(dowry)}文"
    ev = w.event("marriage", f"{g['name']}娶{b['name']}过门（{how}），{gifts}。",
                 causes=list(causes), decision=decision, actors=[groom, bride], place=g["home"], important=True,
                 data={"bride_from": bacc, "groom_hh": gacc})
    if alone and bacc != gacc:
        _merge_household(w, bacc, gacc, ev)
    fid = w.new_fact("deed", f"{g['name']}和{b['name']}成了亲", subject=groom, spread=0.4, source_event=ev)
    for q in sorted({m["id"] for m in w.members(gacc)} | {m["id"] for m in w.members(bacc)} | {groom, bride}):
        w.learn(q, fid, None, ev)
    return ev


def _drop_widowhood(w: World, pid: str) -> None:
    job = w.person(pid)["job"]
    for word in ("，寡妇", "寡妇，", "，鳏夫", "寡妇", "鳏夫"):
        if word in job:
            job = job.replace(word, "") or "操持家务"
            w.con.execute("UPDATE people SET job = ? WHERE id = ?", (job, pid))
            break


def settle_secret(w: World, pid: str) -> None:
    """A secret crush on the person one has just married is no secret any more: it becomes a fond one."""
    p = w.person(pid)
    if not p["secret"] or not p["spouse"] or w.cfg.get("architecture", 1) < 2:
        return
    f = w.fact(p["secret"])
    spouse = w.person(p["spouse"])
    if f and "喜欢" in f["text"] and spouse["name"] in f["text"]:
        w.con.execute("UPDATE facts SET text = ? WHERE id = ?",
                      (f"{p['name']}成亲前就偷偷喜欢{spouse['name']}，一直没说出口", f["id"]))


def settle_love_want(w: World, pid: str) -> None:
    """Once married, a wish to marry is fulfilled; the person now wants to keep the family going."""
    settle_secret(w, pid)
    want = json.loads(w.person(pid)["want"])
    if want.get("goal", {}).get("type") in ("married_to", "married") or any(
            k in want.get("text", "") for k in ("娶", "嫁", "亲事", "成亲", "彩礼")):
        new = {"text": "把这个家撑起来，一家人吃饱过冬", "category": "family", "goal": {"type": "food_secure"},
               "was": want["text"]}
        w.con.execute("UPDATE people SET want = ? WHERE id = ?", (jdump(new), pid))
    if w.cfg.get("architecture", 1) >= 2:
        fear = json.loads(w.person(pid)["fear"] or "{}")
        if any(k in fear.get("text", "") for k in ("亲事", "嫁", "娶", "孤零零")):
            # The match is made; what a married person fears now is the household going hungry.
            w.con.execute("UPDATE people SET fear = ? WHERE id = ?",
                          (jdump({"text": "家里断了粮", "category": "food", "was": fear["text"]}), pid))


def _merge_household(w: World, src: str, dst: str, ev: int) -> None:
    acc = w.account(src)
    w.transfer(src, dst, money=acc["money"], food=acc["food"])
    w.con.execute("UPDATE accounts SET rice_mu = rice_mu + ?, wheat_mu = wheat_mu + ? WHERE id = ?",
                  (acc["rice_mu"], acc["wheat_mu"], dst))
    w.con.execute("UPDATE accounts SET rice_mu = 0, wheat_mu = 0, closed = 1 WHERE id = ?", (src,))
    w.con.execute("UPDATE accounts SET landlord = ? WHERE landlord = ?", (dst, src))
    if acc["seller"]:
        w.con.execute("UPDATE accounts SET seller = 1, reserve = max(reserve, ?) WHERE id = ?", (acc["reserve"], dst))
        w.con.execute("UPDATE accounts SET seller = 0 WHERE id = ?", (src,))
    w.con.execute("UPDATE debts SET lender = ? WHERE lender = ? AND status IN ('open','overdue')", (dst, src))
    w.con.execute("UPDATE debts SET borrower = ? WHERE borrower = ? AND status IN ('open','overdue')", (dst, src))


def marriage_season(w: World) -> None:
    lc = life_cfg(w)
    if cal.tiy(w.turn) not in lc["marriage_turns"]:
        return
    rng = w.rng("marriage", w.turn)
    te = w.turn_event()
    done: set[str] = set()
    mt = marriage_tun(w)
    betrothed = w.ws("child_brides", {}) or {}
    for girl, boy in sorted(betrothed.items()):
        # A girl taken in young is married to the son of the house once both are of age.
        if w.is_person(girl) and w.is_person(boy) and _eligible(w, w.person(girl)) and _eligible(w, w.person(boy)):
            marry(w, boy, girl, [te], how="童养媳圆房", price=0)
            done |= {girl, boy}
    for girl in [g for g, b in betrothed.items() if g in done or not w.is_person(g) or not w.person(g)["alive"]
                 or not w.is_person(b) or not w.person(b)["alive"] or w.person(b)["spouse"]]:
        betrothed.pop(girl)
    if mt:
        w.set_ws("child_brides", betrothed)
    promised = set(betrothed) | set(betrothed.values())
    for p in w.people():
        if p["id"] in done or p["id"] in promised or not _eligible(w, p) or rng.random() >= lc["marriage_chance"]:
            continue
        best, best_score = None, 0
        for q in w.people():
            if q["id"] in done or q["id"] in promised or q["gender"] == p["gender"] or not _eligible(w, q) \
                    or _close_kin(p, q):
                continue
            ab, ba = w.trust(p["id"], q["id"]), w.trust(q["id"], p["id"])
            if ab >= 40 and ba >= 40 and ab + ba > best_score:
                best, best_score = q["id"], ab + ba
        if best:
            from . import match
            if match.refusal(w, p["id"], best):
                # Turned down before: the matchmaker goes, but the answer is the one who refused.
                match.ask_again(w, p["id"], best, "媒人说合", [te])
                done |= {p["id"], best}
                continue
            groom, bride = (p["id"], best) if p["gender"] == "M" else (best, p["id"])
            if w.account(w.person(groom)["household"])["money"] < lc["bride_price"]:
                w.event("marriage_delay", f"{w.name(groom)}和{w.name(bride)}情投意合，但男家凑不齐彩礼，婚事拖了下来。",
                        causes=[te], actors=[groom, bride], important=True)
                continue
            marry(w, groom, bride, [te])
            done |= {groom, bride}
        elif mt and p["gender"] == "F":
            # No match among the named: a daughter marries out into another village family, unless her
            # family has no son and the means to take in a son-in-law to carry the household on.
            if rng.random() < mt.get("no_match_chance_f", 0.8) and w.account("g_village")["size"] > 20:
                if young_children(w, p):
                    # A mother does not leave her children: she stays, or her family takes a husband in.
                    ev = marry_in(w, rng, p["id"], te) if takes_son_in_law(w, p, mother=True) else None
                else:
                    ev = marry_in(w, rng, p["id"], te) if takes_son_in_law(w, p) else marry_out(w, rng, p["id"], te)
                if ev:
                    done.add(p["id"])
        elif rng.random() < lc["marry_in_chance"] and w.account("g_village")["size"] > 20:
            ev = marry_in(w, rng, p["id"], te)
            if ev:
                done.add(p["id"])


def has_son(w: World, p) -> bool:
    """Whether the woman's parents have a living son (her brother) to carry the family on."""
    parents = {x for x in (p["father"], p["mother"]) if x}
    if not parents:  # no parents on record: a brother is a man of the household of about her generation
        return any(m["gender"] == "M" and m["id"] != p["spouse"] and m["origin"] != "married_in"
                   and abs(m["age"] - p["age"]) <= 15 for m in w.members(p["household"]))
    return any(q["alive"] and q["gender"] == "M" and (q["father"] in parents or q["mother"] in parents)
               for q in w.con.execute("SELECT * FROM people WHERE father IN ({0}) OR mother IN ({0})".format(
                   ",".join("?" * len(parents))), (*parents, *parents)).fetchall())


def young_children(w: World, p) -> list:
    """A woman's own children under the age the marriage customs name (15) who live with her."""
    age = marriage_tun(w).get("mother_child_age", 15)
    return [q for q in w.members(p["household"]) if p["id"] in (q["father"], q["mother"]) and q["age"] < age]


def takes_son_in_law(w: World, p, mother: bool = False) -> bool:
    """招赘 is for a sonless family with land or savings: a poor man marries in to carry the household on.
    A widowed mother's family may take one in to help raise her children: then her son does not bar it."""
    mt = marriage_tun(w)
    acc = w.account(p["household"])
    well_off = acc["money"] >= mt.get("zhaozhui_min_money", 3000) or acc["rice_mu"] + acc["wheat_mu"] >= mt.get(
        "zhaozhui_min_mu", 8)
    grown_man = any(m["gender"] == "M" and not w.is_child(m) and m["id"] != p["id"] for m in w.members(p["household"]))
    if mother:
        return well_off and not grown_man
    return well_off and not has_son(w, p)


def marry_out(w: World, rng, pid: str, te: int) -> int | None:
    """A named daughter marries a man of the other villagers: his family pays the bride price, hers sends a
    dowry, and she moves to his household (and so leaves the named people, living on in that group)."""
    from . import villagers
    p = w.person(pid)
    lc, mt = life_cfg(w), marriage_tun(w)
    acc = w.account(p["household"])
    # She marries into a family of about her own family's standing.
    rich = acc["money"] >= mt.get("zhaozhui_min_money", 3000) or acc["rice_mu"] + acc["wheat_mu"] >= 8
    order = ("gv_rich", "gv_small") if rich else ("gv_small", "gv_tenant", "gv_poor")
    have = {g["id"]: g for g in villagers.groups(w) if g["size"] > 0} if villagers.enabled(w) else {}
    grp = next((have[k] for k in order if k in have), None) or (max(have.values(), key=lambda g: (g["size"], g["id"]))
                                                                 if have else None)
    gid = grp["id"] if grp else "g_village"
    gacc = w.account(gid)
    price = int(min(lc["bride_price"] * (1.5 if gid == "gv_rich" else 1.0 if gid == "gv_small" else 0.5),
                    gacc["money"]))
    dowry = int(min(price * mt.get("dowry_share", 0.5), (acc["money"] + price) * mt.get("dowry_cap", 0.3)))
    if price:
        w.transfer(gid, p["household"], money=price)
    if dowry:
        w.transfer(p["household"], gid, money=dowry)
    alone = len(w.members(p["household"])) == 1
    w.con.execute("UPDATE people SET alive = 0, died_turn = ?, death_cause = '出嫁', away_until = 0 WHERE id = ?",
                  (w.turn, pid))
    w.con.execute("UPDATE accounts SET size = size + 1 WHERE id = ?", (gid,))
    if villagers.enabled(w):
        villagers.sync(w)
    name = {"gv_rich": "殷实人家", "gv_small": "小户人家", "gv_tenant": "佃户人家", "gv_poor": "穷苦人家"}.get(gid, "人家")
    gifts = f"男家出彩礼{cal.cn_num(price)}文" if price else "男家穷，没出彩礼"
    if dowry:
        gifts += f"，娘家陪嫁{cal.cn_num(dowry)}文"
    ev = w.event("marry_out", f"{p['name']}嫁给了村里一户{name}，{gifts}。", causes=[te], actors=[pid],
                 place=p["home"], important=True, data={"group": gid, "price": price, "dowry": dowry})
    settle_love_want(w, pid)
    if alone:
        left = w.account(p["household"])
        w.transfer(p["household"], gid, money=left["money"], food=left["food"])
        w.con.execute("UPDATE accounts SET closed = 1 WHERE id = ?", (p["household"],))
    return ev


def child_brides(w: World) -> None:
    """In a famine a family that cannot feed its daughter may send her young to another household as a
    童养媳: a household with food and an unmarried son takes her in to marry him when both come of age."""
    from . import unrest, villagers
    mt = marriage_tun(w)
    if not mt or not mt.get("child_bride_chance") or not unrest.famine(w):
        return
    rng = w.rng("child_bride", w.turn)
    te = w.turn_event()
    price = max(w.price(), 1)
    betrothed = w.ws("child_brides", {}) or {}
    lo, hi = mt.get("child_bride_age", [6, 13])
    for acc in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 AND id != 'h_yicang'"
                             " ORDER BY id").fetchall():
        need = w.household_need(acc["id"])
        if acc["food"] >= need or acc["money"] >= price * need:
            continue
        girls = [m for m in w.members(acc["id"]) if m["gender"] == "F" and lo <= m["age"] <= hi
                 and m["id"] not in betrothed]
        adults = [m for m in w.members(acc["id"]) if not w.is_child(m)]
        if not girls or not adults or rng.random() >= mt["child_bride_chance"]:
            continue
        girl = max(girls, key=lambda m: (m["age"], m["id"]))
        hosts = []
        for h in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 AND id NOT IN (?, ?)"
                               " ORDER BY id", (acc["id"], "h_yicang")).fetchall():
            if h["food"] < w.household_need(h["id"]) * mt.get("host_food_turns", 6):
                continue
            sons = [m for m in w.members(h["id"]) if m["gender"] == "M" and not m["spouse"] and "道" not in m["job"]
                    and girl["age"] - 2 <= m["age"] <= girl["age"] + 10 and not _close_kin(girl, m)
                    and m["id"] not in betrothed.values()]
            if sons:
                hosts.append((h, min(sons, key=lambda m: (abs(m["age"] - girl["age"] - 2), m["id"]))))
        if hosts:
            h, son = max(hosts, key=lambda x: (x[0]["food"], x[0]["id"]))
            w.con.execute("UPDATE people SET household = ?, home = ?, location = ?, work_place = ? WHERE id = ?",
                          (h["id"], son["home"], son["home"], son["home"], girl["id"]))
            betrothed[girl["id"]] = son["id"]
            relate(w, girl["id"], son["id"], "童养媳", 20, 20)
            w.event("child_bride", f"荒年{acc['name']}养不活{girl['name']}，送到{h['name']}做童养媳，"
                    f"等大了配给{son['name']}。", causes=[te], actors=[girl["id"], son["id"]], place=son["home"],
                    important=True, data={"from": acc["id"], "to": h["id"]})
        elif villagers.enabled(w):
            grp = next((g for g in sorted(villagers.groups(w), key=lambda g: (-g["food"], g["id"]))
                        if g["id"] in ("gv_rich", "gv_small") and g["food"] > 0), None)
            if grp is None:
                continue
            w.con.execute("UPDATE people SET alive = 0, died_turn = ?, death_cause = '送去做童养媳', away_until = 0"
                          " WHERE id = ?", (w.turn, girl["id"]))
            w.con.execute("UPDATE accounts SET size = size + 1 WHERE id = ?", (grp["id"],))
            villagers.sync(w)
            w.event("child_bride", f"荒年{acc['name']}养不活{girl['name']}，送到{grp['name']}里的一户人家做童养媳。",
                    causes=[te], actors=[girl["id"]], place=girl["home"], important=True,
                    data={"from": acc["id"], "to": grp["id"]})
    w.set_ws("child_brides", betrothed)


def marry_in(w: World, rng, pid: str, te: int) -> int | None:
    """Someone from the other villagers marries a named person and becomes named too."""
    p = w.person(pid)
    lc = life_cfg(w)
    gender = "F" if p["gender"] == "M" else "M"
    lo, hi = lc["marriage_age_f" if gender == "F" else "marriage_age_m"]
    age = max(lo, min(hi, p["age"] + rng.randint(-4, 3) if gender == "F" else p["age"] + rng.randint(-2, 5)))
    family = rng.choice(SURNAMES)
    name = unique_name(w, rng, family, gender)
    if gender == "M" and w.account("g_village")["money"] < lc["bride_price"]:
        return None
    if gender == "F" and w.account(p["household"])["money"] < lc["bride_price"]:
        return None
    takes_in = gender == "M" and w.cfg.get("architecture", 1) >= 2  # 招赘: the bride's family gives the gift
    zz = marriage_tun(w).get("zhaozhui_gift") if takes_in else None
    if takes_in and w.account(p["household"])["money"] < (zz if zz is not None else lc["bride_price"]):
        return None
    traits = pick_traits(rng, avoid_clash=w.cfg.get("architecture", 1) >= 2)
    job = "种田" if gender == "M" else "操持家务"
    newcomer = new_person(w, name=name, gender=gender, age=age, household=p["household"], home=p["home"],
                          work_place=p["home"], job=job, income=90 if gender == "M" else 70, traits=traits,
                          want=CHILD_WANT, fear=CHILD_FEAR, origin="married_in")
    want, fear, secret = adult_profile(w, rng, newcomer)
    from . import psyche
    # A wish that fits the newcomer's temper, and never one to marry: they have just married.
    want = psyche.fitting_want(w, w.person(newcomer), rng, exclude=("love",))
    w.con.execute("UPDATE people SET want = ?, fear = ?, secret = ? WHERE id = ?",
                  (jdump(want), jdump(fear), secret, newcomer))
    from . import villagers
    from_gid = None
    if villagers.enabled(w):
        # A man who marries in is most often from a poor family that could not pay a bride price.
        from_gid = villagers.take_one(w, prefer=("gv_poor", "gv_tenant") if zz is not None else ("gv_small", "gv_tenant"))
    else:
        w.con.execute("UPDATE accounts SET size = size - 1 WHERE id = 'g_village'")
    side = "嫁进" if gender == "F" else "入赘到"
    past, kin_line = marry_in_past(w, rng, gender, family)
    w.con.execute("UPDATE people SET background = ? WHERE id = ?", (jdump(grown_background(
        w, newcomer, f"{past}；{cal.year_name(cal.year_of(w.turn))}{side}{w.name(p['household'])}",
        f"配偶{p['name']}；{kin_line}")), newcomer))
    for q in w.people():  # the neighbours have known the family for years
        if q["id"] not in (newcomer, pid) and q["home"] == p["home"] and not w.is_child(q):
            relate(w, q["id"], newcomer, "邻居", 10, 10)
    price = zz if zz is not None else lc["bride_price"]
    groom, bride = (pid, newcomer) if p["gender"] == "M" else (newcomer, pid)
    if p["gender"] == "M":
        w.transfer(p["household"], "g_village", money=price)
        how = "从村里别家娶进门"
    elif takes_in:
        w.transfer(p["household"], "g_village", money=price)
        how = "上门入赘"
    else:
        w.transfer("g_village", p["household"], money=price)
        how = "上门入赘"
    w.con.execute("UPDATE people SET spouse = ? WHERE id = ?", (bride, groom))
    w.con.execute("UPDATE people SET spouse = ? WHERE id = ?", (groom, bride))
    relate(w, groom, bride, "夫妻", 50, 50)
    settle_love_want(w, pid)
    settle_secret(w, newcomer)
    _drop_widowhood(w, pid)
    for k in ("father", "mother"):
        if p[k] and w.is_person(p[k]):
            relate(w, p[k], newcomer, "翁婆与儿媳" if p["gender"] == "M" else "岳家与女婿", 20, 20)
    gift = f"女家出礼金{cal.cn_num(price)}文" if takes_in else f"彩礼{cal.cn_num(price)}文"
    mt = marriage_tun(w)
    if mt and gender == "F" and from_gid:
        # The bride's family among the other villagers sends what dowry it can.
        dowry = int(min(price * mt.get("dowry_share", 0.5), w.account(from_gid)["money"] * 0.05))
        if dowry > 0:
            w.transfer(from_gid, p["household"], money=dowry)
            gift += f"，娘家陪嫁{cal.cn_num(dowry)}文"
    ev = w.event("marriage", f"{w.name(groom)}和{w.name(bride)}成亲（{how}），{gift}。",
                 causes=[te], actors=[groom, bride], place=p["home"], important=True)
    w.learn(newcomer, w.new_fact("deed", f"{w.name(groom)}和{w.name(bride)}成了亲", subject=pid, spread=0.4,
                                 source_event=ev), None, ev)
    return ev


def marry_in_past(w: World, rng, gender: str, family: str) -> tuple[str, str]:
    """Where a newcomer by marriage comes from, from the world's marry_in tables: the family's means, the
    place among the children, a skill, and how things stand with the new family."""
    t = w.cfg.get("marry_in") or {}
    child = "女儿" if gender == "F" else "儿子"
    if not t:
        return f"村里{family}姓人家的{child}", "娘家是村里其余人家"
    wealth, wealth_text = rng.choice(t["family_wealth"])
    orders = [o for o in t["birth_order"] if ("女" in o) == (gender == "F") or o in ("老二", "老幺")]
    order = rng.choice(orders)
    banned = set(t.get("male_only_skills" if gender == "F" else "female_only_skills", []))
    _, skill_text = rng.choice([s for s in t["skills"] if s[0] not in banned])
    _, in_law_text = rng.choice(t["in_laws"])
    if gender == "M":
        in_law_text = in_law_text.replace("婆家", "岳家")
        wealth_text = wealth_text.replace("娘家", "本家").replace("陪嫁", "带来的家当")
    past = f"村里{family}姓人家的{order}，{wealth_text}；{skill_text}"
    return past, f"娘家姓{family}（{wealth}）；{in_law_text}" if gender == "F" else f"本家姓{family}（{wealth}）；{in_law_text}"


# ---- birth --------------------------------------------------------------------------------

def births(w: World) -> None:
    lc = life_cfg(w)
    p_turn = per_turn(lc["fertility_per_year"])
    lo, hi = lc["fertility_age"]
    for mother in w.people():
        if mother["gender"] != "F" or not (lo <= mother["age"] <= hi) or not mother["spouse"]:
            continue
        father = w.person(mother["spouse"])
        if not father["alive"] or w.turn - mother["last_birth"] < 30 or mother["away_until"] > w.turn \
                or father["away_until"] > w.turn:
            continue
        wed = w.con.execute("SELECT MAX(turn) FROM events WHERE kind = 'marriage' AND actors LIKE ?",
                            (f'%"{mother["id"]}"%',)).fetchone()[0]
        if wed is not None and w.turn - wed < lc.get("turns_to_first_birth", 27):
            continue  # nine months at least after the wedding
        rng = w.rng("birth", w.turn, mother["id"])
        if rng.random() >= p_turn:
            continue
        gender = "M" if rng.random() < 0.51 else "F"
        family = surname(father) or surname(mother) or rng.choice(SURNAMES)
        if marriage_tun(w) and father is not None and mother is not None and father["origin"] == "married_in" \
                and father["gender"] == "M":
            family = surname(mother)  # a son-in-law married in: the children carry on the wife's family
        name = unique_name(w, rng, family, gender)
        child = new_person(w, name=name, gender=gender, age=0, household=mother["household"], home=mother["home"],
                           work_place=mother["home"], job="孩子", income=0, traits=pick_traits(rng, [father, mother], w.cfg.get("architecture", 1) >= 2),
                           want=CHILD_WANT, fear=CHILD_FEAR, father=father["id"], mother=mother["id"])
        w.con.execute("UPDATE people SET last_birth = ? WHERE id = ?", (w.turn, mother["id"]))
        relate(w, father["id"], child, "父子" if gender == "M" else "父女", 80, 70)
        relate(w, mother["id"], child, "母子" if gender == "M" else "母女", 85, 75)
        ev = w.event("birth", f"{mother['name']}生下一个{'儿子' if gender == 'M' else '女儿'}，取名{name}。",
                     causes=[w.turn_event()], actors=[mother["id"], father["id"], child], place=mother["home"],
                     important=True)
        if rng.random() < lc["childbirth_death"]:
            die(w, mother["id"], "难产", [ev])


# ---- illness and death --------------------------------------------------------------------

def _draw(w: World, rng, what: str, p) -> float:
    """A person's own draw for falling sick, getting well or dying. In the new architecture each person draws
    on their own, so one more or one fewer person in the village does not change who else lives or dies,
    and two runs that differ in one rule can be compared fairly."""
    if w.cfg.get("architecture", 1) >= 2:
        return w.rng(what, w.turn, p["id"]).random()
    return rng.random()


def illness(w: World) -> None:
    lc = life_cfg(w)
    rng = w.rng("illness", w.turn)
    te = w.turn_event()
    doctor = w.con.execute("SELECT * FROM people WHERE alive = 1 AND job LIKE '%郎中%' ORDER BY id").fetchone()
    # recovery first, for people already sick and not starving
    for p in w.people():
        if not p["sick"] or p["hunger"]:
            continue
        chance = lc["recover_chance"]
        treated = False
        if doctor and doctor["id"] != p["id"] and w.account(p["household"])["money"] >= lc["doctor_fee"]:
            if doctor["household"] != p["household"]:
                w.transfer(p["household"], doctor["household"], money=lc["doctor_fee"])
            chance, treated = lc["recover_treated"], True
        if _draw(w, rng, "recover", p) < chance:
            w.con.execute("UPDATE people SET sick = 0 WHERE id = ?", (p["id"],))
            how = f"请{doctor['name']}抓了药，" if treated else ""
            w.event("recover", f"{p['name']}{how}病好了。", causes=[te], actors=[p["id"]], place=p["home"])
    factor = lc["illness_winter_factor"] if cal.season(w.turn) == "winter" else 1.0
    epidemic = rng.random() < lc["epidemic_per_turn"] or (w.ws("epidemic_turn") == w.turn)
    epi_ev = None
    if epidemic:
        epi_ev = w.event("epidemic", "村里闹起了时疫，一家传一家。", causes=[te, w.weather()["event"]], important=True)
    for p in w.people():
        if p["sick"]:
            continue
        chance = lc["illness_per_turn"] * factor + (lc["epidemic_share"] if epidemic else 0)
        if _draw(w, rng, "sick", p) < chance:
            w.con.execute("UPDATE people SET sick = 1 WHERE id = ?", (p["id"],))
            w.event("sick", f"{p['name']}{'染上时疫' if epidemic else '病倒了'}。", causes=[epi_ev or te],
                    actors=[p["id"]], place=p["home"], important=p["age"] >= 60 or p["age"] < 5 or epidemic)


def annual_mortality(w: World, age: int) -> float:
    for lo, hi, q in life_cfg(w)["mortality"]:
        if lo <= age <= hi:
            return q
    return 0.2


def deaths(w: World) -> None:
    lc = life_cfg(w)
    rng = w.rng("death", w.turn)
    for p in w.people():
        q = annual_mortality(w, p["age"])
        if p["sick"]:
            q *= lc["sick_factor"]
        if p["hunger"] >= 2:
            q *= lc["hunger_factor"]
        elif p["hunger"] == 1:
            q *= 1.5
        if _draw(w, rng, "die", p) >= per_turn(q):
            continue
        if p["age"] < 5:
            cause = "夭折"
        elif p["hunger"] >= 2:
            cause = "饿死"
        elif p["sick"]:
            cause = "病故"
        elif p["age"] >= 60:
            cause = "老死"
        elif p["age"] >= 50:
            cause = "病故"  # at fifty and past, a death without a long illness first is still no surprise
        else:
            cause = "暴病而亡"
        recent = w.con.execute(
            "SELECT id FROM events WHERE kind IN ('sick', 'hunger', 'epidemic') AND turn >= ? AND actors LIKE ?"
            " ORDER BY id DESC LIMIT 2", (w.turn - 6, f'%"{p["id"]}"%')).fetchall()
        die(w, p["id"], cause, [w.turn_event()] + [r["id"] for r in recent])


def die(w: World, pid: str, cause: str, causes) -> int:
    p = w.person(pid)
    w.con.execute("UPDATE people SET alive = 0, died_turn = ?, death_cause = ?, sick = 0 WHERE id = ?",
                  (w.turn, cause, pid))
    if p["spouse"]:
        w.con.execute("UPDATE people SET spouse = NULL WHERE id = ?", (p["spouse"],))
    text = f"{p['name']}{cause}，享年{cal.cn_num(p['age'])}岁。"
    if p["age"] == 0 and w.cfg.get("architecture", 1) >= 2:
        text = f"{p['name']}生下不久就{cause}了。"
    ev = w.event("death", text, causes=list(causes),
                 actors=[pid], place=p["home"], important=True, data={"cause": cause})
    acc = p["household"]
    cost = life_cfg(w)["funeral_cost"] + max(0, w.account(acc)["money"] - 8000) // 30  # the rich bury grandly
    paid = min(cost, w.account(acc)["money"])
    if paid:
        w.transfer(acc, "g_village", money=paid)
    help_ = 0
    if paid < cost:
        help_ = min(cost - paid, w.account("h_yicang")["money"])
        if help_:
            w.transfer("h_yicang", "g_village", money=help_)
    note = f"，义仓贴了{cal.cn_num(help_)}文" if help_ else ""
    fev = w.event("funeral", f"{p['name']}出殡，丧事花了{cal.cn_num(paid + help_)}文{note}。", causes=[ev],
                  actors=[pid], place=p["home"])
    fid = w.new_fact("deed", f"{p['name']}{cause}了", subject=pid, spread=0.5, source_event=ev)
    relatives = [m["id"] for m in w.members(acc)]
    for k in ("father", "mother", "spouse"):
        if p[k]:
            relatives.append(p[k])
    relatives += [q["id"] for q in w.people() if pid in (q["father"], q["mother"])]
    for q in sorted(set(relatives)):
        if w.is_person(q):
            w.learn(q, fid, None, fev)
    # A death is all over the village within half a day.
    for q in w.people():
        if q["id"] not in relatives and not w.knows(q["id"], fid):
            w.learn(q["id"], fid, None, fev)
    if not w.members(acc):
        inherit(w, acc, pid, fev)
    return ev


def adopt(w: World, acc_id: str, p, cause_ev: int) -> int | None:
    """过继: a household that would die out takes a young man to carry on its line: a nephew (a brother's
    or sister's son) first, else one of the same surname from a family with sons to spare. He must be old
    enough to keep the household going. He moves in and the household, its land and its debts go on under
    him. A line is carried on this way once."""
    family = surname(p)
    if w.con.execute("SELECT 1 FROM events WHERE kind = 'adopt' AND json_extract(data, '$.to') = ?",
                     (acc_id,)).fetchone():
        return None  # a line is carried on once; if the heir dies out too, it ends
    # The boy must be old enough to keep a household going: a child heir on his own would only starve.
    lo = w.cfg["child_age"]
    alive = [q for q in w.people() if q["gender"] == "M" and lo <= q["age"] <= 25 and not q["spouse"]
             and q["household"] != acc_id and len(w.members(q["household"])) >= 2]

    def kin_of(q):
        sibs = [x for x in w.people() if x["id"] != p["id"] and (
            (p["father"] and x["father"] == p["father"]) or (p["mother"] and x["mother"] == p["mother"]))]
        return any(s["id"] in (q["father"], q["mother"]) for s in sibs)

    def spare(q):
        return sum(1 for x in w.members(q["household"]) if x["gender"] == "M" and x["age"] <= 30) >= 2

    nephews = sorted((q for q in alive if kin_of(q)), key=lambda q: (-q["age"], q["id"]))
    clan = sorted((q for q in alive if family and surname(q) == family and spare(q) and not kin_of(q)),
                  key=lambda q: (-q["age"], q["id"]))
    boy = (nephews or clan or [None])[0]
    if boy is None:
        return _adopt_from_clan(w, acc_id, p, family, cause_ev)
    old = boy["household"]
    w.con.execute("UPDATE people SET household = ? , home = ? WHERE id = ?",
                  (acc_id, p["home"], boy["id"]))
    relate(w, boy["id"], p["id"], "嗣子", 30, 30)
    how = "亲侄子" if nephews else "同族的孩子"
    return w.event("adopt", f"{w.account(acc_id)['name']}眼看要绝户，族里做主把{how}{boy['name']}过继过来承嗣，"
                   f"家业由他接着。", causes=[cause_ev], actors=[boy["id"], p["id"]], important=True,
                   data={"from": old, "to": acc_id})


def _adopt_from_clan(w: World, acc_id: str, p, family: str, cause_ev: int) -> int | None:
    """No boy among the named families: the clan finds one among its poorer branches in the rest of the
    village, but only for a household with land or savings worth carrying on."""
    from . import villagers
    acc = w.account(acc_id)
    if not villagers.enabled(w) or not family or (acc["rice_mu"] + acc["wheat_mu"] <= 0 and acc["money"] < 5000):
        return None
    rng = w.rng("adopt", acc_id, w.turn)
    gid = max((g for g in villagers.groups(w) if g["id"] in ("gv_small", "gv_tenant", "gv_poor")),
              key=lambda g: (g["size"], g["id"]), default=None)
    if gid is None or gid["size"] < 5:
        return None
    lo = w.cfg["child_age"]
    boy = villagers.promote(w, gid["id"], rng, gender="M", age=(lo, lo + 8), job="种田",
                            why=f"是{family}家的远房，{{year}}过继给{acc['name']}承嗣", family=family, into=acc_id)
    relate(w, boy, p["id"], "嗣子", 30, 30)
    if w.cfg.get("architecture", 1) >= 2 and p["name"] in acc["name"]:
        # The household is called after whoever heads it now.
        w.con.execute("UPDATE accounts SET name = ? WHERE id = ?", (acc["name"].replace(p["name"], w.name(boy)), acc_id))
    return w.event("adopt", f"{acc['name']}眼看要绝户，族里从远房里挑了{w.name(boy)}过继过来承嗣，家业由他接着。",
                   causes=[cause_ev], actors=[boy, p["id"]], important=True, data={"from": gid["id"], "to": acc_id})


def inherit(w: World, acc_id: str, deceased: str, cause_ev: int) -> int:
    acc = w.account(acc_id)
    p = w.person(deceased)
    alive = {r["id"] for r in w.people()}
    children = sorted((q for q in alive if deceased in (w.person(q)["father"], w.person(q)["mother"])),
                      key=lambda q: (-w.person(q)["age"], q))
    parents = [x for x in (p["father"], p["mother"]) if x in alive]
    siblings = sorted((q for q in alive if (p["father"] and w.person(q)["father"] == p["father"])
                       or (p["mother"] and w.person(q)["mother"] == p["mother"])), key=lambda q: (-w.person(q)["age"], q))
    seeded = [r["b"] for r in w.con.execute(
        "SELECT b FROM relationships WHERE a = ? AND (kind LIKE '%父%' OR kind LIKE '%母%' OR kind LIKE '%师徒%')"
        " ORDER BY trust DESC, b", (deceased,)) if r["b"] in alive]
    heir = next(iter(children + parents + siblings + seeded), None)
    if heir is None and acc["kind"] == "household" and acc_id not in ("h_yicang", "h_guan") \
            and w.cfg.get("tunables", {}).get("inheritance", {}).get("adopt", False):
        adopted = adopt(w, acc_id, p, cause_ev)
        if adopted:
            return adopted
    dst = w.person(heir)["household"] if heir else "h_yicang"
    money, food = acc["money"], acc["food"]
    if heir is None:
        # Debts the dead owed are paid from what they left; the rest are cancelled.
        for d in w.con.execute("SELECT * FROM debts WHERE borrower = ? AND status IN ('open','overdue') ORDER BY id",
                               (acc_id,)).fetchall():
            pay = int(min(d["balance"], w.account(acc_id)["money"]))
            if pay:
                w.transfer(acc_id, d["lender"], money=pay)
            w.con.execute("UPDATE debts SET balance = ?, status = ? WHERE id = ?",
                          (round(d["balance"] - pay, 2), "paid" if pay >= d["balance"] - 0.5 else "void", d["id"]))
        money = w.account(acc_id)["money"]
    if money or food:
        w.transfer(acc_id, dst, money=money, food=food)
    w.con.execute("UPDATE accounts SET rice_mu = rice_mu + ?, wheat_mu = wheat_mu + ? WHERE id = ?",
                  (acc["rice_mu"], acc["wheat_mu"], dst))
    w.con.execute("UPDATE accounts SET rice_mu = 0, wheat_mu = 0, closed = 1 WHERE id = ?", (acc_id,))
    w.con.execute("UPDATE debts SET lender = ? WHERE lender = ? AND status IN ('open','overdue')", (dst, acc_id))
    w.con.execute("UPDATE debts SET borrower = ? WHERE borrower = ? AND status IN ('open','overdue')", (dst, acc_id))
    # The trade and the tenancies pass on too: whoever inherits a grain shop keeps selling grain, and
    # tenants pay their rent to the new owner.
    w.con.execute("UPDATE accounts SET landlord = ? WHERE landlord = ?", (dst, acc_id))
    w.con.execute("UPDATE tenancies SET landlord = ? WHERE landlord = ? AND ended IS NULL", (dst, acc_id))
    w.con.execute("UPDATE tenancies SET ended = ? WHERE tenant = ? AND ended IS NULL", (w.turn, acc_id))
    if acc["seller"]:
        w.con.execute("UPDATE accounts SET seller = 1, reserve = max(reserve, ?) WHERE id = ?",
                      (max(acc["reserve"], 40), dst))
        w.con.execute("UPDATE accounts SET seller = 0 WHERE id = ?", (acc_id,))
    land = acc["rice_mu"] + acc["wheat_mu"]
    what = f"{cal.cn_num(money)}文钱、{cal.cn_dou(food)}粮" + (f"、{cal.cn_num(land)}亩田" if land else "")
    who = f"由{w.name(heir)}继承" if heir else "无人继承，归了祠堂义仓"
    return w.event("inherit", f"{acc['name']}绝了户，留下{what}，连同债务{who}。", causes=[cause_ev],
                   actors=[deceased] + ([heir] if heir else []), important=True,
                   data={"from": acc_id, "to": dst})


# ---- households, coming of age, the village group ---------------------------------------

def split_households(w: World) -> None:
    if cal.tiy(w.turn) != cal.TURNS_PER_YEAR:
        return
    te = w.turn_event()
    for acc in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 ORDER BY id").fetchall():
        members = w.members(acc["id"])
        husbands = sorted((m for m in members if m["gender"] == "M" and m["spouse"]
                           and w.person(m["spouse"])["household"] == acc["id"]), key=lambda m: (-m["age"], m["id"]))
        if len(husbands) < 2 or acc["seller"] or acc["id"] in ("h_guan", "h_yicang"):
            continue
        young = husbands[-1]
        new_id = f"h_{young['id']}"
        if w.con.execute("SELECT 1 FROM accounts WHERE id = ?", (new_id,)).fetchone():
            continue
        w.con.execute(
            "INSERT INTO accounts (id, name, kind, food, money, rice_mu, wheat_mu, landlord, rent_share)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (new_id, f"{young['name']}家", "household", 0, 0, round(acc["rice_mu"] / 3 * 2) / 2,
             round(acc["wheat_mu"] / 3 * 2) / 2, acc["landlord"], acc["rent_share"]))
        w.con.execute("UPDATE accounts SET rice_mu = rice_mu - ?, wheat_mu = wheat_mu - ? WHERE id = ?",
                      (round(acc["rice_mu"] / 3 * 2) / 2, round(acc["wheat_mu"] / 3 * 2) / 2, acc["id"]))
        w.transfer(acc["id"], new_id, money=acc["money"] // 3, food=floor1(acc["food"] / 3))
        movers = [young["id"], young["spouse"]] + [m["id"] for m in members
                                                     if young["id"] in (m["father"], m["mother"])]
        for m in movers:
            w.con.execute("UPDATE people SET household = ? WHERE id = ?", (new_id, m))
        w.event("split", f"{acc['name']}分家，{young['name']}一家自立门户，分走三分之一的钱粮和田。",
                causes=[te], actors=movers, place=young["home"], important=True,
                data={"parent": acc["id"], "new": new_id})


def coming_of_age(w: World) -> None:
    for p in w.people():
        want = json.loads(p["want"])
        if p["age"] >= w.cfg["min_decision_age"] and want.get("goal", {}).get("type") == "child":
            rng = w.rng("ofage", p["id"])
            from .psyche import shape_child
            shape_child(w, p["id"])
            new_want, fear, secret = adult_profile(w, rng, p["id"])
            job = p["job"] if p["job"] != "孩子" else ("帮家里种田" if p["gender"] == "M" else "帮家里干活")
            w.con.execute("UPDATE people SET want = ?, fear = ?, secret = ?, job = ?, income = ? WHERE id = ?",
                          (jdump(new_want), jdump(fear), secret, job, max(p["income"], 90 if p["gender"] == "M" else 70), p["id"]))
            ties = "、".join(f"{word}{w.name(p[k])}" for k, word in (("father", "父"), ("mother", "母")) if p[k])
            w.con.execute("UPDATE people SET background = ? WHERE id = ?",
                          (jdump(grown_background(w, p["id"], childhood(w, p["id"]), ties or "无")), p["id"]))
            w.event("of_age", f"{p['name']}长大成人，心里想的是{new_want['text']}。", causes=[w.turn_event()],
                    actors=[p["id"]], place=p["home"])


def village_year(w: World) -> None:
    if cal.tiy(w.turn) != cal.TURNS_PER_YEAR:
        return
    year = cal.year_of(w.turn)
    lo, hi = cal.abs_turn(year, 1), cal.abs_turn(year, cal.TURNS_PER_YEAR)
    rows = w.con.execute("SELECT SUM(unmet) AS u FROM village WHERE turn BETWEEN ? AND ?", (lo, hi)).fetchone()
    unmet = rows["u"] or 0
    from . import villagers
    if villagers.enabled(w):
        born, died = villagers.year(w)
        size = w.account("g_village")["size"]
        w.event("village_year", f"这一年其余村民添丁{cal.cn_num(born)}口、故去{cal.cn_num(died)}口（饿死和逃荒的另计），"
                                f"现有{cal.cn_num(size)}口。", causes=[w.turn_event()], data={"born": born, "died": died},
                important=died > born)
        return
    size = w.account("g_village")["size"]
    yearly_demand = sum(a * (b - a0 + 1) for a0, b, a in w.cfg["village_demand"]) * size / w.cfg["village_base_size"]
    short = min(1.0, unmet / yearly_demand) if yearly_demand else 0
    born = round(size * w.cfg["village_birth_rate"])
    died = round(size * (w.cfg["village_death_rate"] + 0.08 * short))
    w.con.execute("UPDATE accounts SET size = ? WHERE id = 'g_village'", (size + born - died,))
    w.event("village_year", f"这一年其余村民添丁{cal.cn_num(born)}口、故去{cal.cn_num(died)}口，"
                            f"现有{cal.cn_num(size + born - died)}口。",
            causes=[w.turn_event()], data={"born": born, "died": died, "short": round(short, 3)},
            important=died > born)


# ---- rare events --------------------------------------------------------------------------

def outsiders(w: World) -> None:
    lc = life_cfg(w)
    rng = w.rng("outsider", w.turn)
    te = w.turn_event()
    # people who came in and decided not to stay walk back out
    for p in w.people():
        if p["origin"] != "outsider" or "过客" not in json.loads(p["traits"]) or not w.weather()["pass_open"]:
            continue
        arrived = w.con.execute("SELECT turn FROM events WHERE kind = 'outsider' AND actors LIKE ?",
                                (f'%"{p["id"]}"%',)).fetchone()
        if arrived and w.turn - arrived["turn"] >= 3:
            w.con.execute("UPDATE people SET alive = 0, died_turn = ?, death_cause = '出山离去' WHERE id = ?",
                          (w.turn, p["id"]))
            acc = w.account(p["household"])
            if acc["money"] or acc["food"]:
                w.transfer(p["household"], "g_outside", money=acc["money"], food=acc["food"])
            w.con.execute("UPDATE accounts SET closed = 1 WHERE id = ?", (p["household"],))
            w.event("leave", f"外来的{p['name']}从山口出山去了。", causes=[te], actors=[p["id"]],
                    place="shankou", important=True)
    from .trend import stage
    s = stage(w)
    refugees = s["refugees"] if s else 1.0
    if not w.weather()["pass_open"] or rng.random() >= lc["outsider_per_turn"] * refugees:
        return
    if s and refugees >= 1 and rng.random() < min(0.8, 0.3 * refugees):
        from . import refugee
        refugee.arrive(w, rng, causes=[te, w.weather()["event"]])  # the village decides whether to take them in
        return
    kind, gender, traits, (want_text, cat, goal) = rng.choice(OUTSIDERS)
    stays = rng.random() < lc["outsider_stay_chance"]
    name = unique_name(w, rng, rng.choice(SURNAMES), gender)
    acc_id = f"h_out{w.turn}"
    money, food = rng.randint(100, 800), rng.randint(2, 6)
    w.con.execute("INSERT INTO accounts (id, name, kind, food, money) VALUES (?,?,?,0,0)",
                  (acc_id, f"{name}（外来）", "household"))
    w.transfer("g_outside", acc_id, money=money, food=food)
    pid = new_person(w, name=name, gender=gender, age=rng.randint(22, 50), household=acc_id, home="cunkou",
                     work_place="cunkou", job=kind, income=80, traits=traits + ([] if stays else ["过客"]),
                     want={"text": want_text, "category": cat, "goal": goal}, fear={"text": "被村里人当成贼", "category": "safety"},
                     origin="outsider", location="shankou")
    _, _, secret = adult_profile(w, rng, pid)
    w.con.execute("UPDATE people SET secret = ?, background = ? WHERE id = ?", (secret, jdump(grown_background(
        w, pid, f"{cal.year_name(cal.year_of(w.turn))}从山外翻过山口来的{kind}", "在村里没有亲人")), pid))
    ev = w.event("outsider", f"山口来了一个{kind}，叫{name}，{'打算在村里住下' if stays else '说是歇几天就走'}。",
                 causes=[te, w.weather()["event"]], actors=[pid], place="shankou", important=True)
    news, truth = rng.choice(OUTSIDE_NEWS)
    fid = w.new_fact("rumor", news, truth=truth, spread=0.5, source_event=ev)
    w.learn(pid, fid, None, ev)


def immortal_sighting(w: World) -> None:
    rng = w.rng("immortal", w.turn)
    if rng.random() >= life_cfg(w)["immortal_per_turn"]:
        return
    near = [p for p in w.people() if p["location"] in ("titian", "shanmiao", "shankou") and not w.is_child(p)]
    pool = near or [p for p in w.people() if not w.is_child(p)]
    if not pool:
        return
    witness = rng.choice(pool)
    ev = w.event("immortal", f"{witness['name']}在后山看见一个白衣人踏云而过，转眼就不见了。",
                 causes=[w.turn_event()], actors=[witness["id"]], place=witness["location"], important=True)
    fid = w.new_fact("rumor", f"{witness['name']}在后山亲眼看见仙人踏云而过", subject=witness["id"], truth=1,
                     spread=0.6, source_event=ev)
    w.learn(witness["id"], fid, None, ev)


# ---- customs: the year's gatherings -------------------------------------------------------

def customs(w: World) -> None:
    """Festivals that bring people together: they cost a little, warm family ties, and lift spirits."""
    from .systems import adjust_mood
    t = cal.tiy(w.turn)
    te = w.turn_event()
    if t == 7 and w.weather()["mountain_open"]:  # 二月 temple fair at the mountain shrine
        gift = min(300, w.account("g_village")["money"])
        if gift > 0 and not w.account("h_guan")["closed"]:
            w.transfer("g_village", "h_guan", money=gift)
            w.event("custom", f"二月山神庙会，村民上山烧香，庙里收香火钱{cal.cn_num(gift)}文。", causes=[te],
                    place="shanmiao", data={"gift": gift})
            adjust_mood(w, 2)
    elif t == 10:  # 清明 at the ancestral hall
        given = 0
        for acc in _open_households(w):
            share = min(20, acc["money"])
            if share > 0:
                w.transfer(acc["id"], "h_yicang", money=share)
                given += share
        _warm_kin(w, 2)
        w.event("custom", f"清明，各家到祠堂祭祖，凑了香烛钱{cal.cn_num(given)}文。", causes=[te], place="citang",
                data={"given": given})
        adjust_mood(w, 2)
    elif t == 24:  # 中秋
        _warm_kin(w, 2)
        w.event("custom", "中秋，各家团圆，走动亲戚。", causes=[te])
        adjust_mood(w, 3)
    elif t == 35:  # 腊月 New Year preparations
        spent, short = 0, []
        for acc in _open_households(w):
            cost = min(60, acc["money"] // 10)
            if cost > 0:
                w.transfer(acc["id"], "g_village", money=cost)
                spent += cost
            if acc["food"] < w.household_need(acc["id"]) * 2:
                short.append(acc["name"])
        _warm_kin(w, 3)
        text = f"腊月办年货，各家共花{cal.cn_num(spent)}文。"
        if short:
            text += f"{'、'.join(short[:6])}{'等' if len(short) > 6 else ''}家里缺粮，年关难过。"
        w.event("custom", text, causes=[te], data={"spent": spent, "short": len(short)})
        adjust_mood(w, 3)


def _open_households(w: World):
    return [a for a in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 AND seller = 0"
                                     " ORDER BY id").fetchall() if w.members(a["id"])]


def _warm_kin(w: World, delta: int) -> None:
    for p in w.people():
        for q in sum(kin(w, p["id"]).values(), []):
            if w.trust(p["id"], q) < 90:
                w.adjust_trust(p["id"], q, delta)


def start_epidemic(w: World) -> None:
    """An epidemic brought in from outside: it breaks out next turn."""
    w.set_ws("epidemic_turn", w.turn + 1)


def outsider_family(w: World, rng, rich: bool = False, name: str | None = None) -> str:
    """A household from outside settles: refugees from famine or war, or a well-off family fleeing trouble."""
    acc_id = f"h_in{w.turn}"
    while w.con.execute("SELECT 1 FROM accounts WHERE id = ?", (acc_id,)).fetchone():
        acc_id += "x"
    gender = "M"
    name = name or unique_name(w, rng, rng.choice(SURNAMES), gender)
    money, food = (rng.randint(15000, 40000), rng.randint(20, 60)) if rich else (rng.randint(50, 400), rng.randint(1, 4))
    w.con.execute("INSERT INTO accounts (id, name, kind, food, money) VALUES (?,?,?,0,0)",
                  (acc_id, f"{name}家（外来）", "household"))
    w.transfer("g_outside", acc_id, money=money, food=food)
    traits = pick_traits(rng, avoid_clash=w.cfg.get("architecture", 1) >= 2)
    kind = "进山避乱的大户" if rich else "逃荒进山的流民"
    pid = new_person(w, name=name, gender=gender, age=rng.randint(25, 45), household=acc_id, home="cundong",
                     work_place="cundong", job=kind, income=90, traits=traits,
                     want={"text": "在村里落下脚，一家人安稳度日", "category": "safety", "goal": {"type": "food_secure"}},
                     fear={"text": "被村里人当成外人赶走", "category": "safety"}, origin="settler", location="cundong")
    _, _, secret = adult_profile(w, rng, pid)
    w.con.execute("UPDATE people SET secret = ?, background = ? WHERE id = ?", (secret, jdump(grown_background(
        w, pid, f"{cal.year_name(cal.year_of(w.turn))}从山外翻过山口来的{kind}", "在村里没有亲人")), pid))
    from .psyche import SKIN
    from .nature import mind
    w.con.execute("UPDATE people SET numeracy = ?, rationality = ? WHERE id = ?",
                  (mind.numeracy_from(traits, rng, SKIN), mind.rationality_from(traits, rng, SKIN), pid))
    # "一家" means a family: a wife and, often, a child or two come with him
    wife = new_person(w, name=unique_name(w, rng, rng.choice(SURNAMES), "F"), gender="F",
                      age=max(18, w.person(pid)["age"] - rng.randint(0, 6)), household=acc_id, home="cundong",
                      work_place="cundong", job="帮着家里干活", income=70, traits=pick_traits(rng, avoid_clash=w.cfg.get("architecture", 1) >= 2),
                      want={"text": "一家人吃饱过冬", "category": "safety", "goal": {"type": "food_secure"}},
                      fear={"text": "孩子饿着", "category": "family"}, origin="settler", location="cundong")
    w.con.execute("UPDATE people SET spouse = ? WHERE id = ?", (wife, pid))
    w.con.execute("UPDATE people SET spouse = ? WHERE id = ?", (pid, wife))
    if w.cfg.get("architecture", 1) >= 2:
        relate(w, pid, wife, "夫妻", 50, 50)  # a couple who crossed the pass together trust each other
    family = w.person(pid)["name"][0]
    for _ in range(rng.choice((0, 1, 1, 2))):
        g = rng.choice("MF")
        new_person(w, name=unique_name(w, rng, family, g), gender=g, age=rng.randint(1, 12), household=acc_id,
                   home="cundong", work_place="cundong", job="孩子", income=0, traits=pick_traits(rng, avoid_clash=w.cfg.get("architecture", 1) >= 2),
                   want={"text": "吃饱饭", "category": "safety", "goal": {"type": "food_secure"}},
                   fear={"text": "爹娘不要自己", "category": "family"}, father=pid, mother=wife,
                   origin="settler", location="cundong")
    return pid

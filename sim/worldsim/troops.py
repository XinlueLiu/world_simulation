"""Soldiers in bad times. Government troops come to take young men (and grain), deserters come to plunder.
Sometimes word arrives a turn or two ahead (a hunter, a peddler, people fleeing), sometimes not. The clan
head decides, as a fork: pay them off (a levy on the clan granary and the households), hide grain and men
in the hills (only with warning), or fight. Villagers with farm tools count for a fraction of an armed
soldier, double when holding the pass; fighting government troops is rebellion and invites a return.
A family whose man is taken can ransom him or pay a poor man to go instead. Numbers in tunables.json,
under "troops"."""
from __future__ import annotations

from . import cal
from .state import World, floor1


def tun(w: World) -> dict:
    t = {"官兵": {"size": [15, 30], "armed": 1.0, "fee_per_man": 120, "men_per_ten": 1},
         "溃兵": {"size": [20, 50], "armed": 0.6, "grain_per_man": 1.0},
         "warning_chance": 0.5, "village_fight": 0.3, "pass_bonus": 2.0, "pay_success": {"官兵": 0.85, "溃兵": 0.7},
         "hide_keep": 0.7, "burn_chance": 0.3, "ransom": 3000, "substitute": 1500, "retaliate_chance": 0.5}
    t.update(w.cfg.get("tunables", {}).get("troops", {}))
    return t


def pending(w: World) -> dict | None:
    return w.ws("troops")


def able_men(w: World) -> int:
    from . import refugee
    return refugee.able_men(w)


def coming(w: World, kind: str, rng, causes) -> int:
    """Soldiers set out for the valley; with luck the village hears of it first."""
    t = tun(w)
    k = t[kind]
    size = rng.randint(*k["size"])
    warned = rng.random() < t["warning_chance"]
    # With word ahead there are two or three xun to get ready; without, they are at the pass and the village
    # has this one turn to decide what to do (too late to hide anything).
    arrive = w.turn + (rng.choice([2, 3]) if warned else 1)
    want = "拉壮丁、征粮" if kind == "官兵" else "抢粮"
    text = (f"有风声：{size}来个{kind}要进山{want}，大约{cal.cn_num(arrive - w.turn)}旬后到。" if warned
            else f"{size}来个{kind}突然进了山口，要{want}。")
    ev = w.event("troops_coming", text, causes=causes, important=True, place="shankou",
                 data={"kind": kind, "size": size, "warned": warned})
    w.set_ws("troops", {"kind": kind, "size": size, "warned": warned, "arrive": arrive, "event": ev,
                        "answer": None, "turn": w.turn})
    return ev


def fork_text(w: World) -> str:
    p = pending(w)
    yc = w.account("h_yicang")
    when = f"大约{cal.cn_num(p['arrive'] - w.turn)}旬后到" if p["warned"] else "人已经到了山口"
    want = "拉壮丁、征粮" if p["kind"] == "官兵" else "抢粮"
    return (f"山外有{p['size']}来个{p['kind']}要进村{want}，{when}。村里能动手的青壮约{able_men(w)}人，"
            f"{p['kind']}{'有刀枪' if p['kind'] == '官兵' else '又饿又乱'}；义仓存粮{cal.cn_dou(yc['food'])}、钱{cal.cn_num(yc['money'])}文。"
            f"打发（凑钱粮）、躲（藏粮藏人进山" + ("" if p["warned"] else "，可没有风声，来不及") + "）还是硬顶，由你替村里拿主意")


def answer(w: World, pid: str, choice: str, d=None, causes=None) -> int:
    p = pending(w)
    p["answer"] = {"choice": choice, "by": pid}
    w.set_ws("troops", p)
    words = {"pay": "凑钱粮打发他们", "hide": "把粮和青壮藏进山里", "resist": "召集青壮硬顶"}[choice]
    return w.event("troops_answer", f"{w.name(pid)}替村里拿了主意：{words}。", causes=(causes or []) + [p["event"]],
                   decision=d, actors=[pid], important=True)


def _levy(w: World, money: int = 0, food: float = 0.0) -> tuple[int, float]:
    """Raise money or grain: the clan granary first, then the households by their land."""
    got_m = got_f = 0
    for aid in ["h_yicang"] + [a["id"] for a in w.con.execute(
            "SELECT id FROM accounts WHERE kind = 'household' AND closed = 0 AND id != 'h_yicang' "
            "ORDER BY rice_mu + wheat_mu DESC, money DESC, id").fetchall()]:
        acc = w.account(aid)
        m = min(money - got_m, int(acc["money"] * (0.6 if aid == "h_yicang" else 0.2)))
        f = min(food - got_f, floor1(acc["food"] * (0.5 if aid == "h_yicang" else 0.15)))
        if m > 0 or f > 0:
            w.transfer(aid, "g_outside", money=max(0, m), food=max(0.0, f))
            got_m += max(0, m)
            got_f += max(0.0, f)
        if got_m >= money and got_f >= food:
            break
    return got_m, round(got_f, 1)


def _plunder(w: World, share: float) -> list[str]:
    lost = []
    for acc in w.con.execute("SELECT * FROM accounts WHERE kind IN ('household','vgroup') AND closed = 0 AND food > 10"
                             " ORDER BY food DESC LIMIT 4").fetchall():
        q = floor1(acc["food"] * share)
        w.transfer(acc["id"], "g_outside", food=q)
        lost.append(f"{acc['name']}{cal.cn_dou(q)}")
    return lost


def _take_men(w: World, rng, n: int, hidden: bool) -> list[str]:
    """Men taken for the army: named young men and men of the other villagers' groups; one of the latter
    becomes a named person so the story can follow him."""
    from . import villagers
    men = [m for m in w.people() if m["gender"] == "M" and 16 <= m["age"] <= 35 and m["away_until"] <= w.turn
           and not m["sick"]]
    rng.shuffle(men)
    if hidden:
        n = max(0, n - 2)
    named = men[: min(2, n)]
    taken = []
    for m in named:
        _away(w, m["id"], rng)
        taken.append(m["id"])
    rest = n - len(named)
    if rest > 0 and villagers.enabled(w):
        g = max(villagers.groups(w), key=lambda x: (x["size"], x["id"]))
        pid = villagers.promote(w, g["id"], rng, gender="M", age=(17, 30), job="种田", why="被官兵拉了壮丁")
        _away(w, pid, rng)
        taken.append(pid)
        others = rest - 1
        if others > 0:
            w.con.execute("UPDATE accounts SET size = max(0, size - ?) WHERE id = ?", (others, g["id"]))
            villagers.sync(w)
    return taken


def _away(w: World, pid: str, rng) -> None:
    years = rng.choice([1, 2, 3])
    w.con.execute("UPDATE people SET away_until = ?, location = 'shankou' WHERE id = ?",
                  (w.turn + years * cal.TURNS_PER_YEAR, pid))
    w.con.execute("INSERT INTO ventures (person, household, kind, cost, start, due, status, origin_event)"
                  " VALUES (?,?,?,?,?,?,?,?)", (pid, w.person(pid)["household"], "当兵", 0, w.turn,
                                                 w.turn + years * cal.TURNS_PER_YEAR, "away", w.turn_event()))
    conscripts = w.ws("conscripts", {}) or {}
    conscripts[pid] = {"turn": w.turn}
    w.set_ws("conscripts", conscripts)


def resolve(w: World) -> None:
    p = pending(w)
    if not p or w.turn < p["arrive"]:
        return
    t = tun(w)
    k = t[p["kind"]]
    rng = w.rng("troops", w.turn)
    causes = [w.turn_event(), p["event"]]
    choice = (p["answer"] or {}).get("choice")
    if choice == "hide" and not p["warned"]:
        choice = None
    taken: list[str] = []
    text = ""
    data = {"kind": p["kind"], "size": p["size"], "choice": choice}
    if choice == "pay":
        fee = p["size"] * k.get("fee_per_man", 0) * (3 if p["kind"] == "官兵" else 0)
        grain = p["size"] * k.get("grain_per_man", 0.5)
        m, f = _levy(w, money=fee, food=grain)
        ok = rng.random() < t["pay_success"][p["kind"]] and m >= fee * 0.7 and f >= grain * 0.7
        text = f"村里凑了{cal.cn_num(m)}文、{cal.cn_dou(f)}粮送给{p['kind']}"
        if ok:
            text += "，他们收了东西就走了"
        else:
            text += "，他们嫌少，又闯进村"
            if p["kind"] == "官兵":
                taken = _take_men(w, rng, max(1, p["size"] // 10), False)
            text += "抢走" + "、".join(_plunder(w, 0.15))
        data["paid"] = [m, f]
    elif choice == "hide":
        text = f"村里把粮和青壮藏进了山里，{p['kind']}进村"
        if p["kind"] == "官兵":
            taken = _take_men(w, rng, max(1, p["size"] // 10), True)
        lost = _plunder(w, 1 - t["hide_keep"] - 0.15)
        if w.cfg.get("architecture", 1) >= 2:
            text += "，没藏严实的粮还是被搜走了：" + "、".join(lost) if lost else "扑了个空"
        else:
            text += "扑了个空" + ("，只搜走" + "、".join(lost) if lost else "")
        if rng.random() < t["burn_chance"]:
            acc = w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 ORDER BY rice_mu DESC, id"
                                " LIMIT 1").fetchone()
            if acc:
                q = floor1(acc["food"] * 0.5)
                w.transfer(acc["id"], "g_outside", food=q)
                text += f"，临走一把火烧了{acc['name']}的仓房，烧掉{cal.cn_dou(q)}粮"
    elif choice == "resist":
        warned_bonus = t["pass_bonus"] if p["warned"] else 1.0
        ours = able_men(w) * t["village_fight"] * warned_bonus
        theirs = p["size"] * k["armed"]
        chance = ours / (ours + theirs)
        won = rng.random() < chance
        dead = _casualties(w, rng, 1 if won else 3)
        if won:
            text = f"村里青壮{'守在山口' if p['kind'] and p['warned'] else '在村口'}和{p['kind']}打了一仗，把他们打退了"
        else:
            text = f"村里青壮和{p['kind']}打了一仗，打不过，{p['kind']}冲进村里大抢一通，抢走" + "、".join(_plunder(w, 0.4))
            if p["kind"] == "官兵":
                taken = _take_men(w, rng, max(2, p["size"] // 6), False)
        if dead:
            text += "；" + "、".join(w.name(x) for x in dead) + "死在这一仗里"
        if p["kind"] == "官兵":
            w.set_ws("rebel_mark", (w.ws("rebel_mark", 0) or 0) + 1)
            text += "。对抗官兵，等于造反，官府记下了这个村子"
        data.update(won=won, chance=round(chance, 2), dead=dead)
    else:
        text = f"{p['kind']}进了村"
        if p["kind"] == "官兵":
            taken = _take_men(w, rng, max(1, p["size"] // 10), False)
        text += "，抢走" + "、".join(_plunder(w, 0.25))
    if taken:
        text += "；" + "、".join(w.name(x) for x in taken) + "被拉了壮丁"
    data["taken"] = taken
    w.event("troops", text + "。", causes=causes, actors=taken[:4], important=True, place="cunkou", data=data)
    w.set_ws("troops", None)


def _casualties(w: World, rng, n: int) -> list[str]:
    from .life import die
    men = [m for m in w.people() if m["gender"] == "M" and 16 <= m["age"] <= 50 and m["away_until"] <= w.turn]
    rng.shuffle(men)
    dead = []
    for m in men[:n]:
        if rng.random() < 0.5:
            die(w, m["id"], "死于兵祸", [w.turn_event()])
            dead.append(m["id"])
        else:
            w.con.execute("UPDATE people SET sick = 1 WHERE id = ?", (m["id"],))
    return dead


def retaliate(w: World) -> None:
    """A village that fought government troops may see them come back, more of them."""
    mark = w.ws("rebel_mark", 0) or 0
    if not mark or pending(w) or cal.tiy(w.turn) != 18:
        return
    rng = w.rng("retaliate", w.turn)
    if rng.random() < tun(w)["retaliate_chance"]:
        w.set_ws("rebel_mark", mark - 1)
        ev = coming(w, "官兵", rng, [w.turn_event()])
        p = pending(w)
        p["size"] = int(p["size"] * 2)
        w.set_ws("troops", p)
        w.event("troops_coming", "官府派兵来追究上回抗兵的事，人数比上回多了一倍。", causes=[ev], important=True)


def ransom_fork(w: World, p) -> str | None:
    """The head of a household whose man was taken this year can buy him back or send someone in his place."""
    conscripts = w.ws("conscripts", {}) or {}
    for cid, c in sorted(conscripts.items()):
        q = w.person(cid)
        if not q["alive"] or q["away_until"] <= w.turn or w.turn - c["turn"] > 3 or q["household"] != p["household"]:
            continue
        if q["id"] == p["id"] or w.is_child(p):
            continue
        t = tun(w)
        return (f"家里的{q['name']}被官兵拉了壮丁：花{cal.cn_num(t['ransom'])}文能把人赎回来，"
                f"或者花{cal.cn_num(t['substitute'])}文雇一个穷人去顶替")
    return None

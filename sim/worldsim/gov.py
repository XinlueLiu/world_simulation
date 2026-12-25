"""官府: how far the county's reach goes into the valley, by the times (trends.json, each stage's "gov").

When the government reaches the village (甲, 乙):
- a 里长 is named each year, in turn among the households with the most land. He answers to the county for
  the land tax: when households cannot pay, he advances it or calls in the county's runners;
- each winter brings 徭役: every household with an able man sends him for a while, or pays to be let off;
  the 里长's own household is spared;
- a household that is robbed can go to the county. It costs money to get a hearing, and the side with more
  money is more likely to win.
In the 乱世 (丙) the county cannot reach the village: no 里长, no corvee, no court, only soldiers passing."""

from __future__ import annotations

from . import cal
from .state import World, floor1


def tun(w: World) -> dict:
    t = {"rotation": 5, "corvee_tiy": 31, "corvee_turns": 3, "corvee_fee": 500, "report_fee": 800,
         "report_fee_share": 0.2, "report_min_money": 2000, "jail_turns": 18, "find_thief": 0.3,
         "lizhang_fine_share": 0.5, "press_share": 1.2, "report_min_loss": 500}
    t.update(w.cfg.get("tunables", {}).get("government", {}))
    return t


def strength(w: World) -> float:
    """0 when the county has no reach here, up to 1 at the height of a dynasty."""
    if w.cfg.get("architecture", 1) < 2 or not w.cfg.get("tunables", {}).get("government"):
        return 0.0
    from . import trend
    s = trend.stage(w)
    return float(s.get("gov", 0)) if s else 0.0


def lizhang(w: World) -> str | None:
    d = w.ws("lizhang")
    if not d or not w.is_person(d["pid"]) or not w.person(d["pid"])["alive"]:
        return None
    return d["pid"]


def _head_man(w: World, aid: str):
    men = sorted((m for m in w.members(aid) if m["gender"] == "M" and 25 <= m["age"] <= 65
                  and m["away_until"] <= w.turn), key=lambda m: (-m["age"], m["id"]))
    return men[0] if men else None


def year_start(w: World) -> None:
    """Each New Year the county names the 里长 for the year, in turn among the households with most land."""
    if cal.tiy(w.turn) != 1:
        return
    from . import refugee
    if strength(w) <= 0:
        if w.ws("lizhang"):
            w.set_ws("lizhang", None)
            w.event("lizhang", "山外乱了，官府管不到山里，里长的差事没人再当。", causes=[w.turn_event()],
                    important=True)
        return
    head = refugee.headman(w)
    skip = w.person(head)["household"] if head else None
    rows = [a for a in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0"
                                     " AND id != 'h_yicang' ORDER BY rice_mu + wheat_mu DESC, id").fetchall()
            if a["id"] != skip and _head_man(w, a["id"])][:tun(w)["rotation"]]
    if not rows:
        return
    acc = rows[(cal.year_of(w.turn) - 1) % len(rows)]
    man = _head_man(w, acc["id"])
    old = lizhang(w)
    w.set_ws("lizhang", {"pid": man["id"], "year": cal.year_of(w.turn)})
    if old == man["id"]:
        return
    w.event("lizhang", f"官府点了{man['name']}当今年的里长，替县里催粮、派徭役。", causes=[w.turn_event()],
            actors=[man["id"]], important=True, data={"household": acc["id"]})


# ---- land tax arrears -------------------------------------------------------------------------

def tax_arrears(w: World, owed: dict[str, int], cause: int) -> None:
    """Households short on the land tax: the 里长 has to see it paid."""
    li = lizhang(w)
    if not li or not owed or strength(w) <= 0:
        return
    w.set_ws("arrears", {"pid": li, "owed": owed, "turn": w.turn, "event": cause})


def arrears_fork(w: World, pid: str) -> str | None:
    a = w.ws("arrears")
    if not a or a["pid"] != pid:
        return None
    parts = "、".join(f"{w.account(h)['name']}差{cal.cn_num(n)}文" for h, n in sorted(a["owed"].items()))
    return (f"官府催田赋：{parts}，没交齐。你是里长，要替县里收齐：自己垫上（他们日后还你），"
            f"还是报给官差下来催逼（抄粮、打人），由你定。你家现钱{cal.cn_num(w.account(w.person(pid)['household'])['money'])}文")


def answer_arrears(w: World, pid: str, way: str, d=None, causes=None) -> int:
    a = w.ws("arrears")
    w.set_ws("arrears", None)
    mine = w.person(pid)["household"]
    total = sum(a["owed"].values())
    if way == "垫上":
        w.transfer(mine, "g_outside", money=total)
        for h, n in sorted(a["owed"].items()):
            w.con.execute("INSERT INTO debts (lender, borrower, principal, balance, rate, due, status, note,"
                          " created_turn, origin_event) VALUES (?,?,?,?,?,?,?,?,?,?)",
                          (mine, h, n, float(n), 0.0, w.turn + 18, "open", "里长垫付田赋", w.turn, a["event"]))
            for m in w.members(h):
                if not w.is_child(m):
                    w.adjust_trust(m["id"], pid, 10)
        return w.event("arrears", f"里长{w.name(pid)}替交不齐田赋的人家垫上了{cal.cn_num(total)}文，"
                       f"约好一年半内还。", causes=(causes or []) + [a["event"]], decision=d, actors=[pid],
                       important=True, data={"way": way, "owed": a["owed"]})
    return _press(w, a, pid, d, causes)


def _press(w: World, a: dict, pid: str | None, d=None, causes=None, fined: int = 0) -> int:
    """The county's runners come for the arrears: they take grain, and beat whoever still cannot pay."""
    price = max(w.price(), 1)
    took, beaten, homes = [], [], []
    for h, n in sorted(a["owed"].items()):
        acc = w.account(h)
        grain = floor1(min(acc["food"], n * tun(w)["press_share"] / price))
        if grain > 0:
            w.transfer(h, "g_outside", food=grain)
            took.append(f"{acc['name']}{cal.cn_dou(grain)}")
        if grain * price < n:
            man = _head_man(w, h) or next((m for m in w.members(h) if not w.is_child(m)), None)
            if man:
                w.con.execute("UPDATE people SET sick = 1 WHERE id = ?", (man["id"],))
                beaten.append(man["name"])
        homes.append(h)
        if pid:
            for m in w.members(h):
                if not w.is_child(m):
                    w.adjust_trust(m["id"], pid, -15)
    text = "县里的官差下乡催田赋" + (f"，拿走{'、'.join(took)}粮" if took else "")
    text += (f"，{'、'.join(beaten)}交不出来挨了板子" if beaten else "") + "。"
    if fined:
        text += f"里长{w.name(pid)}催粮不力，被罚{cal.cn_num(fined)}文。"
    return w.event("gov_press", text, causes=(causes or []) + [a["event"]], decision=d,
                   actors=([pid] if pid else []) + [], important=True,
                   data={"households": homes, "beaten": beaten})


def lapse_arrears(w: World) -> None:
    """A 里长 who neither advances the tax nor calls the runners is blamed: the runners come anyway and he
    pays part of the arrears himself."""
    a = w.ws("arrears")
    if not a or w.turn - a["turn"] < 3:
        return
    w.set_ws("arrears", None)
    pid = a["pid"]
    fined = 0
    if w.is_person(pid) and w.person(pid)["alive"]:
        mine = w.person(pid)["household"]
        fined = min(int(sum(a["owed"].values()) * tun(w)["lizhang_fine_share"]), w.account(mine)["money"])
        if fined:
            w.transfer(mine, "g_outside", money=fined)
    _press(w, a, pid if fined else None, causes=[w.turn_event()], fined=fined)


# ---- corvee -----------------------------------------------------------------------------------

def corvee(w: World) -> None:
    """Each winter the county calls for labour: a man from every household, or money to be let off."""
    if strength(w) <= 0 or cal.tiy(w.turn) != tun(w)["corvee_tiy"]:
        return
    from . import villagers
    t = tun(w)
    fee = t["corvee_fee"]
    li = lizhang(w)
    spared = w.person(li)["household"] if li else None
    paid, sent, men = [], [], []
    for acc in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 AND id != 'h_yicang'"
                             " ORDER BY id").fetchall():
        if acc["id"] == spared:
            continue
        able = sorted((m for m in w.members(acc["id"]) if m["gender"] == "M" and 16 <= m["age"] <= 50
                       and not m["sick"] and m["away_until"] <= w.turn), key=lambda m: (m["age"], m["id"]))
        if not able:
            continue
        if acc["money"] >= fee * 4:
            w.transfer(acc["id"], "g_outside", money=fee)
            paid.append(acc["id"])
        else:
            man = able[-1] if len(able) > 1 else able[0]
            w.con.execute("UPDATE people SET away_until = ? WHERE id = ?", (w.turn + t["corvee_turns"], man["id"]))
            sent.append(acc["id"])
            men.append(man["id"])
    group_paid = 0
    for g in villagers.groups(w) if villagers.enabled(w) else []:
        if g["id"] in ("gv_rich", "gv_small"):
            due = min(int(max(0, g["size"]) / 5 * fee), int(g["money"] * 0.3))
            if due > 0:
                w.transfer(g["id"], "g_outside", money=due)
                group_paid += due
    text = (f"县里派徭役，修路筑堤一个月：有名有姓的人家里{cal.cn_num(len(paid))}户出钱免役，"
            f"{cal.cn_num(len(sent))}户出了人")
    if men:
        text += "（" + "、".join(w.name(m) for m in men[:6]) + ("等" if len(men) > 6 else "") + "）"
    if spared:
        text += f"；里长{w.name(li)}家不出役"
    if group_paid:
        text += f"；其余村民里殷实的出钱{cal.cn_num(group_paid)}文，穷的出人"
    w.event("corvee", text + "。", causes=[w.turn_event()], actors=men[:6], important=True,
            data={"paid": paid, "sent": sent})


# ---- going to the county ----------------------------------------------------------------------

def offer_report(w: World, victim_household: str, offender: str | None, kind: str, cause: int, loss: int,
                 known: bool = True) -> None:
    """After a theft or a raid, a household with money enough may take it to the county."""
    if strength(w) <= 0 or not victim_household or victim_household == "h_yicang":
        return
    acc = w.account(victim_household)
    if acc["money"] < tun(w)["report_min_money"] or not offender or not w.person(offender)["alive"]:
        return
    if loss < tun(w)["report_min_loss"]:
        return  # nobody pays the county's runners to chase a few pecks of grain
    head = _head_man(w, victim_household) or next((m for m in w.members(victim_household) if not w.is_child(m)), None)
    if not head:
        return
    reports = w.ws("reports", {}) or {}
    reports[head["id"]] = {"offender": offender, "victim": victim_household, "kind": kind, "event": cause,
                           "turn": w.turn, "loss": int(loss), "known": known}
    w.set_ws("reports", reports)


def fee_for(w: World, r: dict) -> int:
    t = tun(w)
    return int(t["report_fee"] + r["loss"] * t["report_fee_share"])


def report_fork(w: World, pid: str) -> str | None:
    r = (w.ws("reports", {}) or {}).get(pid)
    if not r:
        return None
    what = {"theft": "偷了东西", "seize": "围了仓"}.get(r["kind"], "欺负了")
    who = w.name(r["offender"]) if r["known"] else "不知是谁"
    other = w.account(w.person(r["offender"])["household"])["money"] if r["known"] else None
    return (f"县里可以告状：家里被{who}{what}（损失约{cal.cn_num(r['loss'])}文）。去县里告状要打点约"
            f"{cal.cn_num(fee_for(w, r))}文，县官管不管、判不判得赢说不准"
            + (f"；对方家里约有{cal.cn_num(other)}文" if other is not None else "；贼是谁还要县里去查")
            + "。告还是不告，由你定")


def answer_report(w: World, pid: str, go: bool, d=None, causes=None) -> int:
    reports = w.ws("reports", {}) or {}
    r = reports.pop(pid)
    w.set_ws("reports", reports)
    base = (causes or []) + [r["event"]]
    if not go:
        return w.event("no_report", f"{w.name(pid)}想了想，没去县里告状。", causes=base, decision=d, actors=[pid])
    t = tun(w)
    mine = r["victim"]
    fee = fee_for(w, r)
    w.transfer(mine, "g_outside", money=fee)
    off = w.person(r["offender"])
    theirs = w.account(off["household"])["money"]
    vm = w.account(mine)["money"]
    chance = strength(w) * (0.35 + 0.65 * vm / max(1, vm + theirs))
    if not r["known"]:
        chance *= t["find_thief"]
    rng = w.rng("county", w.turn, pid)
    if rng.random() >= chance:
        w.adjust_trust(off["id"], pid, -15)
        return w.event("lawsuit", f"{w.name(pid)}花了{cal.cn_num(fee)}文打点，去县里告{off['name'] if r['known'] else '贼'}，"
                       f"县里收了钱，却没派人来。", causes=base, decision=d, actors=[pid],
                       important=True, data={"won": False, "fee": fee})
    back = min(r["loss"], w.account(off["household"])["money"])
    if back:
        w.transfer(off["household"], mine, money=back)
    w.con.execute("UPDATE people SET sick = 1, away_until = max(away_until, ?) WHERE id = ?",
                  (w.turn + t["jail_turns"], off["id"]))
    w.adjust_trust(off["id"], pid, -30)
    text = (f"{w.name(pid)}花了{cal.cn_num(fee)}文打点，去县里告{off['name']}，县官派差拿人：{off['name']}挨了板子，"
            f"关进县牢半年" + (f"，家里赔了{cal.cn_num(back)}文" if back else "") + "。")
    ev = w.event("punish", text, causes=base, decision=d, actors=[off["id"], pid], important=True,
                 data={"kind": "county", "won": True, "fee": fee, "back": back})
    w.new_fact("deed", f"{off['name']}被{w.name(pid)}告到县里，挨了板子坐了牢", subject=off["id"], harm_to=off["id"],
               spread=0.6, source_event=ev)
    return ev


def lapse_reports(w: World) -> None:
    reports = w.ws("reports", {}) or {}
    for pid in sorted(reports):
        if w.turn - reports[pid]["turn"] >= 3 or not w.person(pid)["alive"]:
            reports.pop(pid)
    w.set_ws("reports", reports)

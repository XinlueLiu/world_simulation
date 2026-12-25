"""How much a fork matters, and who answers it.

Each fork gets a score from 0 to 100: its base score from the world's tunables.json, raised or lowered by
the person's situation. Forks at or above the threshold go to the model; the rest are answered by code,
from the person's temperament and, when the same question comes back soon after, from the answer the
model gave last time (so a person keeps to a choice they made). A repeat counts as new again once
something important has happened to the person since, or once their situation has turned: the price, the
household's food, their hunger or an overdue debt has moved past the thresholds in tunables.json.
"""
from __future__ import annotations

from . import cal
from .state import World


KEEP = ("work", "extend_debt")   # decisions to hold off, which a quick repeat follows
# Forks about the household rather than the person: asked of one of its people a turn.
HOUSEHOLD_FORKS = ("债到了要紧的时候", "饿到走投无路", "饿急了", "家里田少人多，冬闲了", "家里田少人多，要不要出山", "家底厚")


def tun(w: World) -> dict:
    t = {"threshold": 50, "repeat_window": 9, "repeat_penalty": 45, "base": {},
         "turned": {"price_rise": 0.4, "famine_price": 1.5, "food_drop": 0.5,
                                                  "food_turns_left": 3}, "granary_price_step": 0.25, "granary_step_points": 10,
         "small_loan_share": 0.1, "small_loan_points": 25, "household_once": True}
    t.update(w.cfg.get("tunables", {}).get("forks", {}))
    return t


def snapshot(w: World, p) -> dict:
    """The numbers a choice rests on: when they move far, the same question is a new one."""
    acc = w.account(p["household"])
    overdue = w.con.execute("SELECT COUNT(*) FROM debts WHERE borrower = ? "
                            "AND status IN ('open','overdue') AND due <= ?", (p["household"], w.turn)).fetchone()[0]
    # The latest mood on record (this turn's row is written after people decide).
    mood = w.con.execute("SELECT mood FROM village WHERE turn <= ? ORDER BY turn DESC LIMIT 1", (w.turn,)).fetchone()
    owed = w.con.execute("SELECT COALESCE(SUM(balance), 0) FROM debts WHERE borrower = ? "
                         "AND status IN ('open','overdue')", (p["household"],)).fetchone()[0]
    return {"price": w.price(), "food": round(acc["food"], 2), "hunger": p["hunger"], "overdue": overdue,
            "mood": mood[0] if mood else None, "owed": round(owed)}


def turned(w: World, p, memo: dict, key: str = "") -> str | None:
    """Why the situation is no longer the one the last answer was given in, or None."""
    then = memo.get("situation")
    if not then:
        return None
    now, t = snapshot(w, p), tun(w)["turned"]
    g = tun(w).get("granary_turned")
    if g and key.startswith("管着公家的粮"):
        # The public grain is asked again only when things have got much worse since the last answer.
        if now["price"] >= then["price"] * (1 + g.get("price_rise", 0.5)):
            return f"米价从{then['price']}涨到{now['price']}"
        if then.get("mood") is not None and now.get("mood") is not None \
                and now["mood"] <= then["mood"] - g.get("mood_drop", 15):
            return f"村里心情从{then['mood']}跌到{now['mood']}"
        return None
    if tun(w).get("match_turned") and key.startswith("到了说亲"):
        # Whether to seek a match does not turn on this month's rice or store: only news to the person (a refusal,
        # someone new in the village) or the end of the repeat window makes it a new question.
        return None
    d = tun(w).get("debt_turned")
    if d and key.startswith("债到了要紧"):
        # A pressing debt is asked again only when it has got worse: another debt fallen due unpaid, or much more
        # owed than when the last answer was given. A lender's reminder or a grace period is not a new question.
        if now["overdue"] > then["overdue"]:
            return "又有债到期没还"
        if then.get("owed") is not None and now["owed"] >= max(1, then["owed"]) * (1 + d.get("owed_rise", 0.5)):
            return f"欠的钱从{then['owed']}文涨到{now['owed']}文"
        return None
    # Only a turn for the worse into hard times counts: a rise to famine prices, a store falling under a few
    # turns' food. The ordinary swing of prices and a store eaten down in the usual way do not.
    if now["price"] >= then["price"] * (1 + t["price_rise"]) and now["price"] >= w.cfg["base_price"] * t["famine_price"]:
        return f"米价从{then['price']}涨到{now['price']}"
    if then["food"] > 0 and now["food"] <= then["food"] * (1 - t["food_drop"]) \
            and now["food"] < w.household_need(p["household"]) * t["food_turns_left"]:
        return f"存粮从{then['food']:.1f}斗降到{now['food']:.1f}斗"
    if now["hunger"] > 0 and then["hunger"] == 0:
        return "开始挨饿"
    if now["overdue"] > then["overdue"]:
        return "又有债到期没还"
    return None


def fresh_memo(w: World, p, key: str) -> dict | None:
    """The last answer to this kind of fork, while it still stands: soon after, with no important news to
    the person and the situation not turned."""
    memo = (w.ws("fork_memo", {}) or {}).get(p["id"], {}).get(key)
    if not memo or w.turn - memo["turn"] > tun(w)["repeat_window"] or turned(w, p, memo, key):
        return None
    quiet = ["hunger", "hire", "rejected", "want_met"]
    debt_news = tun(w).get("debt_news")
    if debt_news and key.startswith("债到了要紧"):
        # Only news about money or grain reopens a debt (a death, illness, a theft, land lost, a creditor at the
        # door); a neighbour asking for help or a baby born does not change what can be done about it.
        news = w.con.execute(f"SELECT 1 FROM events WHERE turn > ? AND important = 1 AND actors LIKE ? "
                             f"AND kind IN ({','.join('?' * len(debt_news))}) LIMIT 1",
                             (memo["turn"], f'%"{p["id"]}"%', *debt_news)).fetchone()
        return None if news else memo
    match_news = tun(w).get("match_news")
    if match_news and key.startswith("到了说亲"):
        # Only news about a match reopens it: a refusal, a wedding or a death close to the person, the bride money
        # saved; falling ill or a neighbour asking for help does not.
        news = w.con.execute(f"SELECT 1 FROM events WHERE turn > ? AND actors LIKE ? "
                             f"AND kind IN ({','.join('?' * len(match_news))}) LIMIT 1",
                             (memo["turn"], f'%"{p["id"]}"%', *match_news)).fetchone()
        return None if news else memo
    if tun(w).get("debt_turned") and key.startswith("债到了要紧"):
        quiet += ["default", "extend", "repay", "borrow", "debt_paid"]  # the debt's own news is judged by turned()
    news = w.con.execute(f"SELECT 1 FROM events WHERE turn > ? AND important = 1 AND actors LIKE ? "
                         f"AND kind NOT IN ({','.join('?' * len(quiet))}) LIMIT 1",
                         (memo["turn"], f'%"{p["id"]}"%', *quiet)).fetchone()
    return None if news else memo


def prefix(reason: str, base: dict) -> str:
    return next((k for k in sorted(base, key=len, reverse=True) if reason.startswith(k)), reason[:8])


def score(w: World, p, reason: str, obs: dict) -> tuple[int, str, list[str]]:
    """The fork's importance, its key and the notes on how the score was reached."""
    t = tun(w)
    key = prefix(reason, t["base"])
    s = t["base"].get(key, 60)
    notes = [f"基础{s}"]
    acc = w.account(p["household"])
    need = obs["household"]["need_per_turn"]

    def adj(n, why):
        nonlocal s
        s += n
        notes.append(f"{why}{n:+d}")

    if key.startswith("债"):
        mine = [d for d in obs["debts"] if d["role"] == "欠债"]
        theirs = [d for d in obs["debts"] if d["role"] != "欠债"]
        if mine and all(d["balance"] <= acc["money"] for d in mine) and not theirs:
            adj(-30, "钱够还")
        elif theirs and not mine and sum(d["balance"] for d in theirs) <= acc["money"] * t["small_loan_share"]:
            adj(-t["small_loan_points"], "别人欠的是小数目")
    elif key.startswith("饿"):
        if acc["food"] >= need * 2:
            adj(-50, "家里已经有粮")
    elif key.startswith("到了说亲"):
        if not any(k["trust"] >= 20 and not k["married"] and k["relation"] not in ("父女", "母女", "父子", "母子")
                   for k in obs["people_you_know"]):
            adj(-20, "眼前没有合适的人")
    elif key.startswith("家里田少人多，冬闲了"):
        from . import land
        able = [m for m in w.members(p["household"]) if not w.is_child(m) and not m["sick"]]
        if len(able) < 2 and acc["money"] < land.HIRE_PER_MU:
            adj(-40, "开不动也雇不起")
        if acc["young_turn"] and w.turn - acc["young_turn"] < 12:
            adj(-40, "这个冬天已经开过")
    elif key.startswith("家里田少人多，要不要出山") or key.startswith("想走出山去"):
        if acc["money"] > 5000:
            adj(-40, "家底厚，不缺这份工钱")
    elif key.startswith("家底厚"):
        adults = sorted((m for m in w.members(p["household"]) if not w.is_child(m)), key=lambda m: (-m["age"], m["id"]))
        if adults and adults[0]["id"] != p["id"] and (p["gender"] == "F" or t.get("elder_decides")):
            adj(-25, "家里的大主意不归自己拿")  # a son-in-law or a grown son does not decide while the head lives
    steps = 0
    if key.startswith("管着公家的粮"):
        steps = int((obs["price"] / w.cfg["base_price"] - 1.5) / t["granary_price_step"])
        if steps > 0:
            adj(steps * t["granary_step_points"], "米价越涨越高")
    memo = (w.ws("fork_memo", {}) or {}).get(p["id"], {}).get(key)
    if memo and fresh_memo(w, p, key):
        adj(-t["repeat_penalty"] - (steps * t["granary_step_points"] if key.startswith("管着公家的粮")
                                    and t.get("granary_turned") and steps > 0 else 0), "同一件事刚拿过主意")
    elif memo and turned(w, p, memo, key):
        notes.append(turned(w, p, memo, key))
    return max(0, min(100, s)), key, notes


def remember(w: World, pid: str, key: str, decision: dict) -> None:
    """Keep the model's answer to this kind of fork, and the situation it was given in, so a quick repeat
    in the same situation can follow it."""
    memo = w.ws("fork_memo", {}) or {}
    memo.setdefault(pid, {})[key] = {"turn": w.turn, "situation": snapshot(w, w.person(pid)), "decision": {k: decision.get(k) for k in
                                                                ("action", "args", "reason", "expected_gain",
                                                                 "risk", "rejected_alternative")}}
    w.set_ws("fork_memo", memo)


def rule_answer(w: World, p, key: str, obs: dict) -> dict:
    """Code's answer to a fork that is not worth asking about: keep to the last answer, or act in character."""
    from . import habits
    from .actions import ACTIONS
    memo = fresh_memo(w, p, key)
    if memo and not key.startswith("饿") and memo["decision"].get("action") in KEEP:
        # Keep to a decision to hold off (not to marry yet, not to leave, to wait on a debtor); an act such
        # as a proposal or a request is not simply tried again: the habits below decide afresh.
        d = dict(memo["decision"])
        if d.get("action") in ACTIONS and not ACTIONS[d["action"]].check(w, p["id"], d.get("args") or {}):
            d["reason"] = f"和{cal.label(memo['turn'], False)}拿的主意一样：{d.get('reason', '')}"
            d["evidence"] = []
            d["by"] = "code"
            return d
    from . import shop
    if key.startswith(shop.STANCE_KEY):
        s = shop.default_stance(w, p["household"])
        return habits._decision("price_stance", {k: s[k] for k in ("level", "floor", "kin_off", "friend_off", "credit",
                                                                   "credit_cap", "work")},
                                "照自家一向的做法卖", "生意照做")
    if key.startswith("债"):
        acc = w.account(p["household"])
        for debt in obs["debts"]:
            if debt["role"] == "欠债" and debt["balance"] <= acc["money"]:
                return habits._decision("repay", {"debt": str(debt["id"]), "amount": debt["balance"]},
                                        "钱够，到期就还上", "不欠人家的")
    if key.startswith("饿") and p["sick"]:
        return habits._decision("see_doctor", {}, "家里有粮了，先把饿出来的病治好", "把病养好")
    return habits.routine(w, p, obs)

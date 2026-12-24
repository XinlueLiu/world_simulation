"""How much a fork matters, and who answers it.

Each fork gets a score from 0 to 100: its base score from the world's tunables.json, raised or lowered by
the person's situation. Forks at or above the threshold go to the model; the rest are answered by code,
from the person's temperament and, when the same question comes back soon after, from the answer the
model gave last time (so a person keeps to a choice they made). A repeat counts as new again once
something important has happened to the person since.
"""
from __future__ import annotations

from . import cal
from .state import World


KEEP = ("work", "extend_debt")   # decisions to hold off, which a quick repeat follows


def tun(w: World) -> dict:
    t = {"threshold": 50, "repeat_window": 9, "repeat_penalty": 45, "base": {}}
    t.update(w.cfg.get("tunables", {}).get("forks", {}))
    return t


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
        if adults and adults[0]["id"] != p["id"] and p["gender"] == "F":
            adj(-25, "家里的大主意不归自己拿")
    memo = (w.ws("fork_memo", {}) or {}).get(p["id"], {}).get(key)
    if memo and w.turn - memo["turn"] <= t["repeat_window"]:
        news = w.con.execute("SELECT 1 FROM events WHERE turn > ? AND important = 1 AND actors LIKE ? "
                             "AND kind NOT IN ('hunger','hire','rejected','want_met') LIMIT 1",
                             (memo["turn"], f'%"{p["id"]}"%')).fetchone()
        if not news:
            adj(-t["repeat_penalty"], "同一件事刚拿过主意")
    return max(0, min(100, s)), key, notes


def remember(w: World, pid: str, key: str, decision: dict) -> None:
    """Keep the model's answer to this kind of fork, so a quick repeat can follow it."""
    memo = w.ws("fork_memo", {}) or {}
    memo.setdefault(pid, {})[key] = {"turn": w.turn, "decision": {k: decision.get(k) for k in
                                                                ("action", "args", "reason", "expected_gain",
                                                                 "risk", "rejected_alternative")}}
    w.set_ws("fork_memo", memo)


def rule_answer(w: World, p, key: str, obs: dict) -> dict:
    """Code's answer to a fork that is not worth asking about: keep to the last answer, or act in character."""
    from . import habits
    from .actions import ACTIONS
    memo = (w.ws("fork_memo", {}) or {}).get(p["id"], {}).get(key)
    if memo and w.turn - memo["turn"] <= tun(w)["repeat_window"] and not key.startswith("饿") \
            and memo["decision"].get("action") in KEEP:
        # Keep to a decision to hold off (not to marry yet, not to leave, to wait on a debtor); an act such
        # as a proposal or a request is not simply tried again: the habits below decide afresh.
        d = dict(memo["decision"])
        if d.get("action") in ACTIONS and not ACTIONS[d["action"]].check(w, p["id"], d.get("args") or {}):
            d["reason"] = f"和{cal.label(memo['turn'], False)}拿的主意一样：{d.get('reason', '')}"
            d["evidence"] = []
            d["by"] = "code"
            return d
    if key.startswith("债"):
        acc = w.account(p["household"])
        for debt in obs["debts"]:
            if debt["role"] == "欠债" and debt["balance"] <= acc["money"]:
                return habits._decision("repay", {"debt": str(debt["id"]), "amount": debt["balance"]},
                                        "钱够，到期就还上", "不欠人家的")
    if key.startswith("饿") and p["sick"]:
        return habits._decision("see_doctor", {}, "家里有粮了，先把饿出来的病治好", "把病养好")
    return habits.routine(w, p, obs)

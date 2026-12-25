"""Decisions: pick the key people, show each only what they know, ask the model, and let code
refuse anything they cannot afford, cannot reach, or would only do on facts they do not know.
Hostile actions must also pass the 降智 test."""

from __future__ import annotations

import hashlib
import json

from . import cal
from .actions import ACTIONS
from .db import jdump
from . import bio, land, mood, psyche, scales
from .nature import mind
from .state import World

SYSTEM_PROMPT = """你在为一个与世隔绝的小山村里的一个人做本旬（十天）的决定。
你只知道输入里给出的东西：这个人的处境、家里的钱粮、欠债、认识的人和知道的消息。不要用输入以外的任何信息。
从“可选行动”里选一个，只回一个 JSON 对象，不要别的文字。格式：
{"action": "行动名", "args": {参数}, "evidence": ["这个决定所依据的消息编号"],
 "reason": "为什么这么做", "expected_gain": {"serves_want": true或false, "text": "预期得到什么"},
 "risk": {"text": "有什么风险", "facts": ["据以判断风险的消息编号"]},
 "rejected_alternative": {"action": "考虑过但没选的行动名", "args": {参数}, "why": "为什么没选"}}
规则：负担不起、到不了、或基于他不知道的事的行动会被驳回。
敌对行动（逼债、散布伤人的消息、揭人秘密、囤粮、摊派）还必须：服务于他自己的心愿；风险引用他确实知道的消息；
替代方案是一个他负担得起、到得了、不伤人的行动；符合他的性格或过往行为。
【底色】写的是这个人的往事、脾气、看重什么和亲故，决定要合乎这个人的底色。
【算账和性子】说这个人算账清不清楚、做事理不理性：算账糊涂的人看到的数是大概的，也会弄错先后；
不太理性的人有时凭一时性子做事。【劲头】高的时候更容易做出平时不做的事。照着这个人的样子做决定，不必替他算到最优。"""


# ---- who decides this turn --------------------------------------------------------------------

def prompt_tun(w: World) -> dict:
    return (w.cfg.get("tunables", {}).get("prompt") or {}) if w.cfg.get("architecture", 1) >= 2 else {}


def routine_tun(w: World) -> dict:
    return w.cfg.get("tunables", {}).get("routine") or {}


def select_key_people(w: World) -> list[tuple[str, list[int]]]:
    """Up to max_key_people adults, most pressed first. Returns (person, trigger events)."""
    t = w.turn
    rng = w.rng("select", t)
    price = w.price()
    scored = []
    last_important = w.con.execute("SELECT id, actors FROM events WHERE turn = ? AND important = 1",
                                   (t - 1,)).fetchall()
    from . import refugee
    refugee_wait = refugee.pending(w)
    refugee_wait = refugee_wait if refugee_wait and refugee_wait["answer"] is None else None
    refugee_headman = refugee.headman(w) if refugee_wait else None
    from . import match, unrest
    proposals = match.pending(w)
    cases = w.ws("cases", {}) or {}
    gov_wait = {pid: r["event"] for pid, r in (w.ws("reports", {}) or {}).items()}
    if w.ws("arrears"):
        gov_wait[w.ws("arrears")["pid"]] = w.ws("arrears")["event"]
    from . import troops
    troop_wait = troops.pending(w)
    troop_wait = troop_wait if troop_wait and troop_wait["answer"] is None else None
    skip_away = w.cfg.get("architecture", 1) >= 2 and routine_tun(w).get("skip_away")
    for p in w.people():
        if p["age"] < w.cfg["min_decision_age"]:
            continue
        if skip_away and p["away_until"] > t:
            continue  # working outside the mountains or on the road: nothing to decide in the village this turn
        acc = w.account(p["household"])
        need = w.household_need(p["household"])
        score, triggers = 0.0, []
        for d in w.con.execute("SELECT * FROM debts WHERE borrower = ? AND status IN ('open','overdue')",
                               (p["household"],)):
            if d["status"] == "overdue" or d["due"] - t <= 3:
                score += 5
                triggers.append(d["origin_event"])
        for d in w.con.execute("SELECT * FROM debts WHERE lender = ? AND status = 'overdue'", (p["household"],)):
            if w.controls(p["id"], d["lender"]):
                score += 2
                triggers.append(d["origin_event"])
        if p["hunger"]:
            score += 4
        if acc["food"] < need * 2 and acc["money"] < price * need * 2:
            score += 3
        if p["sick"] or any(m["sick"] for m in w.members(p["household"])):
            score += 3
        for e in last_important:
            if f'"{p["id"]}"' in e["actors"]:
                score += 2
                triggers.append(e["id"])
                break
        want = json.loads(p["want"])
        if want["category"] == "love" and not p["spouse"]:
            score += 2
        if w.con.execute("SELECT 1 FROM factions WHERE head = ?", (p["id"],)).fetchone():
            score += 1
        if p["id"] == refugee_headman and refugee_wait:
            score += 100  # people are waiting at the pass for the village's answer
            triggers.append(refugee_wait["event"])
        if unrest.fork_hoarder(w, p):
            score += 50  # the village is talking about this household's full store
        if troop_wait and p["id"] == refugee.headman(w):
            score += 100  # soldiers are on their way
            triggers.append(troop_wait["event"])
        if gov_wait.get(p["id"]):
            score += 100
            triggers.append(gov_wait[p["id"]])
        if p["id"] in cases:
            score += 100  # a case waits for this elder's judgement
            triggers.append(cases[p["id"]]["event"])
        if acc["seller"]:
            from . import shop
            if shop.stance_fork(w, p):
                score += 100  # time for the shop head to settle how to sell this season
        if p["id"] in proposals:
            score += 100  # a family waits for an answer to a second proposal
            triggers.append(proposals[p["id"]]["event"])
        score += rng.random() * 2.5
        scored.append((-score, p["id"], sorted({x for x in triggers if x})))
    scored.sort()
    return [(pid, trig) for _, pid, trig in scored[: w.cfg["max_key_people"]]]


# ---- what they know -------------------------------------------------------------------------

def observation(w: World, pid: str) -> dict:
    p = w.person(pid)
    acc = w.account(p["household"])
    t = w.turn
    weather = w.weather()
    want, fear = json.loads(p["want"]), json.loads(p["fear"])
    secret = w.fact(p["secret"]) if p["secret"] else None
    debts = []
    for d in w.con.execute("SELECT * FROM debts WHERE (borrower = ? OR lender = ?) AND status IN ('open','overdue')"
                           " ORDER BY id", (p["household"], p["household"])):
        mine = d["borrower"] == p["household"]
        grain = (w.ws("shecang_grain", {}) or {}).get(str(d["id"])) if d["note"] == "社仓借粮" else None
        debts.append({"id": d["id"], "role": "欠债" if mine else "债主",
                      "other": w.name(d["lender"] if mine else d["borrower"]),
                      "balance": round(d["balance"]), "due": cal.label(d["due"]), "status": d["status"],
                      "due_in_turns": d["due"] - t, "grain": grain})
    known = []
    for q in w.people():
        if q["id"] == pid or not w.knows_person(pid, q["id"]):
            continue
        rel = w.con.execute("SELECT kind, trust FROM relationships WHERE a = ? AND b = ?", (pid, q["id"])).fetchone()
        known.append({"id": q["id"], "name": q["name"], "age": q["age"], "gender": q["gender"], "job": q["job"],
                      "where": q["location"], "relation": rel["kind"] if rel else "",
                      "trust": rel["trust"] if rel else 0, "married": bool(q["spouse"]), "sick": bool(q["sick"]),
                      "household": q["household"], "feels": _feels(w.trust(q["id"], pid))})
        if prompt_tun(w).get("mark_people"):
            from .actions import _eligible
            known[-1]["no_match"] = not q["spouse"] and not w.is_child(q) and not _eligible(w, q)
            known[-1]["own_kin"] = bool(prompt_tun(w).get("mark_kin")) and not q["spouse"] and not w.is_child(q) and (
                (p["father"] and q["father"] == p["father"]) or (p["mother"] and q["mother"] == p["mother"]))
            known[-1]["unreachable"] = not w.can_reach(pid, q["location"])
    known.sort(key=lambda k: (-abs(k["trust"]), k["id"]))
    facts = w.known_facts(pid)
    facts = sorted(facts, key=lambda f: (f["kind"] != "secret", -f["created_turn"], f["id"]))[:30]
    places = [r["id"] for r in w.con.execute("SELECT id FROM places ORDER BY id")]
    recent = w.con.execute(
        "SELECT summary FROM events WHERE turn >= ? AND (important = 1 OR kind = 'refused') AND actors LIKE ?"
        " ORDER BY id DESC LIMIT 5", (t - 2, f'%"{pid}"%')).fetchall()
    news = w.con.execute(
        "SELECT summary, actors FROM events WHERE turn >= ? AND kind IN ('death', 'marriage', 'birth', 'want_met',"
        " 'venture', 'return', 'granary_open', 'hire', 'build') ORDER BY id DESC LIMIT 12", (t - 3,)).fetchall()
    news = [n["summary"] for n in news
            if f'"{pid}"' not in n["actors"] and any(w.is_person(a) and w.knows_person(pid, a)
                                                    for a in json.loads(n["actors"] or "[]"))][:4]
    controls = [a["id"] for a in w.con.execute("SELECT id, controllers FROM accounts WHERE kind = 'household'"
                                               " AND closed = 0 ORDER BY id")
                if pid in json.loads(a["controllers"])]
    return {
        "turn": t, "when": cal.label(t),
        "you": {"id": pid, "name": p["name"], "age": p["age"], "gender": p["gender"], "job": p["job"],
                "traits": json.loads(p["traits"]), "want": want, "fear": fear,
                "secret": secret["text"] if secret else None, "where": p["location"], "home": p["home"],
                "work_place": p["work_place"], "sick": bool(p["sick"]), "hunger": p["hunger"],
                "spouse": w.name(p["spouse"]) if p["spouse"] else None, "spouse_id": p["spouse"]},
        "household": {"id": acc["id"], "name": acc["name"], "food": round(acc["food"], 1), "money": acc["money"],
                      "need_per_turn": round(w.household_need(acc["id"]), 2), "seller": bool(acc["seller"]),
                      "members": [m["name"] for m in w.members(acc["id"])],
                      "land_mu": acc["rice_mu"] + acc["wheat_mu"], "young_mu": acc["young_mu"],
                      **({"rice_mu": acc["rice_mu"], "wheat_mu": acc["wheat_mu"]} if prompt_tun(w).get("split_fields")
                         else {}),
                      "young_share": land.young_share(w, acc) if acc["young_mu"] > 0 else 0,
                      "young_since": cal.label(acc["young_turn"]) if acc["young_mu"] > 0 else None},
        "also_controls": [{"id": c, "name": w.name(c), "food": round(w.account(c)["food"], 1),
                           "money": w.account(c)["money"]} for c in controls],
        "price": w.price(), "weather": weather["label"], "pass_open": bool(weather["pass_open"]),
        "mountain_open": bool(weather["mountain_open"]),
        "village_mood": w.con.execute("SELECT mood FROM village WHERE turn <= ? ORDER BY turn DESC LIMIT 1",
                                      (t,)).fetchone()["mood"] if t > 1 else 60,
        "home_mood": mood.of(w, p["household"]),
        "debts": debts,
        "people_you_know": known[:20],
        "facts": [{"id": f["id"], "text": f["text"], "kind": f["kind"],
                   "about": f["subject"], "harmful_to": f["harm_to"]} for f in facts],
        "errand_places": [pl for pl in places if w.can_reach(pid, pl)],
        "travel_places": [pl for pl in places if pl != p["location"]
                          and (w.path_days(p["location"], pl) or 99) <= w.cfg["days_per_turn"]],
        "recent": [r["summary"] for r in recent],
        "news": news,
        "ledger": _ledger(w, acc["id"], t - 1),
        "numeracy": p["numeracy"], "money_sense": mind.money_sense_text(p),
        "plan": psyche.plan_text(w, p), "drive": mind.drive_label(p["drive"]),
        "my_recent": [{"turn": r["turn"], "action": json.loads(r["parsed"]).get("action"),
                       "fact": (json.loads(r["parsed"]).get("args") or {}).get("fact"), "status": r["status"],
                       "why": json.loads(r["reasons"])[0]["text"] if r["status"] == "rejected" else ""}
                      for r in w.con.execute("SELECT turn, parsed, status, reasons FROM decisions WHERE person = ?"
                                             " AND parsed IS NOT NULL ORDER BY id DESC LIMIT 6", (pid,))],
    }


def _ledger(w: World, aid: str, turn: int) -> list[tuple[str, int, float]]:
    return [(r["phase"], r["money"], round(r["food"], 1)) for r in w.con.execute(
        "SELECT phase, money, food FROM flows WHERE turn = ? AND account = ? ORDER BY phase", (turn, aid))]


def _ledger_text(obs: dict) -> str:
    """Last turn's comings and goings, as clearly as this person keeps accounts."""
    rows = [r for r in obs["ledger"] if r[1] or r[2]]
    if not rows:
        return ""
    n = obs["numeracy"]
    if n == 2:
        parts = []
        for phase, money, food in rows:
            bits = ([f"{'+' if money > 0 else ''}{money}文"] if money else []) + \
                   ([f"{'+' if food > 0 else ''}{food}斗"] if food else [])
            parts.append(f"{phase}{'、'.join(bits)}")
        return "【上一旬家里的进出】" + "；".join(parts) + "。"
    money_in = sum(m for _, m, _ in rows if m > 0)
    money_out = -sum(m for _, m, _ in rows if m < 0)
    food_out = -sum(f for _, _, f in rows if f < 0)
    if n == 1:
        return (f"【上一旬家里的进出，大概】进了{_rough(money_in)}文，出了{_rough(money_out)}文，"
                f"粮少了{_rough(food_out, dou=True)}。")
    return "【上一旬家里的进出】说不清，只觉得" + ("钱不经花" if money_out > money_in else "手头还过得去") + "。"


def _rough(x: float, dou: bool = False) -> str:
    if dou:
        return "一点" if x < 1 else f"{cal.cn_num(int(x))}斗多"
    if x < 50:
        return "几十" if x >= 10 else "几"
    step = 100 if x < 2000 else 1000
    return f"{cal.cn_num(int(x // step * step))}多"


PLACE_NAMES = {}


def _place(w: World, pid: str) -> str:
    return w.name(pid)


def action_list() -> str:
    out = []
    for name, s in ACTIONS.items():
        args = "，".join(f"{k}（{v}）" for k, v in s.args.items()) or "无参数"
        hostile = "【敌对】" if s.serves else ""
        out.append(f"- {name}：{s.label}。参数：{args}{hostile}")
    return "\n".join(out)


def system_prompt() -> str:
    return SYSTEM_PROMPT + "\n\n可选行动（标【敌对】的在用来伤人时算敌对行动）：\n" + action_list()


def _amount(obs: dict, x, dou: bool = False) -> str:
    """Exact for careful people; for the muddled, only roughly."""
    if obs["numeracy"] >= 1 or x == 0:
        return f"{x}斗" if dou else f"{x}文"
    return f"大约{_rough(x, dou=True)}" if dou else f"大约{_rough(x)}文"


def _feels(trust: int) -> str:
    """How someone seems to treat you, as anyone in a small village can tell."""
    return "待你亲厚" if trust >= 40 else "待你还好" if trust >= 10 else "待你一般" if trust > -10 else "待你冷淡"


def field_text(hh: dict) -> str:
    """The household's land as its people think of it: ripe fields, and new fields not yet ripe."""
    if hh.get("wheat_mu") is not None and hh.get("wheat_mu"):
        ripe = f"水田{hh['rice_mu']:g}亩、麦地{hh['wheat_mu']:g}亩"
        if not hh.get("young_mu"):
            return ripe
        return (f"{ripe}，另有新开荒地{hh['young_mu']}亩（{hh['young_since']}开的，"
                f"还没熟，收成约平常的{round(hh['young_share'] * 10)}成，还不能卖）")
    if not hh.get("young_mu"):
        return f"田{hh['land_mu']}亩"
    return (f"熟田{hh['land_mu']}亩，另有新开荒地{hh['young_mu']}亩（{hh['young_since']}开的，"
            f"还没熟，收成约平常的{round(hh['young_share'] * 10)}成）")


def render_text(w: World, obs: dict) -> str:
    """The person's situation as plain Chinese text: this is exactly what a language model sees."""
    you, hh = obs["you"], obs["household"]
    g = "男" if you["gender"] == "M" else "女"
    health = "生病" if you["sick"] else "无恙"
    if you["hunger"]:
        health += f"，已挨饿{you['hunger']}旬"
    lines = [f"【时间】{obs['when']}",
             f"【你】{you['name']}（{you['id']}），{g}，{you['age']}岁，{you['job']}。性格：{'、'.join(you['traits'])}。"
             f"人在{w.name(you['where'])}，家在{w.name(you['home'])}，干活在{w.name(you['work_place'])}。身体：{health}。"
             f"配偶：{you['spouse'] or '无'}。",
             f"心愿：{you['want']['text']}（类别 {you['want']['category']}）。恐惧：{you['fear']['text']}。"
             f"秘密：{you['secret'] or '无'}。",
             _background_line(w, you["id"]),
             bio.text(w, you["id"]) if w.cfg.get("architecture", 1) >= 2 else "",
             f"【算账和性子】{obs['money_sense']}。【眼下打算】{obs['plan']}。【劲头】{obs['drive']}。",
             f"【家里】{hh['name']}（{hh['id']}）：存粮{_amount(obs, hh['food'], True)}，现钱{_amount(obs, hh['money'])}，"
             f"全家每旬吃{hh['need_per_turn']}斗，"
             f"{field_text(hh)}。家人：{'、'.join(hh['members'])}。" + ("家里卖粮。" if hh["seller"] else "")]
    for c in obs["also_controls"]:
        lines.append(f"你还管着{c['name']}（{c['id']}）：存粮{c['food']}斗，现钱{c['money']}文。")
    lines.append(f"【村里】米价每斗{obs['price']}文；天气{obs['weather']}；山口{'开着' if obs['pass_open'] else '封着'}；"
                 f"去山神庙的山路{'通' if obs['mountain_open'] else '不通'}；其余村民心情{obs['village_mood']}/100"
                 + (f"；你家心情{obs['home_mood']}/100" if mood.enabled(w) else "") + "。")
    if w.cfg.get("architecture", 1) >= 2:
        lines.append(scales.outside_text(w))
    if obs["debts"]:
        lines.append("【债务】")
        for d in obs["debts"]:
            who = f"你家欠{d['other']}" if d["role"] == "欠债" else f"{d['other']}欠你家"
            state = "已过期" if d["status"] == "overdue" else f"还有{d['due_in_turns']}旬到期"
            if d.get("grain") is not None and w.cfg.get("architecture", 1) >= 2:
                # A 社仓 loan is grain lent and grain paid back after the harvest, not money.
                lines.append(f"- 债务编号 {d['id']}：{who}社仓的借粮，秋后要还{cal.cn_dou(d['grain'])}粮，"
                             f"{d['due']}到期（{state}）")
            else:
                lines.append(f"- 债务编号 {d['id']}：{who}{d['balance']}文，{d['due']}到期（{state}）")
    ledger = _ledger_text(obs)
    if ledger:
        lines.append(ledger)
    lines = [x for x in lines if x]
    lines.append("【认识的人】编号 名字 年龄 职业 关系 你对他的信任 他待你如何 在哪")
    for k in obs["people_you_know"][:10]:
        extra = ("，有配偶" if k["married"] else "，单身") + ("，生病" if k["sick"] else "")
        extra += ("，自家兄弟姐妹，不能议亲" if k.get("own_kin") else "，不在议亲的年纪" if k.get("no_match") else "") + ("，这一旬见不着" if k.get("unreachable") else "")
        lines.append(f"- {k['id']} {k['name']} {k['age']}岁 {k['job']} {k['relation'] or '相识'} 信任{k['trust']} {k['feels']} "
                     f"在{w.name(k['where'])}{extra}")
    lines.append("【你知道的消息】编号：内容")
    for f in obs["facts"][:10]:
        harm = f"（对{w.name(f['harmful_to'])}不利）" if f["harmful_to"] else ""
        lines.append(f"- {f['id']}：{f['text']}{harm}")
    lines.append(f"【这一旬能去办事的地方】{'、'.join(w.name(p) + '(' + p + ')' for p in obs['errand_places'])}")
    if obs["travel_places"]:
        lines.append(f"【一旬内能走到的地方】{'、'.join(w.name(p) + '(' + p + ')' for p in obs['travel_places'])}")
    if obs["recent"]:
        lines.append("【最近和你有关的事】" + "；".join(obs["recent"][:4]))
    if obs.get("news"):
        lines.append("【村里最近的大事】" + "；".join(obs["news"]))
    if obs["my_recent"]:
        lines.append("【你最近的决定】" + "；".join(
            f"{cal.label(r['turn'], False)} {r['action']}{'（被拦下：' + r['why'] + '）' if r['status'] == 'rejected' else ''}"
            for r in obs["my_recent"][:4]))
    if obs.get("fork") and obs["fork"] != "每个人都问模型":
        lines.append(f"【这一旬要拿主意的事】{obs['fork']}")
    return "\n".join(lines)


def _background_line(w: World, pid: str) -> str:
    bg = json.loads(w.person(pid)["background"] or "{}")
    if not bg:
        return ""
    parts = [f"{label}：{bg[k]}" for k, label in (("past", "往事"), ("temper", "脾气"), ("values", "看重"),
                                                 ("ties", "亲故")) if bg.get(k)]
    return "【底色】" + "。".join(parts) + "。"


def build_prompt(w: World, obs: dict) -> tuple[str, str, str]:
    system = system_prompt()
    user = render_text(w, obs)
    sha = hashlib.sha256((system + "\n" + user).encode()).hexdigest()
    return system, user, sha


# ---- checking a reply ---------------------------------------------------------------------

def parse_reply(text: str):
    """Pull the JSON object out of a reply. Returns (dict, None) or (None, error)."""
    if not isinstance(text, str):
        return None, "回复不是文字"
    s = text.strip()
    if s.startswith("```"):
        s = s.strip("`")
        s = s[s.find("{"):]
    start, end = s.find("{"), s.rfind("}")
    if start < 0 or end < start:
        return None, "回复里没有 JSON"
    try:
        obj = json.loads(s[start:end + 1])
    except json.JSONDecodeError as e:
        return None, f"JSON 解析失败：{e.msg}"
    if not isinstance(obj, dict):
        return None, "JSON 不是对象"
    return obj, None


def _shape_problems(d: dict) -> list[str]:
    out = []
    if not isinstance(d.get("action"), str):
        out.append("缺少 action")
    if not isinstance(d.get("args", {}), dict):
        out.append("args 不是对象")
    if not isinstance(d.get("reason"), str) or not d.get("reason"):
        out.append("缺少理由")
    g = d.get("expected_gain")
    if not isinstance(g, dict) or not isinstance(g.get("text"), str):
        out.append("缺少预期收益")
    r = d.get("risk")
    if not isinstance(r, dict) or not isinstance(r.get("text"), str) or not isinstance(r.get("facts", []), list):
        out.append("缺少风险")
    alt = d.get("rejected_alternative")
    if not isinstance(alt, dict) or not isinstance(alt.get("action"), str) or not isinstance(alt.get("args", {}), dict):
        out.append("缺少被否决的替代方案")
    if not isinstance(d.get("evidence", []), list):
        out.append("evidence 不是列表")
    return out


def zhi_test(w: World, pid: str, d: dict) -> dict:
    """The four-part 降智 test for a hostile action. Each part returns ok and a note."""
    spec = ACTIONS[d["action"]]
    want = w.want(pid)
    gain = d.get("expected_gain") or {}
    risk = d.get("risk") or {}
    alt = d.get("rejected_alternative") or {}
    checks = {}

    ok = bool(gain.get("serves_want")) and want["category"] in spec.serves
    checks["gain"] = {"ok": ok, "note": f"心愿类别“{want['category']}”" + ("对得上" if ok else "和这个行动对不上")}

    rf = [f for f in risk.get("facts", []) if isinstance(f, str)]
    unknown = [f for f in rf if not w.knows(pid, f)]
    ok = bool(rf) and not unknown
    checks["risk"] = {"ok": ok, "note": "风险没有引用任何他知道的消息" if not rf else
                      (f"风险引用了他不知道的消息{unknown}" if unknown else "风险依据他知道的消息")}

    alt_name = alt.get("action")
    alt_spec = ACTIONS.get(alt_name)
    note, ok = "", False
    if alt_spec is None or alt_name == d["action"]:
        note = "替代方案不是另一个可选行动"
    elif alt_spec.hostile(w, pid, alt.get("args", {})):
        note = "替代方案本身也是敌对行动"
    elif not alt.get("why"):
        note = "没说为什么否决替代方案"
    else:
        probs = alt_spec.check(w, pid, alt.get("args", {}))
        ok = not probs
        note = "替代方案可行" if ok else "替代方案他其实做不到：" + probs[0]["text"]
    checks["alternative"] = {"ok": ok, "note": note}

    traits = set(w.traits(pid))
    prior = w.con.execute("SELECT 1 FROM decisions WHERE person = ? AND status = 'accepted' AND parsed LIKE ?",
                          (pid, f'%"action":"{d["action"]}"%')).fetchone()
    ok = bool(traits & spec.traits) or bool(prior)
    checks["consistency"] = {"ok": ok, "note": ("性格里有" + "、".join(sorted(traits & spec.traits))) if traits & spec.traits
                             else ("以前做过同样的事" if prior else "性格和过往都不像会这么做")}
    return checks


def validate(w: World, pid: str, d: dict) -> tuple[list[dict], dict]:
    """Return (problems, 降智 checks). No problems means the action goes ahead."""
    probs: list[dict] = [{"tag": "invalid", "text": s} for s in _shape_problems(d)]
    if probs:
        return probs, {}
    spec = ACTIONS.get(d["action"])
    if spec is None:
        return [{"tag": "invalid", "text": f"没有这个行动：{d['action']}"}], {}
    for fid in d.get("evidence", []):
        f = w.fact(fid)
        if f is None:
            probs.append({"tag": "invalid", "text": f"没有这条消息：{fid}"})
        elif not w.knows(pid, fid):
            probs.append({"tag": "knowledge", "text": f"{w.name(pid)}并不知道“{f['text']}”"})
    for p in spec.check(w, pid, d.get("args", {})):
        if p not in probs:
            probs.append(p)
    checks = {}
    if not probs and spec.hostile(w, pid, d.get("args", {})):
        checks = zhi_test(w, pid, d)
        for name, c in checks.items():
            if not c["ok"]:
                probs.append({"tag": "降智", "text": {"gain": "收益", "risk": "风险", "alternative": "替代方案",
                                                     "consistency": "一致性"}[name] + "：" + c["note"]})
    return probs, checks


def decide_all(w: World, model) -> set[str]:
    """Pick this turn's key people. Ordinary turns are decided by code from temperament and situation;
    real forks go to the model, all of a turn's forks in one batch. Then check and resolve in order."""
    from . import habits
    from .nature.decide import estimate_tokens, record_usage
    acted = set()
    te = w.turn_event()
    mode = w.cfg.get("decision_mode", "forks")
    pending, forks = [], []
    system = system_prompt()
    from . import importance
    arch2 = w.cfg.get("architecture", 1) >= 2
    fork_keys: dict[str, str] = {}
    fork_reasons: dict[str, str] = {}
    household_forks: set[tuple[str, str]] = set()
    buyers: dict[tuple, str] = {}
    ruled = 0
    for pid, triggers in select_key_people(w):
        obs = observation(w, pid)
        p = w.person(pid)
        why = habits.fork_reason(w, p, obs) if mode == "forks" else "每个人都问模型"
        if why is None:
            pending.append([pid, triggers, "code", jdump(habits.routine(w, p, obs))])
            continue
        fork_reasons[pid] = why
        if arch2 and mode == "forks":
            imp, key, notes = importance.score(w, p, why, obs)
            fork_keys[pid] = key
            # A household's fork (a debt, its land, its stores) is put to one of its people a turn, not to
            # husband and wife both: the second goes by habit.
            hh_key = (p["household"], key)
            if importance.tun(w)["household_once"] and key in importance.HOUSEHOLD_FORKS and hh_key in household_forks:
                imp, notes = 0, notes + ["家里已经有人在拿这个主意"]
            if imp < importance.tun(w)["threshold"]:
                ruled += 1  # not worth asking: code answers from temperament and the last answer
                d = importance.rule_answer(w, p, key, obs)
                d["fork"] = {"reason": why, "importance": imp, "notes": notes}
                pending.append([pid, triggers, "code", jdump(d)])
                continue
        if arch2 and mode == "forks":
            household_forks.add((p["household"], fork_keys[pid]))
        obs["fork"] = why
        _, user, sha = build_prompt(w, obs)
        item = {"turn": w.turn, "person": pid, "sha": sha, "obs": obs, "name": w.name(pid), "fork": why,
                "user": user}
        forks.append(item)
        pending.append([pid, triggers, sha, item])
    if forks:
        if hasattr(model, "complete_batch"):
            replies = model.complete_batch(system, forks)
        else:
            replies = {it["person"]: model.complete(system, it["user"], it) for it in forks}
        for row in pending:
            if isinstance(row[3], dict):
                row[3] = replies.get(row[0], "")
    if hasattr(model, "check_complete"):
        model.check_complete(w.turn)  # a file model stops here until its answers are written
    record_usage(w, calls=1 if forks else 0, ai_decisions=len(forks), code_decisions=len(pending) - len(forks),
                 forks_ruled=ruled,
                 prompt_tokens=(estimate_tokens(system) + sum(estimate_tokens(it["user"]) for it in forks)) if forks else 0,
                 reply_tokens=sum(estimate_tokens(r[3]) for r in pending if r[2] != "code"))
    # All replies are collected against the same state, then checked and resolved in order.
    one_buyer = arch2 and routine_tun(w).get("one_buyer")
    shared = set(routine_tun(w).get("one_per_household", ["buy_food"])) if one_buyer else set()

    def errand(pid, parsed):
        """The household errand a decision is (one per house a turn), or None."""
        act = parsed.get("action")
        if act not in shared:
            return None
        hh = w.person(pid)["household"]
        if act == "see_doctor":
            return hh, act, (parsed.get("args") or {}).get("target") or pid  # one doctor per sick person
        return hh, act, ""

    if one_buyer:
        # The model's own errands come first; code-made ones in the same house give way.
        for pid, _, sha, reply in pending:
            got, bad = parse_reply(reply)
            if sha != "code" and not bad and errand(pid, got):
                buyers.setdefault(errand(pid, got), pid)
    for pid, triggers, sha, reply in pending:
        parsed, err = parse_reply(reply)
        key = errand(pid, parsed) if one_buyer and not err and sha == "code" else None
        if key and buyers.setdefault(key, pid) != pid:
            label = {"buy_food": "买米", "see_doctor": "请郎中", "sell_land": "卖田", "sell_food": "卖粮",
                     "buy_outside": "出山买粮"}.get(parsed["action"], "办这件事")
            parsed = {**parsed, **habits.work_instead(f"{w.name(buyers[key])}已经去{label}了，自己照常干活")}
        if arch2 and not err and sha == "code" and parsed.get("action") == "see_doctor":
            target = (parsed.get("args") or {}).get("target") or pid
            if w.is_person(target) and not w.person(target)["sick"]:
                # Someone else in the house already fetched the doctor this turn and the sick one is better:
                # the routine falls back to the day's work instead of a call the rules would turn away.
                parsed = {**parsed, "action": "work", "args": {}, "reason": f"{w.name(target)}的病见好了，照常干活",
                          "expected_gain": {"serves_want": False, "text": "混过这一旬"}}
        if err:
            probs, checks = [{"tag": "invalid", "text": err}], {}
        else:
            probs, checks = validate(w, pid, parsed)
        if arch2 and sha != "code" and fork_reasons.get(pid):
            checks = {**checks, "fork": fork_reasons[pid]}  # which fork the model was asked, for the checkup
        status = "rejected" if probs else "accepted"
        cur = w.con.execute(
            "INSERT INTO decisions (turn, person, prompt_sha, reply, parsed, status, reasons, checks, trigger_events)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (w.turn, pid, sha, reply, jdump(parsed) if parsed else None, status, jdump(probs), jdump(checks),
             jdump(triggers)))
        did = cur.lastrowid
        if probs:
            if arch2 and sha != "code" and pid in fork_keys and importance.tun(w).get("remember_rejected"):
                # The person did think it over: what could not be done is not asked again next turn.
                importance.remember(w, pid, fork_keys[pid],
                                    {**(parsed or {}), **habits.work_instead("上回想的办不成，先照常过日子")})
            label = ACTIONS[parsed["action"]].label if parsed and parsed.get("action") in ACTIONS else "做一件事"
            w.event("rejected", f"{w.name(pid)}想{label}，被规则拦下：{probs[0]['text']}。",
                    causes=[te], decision=did, actors=[pid],
                    data={"tags": sorted({p['tag'] for p in probs})})
            continue
        causes = [te] + triggers
        for fid in parsed.get("evidence", []):
            f = w.fact(fid)
            if f and f["source_event"]:
                causes.append(f["source_event"])
        if arch2 and sha != "code" and pid in fork_keys:
            importance.remember(w, pid, fork_keys[pid], parsed)
        psyche.note_decision(w, pid, fork_reasons.get(pid), parsed["action"])
        w.phase = ACTIONS[parsed["action"]].label
        ACTIONS[parsed["action"]].resolve(w, pid, parsed.get("args", {}), did, causes)
        w.phase = "其他"
        acted.add(pid)
    return acted

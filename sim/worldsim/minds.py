"""Decisions: pick the key people, show each only what they know, ask the model, and let code
refuse anything they cannot afford, cannot reach, or would only do on facts they do not know.
Hostile actions must also pass the 降智 test."""

from __future__ import annotations

import hashlib
import json

from . import cal
from .actions import ACTIONS
from .db import jdump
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
替代方案是一个他负担得起、到得了、不伤人的行动；符合他的性格或过往行为。"""


# ---- who decides this turn --------------------------------------------------------------------

def select_key_people(w: World) -> list[tuple[str, list[int]]]:
    """Up to max_key_people adults, most pressed first. Returns (person, trigger events)."""
    t = w.turn
    rng = w.rng("select", t)
    price = w.price()
    scored = []
    last_important = w.con.execute("SELECT id, actors FROM events WHERE turn = ? AND important = 1",
                                   (t - 1,)).fetchall()
    for p in w.people():
        if p["age"] < w.cfg["min_decision_age"]:
            continue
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
        debts.append({"id": d["id"], "role": "欠债" if mine else "债主",
                      "other": w.name(d["lender"] if mine else d["borrower"]),
                      "balance": round(d["balance"]), "due": cal.label(d["due"]), "status": d["status"],
                      "due_in_turns": d["due"] - t})
    known = []
    for q in w.people():
        if q["id"] == pid or not w.knows_person(pid, q["id"]):
            continue
        rel = w.con.execute("SELECT kind, trust FROM relationships WHERE a = ? AND b = ?", (pid, q["id"])).fetchone()
        known.append({"id": q["id"], "name": q["name"], "age": q["age"], "gender": q["gender"], "job": q["job"],
                      "where": q["location"], "relation": rel["kind"] if rel else "",
                      "trust": rel["trust"] if rel else 0, "married": bool(q["spouse"]), "sick": bool(q["sick"]),
                      "household": q["household"]})
    known.sort(key=lambda k: (-abs(k["trust"]), k["id"]))
    facts = w.known_facts(pid)
    facts = sorted(facts, key=lambda f: (f["kind"] != "secret", -f["created_turn"], f["id"]))[:30]
    places = [r["id"] for r in w.con.execute("SELECT id FROM places ORDER BY id")]
    recent = w.con.execute(
        "SELECT summary FROM events WHERE turn >= ? AND important = 1 AND actors LIKE ? ORDER BY id DESC LIMIT 5",
        (t - 2, f'%"{pid}"%')).fetchall()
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
        "household": {"id": acc["id"], "name": acc["name"], "food": acc["food"], "money": acc["money"],
                      "need_per_turn": w.household_need(acc["id"]), "seller": bool(acc["seller"]),
                      "members": [m["name"] for m in w.members(acc["id"])],
                      "land_mu": acc["rice_mu"] + acc["wheat_mu"]},
        "also_controls": [{"id": c, "name": w.name(c), "food": w.account(c)["food"],
                           "money": w.account(c)["money"]} for c in controls],
        "price": w.price(), "weather": weather["label"], "pass_open": bool(weather["pass_open"]),
        "mountain_open": bool(weather["mountain_open"]),
        "village_mood": w.con.execute("SELECT mood FROM village WHERE turn <= ? ORDER BY turn DESC LIMIT 1",
                                      (t,)).fetchone()["mood"] if t > 1 else 60,
        "debts": debts,
        "people_you_know": known[:20],
        "facts": [{"id": f["id"], "text": f["text"], "kind": f["kind"],
                   "about": f["subject"], "harmful_to": f["harm_to"]} for f in facts],
        "errand_places": [pl for pl in places if w.can_reach(pid, pl)],
        "travel_places": [pl for pl in places if pl != p["location"]
                          and (w.path_days(p["location"], pl) or 99) <= w.cfg["days_per_turn"]],
        "recent": [r["summary"] for r in recent],
        "my_recent": [{"turn": r["turn"], "action": json.loads(r["parsed"]).get("action"),
                       "fact": (json.loads(r["parsed"]).get("args") or {}).get("fact"), "status": r["status"]}
                      for r in w.con.execute("SELECT turn, parsed, status FROM decisions WHERE person = ? AND parsed IS NOT NULL"
                                             " ORDER BY id DESC LIMIT 6", (pid,))],
        "actions": {name: {"label": s.label, "args": s.args} for name, s in ACTIONS.items()},
    }


def build_prompt(obs: dict) -> tuple[str, str, str]:
    user = jdump(obs)
    sha = hashlib.sha256((SYSTEM_PROMPT + "\n" + user).encode()).hexdigest()
    return SYSTEM_PROMPT, user, sha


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
    """Ask the model for each key person, check, resolve. Returns who acted."""
    acted = set()
    te = w.turn_event()
    pending = []
    for pid, triggers in select_key_people(w):
        obs = observation(w, pid)
        system, user, sha = build_prompt(obs)
        reply = model.complete(system, user, {"turn": w.turn, "person": pid, "sha": sha})
        pending.append((pid, triggers, sha, reply))
    # All replies are collected against the same state, then checked and resolved in order.
    for pid, triggers, sha, reply in pending:
        parsed, err = parse_reply(reply)
        if err:
            probs, checks = [{"tag": "invalid", "text": err}], {}
        else:
            probs, checks = validate(w, pid, parsed)
        status = "rejected" if probs else "accepted"
        cur = w.con.execute(
            "INSERT INTO decisions (turn, person, prompt_sha, reply, parsed, status, reasons, checks, trigger_events)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (w.turn, pid, sha, reply, jdump(parsed) if parsed else None, status, jdump(probs), jdump(checks),
             jdump(triggers)))
        did = cur.lastrowid
        if probs:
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
        ACTIONS[parsed["action"]].resolve(w, pid, parsed.get("args", {}), did, causes)
        acted.add(pid)
    return acted

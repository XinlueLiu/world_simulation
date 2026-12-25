"""Readable outputs from a run's database: chronicle.md and people_worth_following.md.
Both are written by code templates from the event log. They are history records, not prose."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

from . import cal
from .engine import open_world
from .state import World

# Event kinds that go into the turning-point chronicle when they are marked important.
CHRONICLE_KINDS = {
    "weather", "harvest", "price", "market", "unrest", "epidemic", "sick", "death", "birth", "marriage",
    "marriage_delay", "split", "inherit", "default", "debt_paid", "granary", "outsider", "leave", "immortal",
    "borrow", "lend", "repay", "give", "help", "refused", "press", "extend", "hoard", "spread", "expose",
    "tell", "relief", "treat", "levy", "move", "village_year",
}


def _causes(e) -> str:
    c = json.loads(e["causes"])
    out = f"#{e['id']}"
    if e["decision"]:
        out += f"，决定 D{e['decision']}"
    if c:
        out += "，起因 " + "、".join(f"#{x}" for x in c[:4]) + ("等" if len(c) > 4 else "")
    return out


def year_stats(w: World, year: int) -> dict:
    lo, hi = cal.abs_turn(year, 1), cal.abs_turn(year, cal.TURNS_PER_YEAR)
    c = w.con
    q = lambda sql, *a: c.execute(sql, a).fetchall()
    prices = q("SELECT turn, price FROM prices WHERE turn BETWEEN ? AND ? ORDER BY turn", lo, hi)
    harvest = {json.loads(r["data"])["crop"]: json.loads(r["data"])["condition"]
               for r in q("SELECT data FROM events WHERE kind = 'harvest' AND turn BETWEEN ? AND ?", lo, hi)}
    kinds = Counter(r["kind"] for r in q("SELECT kind FROM events WHERE turn BETWEEN ? AND ?", lo, hi))
    hungry_households = {r["summary"].split("断粮")[0]
                         for r in q("SELECT summary FROM events WHERE kind = 'hunger' AND turn BETWEEN ? AND ?", lo, hi)}
    hunger_turns = sorted({r["turn"] for r in q("SELECT turn FROM events WHERE kind = 'hunger' AND turn BETWEEN ? AND ?", lo, hi)})
    top = max(prices, key=lambda r: (r["price"], -r["turn"])) if prices else None
    low = min(prices, key=lambda r: (r["price"], r["turn"])) if prices else None
    size = c.execute("SELECT size FROM village WHERE turn <= ? ORDER BY turn DESC LIMIT 1", (hi,)).fetchone()
    return {
        "harvest": harvest, "price_top": top, "price_low": low, "kinds": kinds,
        "hungry_households": sorted(hungry_households), "hunger_turns": hunger_turns,
        "decisions": c.execute("SELECT COUNT(*), SUM(status = 'rejected') FROM decisions WHERE turn BETWEEN ? AND ?",
                               (lo, hi)).fetchone(),
        "village_size": size["size"] if size else None,
        "events": sum(kinds.values()),
    }


def _names(w, kind, lo, hi):
    return [r["summary"].rstrip("。") for r in w.con.execute(
        "SELECT summary FROM events WHERE kind = ? AND turn BETWEEN ? AND ? ORDER BY id", (kind, lo, hi))]


def year_overview(w: World, year: int) -> list[str]:
    s = year_stats(w, year)
    lo, hi = cal.abs_turn(year, 1), cal.abs_turn(year, cal.TURNS_PER_YEAR)
    out = []
    h = s["harvest"]
    def q(c):
        return "丰收" if c >= 1.0 else "平收" if c >= 0.8 else "歉收" if c >= 0.55 else "大歉收"
    if h:
        out.append("收成：" + "，".join(f"{k}{q(v)}（{int(v * 100)}分）" for k, v in h.items()) + "。")
    if s["price_top"]:
        out.append(f"米价：最低每斗{cal.cn_num(s['price_low']['price'])}文（{cal.label(s['price_low']['turn'], False)}），"
                   f"最高{cal.cn_num(s['price_top']['price'])}文（{cal.label(s['price_top']['turn'], False)}）。")
    if s["hunger_turns"]:
        months = sorted({cal.month_of(t) for t in s["hunger_turns"]})
        out.append(f"断粮：{cal.cn_num(len(s['hungry_households']))}户人家在"
                   f"{'、'.join(cal.MONTHS[m - 1] for m in months)}断过粮。")
    for kind, label in (("birth", "出生"), ("marriage", "婚嫁"), ("death", "去世")):
        items = _names(w, kind, lo, hi)
        if items:
            out.append(f"{label}：" + "；".join(items) + "。")
    for kind, label in (("outsider", "外来者"), ("immortal", "仙人踪迹"), ("epidemic", "时疫")):
        items = _names(w, kind, lo, hi)
        if items:
            out.append(f"{label}：" + "；".join(items) + "。")
    k = s["kinds"]
    acts = [(k["press"], "逼债"), (k["expose"], "揭短"), (k["hoard"], "囤粮"), (k["levy"], "摊派"),
            (k["relief"], "施粥接济"), (k["help"] + k["give"], "相助送礼"), (k["lend"] + k["borrow"], "借贷")]
    acts = [f"{label}{cal.cn_num(n)}次" for n, label in acts if n]
    if acts:
        out.append("人事：" + "，".join(acts) + "。")
    total, rejected = s["decisions"]
    if total:
        out.append(f"决定：关键人物共做{cal.cn_num(total)}个决定，被规则拦下{cal.cn_num(rejected or 0)}个。")
    if s["village_size"]:
        out.append(f"其余村民年底{cal.cn_num(s['village_size'])}口。")
    return out[:10]


def chronicle_lines(w: World, year: int) -> list[str]:
    lo, hi = cal.abs_turn(year, 1), cal.abs_turn(year, cal.TURNS_PER_YEAR)
    rows = w.con.execute("SELECT * FROM events WHERE turn BETWEEN ? AND ? AND important = 1 ORDER BY id",
                         (lo, hi)).fetchall()
    by_month: dict[int, list[str]] = defaultdict(list)
    hunger_by_month: dict[int, Counter] = defaultdict(Counter)
    sick_by_month: dict[int, list[str]] = defaultdict(list)
    for e in rows:
        m = cal.month_of(e["turn"])
        if e["kind"] not in CHRONICLE_KINDS and e["kind"] != "hunger":
            continue
        if e["kind"] == "hunger":
            hunger_by_month[m][e["summary"].split("断粮")[0]] += 1
            continue
        if e["kind"] == "sick":
            who = e["summary"].split("染上")[0].split("饿病")[0].split("病倒")[0]
            sick_by_month[m].append(who + ("（时疫）" if "时疫" in e["summary"] else "（饿病）" if "饿病" in e["summary"] else ""))
            continue
        if e["kind"] == "price":
            continue
        if e["kind"] == "refused" and "提亲" not in e["summary"]:
            continue
        by_month[m].append(f"- {cal.XUN[cal.xun_of(e['turn'])]}　{e['summary']}（{_causes(e)}）")
    out = []
    for m in range(1, 13):
        lines = list(by_month.get(m, []))
        a_, b_ = lo + (m - 1) * 3, lo + m * 3 - 1
        pr = w.con.execute("SELECT price FROM prices WHERE turn BETWEEN ? AND ? ORDER BY turn", (a_ - 1, b_)).fetchall()
        if len(pr) >= 2 and abs(pr[-1]["price"] - pr[0]["price"]) >= max(30, pr[0]["price"] * 0.25):
            verb = "涨" if pr[-1]["price"] > pr[0]["price"] else "落"
            lines.insert(0, f"- 本月米价从每斗{cal.cn_num(pr[0]['price'])}文{verb}到{cal.cn_num(pr[-1]['price'])}文。")
        if sick_by_month.get(m):
            lines.append(f"- 本月病倒的：{'、'.join(sick_by_month[m])}。")
        if hunger_by_month.get(m):
            hh = hunger_by_month[m]
            lines.append("- 本月开始断粮的人家：" + "、".join(f"{k}" for k in sorted(hh)) + "。")
        if lines:
            out.append(f"#### {cal.MONTHS[m - 1]}")
            out += lines
            out.append("")
    return out


AI_INSTRUCTIONS = """你是一位修史的人。下面是一个模拟山村在一段时期里由代码记录下来的转折事件（带编号）。
请据此写这一时期的史书段落：两到四段，共不超过三百字，用简体中文，史书笔法（如“是年”“秋”“某某卒”），
按时间顺序，点出最要紧的几条线索之间的因果。
规则：只写输入里有的事，不添加任何人物、事件、对话或心理活动；不评论、不抒情；人名地名照抄；
这不是小说，不要写成场景。每段末尾可以用括号注明所依据的事件编号，如（#123）。"""

AI_OVERALL = """根据下面各时期的故事线，写全部年份的总纲：一到两段，共不超过两百五十字，简体中文，史书笔法，
只写输入里有的事，点出贯穿全程的两三条主线和它们的结局。不添加任何输入以外的内容。"""


def _tp_line(w: World, line, e) -> str:
    return f"- 〔{line.title}〕{cal.label(e[1])}　{e[3]}（#{e[0]}）"


def chronicle_material(w: World, years: int) -> dict:
    """Everything the chronicle (and the AI pass) is written from."""
    from . import storylines as sl
    lines = sl.build_lines(w)
    ranked = sorted(lines.values(), key=lambda l: (-l.score, l.key))
    out = {"periods": [], "lines": ranked, "firsts": sl.firsts(w)}
    for i, (lo, hi, title) in enumerate(sl.periods(years), 1):
        active = [l for l in ranked if l.turning_points(lo, hi)]
        active.sort(key=lambda l: (-sum(e[4] for e in l.turning_points(lo, hi, cap=9)), l.key))
        firsts = [(label, e) for label, e in out["firsts"] if lo <= e["turn"] <= hi]
        out["periods"].append({"id": f"p{i}", "title": title, "lo": lo, "hi": hi, "lines": active[:6],
                               "firsts": firsts, "routine": sl.routine(w, lo, hi)})
    return out


def ai_inputs(w: World, mat: dict) -> dict:
    periods = []
    for p in mat["periods"]:
        text = [f"时期：{p['title']}", f"常事：{p['routine']}"]
        if p["firsts"]:
            text.append("首次：" + "；".join(f"{label}：{e['summary'].rstrip('。')}（#{e['id']}）" for label, e in p["firsts"]))
        for line in p["lines"]:
            text.append(f"故事线〔{line.title}〕：")
            text += [f"  {cal.label(e[1])} {e[3]}（#{e[0]}）" for e in line.turning_points(p["lo"], p["hi"], cap=4)]
        periods.append({"id": p["id"], "title": p["title"], "input": "\n".join(text)})
    overall = []
    for line in mat["lines"][:8]:
        a, b = line.span()
        tps = line.turning_points(cap=5)
        overall.append(f"故事线〔{line.title}〕（{cal.label(a)}至{cal.label(b)}）：" +
                       "；".join(f"{cal.label(e[1])}{e[3].rstrip('。')}（#{e[0]}）" for e in tps))
    return {"instructions": AI_INSTRUCTIONS, "overall_instructions": AI_OVERALL,
            "periods": periods, "overall": {"input": "\n".join(overall)}}


def _template_paragraph(w: World, p: dict) -> str:
    bits = []
    for line in p["lines"][:3]:
        tps = line.turning_points(p["lo"], p["hi"], cap=2)
        bits.append(f"{line.title}一线，" + "；".join(e[3].rstrip("。") for e in tps) + "。")
    return "".join(bits) or "是期无大事。"


def _usage_line(info: dict, ai_in: dict, ai: dict | None) -> str:
    """AI cost of this run, estimated by code from the size of prompts and replies."""
    from .nature.decide import estimate_tokens
    u = info.get("ai_usage") or {}
    text = (f"AI 用量（代码按字数估算，不是账单）：{u.get('ai_calls', 0)} 次调用，{u.get('ai_decisions', 0)} 个岔口由 AI 定，"
            f"{u.get('code_decisions', 0)} 个平常决定由代码定，约 {u.get('est_tokens', 0):,} token")
    chron_in = estimate_tokens(json.dumps(ai_in, ensure_ascii=False))
    chron_out = estimate_tokens(json.dumps(ai, ensure_ascii=False)) if ai else 0
    return text + f"；写史书段落输入约 {chron_in:,} token" + (f"、输出约 {chron_out:,} token。" if ai else "。")


def write_chronicle(w: World, run_dir: Path) -> Path:
    from . import storylines as sl
    info = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    years = info["years"]
    mat = chronicle_material(w, years)
    ai_in = ai_inputs(w, mat)
    (run_dir / "chronicle_ai_input.json").write_text(json.dumps(ai_in, ensure_ascii=False, indent=1), encoding="utf-8")
    ai_path = run_dir / "chronicle_ai.json"
    ai = json.loads(ai_path.read_text(encoding="utf-8")) if ai_path.exists() else None
    model_name = {"fake": "假模型（规则写死，不是真的语言模型）", "replay": "保存的回复",
                  "file": "Claude（在 Claude Duet 里按旬读文件做决定）"}.get(info["model"], info["model"])
    total_events = w.con.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    step = sl.period_years(years)
    lines = ["# 云岫村编年史（示例世界，placeholder）", "",
             f"> 种子 {info['seed']}，{cal.cn_num(years)}年（{info['turns']}旬），共 {total_events} 个事件。"
             f"人物的决定来自{model_name}。",
             f"> 编年史分三层：总纲，每{'年' if step == 1 else cal.cn_num(step) + '年'}一段，最后是故事线索引。"
             "转折点由代码从事件日志里挑出，#编号可以在网页的完整日志里追查起因。",
             "> " + (f"史书段落由 {ai.get('model', 'AI')} 根据这些转折点写成，只写日志里有的事。" if ai else
                     "史书段落还没有请 AI 写，下面是代码模板拼出来的。"),
             "> " + _usage_line(info, ai_in, ai), ""]
    lines += ["## 总纲", ""]
    lines.append(ai["overall"] if ai and ai.get("overall") else "（AI 总纲尚未写。）")
    lines += ["", "### 主要故事线", ""]
    for line in mat["lines"][:8]:
        a, b = line.span()
        tps = line.turning_points(cap=4)
        arc = " → ".join(e[3].rstrip("。") + f"（#{e[0]}）" for e in tps)
        when = cal.year_name(cal.year_of(a)) + ("" if cal.year_of(a) == cal.year_of(b) else "至" + cal.year_name(cal.year_of(b)))
        lines.append(f"- **{line.title}**（{when}）：{arc}")
    lines.append("")
    for p in mat["periods"]:
        lines += [f"## {p['title']}", ""]
        text = ai["periods"].get(p["id"]) if ai and ai.get("periods") else None
        lines += [text if text else _template_paragraph(w, p), ""]
        if p["lines"]:
            lines.append("**转折**")
            lines.append("")
            seen = set()  # one event can be a turning point of several lines; list it once
            for line in p["lines"][:5]:
                for e in line.turning_points(p["lo"], p["hi"], cap=3):
                    if e[0] not in seen:
                        seen.add(e[0])
                        lines.append(_tp_line(w, line, e))
            lines.append("")
        if p["firsts"]:
            lines.append("**首次**：" + "；".join(f"{label}——{e['summary'].rstrip('。')}（#{e['id']}）" for label, e in p["firsts"]) + "。")
            lines.append("")
        lines += [f"**常事**：{p['routine']}", ""]
    lines += ["## 附录一：故事线索引", "", "按分数排，分数 = 转折点的分量加上跨越的年数。", ""]
    for line in mat["lines"][:20]:
        if line.score < 6:
            break
        a, b = line.span()
        lines.append(f"### {line.title}（{line.score}分）")
        lines += [_tp_line(w, line, e) for e in line.turning_points(cap=8)]
        lines.append("")
    lines += rejected_appendix(w, short=True)
    path = run_dir / "chronicle.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def rejected_appendix(w: World, short: bool = False) -> list[str]:
    rows = w.con.execute("SELECT * FROM decisions WHERE status = 'rejected' ORDER BY id").fetchall()
    tags = Counter()
    for r in rows:
        for t in {p["tag"] for p in json.loads(r["reasons"])}:
            tags[t] += 1
    label = {"afford": "负担不起", "reach": "到不了", "knowledge": "基于他不知道的事", "role": "身份不符",
             "invalid": "不合规则或格式", "降智": "没过降智测试"}
    out = ["## 附录二：被规则拦下的决定", "",
           f"共 {len(rows)} 个。按原因（一个决定可能有几条原因）："]
    out += [f"- {label.get(t, t)}：{n}" for t, n in tags.most_common()]
    out += ["", "例子："]
    seen = set()
    for r in rows:
        reasons = json.loads(r["reasons"])
        tag = reasons[0]["tag"]
        if tag in seen:
            continue
        seen.add(tag)
        parsed = json.loads(r["parsed"]) if r["parsed"] else {}
        out.append(f"- D{r['id']}（{cal.label(r['turn'])}）{w.name(r['person'])}想做 {parsed.get('action', '?')}："
                   + "；".join(p["text"] for p in reasons))
    # A hostile act carries the four checks; checks also record which fork the model was asked.
    hostile = [h for h in w.con.execute("SELECT * FROM decisions WHERE checks != '{}' ORDER BY id").fetchall()
               if set(json.loads(h["checks"])) & {"gain", "risk", "alternative", "consistency"}]
    out += ["", "## 附录三：降智测试", "",
            f"敌对行动共提出 {len(hostile)} 次，通过 {sum(1 for h in hostile if h['status'] == 'accepted')} 次。"]
    names = {"gain": "收益", "risk": "风险", "alternative": "替代方案", "consistency": "一致性"}
    for h in hostile[:(5 if short else 12)]:
        parsed = json.loads(h["parsed"])
        checks = json.loads(h["checks"])
        res = "；".join(f"{names[k]}{'✓' if v['ok'] else '✗'}（{v['note']}）" for k, v in checks.items() if k in names)
        out.append(f"- D{h['id']} {w.name(h['person'])} {parsed['action']}，{'通过' if h['status'] == 'accepted' else '驳回'}："
                   f"理由“{parsed.get('reason', '')}”。{res}")
    out.append("")
    return out


# ---- people worth following --------------------------------------------------------------

MOBILE_JOBS = ("货郎", "猎户", "采药", "讲古", "媒婆", "郎中")


def score_person(w: World, p) -> dict:
    pid = p["id"]
    want = json.loads(p["want"])
    acc = w.account(p["household"])
    c = w.con
    rejected = c.execute("SELECT COUNT(*) FROM decisions WHERE person = ? AND status = 'rejected'", (pid,)).fetchone()[0]
    overdue = c.execute("SELECT COUNT(*) FROM debts WHERE borrower = ? AND status = 'overdue'", (p["household"],)).fetchone()[0]
    hunger = c.execute("SELECT COUNT(*) FROM events WHERE kind = 'hunger' AND actors LIKE ?", (f'%"{pid}"%',)).fetchone()[0]
    blocked = (1 if not goal_met(w, p, want) else 0) + (1 if rejected >= 2 else 0) + (1 if overdue or hunger >= 2 else 0)

    ties = c.execute("SELECT r.b, r.trust FROM relationships r WHERE r.a = ? AND abs(r.trust) >= 30", (pid,)).fetchall()
    factions = set()
    for t in ties:
        q = w.person(t["b"])
        if q["alive"] and q["faction"]:
            factions.add(q["faction"])
    if p["faction"]:
        factions.add(p["faction"])
    owes_qian = c.execute("SELECT COUNT(*) FROM debts WHERE borrower = ? AND lender = 'h_qian' AND status IN ('open','overdue')",
                          (p["household"],)).fetchone()[0]
    between = min(3, max(0, len(factions) - 1) + (1 if owes_qian else 0))

    children = c.execute("SELECT COUNT(*) FROM people WHERE alive = 1 AND (father = ? OR mother = ?)", (pid, pid)).fetchone()[0]
    secret = w.fact(p["secret"]) if p["secret"] else None
    secret_out = bool(secret and secret["harm_to"] and c.execute(
        "SELECT COUNT(*) FROM knowledge WHERE fact = ? AND person != ?", (secret["id"], pid)).fetchone()[0])
    to_lose = (1 if p["spouse"] or children else 0) + (1 if acc["money"] >= 1500 or acc["rice_mu"] + acc["wheat_mu"] >= 5 else 0) \
        + (1 if secret_out else 0)

    moves = c.execute("SELECT COUNT(*) FROM events WHERE kind = 'move' AND decision IS NOT NULL AND actors LIKE ?",
                      (f'%"{pid}"%',)).fetchone()[0]
    known = c.execute("SELECT COUNT(*) FROM knowledge WHERE person = ?", (pid,)).fetchone()[0]
    travel = (1 if any(j in p["job"] for j in MOBILE_JOBS) else 0) + (1 if moves else 0) + (1 if known >= 8 else 0)
    return {"blocked": blocked, "between": between, "to_lose": to_lose, "travel": travel,
            "total": blocked + between + to_lose + travel,
            "facts": {"rejected": rejected, "overdue": overdue, "hunger": hunger, "factions": sorted(factions),
                      "children": children, "known": known, "moves": moves}}


def goal_met(w: World, p, want) -> bool:
    g = want.get("goal", {})
    acc = w.account(p["household"])
    t = g.get("type")
    if t == "money_at_least":
        return acc["money"] >= g["value"]
    if t == "debt_free":
        return not w.con.execute("SELECT 1 FROM debts WHERE borrower = ? AND status IN ('open','overdue')",
                                 (p["household"],)).fetchone()
    if t == "food_secure":
        return acc["food"] >= w.household_need(acc["id"]) * 4
    if t == "married_to":
        return p["spouse"] == g["person"]
    if t == "married":
        return bool(p["spouse"])
    return False


def choice_for(w: World, p) -> str:
    """The decision this person is facing now, worked out from the state of the world."""
    pid = p["id"]
    want, fear = json.loads(p["want"]), json.loads(p["fear"])
    c = w.con
    d = c.execute("SELECT * FROM debts WHERE borrower = ? AND status = 'overdue' ORDER BY balance DESC", (p["household"],)).fetchone()
    if d:
        return (f"家里欠{w.name(d['lender'])}{cal.cn_num(d['balance'])}文，已经过期。是低头去求宽限，借新债还旧债，"
                f"还是卖掉口粮先还上？{p['name']}最怕的是{fear['text']}。")
    d = c.execute("SELECT * FROM debts WHERE lender = ? AND status = 'overdue' ORDER BY balance DESC", (p["household"],)).fetchone()
    if d and w.controls(pid, d["lender"]):
        return (f"{w.name(d['borrower'])}欠的{cal.cn_num(d['balance'])}文过期未还。上门逼债能收回本钱，却会在村里落下刻薄名声；"
                f"宽限下去，可能血本无归。")
    for f in w.known_facts(pid):
        if f["kind"] == "secret" and f["subject"] and f["subject"] != pid and f["harm_to"] and w.is_person(f["subject"]) \
                and w.trust(pid, f["subject"]) <= -20:
            return (f"知道{w.name(f['subject'])}的秘密：“{f['text']}”。两人素有嫌隙。说出去能出一口气，也会结下死仇，"
                    f"自己也落个嚼舌根的名声。")
    if want["category"] == "love" and not p["spouse"]:
        g = want.get("goal", {})
        target = g.get("person")
        if target and w.person(target)["alive"] and w.person(target)["spouse"] and w.person(target)["spouse"] != pid:
            return f"心里想的{w.name(target)}已经嫁娶了别人。是死了这条心另寻良缘，还是放不下？"
        price = w.cfg["life"]["bride_price"]
        money = w.account(p["household"])["money"]
        if p["gender"] == "M" and money < price:
            return f"想成家，彩礼要{cal.cn_num(price)}文，家里只有{cal.cn_num(money)}文。是先借钱提亲，还是再攒一年？"
        return f"想{want['text']}，但还没人去提亲。是自己托媒婆上门，还是等家里做主？"
    if want["category"] == "freedom" and "山口" in want["text"]:
        open_ = w.weather()["pass_open"]
        fam = [m["name"] for m in w.members(p["household"]) if m["id"] != pid]
        left = "、".join(fam[:3]) if fam else "这个村子"
        return f"想走出山口（眼下山口{'开着' if open_ else '封着'}）。走了就要丢下{left}，留下又不甘心。"
    if p["spouse"] is None and c.execute("SELECT 1 FROM people WHERE alive = 0 AND spouse IS NULL AND id IN "
                                         "(SELECT b FROM relationships WHERE a = ? AND kind = '夫妻')", (pid,)).fetchone():
        return f"刚没了另一半，家里的担子落在一个人肩上。想{want['text']}，又怕{fear['text']}。"
    return f"想{want['text']}，又怕{fear['text']}。眼下家里有{cal.cn_num(w.account(p['household'])['food'])}斗粮、" \
           f"{cal.cn_num(w.account(p['household'])['money'])}文钱，下一步怎么走还没定。"


def write_following(w: World, run_dir: Path) -> Path:
    scored = []
    for p in w.people():
        if p["age"] < w.cfg["min_decision_age"]:
            continue
        s = score_person(w, p)
        scored.append((-s["total"], p["id"], p, s))
    scored.sort()
    lines = ["# 值得关注的五个人（示例世界，placeholder）", "",
             "> 由代码按框架的四条标准给每个在世的成年人打分（每条 0 到 3 分），挑出总分最高的五人："
             "心愿被规则卡住、站在两股势力的夹缝里、有可能失去的东西、能走动或见识多。"
             "“面临的抉择”由代码根据模拟结束时的状态生成，不是小说。", ""]
    for rank, (_, pid, p, s) in enumerate(scored[:5], 1):
        want, fear = json.loads(p["want"]), json.loads(p["fear"])
        secret = w.fact(p["secret"]) if p["secret"] else None
        lines.append(f"## {rank}. {p['name']}（{'男' if p['gender'] == 'M' else '女'}，{p['age']}岁，{p['job']}，住{w.name(p['home'])}）")
        lines.append("")
        lines.append(f"- 得分：{s['total']}（心愿受阻 {s['blocked']}，夹缝 {s['between']}，可失去的 {s['to_lose']}，"
                     f"走动见识 {s['travel']}）")
        lines.append(f"- 心愿：{want['text']}；恐惧：{fear['text']}；秘密：{secret['text'] if secret else '无'}")
        f = s["facts"]
        lines.append(f"- 依据：被拦下的决定{f['rejected']}个，过期欠债{f['overdue']}笔，挨饿{f['hunger']}次，"
                     f"牵连的势力：{'、'.join(w.con.execute('SELECT name FROM factions WHERE id = ?', (x,)).fetchone()[0] for x in f['factions']) or '无'}，"
                     f"知道{f['known']}条消息")
        recent = w.con.execute("SELECT id, turn, summary FROM events WHERE important = 1 AND actors LIKE ? ORDER BY id DESC LIMIT 3",
                               (f'%"{pid}"%',)).fetchall()
        if recent:
            lines.append("- 最近的事：" + "；".join(f"{cal.label(r['turn'])}{r['summary'].rstrip('。')}（#{r['id']}）"
                                              for r in reversed(recent)))
        lines.append(f"- **面临的抉择**：{choice_for(w, p)}")
        lines.append("")
    lines.append("## 其余人的得分")
    lines.append("")
    lines.append("| 名字 | 总分 | 受阻 | 夹缝 | 可失去 | 走动 |")
    lines.append("|---|---|---|---|---|---|")
    for _, pid, p, s in scored[5:]:
        lines.append(f"| {p['name']} | {s['total']} | {s['blocked']} | {s['between']} | {s['to_lose']} | {s['travel']} |")
    path = run_dir / "people_worth_following.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def write_all(run_dir) -> None:
    run_dir = Path(run_dir)
    w = open_world(run_dir)
    write_chronicle(w, run_dir)
    write_following(w, run_dir)
    w.con.close()

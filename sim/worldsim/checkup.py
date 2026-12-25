"""体检: scan a finished run for the kinds of fault that real runs have shown before.

Each check looks for one pattern in the run's database and returns the cases it finds. A fault fixed once
should never come back; if it does, it shows up here before anyone spends a real run on it. Run it after a
fake-model run: python3 -m worldsim checkup --run runs/X"""

from __future__ import annotations

import json
import re
import sqlite3
from itertools import pairwise
from pathlib import Path

CLERGY = ("道士", "道姑", "道长", "和尚", "尼姑")


def _ai_forks(c) -> list[tuple[int, str, str]]:
    """(turn, person, fork reason) of every fork put to the model (recorded since the checkup was added)."""
    out = []
    for turn, pid, checks in c.execute("SELECT turn, person, checks FROM decisions WHERE prompt_sha != 'code'"
                                       " ORDER BY id"):
        fork = json.loads(checks or "{}").get("fork")
        if fork:
            out.append((turn, pid, fork))
    return out


def repeated_forks(c, run_len: int = 3) -> list[str]:
    """The same person asked the same kind of fork in run_len turns or more in a row."""
    by = {}
    for turn, pid, fork in _ai_forks(c):
        by.setdefault((pid, fork[:8]), []).append(turn)
    found = []
    for (pid, key), turns in sorted(by.items()):
        streak = 1
        for a, b in pairwise(turns):
            streak = streak + 1 if b == a + 1 else 1
            if streak == run_len:
                found.append(f"{_name(c, pid)} 第{b - run_len + 1}到{b}旬连着被问“{key}”")
    return found


def granary_twice(c) -> list[str]:
    """Two keepers of the public grain asked about it in the same turn."""
    turns = {}
    for turn, pid, fork in _ai_forks(c):
        if fork.startswith("管着公家的粮"):
            turns.setdefault(turn, set()).add(pid)
    return [f"第{t}旬义仓同时问了{'、'.join(_name(c, p) for p in sorted(ps))}" for t, ps in sorted(turns.items())
            if len(ps) > 1]


def women_asked_to_propose(c) -> list[str]:
    return [f"第{t}旬问女子{_name(c, p)}“到了说亲的年纪”" for t, p, f in _ai_forks(c)
            if f.startswith("到了说亲") and _gender(c, p) == "F"]


def wives_asked_household(c) -> list[str]:
    """A woman asked about the household's land or about leaving to work while her husband was at home and well
    (he decides those). Counts only turns when they were already married, he was alive, not away and not sick."""
    found = []
    for t, p, f in _ai_forks(c):
        if not (f.startswith("家里田少人多") and _gender(c, p) == "F"):
            continue
        row = c.execute("SELECT name, spouse FROM people WHERE id = ?", (p,)).fetchone()
        if row and row[1] and _husband_home(c, p, row[0], row[1], t):
            found.append(f"第{t}旬问女子{row[0]}“{f[:12]}”，丈夫{_name(c, row[1])}在家")
    return found


def _husband_home(c, pid, name, spouse, t) -> bool:
    sp = c.execute("SELECT name, household, died_turn FROM people WHERE id = ?", (spouse,)).fetchone()
    if not sp or (sp[2] is not None and sp[2] <= t) or not 16 <= _age_at(c, spouse, t) <= 60:
        return False  # the household's land question goes to a man of working age
    wed = c.execute("SELECT MIN(turn) FROM events WHERE kind = 'marriage' AND summary LIKE ? AND summary LIKE ?",
                    (f"%{name}%", f"%{sp[0]}%")).fetchone()[0]
    if wed is not None and wed >= t:
        return False
    if c.execute("SELECT 1 FROM ventures WHERE person = ? AND start <= ? AND due >= ?", (spouse, t, t)).fetchone():
        return False
    if c.execute("SELECT 1 FROM events WHERE kind = 'remit' AND summary LIKE ? AND turn BETWEEN ? AND ?",
                 (f"%{sp[0]}%", t - 3, t + 3)).fetchone():
        return False  # working outside the mountains around then
    sick = c.execute("SELECT MAX(turn) FROM events WHERE kind = 'sick' AND summary LIKE ? AND turn <= ?",
                     (f"%{sp[0]}%", t)).fetchone()[0]
    well = c.execute("SELECT MAX(turn) FROM events WHERE kind = 'recover' AND summary LIKE ? AND turn <= ?",
                     (f"%{sp[0]}%", t)).fetchone()[0]
    # Illness and recovery in the fork's own turn both count as sick when the question was put (recovery comes after).
    return not (sick is not None and (well is None or well < sick or t in (sick, well)))


def shecang_to_cared(c) -> list[str]:
    """社仓 loans to households of children (under 16) or of old people (60 and up) alone."""
    found = []
    for turn, borrower in c.execute("SELECT created_turn, borrower FROM debts WHERE note = '社仓借粮' ORDER BY id"):
        ages = [_age_at(c, r[0], turn) for r in c.execute(
            "SELECT id FROM people WHERE household = ? AND (alive = 1 OR died_turn > ?)", (borrower, turn))]
        if ages and (all(a < 16 for a in ages) or all(a >= 60 for a in ages)):
            found.append(f"第{turn}旬社仓借给了{_acc(c, borrower)}（只有{'孩子' if ages[0] < 16 else '老人'}）")
    return found


def mothers_married_out(c) -> list[str]:
    """A woman who married out of the named people while she had children under 15 at home."""
    found = []
    for pid, name, turn, hh in c.execute("SELECT id, name, died_turn, household FROM people WHERE death_cause = '出嫁'"):
        # Children still living in her house (a daughter already sent off as a 童养媳 lives elsewhere).
        kids = c.execute("SELECT name, age, id FROM people WHERE (mother = ? OR father = ?) AND alive = 1"
                         " AND household = ?", (pid, pid, hh)).fetchall()
        young = [k for k in kids if _age_at(c, k[2], turn) < 15]
        if young:
            found.append(f"第{turn}旬{name}出嫁，丢下{'、'.join(k[0] for k in young)}")
    return found


def odd_wishes(c) -> list[str]:
    """New wishes that do not fit the person: clergy or the old wanting a match, the rich saving for a house,
    the same wish taken up again."""
    found = []
    for turn, summary, actors in c.execute("SELECT turn, summary, actors FROM events WHERE kind = 'want_met'"):
        m = re.search(r"了了一桩心愿（(.+?)），如今想的是(.+?)。", summary)
        pid = json.loads(actors)[0] if actors else None
        if not m or not pid:
            continue
        old, new = m.group(1), m.group(2)
        row = c.execute("SELECT name, job FROM people WHERE id = ?", (pid,)).fetchone()
        if not row:
            continue
        name, job = row
        age = _age_at(c, pid, turn)
        if old == new:
            found.append(f"第{turn}旬{name}了了“{old}”，新心愿还是它")
        if "娶" in new and (any(k in job for k in CLERGY) or age > 65):
            found.append(f"第{turn}旬{name}（{job}）想“{new}”")
    return found


def gossip_mismatch(c) -> list[str]:
    """Feast words added to a story that is not about a wedding or a birth."""
    feast = ("摆了好几桌酒", "全村都去看了", "办得很风光")
    happy = ("成亲", "成了亲", "娶", "嫁", "生下", "过继", "落户")
    found = []
    for turn, text in c.execute("SELECT turn, text FROM facts f JOIN events e ON e.id = f.source_event "
                                "WHERE f.kind = 'rumor'"):
        if any(x in text for x in feast) and not any(h in text for h in happy):
            found.append(f"第{turn}旬闲话“{text[:40]}”")
    return found


def broke_dealers(c, turns: int = 6) -> list[str]:
    """A grain dealer with no cash for many turns in a row."""
    found = []
    for (acc,) in c.execute("SELECT id FROM accounts WHERE seller = 1"):
        streak = 0
        for turn, money in c.execute("SELECT turn, money FROM snapshots WHERE account = ? ORDER BY turn", (acc,)):
            streak = streak + 1 if money < 100 else 0
            if streak == turns:
                found.append(f"{_acc(c, acc)}到第{turn}旬已经连着{turns}旬没有现钱")
    return found


def household_buy_race(c) -> list[str]:
    """Two people of one household sent to buy grain in the same turn, the second (sent by the routine, not by the
    model, which cannot see what the others in the house decided) turned away for want of money."""
    found = []
    rows = c.execute("SELECT d.turn, d.person, p.household FROM decisions d JOIN people p ON p.id = d.person "
                     "WHERE d.status = 'rejected' AND d.reasons LIKE '%半斗米%' AND d.prompt_sha = 'code'"
                     " ORDER BY d.id").fetchall()
    for turn, pid, hh in rows:
        other = c.execute("SELECT d.person FROM decisions d JOIN people p ON p.id = d.person WHERE d.turn = ? "
                          "AND p.household = ? AND d.person != ? AND d.status = 'accepted' "
                          "AND json_extract(d.parsed, '$.action') = 'buy_food'", (turn, hh, pid)).fetchone()
        if other:
            found.append(f"第{turn}旬{_name(c, other[0])}买了米，{_name(c, pid)}再去被拦下")
    return found


def away_decided(c) -> list[str]:
    """Someone working outside the mountains given a decision in the village."""
    found = []
    for turn, pid in c.execute("SELECT d.turn, d.person FROM decisions d JOIN ventures v ON v.person = d.person "
                               "WHERE v.kind = '外出做工' AND v.start < d.turn AND d.turn < v.due ORDER BY d.id"):
        found.append(f"第{turn}旬{_name(c, pid)}在山外做工，还在村里拿主意")
    return found


def flat_price(c, turns: int = 36) -> list[str]:
    """The rice price not moving at all for a year or more: something in the price rules is stuck. A price held at
    the least a shop head said he would take, decided in that year, is his choice and is not counted."""
    found, streak, last = [], 0, None
    base = json.loads(c.execute("SELECT value FROM meta WHERE key = 'config'").fetchone()[0])["base_price"]
    held = [(t, json.loads(d)["floor"]) for t, d in c.execute("SELECT turn, data FROM events WHERE kind = 'price_stance'")]
    for turn, price in c.execute("SELECT turn, price FROM prices ORDER BY turn"):
        streak = streak + 1 if price == last else 1
        last = price
        if streak == turns:
            floors = [f for t, f in held if turn - turns < t <= turn]
            if floors and base * min(floors) - 2 <= price <= base * max(floors) + 2:
                continue  # resting at the floors the shop heads chose this year
            found.append(f"米价到第{turn}旬已经一年纹丝不动（{price}文）")
    return found


def asked_the_empty(c, run_len: int = 3) -> list[str]:
    """Someone asking the same person for help turn after turn and being turned down every time."""
    found, last = [], {}
    for turn, actors in c.execute("SELECT turn, actors FROM events WHERE kind = 'refused' AND summary LIKE '%求助%'"
                                  " ORDER BY id"):
        a = json.loads(actors or "[]")
        if len(a) < 2:
            continue
        key = (a[0], a[1])
        prev_turn, streak = last.get(key, (None, 0))
        streak = streak + 1 if prev_turn == turn - 1 else 1
        last[key] = (turn, streak)
        if streak == run_len:
            found.append(f"{_name(c, a[0])}第{turn - run_len + 1}到{turn}旬连着求{_name(c, a[1])}，回回被拒")
    return found


def household_double(c) -> list[str]:
    """Two people of one household doing the same household errand in the same turn."""
    found = []
    rows = c.execute("SELECT d.turn, p.household, json_extract(d.parsed, '$.action'),"
                     " COALESCE(json_extract(d.parsed, '$.args.target'), d.person), COUNT(*) FROM decisions d"
                     " JOIN people p ON p.id = d.person WHERE d.status = 'accepted'"
                     " AND json_extract(d.parsed, '$.action') IN ('see_doctor','sell_land','sell_food','buy_outside')"
                     " GROUP BY 1, 2, 3, CASE WHEN json_extract(d.parsed, '$.action') = 'see_doctor'"
                     " THEN COALESCE(json_extract(d.parsed, '$.args.target'), d.person) ELSE '' END HAVING COUNT(*) > 1")
    for turn, hh, act, _, n in rows:
        what = {"see_doctor": "请郎中", "sell_land": "卖田", "sell_food": "卖粮", "buy_outside": "出山买粮"}[act]
        found.append(f"第{turn}旬{_acc(c, hh)}有{n}个人同时{what}")
    return found


def junior_asked_big(c) -> list[str]:
    """“家底厚，有大主意要拿” put to someone while an older grown member of the household was alive."""
    found = []
    for t, p, f in _ai_forks(c):
        if not f.startswith("家底厚"):
            continue
        hh = c.execute("SELECT household FROM people WHERE id = ?", (p,)).fetchone()[0]
        mine = _age_at(c, p, t)
        older = [q for (q,) in c.execute("SELECT id FROM people WHERE household = ? AND id != ? AND"
                                         " (died_turn IS NULL OR died_turn > ?)", (hh, p, t))
                 if _age_at(c, q, t) > mine and _age_at(c, q, t) >= 16]
        if older:
            found.append(f"第{t}旬问{_name(c, p)}家底的大主意，{_name(c, older[0])}还在当家")
    return found


def shop_gave_itself_hungry(c) -> list[str]:
    """A grain shop's own family going hungry in a turn when it handed out grain."""
    found = []
    for turn, shop in c.execute("SELECT DISTINCT turn, json_extract(data, '$.shop') FROM events WHERE kind IN"
                                " ('work_for_grain','porridge','credit_grain') ORDER BY turn"):
        if c.execute("SELECT 1 FROM events WHERE kind = 'hunger' AND turn = ? AND json_extract(data, '$.household') = ?",
                     (turn, shop)).fetchone():
            found.append(f"第{turn}旬{_acc(c, shop)}往外送粮，自家却断了粮")
    return found


def _living_in(c, hh, turn) -> list[str]:
    return [q for (q,) in c.execute("SELECT id FROM people WHERE household = ? AND born_turn <= ? AND"
                                    " (died_turn IS NULL OR died_turn > ?)", (hh, turn, turn))]


def dependents_levied(c) -> list[str]:
    """Households of only children and old people still paying the autumn levy to the clan granary."""
    found = []
    cfg = json.loads(c.execute("SELECT value FROM meta WHERE key = 'config'").fetchone()[0])
    old = (cfg.get("tunables", {}).get("clan_granary") or {}).get("elder_age", 60)
    # Who lived in each paying house at the time, as the levy recorded it (older runs: today's households).
    recorded = {t: json.loads(d or "{}").get("ages") for t, d in c.execute("SELECT turn, data FROM events"
                                                                         " WHERE kind = 'granary'")}
    for turn, acc in c.execute("SELECT turn, account FROM flows WHERE phase = '义仓秋征' AND (food < 0 OR money < 0)"
                               " GROUP BY turn, account"):
        then = recorded.get(turn)
        ages = then.get(acc, []) if then is not None else [_age_at(c, q, turn) for q in _living_in(c, acc, turn)]
        if ages and all(a < cfg["child_age"] or a >= old for a in ages):
            found.append(f"第{turn}旬{_acc(c, acc)}只剩老小，还交了义仓")
    return found


def carer_bonded(c) -> list[str]:
    """The one grown-up looking after small children taken for debt labour by a creditor who is not greedy."""
    found = []
    for turn, actors, data in c.execute("SELECT turn, actors, data FROM events WHERE kind = 'bonded'"):
        lender, worker = json.loads(actors)[:2]
        data = json.loads(data or "{}")
        if "home_ages" in data:  # recorded at the time: who was at home, and the creditor household's nature
            if data["lender_nature"] == "greedy":
                continue
            others = data["home_ages"]
        else:
            traits = set(json.loads(c.execute("SELECT traits FROM people WHERE id = ?", (lender,)).fetchone()[0]
                                    or "[]"))
            if traits & GREEDY:
                continue
            hh = c.execute("SELECT household FROM people WHERE id = ?", (worker,)).fetchone()[0]
            others = [_age_at(c, q, turn) for q in _living_in(c, hh, turn) if q != worker]
        if others and all(a < 15 for a in others):
            found.append(f"第{turn}旬{_name(c, worker)}被叫去做工抵债，家里只剩弟妹")
    return found


def tenants_paid_nothing(c) -> list[str]:
    """A household renting rice land that brought in no crop and paid no rent in a rice harvest the rest of the
    village did bring in (the free lunch of 12月25日: tenants with no land of their own were left out)."""
    found = []
    for (turn,) in c.execute("SELECT turn FROM events WHERE kind = 'harvest' AND summary LIKE '稻熟%'"):
        grew = {a for (a,) in c.execute("SELECT account FROM flows WHERE turn = ? AND phase = '收成' AND food > 0",
                                        (turn,))}
        if not grew:
            continue
        for (tenant,) in c.execute("SELECT DISTINCT tenant FROM tenancies WHERE start <= ? AND"
                                   " (ended IS NULL OR ended > ?)", (turn, turn)):
            ages = [_age_at(c, q, turn) for q in _living_in(c, tenant, turn)]
            if tenant not in grew and any(16 <= a < 60 for a in ages):  # someone who could have worked it
                found.append(f"第{turn}旬{_acc(c, tenant)}佃了田，秋收没收粮也没交租")
    return found


def outside_money_through_shut_pass(c) -> list[str]:
    """The village's takings from outside still coming in while the pass is shut."""
    found = []
    for (turn,) in c.execute("SELECT f.turn FROM flows f JOIN weather x ON x.turn = f.turn WHERE f.account = 'g_outside'"
                             " AND f.phase = '工钱与开销' AND f.money < 0 AND x.pass_open = 0"):
        found.append(f"第{turn}旬山口不通，山外的钱照样进村")
    return found


def idle_leases(c) -> list[str]:
    """Rented rice land held through a harvest by a household with nobody who could work it."""
    found = []
    for (turn,) in c.execute("SELECT turn FROM events WHERE kind = 'harvest' AND summary LIKE '稻熟%'"):
        for (tenant,) in c.execute("SELECT DISTINCT tenant FROM tenancies WHERE start < ? AND"
                                   " (ended IS NULL OR ended > ?)", (turn, turn)):
            ages = [_age_at(c, q, turn) for q in _living_in(c, tenant, turn)]
            if ages and not any(12 <= a <= 60 for a in ages):
                found.append(f"第{turn}旬{_acc(c, tenant)}家里没人能下地，还佃着田")
    return found


def frozen_unasked(c, span: int = 9) -> list[str]:
    """The price unchanged for a season and more while no shop head had settled how to sell for a year before it
    or during it: the formula stuck, not anyone's choice. (A price resting at the floors the heads chose between
    two asks is their choice.)"""
    asked = {t for (t,) in c.execute("SELECT turn FROM events WHERE kind = 'price_stance'")}
    if not asked and not c.execute("SELECT 1 FROM meta WHERE key = 'config' AND value LIKE '%\"stance\"%'").fetchone():
        return []
    found, start, last = [], None, None
    rows = c.execute("SELECT turn, price FROM prices ORDER BY turn").fetchall()
    for i, (turn, price) in enumerate(rows + [(None, None)]):
        if price != last:
            if start is not None and rows[i - 1][0] - start + 1 >= span and \
                    not any(start - 36 <= a <= rows[i - 1][0] for a in asked):
                found.append(f"第{start}到{rows[i - 1][0]}旬米价卡在{last}文，这一年多粮铺当家一次也没定过卖法")
            start, last = turn, price
    return found


def unsellable_glut(c) -> list[str]:
    """Seasons the shops sat on more than a year's grain while hardly anyone could buy (how deep the want of cash
    went; a finding to read, not a fault)."""
    found = []
    rows = c.execute("SELECT turn, offered, demand FROM prices ORDER BY turn").fetchall()
    for i in range(0, len(rows) - 8, 9):
        season = rows[i:i + 9]
        if all(o > 36 * max(d / 9, 1) for _, o, d in season):
            found.append(f"第{season[0][0]}到{season[-1][0]}旬粮铺压着够吃一年以上的粮，村里没几个人买得起")
    return found


CHECKS = [
    ("同一件事连着几旬问", repeated_forks),
    ("义仓同一旬问两个人", granary_twice),
    ("女子被问说亲", women_asked_to_propose),
    ("一家的事问到女人头上", wives_asked_household),
    ("社仓借给孤儿孤老", shecang_to_cared),
    ("当娘的出嫁丢下孩子", mothers_married_out),
    ("心愿和身份不合", odd_wishes),
    ("闲话添的话对不上", gossip_mismatch),
    ("粮铺长期没有现钱", broke_dealers),
    ("一家几口同一旬都去买米", household_buy_race),
    ("在山外的人还在村里拿主意", away_decided),
    ("米价一年纹丝不动", flat_price),
    ("连着求同一个帮不上的人", asked_the_empty),
    ("一家几口同一旬办同一件事", household_double),
    ("家底大主意问到晚辈头上", junior_asked_big),
    ("粮铺送粮送到自家断粮", shop_gave_itself_hungry),
    ("只剩老小的人家还交义仓", dependents_levied),
    ("照看弟妹的被不黑心的债主叫去做工", carer_bonded),
    ("佃了田却没交租", tenants_paid_nothing),
    ("山口不通山外的钱照样进村", outside_money_through_shut_pass),
    ("家里没人能下地还佃着田", idle_leases),
    ("米价卡住一季，一年多没人定过卖法", frozen_unasked),
    ("粮铺压着一年的粮没人买得起（看钱荒）", unsellable_glut),
]


KIND = {"心软", "重义", "好客", "温和"}
GREEDY = {"贪财", "吝啬"}
NATURES = ("厚道", "平常", "黑心")
SITUATIONS = ("孤儿", "孤老", "寡妇带娃", "有娃", "富户", "穷户", "平常人家")
YEARS = ("平年", "荒年")


def coverage(c) -> dict[tuple[str, str, str], int]:
    """How many decisions were made in each combination of temper, household and year: the cells never reached are
    the parts of the rules no run has tried yet."""
    base = (c.execute("SELECT price FROM prices ORDER BY turn LIMIT 1").fetchone() or [100])[0]
    hungry_turns = {t for (t,) in c.execute("SELECT turn FROM events WHERE kind = 'hunger' GROUP BY turn"
                                           " HAVING COUNT(*) >= 3")}
    price = dict(c.execute("SELECT turn, price FROM prices"))
    cells = {(n, s, y): 0 for n in NATURES for s in SITUATIONS for y in YEARS}
    rows = c.execute("SELECT d.turn, d.person, p.traits, p.household, p.gender FROM decisions d"
                     " JOIN people p ON p.id = d.person").fetchall()
    for turn, pid, traits, hh, gender in rows:
        tr = set(json.loads(traits or "[]"))
        nature = "厚道" if tr & KIND and not tr & GREEDY else "黑心" if tr & GREEDY and not tr & KIND else "平常"
        year = "荒年" if turn in hungry_turns or price.get(turn, base) >= base * 2 else "平年"
        cells[(nature, _situation(c, pid, hh, gender, turn), year)] += 1
    return cells


def _situation(c, pid, hh, gender, turn) -> str:
    members = [q for (q,) in c.execute("SELECT id FROM people WHERE household = ? AND born_turn <= ? AND"
                                       " (died_turn IS NULL OR died_turn > ?)", (hh, turn, turn))] or [pid]
    ages = [_age_at(c, q, turn) for q in members]
    if all(a < 16 for a in ages):
        return "孤儿"
    if all(a >= 60 for a in ages):
        return "孤老"
    kids = any(a < 15 for a in ages)
    # A woman on her own with her own young children (the stored spouse is today's, close enough for a tally).
    alone_mother = gender == "F" and c.execute("SELECT spouse IS NULL FROM people WHERE id = ?", (pid,)).fetchone()[0] \
        and any(_age_at(c, q, turn) < 15 for (q,) in c.execute("SELECT id FROM people WHERE mother = ? AND"
                                                               " born_turn <= ?", (pid, turn)))
    if alone_mother:
        return "寡妇带娃"
    snap = c.execute("SELECT money, food FROM snapshots WHERE account = ? AND turn <= ? ORDER BY turn DESC LIMIT 1",
                     (hh, turn)).fetchone()
    if snap and snap[0] >= 8000:
        return "富户"
    if snap and snap[0] < 200 and snap[1] < 2:
        return "穷户"
    return "有娃" if kids else "平常人家"


def coverage_report(cells: dict) -> str:
    lines = ["| 性子＼处境 | " + " | ".join(SITUATIONS) + " |", "|" + "---|" * (len(SITUATIONS) + 1)]
    for y in YEARS:
        for n in NATURES:
            lines.append(f"| {n}·{y} | " + " | ".join(str(cells[(n, s, y)]) for s in SITUATIONS) + " |")
    empty = [f"{n}·{s}·{y}" for (n, s, y), v in cells.items() if v == 0]
    lines.append(f"没碰到过的格子（{len(empty)} 个）：" + ("、".join(empty) if empty else "无"))
    return "\n".join(lines)


def run(run_dir) -> dict[str, list[str]]:
    c = sqlite3.connect(Path(run_dir) / "world.db")
    try:
        return {title: fn(c) for title, fn in CHECKS}
    finally:
        c.close()


def run_coverage(run_dir) -> dict:
    c = sqlite3.connect(Path(run_dir) / "world.db")
    try:
        return coverage(c)
    finally:
        c.close()


def report(results: dict[str, list[str]], limit: int = 5) -> str:
    lines = []
    for title, found in results.items():
        mark = "通过" if not found else f"{len(found)} 处"
        lines.append(f"- {title}：{mark}")
        lines += [f"    {x}" for x in found[:limit]]
        if len(found) > limit:
            lines.append(f"    ……还有 {len(found) - limit} 处")
    return "\n".join(lines)


# ---- small helpers ----------------------------------------------------------------------------------

def _name(c, pid):
    r = c.execute("SELECT name FROM people WHERE id = ?", (pid,)).fetchone()
    return r[0] if r else pid


def _gender(c, pid):
    r = c.execute("SELECT gender FROM people WHERE id = ?", (pid,)).fetchone()
    return r[0] if r else None


def _acc(c, aid):
    r = c.execute("SELECT name FROM accounts WHERE id = ?", (aid,)).fetchone()
    return r[0] if r else aid


def _age_at(c, pid, turn):
    """Age at a past turn: the stored age is today's for the living and the age at death for the dead."""
    age, died = c.execute("SELECT age, died_turn FROM people WHERE id = ?", (pid,)).fetchone()
    ref = died if died is not None else (c.execute("SELECT MAX(turn) FROM events").fetchone()[0] or turn)
    return age - (ref - turn) // 36

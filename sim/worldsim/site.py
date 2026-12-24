"""A local static website for a run: map, charts, timeline, full event log and one page per person.
Plain HTML and inline SVG, no scripts, no network."""

from __future__ import annotations

import html
import json
from pathlib import Path

from . import cal
from .engine import open_world
from .report import year_overview
from .state import World

CSS = """
body{font-family:"PingFang SC","Noto Sans CJK SC","Microsoft YaHei",sans-serif;margin:0;color:#222;background:#faf8f3;line-height:1.6}
header{background:#3b4a3f;color:#f3efe4;padding:14px 24px}header a{color:#f3efe4}
main{max-width:1100px;margin:0 auto;padding:18px 24px}
h1{font-size:22px;margin:0}h2{font-size:19px;border-bottom:1px solid #d8d2c4;padding-bottom:4px;margin-top:28px}
h3{font-size:16px;margin-bottom:4px}a{color:#2f5d8a;text-decoration:none}a:hover{text-decoration:underline}
.note{color:#6b6458;font-size:13px}.grid{display:grid;grid-template-columns:1fr 1fr;gap:18px}
table{border-collapse:collapse;font-size:14px;width:100%}td,th{border-bottom:1px solid #e4dfd3;padding:4px 6px;text-align:left;vertical-align:top}
details{margin:4px 0}summary{cursor:pointer;font-weight:600}.ev{font-size:14px;margin:2px 0}.id{color:#8a8172;font-size:12px}
.dead{color:#8a8172}.tag{display:inline-block;background:#e8e2d3;border-radius:3px;padding:0 5px;font-size:12px;margin-right:4px}
.bad{background:#f1d6cf}.good{background:#d7e8d2}svg text{font-family:inherit}
"""


def esc(s) -> str:
    return html.escape(str(s))


def page(title: str, body: str, depth: int = 0) -> str:
    up = "../" * depth
    return (f"<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'><title>{esc(title)}</title>"
            f"<style>{CSS}</style></head><body><header><h1>{esc(title)}</h1>"
            f"<div><a href='{up}index.html'>总览</a> · <a href='{up}people.html'>人物</a> · "
            f"<a href='{up}events-1.html'>完整日志</a></div></header><main>{body}</main></body></html>")


def ev_link(eid: int, w: World, depth: int = 0) -> str:
    row = w.con.execute("SELECT turn FROM events WHERE id = ?", (eid,)).fetchone()
    year = cal.year_of(row["turn"]) if row and row["turn"] > 0 else 1
    return f"<a class='id' href='{'../' * depth}events-{year}.html#e{eid}'>#{eid}</a>"


def person_link(w: World, pid: str, depth: int = 0) -> str:
    row = w.con.execute("SELECT name, alive FROM people WHERE id = ?", (pid,)).fetchone()
    if not row:
        return esc(w.name(pid))
    cls = "" if row["alive"] else " class='dead'"
    return f"<a{cls} href='{'../' * depth}people/{pid}.html'>{esc(row['name'])}</a>"


def event_html(w: World, e, depth: int = 0) -> str:
    causes = json.loads(e["causes"])
    cause = ("　起因 " + " ".join(ev_link(c, w, depth) for c in causes[:6])) if causes else ""
    dec = f"　<span class='id'>决定 D{e['decision']}</span>" if e["decision"] else ""
    return (f"<div class='ev' id='e{e['id']}'><span class='id'>#{e['id']} {esc(cal.label(e['turn']))}</span> "
            f"{esc(e['summary'])}{dec}{cause}</div>")


# ---- charts ----------------------------------------------------------------------------------

def line_chart(series: dict[str, list[tuple[int, float]]], title: str, width=520, height=200) -> str:
    colors = ["#2f5d8a", "#b5562f", "#5b8a3a", "#8a5b9a", "#a08a2f"]
    pts = [v for s in series.values() for _, v in s]
    if not pts:
        return ""
    xs = [t for s in series.values() for t, _ in s]
    x0, x1 = min(xs), max(xs) or 1
    y1 = max(pts) * 1.1 or 1
    pad = 36
    def X(t):
        return pad + (t - x0) / max(x1 - x0, 1) * (width - pad - 10)
    def Y(v):
        return height - 24 - v / y1 * (height - 44)
    out = [f"<svg viewBox='0 0 {width} {height}' width='100%' role='img' aria-label='{esc(title)}'>",
           f"<text x='{pad}' y='14' font-size='13'>{esc(title)}</text>"]
    for frac in (0, 0.5, 1):
        v = y1 * frac
        out.append(f"<line x1='{pad}' x2='{width - 10}' y1='{Y(v):.1f}' y2='{Y(v):.1f}' stroke='#e4dfd3'/>")
        out.append(f"<text x='2' y='{Y(v) + 4:.1f}' font-size='10' fill='#8a8172'>{int(v)}</text>")
    years = (x1 - x0 + 1) // cal.TURNS_PER_YEAR + 1
    for y in range(1, years + 1):
        t = cal.abs_turn(y, 1)
        if x0 <= t <= x1:
            out.append(f"<text x='{X(t):.1f}' y='{height - 6}' font-size='10' fill='#8a8172'>{esc(cal.year_name(y))}</text>")
    for i, (name, s) in enumerate(series.items()):
        c = colors[i % len(colors)]
        path = " ".join(f"{X(t):.1f},{Y(v):.1f}" for t, v in s)
        out.append(f"<polyline fill='none' stroke='{c}' stroke-width='1.6' points='{path}'/>")
        out.append(f"<text x='{width - 140}' y='{30 + i * 14}' font-size='11' fill='{c}'>— {esc(name)}</text>")
    out.append("</svg>")
    return "".join(out)


def map_svg(w: World) -> str:
    places = w.con.execute("SELECT * FROM places ORDER BY id").fetchall()
    pos = {p["id"]: (p["x"], p["y"]) for p in places}
    out = ["<svg viewBox='0 0 640 640' width='100%' role='img' aria-label='村子地图'>",
           "<rect x='0' y='0' width='640' height='640' fill='#eef0e4'/>"]
    for e in w.edges():
        (x1, y1), (x2, y2) = pos[e["a"]], pos[e["b"]]
        dash = " stroke-dasharray='6 4'" if e["kind"] != "road" else ""
        out.append(f"<line x1='{x1}' y1='{y1}' x2='{x2}' y2='{y2}' stroke='#9a8f78' stroke-width='3'{dash}/>")
        label = {"road": "", "mountain": "山路", "pass": "山口小路"}[e["kind"]]
        out.append(f"<text x='{(x1 + x2) / 2 + 6}' y='{(y1 + y2) / 2}' font-size='11' fill='#6b6458'>"
                   f"{esc(label)}{e['days']:g}天</text>")
    for p in places:
        x, y = pos[p["id"]]
        homes = w.con.execute("SELECT COUNT(*) FROM people WHERE alive = 1 AND home = ?", (p["id"],)).fetchone()[0]
        out.append(f"<circle cx='{x}' cy='{y}' r='{10 + homes * 1.5}' fill='#c9b98f' stroke='#5b513d'/>")
        out.append(f"<text x='{x + 14 + homes * 1.5}' y='{y + 4}' font-size='14' font-weight='600'>{esc(p['name'])}</text>")
        if homes:
            out.append(f"<text x='{x + 14 + homes * 1.5}' y='{y + 20}' font-size='11' fill='#6b6458'>住着{homes}个有名字的人</text>")
    out.append("</svg>")
    return "".join(out)


# ---- pages ---------------------------------------------------------------------------------

def index_page(w: World, info: dict) -> str:
    q = lambda sql, *a: w.con.execute(sql, a).fetchall()
    price = [(r["turn"], r["price"]) for r in q("SELECT turn, price FROM prices ORDER BY turn")]
    village = [(r["turn"], r["size"]) for r in q("SELECT turn, size FROM village ORDER BY turn")]
    mood = [(r["turn"], r["mood"]) for r in q("SELECT turn, mood FROM village ORDER BY turn")]
    def food(acc):
        return [(r["turn"], r["food"]) for r in q("SELECT turn, food FROM snapshots WHERE account = ? ORDER BY turn", acc)]
    def money(acc):
        return [(r["turn"], r["money"]) for r in q("SELECT turn, money FROM snapshots WHERE account = ? ORDER BY turn", acc)]
    pop = []
    for t in range(1, info["turns"] + 1, 3):
        n = w.con.execute("SELECT COUNT(*) FROM people WHERE born_turn <= ? AND (died_turn IS NULL OR died_turn > ?)",
                          (t, t)).fetchone()[0]
        pop.append((t, n))
    body = [f"<p class='note'>示例世界，所有设定都是 placeholder。种子 {info['seed']}，跑了 {info['years']} 年（{info['turns']} 旬），"
            f"决定来自{'假模型（规则写死）' if info['model'] in ('fake', 'replay') else esc(info['model'])}。"
            f"事件 {info['events']} 个，其中重要事件 {info['important_events']} 个；决定 {info['decisions']} 个，"
            f"被拦下 {info['rejected']} 个。历史哈希 <code>{info['digest'][:16]}…</code></p>",
            "<div class='grid'><div><h2>地图</h2>", map_svg(w), "</div><div><h2>走势</h2>",
            line_chart({"米价（文/斗）": price}, "米价"),
            line_chart({"钱家存粮": food("h_qian"), "义仓存粮": food("h_yicang"), "山神庙存粮": food("h_guan")}, "三股势力的存粮（斗）"),
            line_chart({"钱家现钱": money("h_qian"), "义仓现钱": money("h_yicang")}, "钱家和义仓的现钱（文）"),
            line_chart({"有名字的人（在世）": pop}, "有名字的人数"),
            line_chart({"其余村民人数": village, "村民心情": mood}, "其余村民"),
            "</div></div><h2>时间线</h2><p class='note'>每年先看总览，再展开每月的重要事件。点 #编号 可以在完整日志里看到它和它的起因。</p>"]
    for y in range(1, info["years"] + 1):
        body.append(f"<h3>{esc(cal.year_name(y))}</h3><ul>" + "".join(f"<li>{esc(x)}</li>" for x in year_overview(w, y)) + "</ul>")
        lo, hi = cal.abs_turn(y, 1), cal.abs_turn(y, cal.TURNS_PER_YEAR)
        for m in range(1, 13):
            a, b = lo + (m - 1) * 3, lo + m * 3 - 1
            rows = q("SELECT * FROM events WHERE turn BETWEEN ? AND ? AND important = 1 AND kind != 'hunger' ORDER BY id", a, b)
            hunger = q("SELECT COUNT(*) AS n FROM events WHERE turn BETWEEN ? AND ? AND kind = 'hunger'", a, b)[0]["n"]
            if not rows and not hunger:
                continue
            extra = f"，另有{hunger}次断粮" if hunger else ""
            body.append(f"<details><summary>{esc(cal.MONTHS[m - 1])}（{len(rows)}件{extra}）</summary>"
                        + "".join(event_html(w, e) for e in rows) + "</details>")
    return page("云岫村（示例世界）", "".join(body))


def people_index(w: World) -> str:
    rows = w.all_people()
    body = ["<table><tr><th>名字</th><th>性别</th><th>年龄</th><th>职业</th><th>家</th><th>状态</th><th>来历</th></tr>"]
    origin = {"seed": "开局", "born": "出生", "married_in": "嫁娶进来", "outsider": "外来"}
    for p in sorted(rows, key=lambda r: (not r["alive"], r["origin"] != "seed", r["id"])):
        state = "在世" if p["alive"] else f"{esc(p['death_cause'])}（{esc(cal.label(p['died_turn']))}）"
        body.append(f"<tr><td>{person_link(w, p['id'])}</td><td>{'男' if p['gender'] == 'M' else '女'}</td><td>{p['age']}</td>"
                    f"<td>{esc(p['job'])}</td><td>{esc(w.name(p['household']))}</td><td>{state}</td>"
                    f"<td>{origin.get(p['origin'], p['origin'])}</td></tr>")
    body.append("</table>")
    return page("人物", "".join(body))


def person_page(w: World, pid: str) -> str:
    p = w.person(pid)
    want, fear = json.loads(p["want"]), json.loads(p["fear"])
    secret = w.fact(p["secret"]) if p["secret"] else None
    q = lambda sql, *a: w.con.execute(sql, a).fetchall()
    born = "开局时已" + str(p["age"] - (cal.year_of(w.turn) - 1)) + "岁" if p["origin"] == "seed" else \
        ("生于" + cal.label(p["born_turn"]) if p["origin"] == "born" else ("来到村里" if p["origin"] == "outsider" else "嫁娶进村"))
    life = "在世" if p["alive"] else f"{p['death_cause']}于{cal.label(p['died_turn'])}"
    fam = []
    for k, label in (("father", "父"), ("mother", "母"), ("spouse", "配偶")):
        if p[k]:
            fam.append(f"{label}：{person_link(w, p[k], 1)}")
    kids = q("SELECT id FROM people WHERE father = ? OR mother = ? ORDER BY born_turn", pid, pid)
    if kids:
        fam.append("子女：" + "、".join(person_link(w, k["id"], 1) for k in kids))
    body = [f"<p>{'男' if p['gender'] == 'M' else '女'}，{p['age']}岁，{esc(p['job'])}，家：{esc(w.name(p['household']))}，"
            f"住{esc(w.name(p['home']))}。{esc(born)}，{esc(life)}。</p>",
            f"<p>{'　'.join(fam)}</p>" if fam else "",
            "<table>",
            f"<tr><th>欲望</th><td>{esc(want['text'])}</td></tr><tr><th>恐惧</th><td>{esc(fear['text'])}</td></tr>",
            f"<tr><th>秘密</th><td>{esc(secret['text']) if secret else '（未成年，还没有）'}</td></tr>",
            f"<tr><th>性格</th><td>{esc('、'.join(json.loads(p['traits'])))}</td></tr></table>"]
    rels = q("SELECT * FROM relationships WHERE a = ? ORDER BY abs(trust) DESC, b LIMIT 15", pid)
    if rels:
        body.append("<h2>人际关系</h2><table><tr><th>对谁</th><th>关系</th><th>信任</th></tr>")
        for r in rels:
            body.append(f"<tr><td>{person_link(w, r['b'], 1)}</td><td>{esc(r['kind'])}</td><td>{r['trust']}</td></tr>")
        body.append("</table>")
    know = q("SELECT k.*, f.text, f.kind FROM knowledge k JOIN facts f ON f.id = k.fact WHERE k.person = ? ORDER BY k.turn, k.fact", pid)
    body.append(f"<h2>知道什么（{len(know)}条）</h2><table><tr><th>消息</th><th>何时知道</th><th>从谁那里</th></tr>")
    for k in know:
        via = person_link(w, k["via_person"], 1) if k["via_person"] else ("开局就知道" if k["turn"] == 0 else "亲历")
        src = f" {ev_link(k['via_event'], w, 1)}" if k["via_event"] else ""
        body.append(f"<tr><td><span class='tag'>{esc(k['kind'])}</span>{esc(k['text'])}</td><td>{esc(cal.label(k['turn']))}</td>"
                    f"<td>{via}{src}</td></tr>")
    body.append("</table>")
    decs = q("SELECT * FROM decisions WHERE person = ? ORDER BY id", pid)
    if decs:
        body.append(f"<h2>做过的决定（{len(decs)}个）</h2>")
        for d in decs:
            parsed = json.loads(d["parsed"]) if d["parsed"] else {}
            ok = d["status"] == "accepted"
            reasons = "；".join(r["text"] for r in json.loads(d["reasons"]))
            alt = parsed.get("rejected_alternative", {}) or {}
            body.append(f"<div class='ev'><span class='tag {'good' if ok else 'bad'}'>{'执行' if ok else '拦下'}</span>"
                        f"<span class='id'>D{d['id']} {esc(cal.label(d['turn']))}</span> {esc(parsed.get('action', '?'))}："
                        f"{esc(parsed.get('reason', ''))}。预期：{esc((parsed.get('expected_gain') or {}).get('text', ''))}。"
                        f"风险：{esc((parsed.get('risk') or {}).get('text', ''))}。没选：{esc(alt.get('action', ''))}（{esc(alt.get('why', ''))}）"
                        + (f"。<b>拦下原因：</b>{esc(reasons)}" if not ok else "") + "</div>")
    evs = q("SELECT * FROM events WHERE actors LIKE ? AND kind NOT IN ('gossip') ORDER BY id", f'%"{pid}"%')
    body.append(f"<h2>经历（{len(evs)}件）</h2>" + "".join(event_html(w, e, 1) for e in evs))
    return page(p["name"], "".join(body), depth=1)


def events_page(w: World, year: int) -> str:
    lo, hi = cal.abs_turn(year, 1), cal.abs_turn(year, cal.TURNS_PER_YEAR)
    if year == 1:
        lo = -10 ** 6
    rows = w.con.execute("SELECT * FROM events WHERE turn BETWEEN ? AND ? ORDER BY id", (lo, hi)).fetchall()
    years = cal.year_of(w.turn)
    nav = " · ".join(f"<a href='events-{y}.html'>{esc(cal.year_name(y))}</a>" for y in range(1, years + 1))
    return page(f"完整日志：{cal.year_name(year)}", f"<p>{nav}</p><p class='note'>{len(rows)}个事件。</p>"
                + "".join(event_html(w, e) for e in rows))


def write_site(run_dir) -> Path:
    run_dir = Path(run_dir)
    info = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    w = open_world(run_dir)
    out = run_dir / "site"
    (out / "people").mkdir(parents=True, exist_ok=True)
    (out / "index.html").write_text(index_page(w, info), encoding="utf-8")
    (out / "people.html").write_text(people_index(w), encoding="utf-8")
    for p in w.all_people():
        (out / "people" / f"{p['id']}.html").write_text(person_page(w, p["id"]), encoding="utf-8")
    for y in range(1, info["years"] + 1):
        (out / f"events-{y}.html").write_text(events_page(w, y), encoding="utf-8")
    w.con.close()
    return out / "index.html"

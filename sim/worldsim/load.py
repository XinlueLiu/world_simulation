"""Load a world folder (JSON files) into a fresh SQLite database."""

from __future__ import annotations

import json
from pathlib import Path

from . import db, land, psyche, scales, trend
from .state import World


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def load_config(world_dir: str | Path) -> dict:
    cfg = read_json(Path(world_dir) / "config.json")
    tun = Path(world_dir) / "tunables.json"
    cfg["tunables"] = read_json(tun) if tun.exists() else {}
    bg = Path(world_dir) / "marry_in.json"
    cfg["marry_in"] = read_json(bg) if bg.exists() else {}
    rules = Path(world_dir) / "village_rules.json"
    cfg["village_rules"] = read_json(rules) if rules.exists() else {}
    apply_calendar(cfg)
    apply_tunables(cfg)
    return cfg


def apply_tunables(cfg: dict) -> None:
    """Numbers that live in the world's tunables.json rather than in code (placeholders)."""
    from . import land, refugee
    land.configure(cfg.get("tunables", {}).get("land", {}))
    refugee.configure(cfg.get("tunables", {}).get("refugees", {}))


def apply_calendar(cfg: dict) -> None:
    from . import cal
    cal.FIRST_YEAR_INDEX = cfg.get("first_year_index", 42)
    cal.TURNS_PER_YEAR = cfg.get("turns_per_year", 36)


def build(world_dir: str | Path, db_path: str | Path, seed: int, overrides: dict | None = None) -> World:
    world_dir = Path(world_dir)
    cfg = load_config(world_dir)
    cfg.update({k: v for k, v in (overrides or {}).items() if v is not None})
    con = db.create(db_path)
    db.set_meta(con, "seed", seed)
    db.set_meta(con, "turn", 0)
    db.set_meta(con, "world", cfg["name"])
    db.set_meta(con, "config", db.jdump(cfg))

    places = read_json(world_dir / "places.json")
    for p in places["places"]:
        con.execute("INSERT INTO places VALUES (?,?,?,?,?,?)",
                    (p["id"], p["name"], p["desc"], p["x"], p["y"], p["gossip"]))
    for e in places["edges"]:
        con.execute("INSERT INTO edges VALUES (?,?,?,?)", (e["a"], e["b"], e["days"], e["kind"]))

    hh = read_json(world_dir / "households.json")
    for f in hh["factions"]:
        con.execute("INSERT INTO factions VALUES (?,?,?,?)", (f["id"], f["name"], f["goal"], f["head"]))
    for h in hh["households"]:
        con.execute(
            "INSERT INTO accounts (id, name, kind, food, money, seller, reserve, faction, controllers,"
            " rice_mu, wheat_mu, landlord, rent_share, temple_income)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (h["id"], h["name"], "household", h["food"], h["money"], int(h.get("seller", False)),
             h.get("reserve", 0), h.get("faction"), db.jdump(h.get("controllers", [])),
             h.get("rice_mu", 0), h.get("wheat_mu", 0), h.get("landlord"), h.get("rent_share", 0),
             h.get("income_from_townsfolk", 0)))
    for g in hh["groups"]:
        con.execute("INSERT INTO accounts (id, name, kind, food, money, size) VALUES (?,?,?,?,?,?)",
                    (g["id"], g["name"], "group", g["food"], g["money"], g.get("size", 0)))

    for p in read_json(world_dir / "people.json")["people"]:
        con.execute(
            "INSERT INTO people (id, name, age, birth_month, job, home, work_place, location, household,"
            " income, faction, public, traits, want, fear, secret, gender, spouse, father, mother, born_turn,"
            " background) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (p["id"], p["name"], p["age"], p["birth_month"], p["job"], p["home"], p["work_place"],
             p["home"], p["household"], p["income"], p.get("faction"), int(p["public"]),
             db.jdump(p["traits"]), db.jdump(p["want"]), db.jdump(p["fear"]), p.get("secret"),
             p["gender"], p.get("spouse"), p.get("father"), p.get("mother"), -p["age"] * cfg.get("turns_per_year", 36),
             db.jdump(p.get("background", {}))))

    psyche.init_people(World(con, cfg))
    land.init(World(con, cfg))
    trend.init(World(con, cfg), trend.load_trends(world_dir))
    if cfg.get("architecture", 1) >= 2:
        scales.init(World(con, cfg))
        from . import villagers
        villagers.init(World(con, cfg))
        from . import granary
        granary.init(World(con, cfg))

    for r in read_json(world_dir / "relationships.json")["relationships"]:
        con.execute("INSERT INTO relationships VALUES (?,?,?,?)", (r["a"], r["b"], r["kind"], r["ab"]))
        con.execute("INSERT INTO relationships VALUES (?,?,?,?)", (r["b"], r["a"], r["kind"], r["ba"]))

    world = World(con, cfg)
    seed_event = world.event("seed", "开局：世界按种子文件设定。", causes=[], important=False)

    for f in read_json(world_dir / "facts.json")["facts"]:
        truth = None if f["truth"] is None else int(bool(f["truth"]))
        con.execute(
            "INSERT INTO facts (id, kind, text, truth, subject, harm_to, spread, created_turn, source_event)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (f["id"], f["kind"], f["text"], truth, f.get("subject"), f.get("harm_to"),
             f.get("spread", 0.0), 0, seed_event))
        for pid in f["known_by"]:
            world.learn(pid, f["id"], None, seed_event)

    for d in read_json(world_dir / "debts.json")["debts"]:
        ev = world.event(
            "seed", f"去年：{world.name(d['borrower'])}欠{world.name(d['lender'])}{d['principal']}文（{d['note']}），"
                    f"{world.label(d['due'])}到期。",
            causes=[seed_event], actors=[], data=d)
        con.execute(
            "INSERT INTO debts (lender, borrower, principal, balance, rate, due, status, note, created_turn,"
            " origin_event) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (d["lender"], d["borrower"], d["principal"], float(d["principal"]), d["rate"], d["due"],
             "open", d["note"], 0, ev))
    validate(world)
    con.commit()
    return world


def validate(world: World) -> None:
    """Catch broken references in the world files before a run starts."""
    con = world.con
    place_ids = {r["id"] for r in con.execute("SELECT id FROM places")}
    acc_ids = {r["id"] for r in con.execute("SELECT id FROM accounts")}
    person_ids = {r["id"] for r in con.execute("SELECT id FROM people")}
    fact_ids = {r["id"] for r in con.execute("SELECT id FROM facts")}
    problems = []
    for e in con.execute("SELECT * FROM edges"):
        if e["a"] not in place_ids or e["b"] not in place_ids:
            problems.append(f"edge {e['a']}-{e['b']}")
    for p in world.people():
        for key in ("home", "work_place"):
            if p[key] not in place_ids:
                problems.append(f"{p['id']} {key}={p[key]}")
        if p["household"] not in acc_ids:
            problems.append(f"{p['id']} household={p['household']}")
        if p["secret"] and p["secret"] not in fact_ids:
            problems.append(f"{p['id']} secret={p['secret']}")
    for r in con.execute("SELECT * FROM relationships"):
        if r["a"] not in person_ids or r["b"] not in person_ids:
            problems.append(f"relationship {r['a']}-{r['b']}")
    for k in con.execute("SELECT * FROM knowledge"):
        if k["person"] not in person_ids:
            problems.append(f"knowledge {k['person']}")
    for p in world.people():
        for key in ("spouse", "father", "mother"):
            if p[key] and p[key] not in person_ids:
                problems.append(f"{p['id']} {key}={p[key]}")
    for a in con.execute("SELECT * FROM accounts"):
        for c in json.loads(a["controllers"]):
            if c not in person_ids:
                problems.append(f"controller {c}")
    if problems:
        raise ValueError("world files have broken references: " + "; ".join(problems))

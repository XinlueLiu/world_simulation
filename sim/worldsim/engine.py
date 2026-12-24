"""The turn loop, and run / replay entry points."""

from __future__ import annotations

import json
import time
from pathlib import Path

from . import cal, life, load, minds, systems
from .db import connect, history_digest, jdump, set_meta
from .models import Recorder, ReplayModel, make_model
from .state import World


def step(w: World, model=None) -> None:
    """Advance the world by one turn (one xun)."""
    t = w.turn + 1
    systems.start_turn(w, t)
    systems.aging(w)
    life.coming_of_age(w)
    systems.weather(w)
    systems.harvest(w)
    systems.set_price(w)
    systems.income(w)
    life.illness(w)
    life.marriage_season(w)
    life.births(w)
    acted = minds.decide_all(w, model) if model is not None else set()
    market_ev = systems.market(w)
    systems.orphans(w)
    systems.eat(w, market_ev)
    systems.debts(w)
    systems.granary(w)
    life.deaths(w)
    life.split_households(w)
    life.village_year(w)
    life.outsiders(w)
    life.immortal_sighting(w)
    systems.return_home(w, acted)
    systems.gossip(w)
    systems.fade_rumors(w)
    systems.snapshot(w)
    systems.check_invariants(w)
    w.con.commit()


def run(world_dir, out_dir, *, seed: int, years: int | None = None, model_kind: str = "fake",
        replies_from: str | None = None, quiet: bool = False) -> dict:
    """Build the world from its files and run it. model_kind: none, fake, replay, openai, anthropic."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    w = load.build(world_dir, out / "world.db", seed)
    years = years or w.cfg["years"]
    turns = years * cal.TURNS_PER_YEAR
    model = None
    if model_kind != "none":
        if model_kind == "replay":
            model = ReplayModel(replies_from)
            copy = out / "replies.jsonl"
            if Path(replies_from).resolve() != copy.resolve():
                copy.write_text(Path(replies_from).read_text(encoding="utf-8"), encoding="utf-8")
        else:
            model = Recorder(make_model(model_kind, seed, run_dir=out), out / "replies.jsonl")
    set_meta(w.con, "model", model_kind)
    started = time.time()
    for _ in range(turns):
        try:
            step(w, model)
        except Exception:
            w.con.close()
            raise
        if not quiet and w.turn % cal.TURNS_PER_YEAR == 0:
            print(f"  {cal.year_name(cal.year_of(w.turn))}跑完（第{w.turn}回合），用时{time.time() - started:.1f}秒",
                  flush=True)
    elapsed = time.time() - started
    digest = history_digest(w.con)
    summary = run_summary(w)
    info = {"seed": seed, "years": years, "turns": turns, "model": model_kind, "seconds": round(elapsed, 2),
            "digest": digest, **summary}
    (out / "run.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    w.con.close()
    pending = out / "pending.json"
    if pending.exists():
        pending.unlink()
    return info


def advance(world_dir, run_dir, *, seed: int, years: int) -> dict:
    """Run a file-model simulation as far as the saved answers go. Deterministic, so it simply
    replays from the start each time and stops at the first turn that still needs answers."""
    from .models import NeedAnswers
    try:
        return {"status": "done", **run(world_dir, run_dir, seed=seed, years=years, model_kind="file", quiet=True)}
    except NeedAnswers as e:
        return {"status": "waiting", "turn": e.turn, "pending": str(e.path)}


def run_summary(w: World) -> dict:
    c = w.con
    def n(sql, *a):
        return c.execute(sql, a).fetchone()[0]
    return {
        "events": n("SELECT COUNT(*) FROM events"),
        "important_events": n("SELECT COUNT(*) FROM events WHERE important = 1"),
        "decisions": n("SELECT COUNT(*) FROM decisions"),
        "accepted": n("SELECT COUNT(*) FROM decisions WHERE status = 'accepted'"),
        "rejected": n("SELECT COUNT(*) FROM decisions WHERE status = 'rejected'"),
        "births": n("SELECT COUNT(*) FROM events WHERE kind = 'birth'"),
        "deaths": n("SELECT COUNT(*) FROM events WHERE kind = 'death'"),
        "marriages": n("SELECT COUNT(*) FROM events WHERE kind = 'marriage'"),
        "outsiders": n("SELECT COUNT(*) FROM events WHERE kind = 'outsider'"),
        "immortal_sightings": n("SELECT COUNT(*) FROM events WHERE kind = 'immortal'"),
        "living_named": n("SELECT COUNT(*) FROM people WHERE alive = 1"),
        "ever_named": n("SELECT COUNT(*) FROM people"),
        "village_size": c.execute("SELECT size FROM accounts WHERE id = 'g_village'").fetchone()[0],
    }


def open_world(out_dir) -> World:
    out = Path(out_dir)
    con = connect(out / "world.db")
    cfg = json.loads(con.execute("SELECT value FROM meta WHERE key = 'config'").fetchone()[0]) \
        if con.execute("SELECT 1 FROM meta WHERE key = 'config'").fetchone() else None
    if cfg is None:
        raise RuntimeError("database has no stored config")
    load.apply_calendar(cfg)
    return World(con, cfg)

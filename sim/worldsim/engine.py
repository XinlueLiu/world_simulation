"""The turn loop, and run / replay entry points."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from . import caravan, cal, economy, gov, granary, land, law, life, load, match, minds, psyche, refugee, scales, shop, systems, tenancy, trend, troops, unrest, worldwill
from .db import connect, get_meta, history_digest, jdump, set_meta
from .nature.decide import usage_summary
from .models import Recorder, ReplayModel, make_model
from .state import World


def step(w: World, model=None) -> None:
    """Advance the world by one turn (one xun)."""
    t = w.turn + 1

    def do(phase, fn, *a):
        w.phase = phase
        out = fn(w, *a)
        w.phase = "其他"
        return out

    systems.start_turn(w, t)
    totals = systems.totals(w)  # money and grain in the whole world when the turn starts
    systems.aging(w)
    life.coming_of_age(w)
    systems.weather(w)
    do("山外大势", trend.each_turn)
    do("里长", gov.year_start)
    if w.cfg.get("architecture", 1) >= 2:
        scales.tick(w)
    do("佃田", tenancy.year_start)
    do("义田", granary.lease)
    do("陈米", shop.spoil)
    do("收成与交租", systems.harvest)
    systems.set_price(w)
    do("工钱与开销", systems.income)
    do("长工工钱", economy.wages)
    do("看病", life.illness)
    do("婚事", life.marriage_season)
    do("外出到期", economy.term_ends)
    life.births(w)
    psyche.start_of_turn(w)
    acted = minds.decide_all(w, model) if model is not None else set()
    market_ev = do("集市买粮", systems.market)
    do("童养媳", life.child_brides)
    do("义仓接济", systems.orphans)
    do("义仓开仓", economy.granary_relief)
    do("社仓", granary.lend)
    do("粮铺赈济", shop.relief)
    do("吃粮", systems.eat, market_ev)
    do("到期的债", systems.debts)
    do("义仓秋征", systems.granary)
    do("丧事", life.deaths)
    do("分家", life.split_households)
    life.village_year(w)
    worldwill.world_will(w, model)
    do("节令", life.customs)
    do("大户花销", economy.rich_spending)
    land.year_end(w)
    do("筑堤", land.dike)
    land.storm_damage(w)
    do("山外", economy.outside)
    do("运粮", caravan.arrive)
    do("雇脚夫", caravan.send)
    do("流民", refugee.resolve)
    do("再提亲", match.lapse)
    do("过兵", troops.resolve)
    troops.retaliate(w)
    do("吃大户", unrest.tick)
    do("小偷小摸", law.petty)
    do("议罪", law.lapse_cases)
    do("徭役", gov.corvee)
    do("催田赋", gov.lapse_arrears)
    gov.lapse_reports(w)
    do("外来人", life.outsiders)
    life.immortal_sighting(w)
    systems.return_home(w, acted)
    systems.gossip(w)
    systems.fade_rumors(w)
    psyche.end_of_turn(w)
    systems.snapshot(w)
    systems.check_invariants(w, totals)
    w.con.commit()


def run(world_dir, out_dir, *, seed: int, years: int | None = None, model_kind: str = "fake",
        replies_from: str | None = None, quiet: bool = False, on_build=None, trend: str | None = None,
        arch: int | None = None) -> dict:
    """Build the world from its files and run it. model_kind: none, fake, replay, openai, anthropic."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    w = load.build(world_dir, out / "world.db", seed, {"trend": trend, "architecture": arch})
    if on_build:
        on_build(w)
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
            model = Recorder(make_model(model_kind, seed, run_dir=out, routing=w.cfg.get("model_routing")),
                             out / "replies.jsonl")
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
    return _finish(w, out, seed=seed, years=years, model_kind=model_kind, elapsed=time.time() - started)


def _finish(w: World, out: Path, *, seed: int, years: int, model_kind: str, elapsed: float) -> dict:
    digest = history_digest(w.con)
    summary = run_summary(w)
    info = {"seed": seed, "years": years, "trend": w.cfg.get("trend"), "architecture": w.cfg.get("architecture", 1),
            "turns": years * cal.TURNS_PER_YEAR,
            "model": model_kind,
            "seconds": round(elapsed, 2), "digest": digest, **summary}
    (out / "run.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    w.con.close()
    pending = out / "pending.json"
    if pending.exists():
        pending.unlink()
    return info


def source_hash(world_dir) -> str:
    """Fingerprint of the world files and the engine code: a saved run can only be continued by the same."""
    h = hashlib.sha256()
    for path in sorted(Path(world_dir).glob("*.json")) + sorted(Path(__file__).parent.rglob("*.py")):
        h.update(path.name.encode())
        h.update(path.read_bytes())
    return h.hexdigest()


def advance(world_dir, run_dir, *, seed: int, years: int, fresh: bool = False, trend: str | None = None,
            arch: int | None = None) -> dict:
    """Run a file-model simulation as far as the saved answers go, stopping at the first turn that
    still needs answers. It continues from the saved database when the seed, the world files and the
    code are unchanged (every turn's randomness comes from the seed and the turn, and all state is in
    the database, so continuing gives the same history); otherwise, or with fresh, it replays from the
    start. Use `replay` at the end to check the whole history from scratch."""
    from .models import NeedAnswers
    out = Path(run_dir)
    db = out / "world.db"
    stamp = f"{seed}:{years}:{trend}:{arch}:{source_hash(world_dir)}"
    if not fresh and db.exists():
        con = connect(db)
        ok = get_meta(con, "advance_stamp", "") == stamp
        con.close()
        if ok:
            return _continue(out, seed=seed, years=years)
    try:
        info = run(world_dir, run_dir, seed=seed, years=years, model_kind="file", quiet=True, trend=trend, arch=arch,
                   on_build=lambda w: set_meta(w.con, "advance_stamp", stamp))
        return {"status": "done", **info}
    except NeedAnswers as e:
        return {"status": "waiting", "turn": e.turn, "pending": str(e.path)}


def _continue(out: Path, *, seed: int, years: int) -> dict:
    from .models import FileModel, NeedAnswers
    w = open_world(out)
    turns = years * cal.TURNS_PER_YEAR
    replies = out / "replies.jsonl"
    keep = [line for line in replies.read_text(encoding="utf-8").splitlines()
            if line and json.loads(line)["turn"] <= w.turn] if replies.exists() else []
    replies.write_text("".join(x + "\n" for x in keep), encoding="utf-8")
    model = Recorder(FileModel(out), replies, append=True)
    started = time.time()
    while w.turn < turns:
        try:
            step(w, model)
        except NeedAnswers as e:
            w.con.rollback()  # the half-done turn is dropped; the database stays at the last full turn
            w.con.close()
            return {"status": "waiting", "turn": e.turn, "pending": str(e.path)}
        except Exception:
            w.con.rollback()
            w.con.close()
            raise
    return {"status": "done", **_finish(w, out, seed=seed, years=years, model_kind="file",
                                         elapsed=time.time() - started)}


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
        "ai_usage": usage_summary(c, cal.TURNS_PER_YEAR),
    }


def open_world(out_dir) -> World:
    out = Path(out_dir)
    con = connect(out / "world.db")
    cfg = json.loads(con.execute("SELECT value FROM meta WHERE key = 'config'").fetchone()[0]) \
        if con.execute("SELECT 1 FROM meta WHERE key = 'config'").fetchone() else None
    if cfg is None:
        raise RuntimeError("database has no stored config")
    load.apply_calendar(cfg)
    load.apply_tunables(cfg)
    return World(con, cfg)

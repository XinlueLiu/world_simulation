"""Tests for the example world. Run from sim/:  python -m unittest -v"""

from __future__ import annotations

import json
import random
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from worldsim import engine, load, minds
from worldsim.models import HistoryDiverged, ReplayModel
from worldsim.state import World

WORLD = Path(__file__).resolve().parents[2] / "world" / "example"


def q(path, sql, *args):
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    rows = con.execute(sql, args).fetchall()
    con.close()
    return rows


class RunTests(unittest.TestCase):
    """One fake-model year run twice plus a replay, and a five-year code-only run."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="worldsim-test-"))
        # Every key person goes to the (fake) model here, so the interceptors see plenty of replies.
        allw = cls.tmp / "world-all"
        shutil.copytree(WORLD, allw)
        cfg = json.loads((allw / "config.json").read_text(encoding="utf-8"))
        cfg["decision_mode"] = "all"
        (allw / "config.json").write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
        cls.allw = allw
        cls.a = engine.run(allw, cls.tmp / "a", seed=7, years=1, model_kind="fake", quiet=True)
        cls.b = engine.run(allw, cls.tmp / "b", seed=7, years=1, model_kind="fake", quiet=True)
        cls.c = engine.run(allw, cls.tmp / "c", seed=7, years=1, model_kind="replay",
                           replies_from=str(cls.tmp / "a" / "replies.jsonl"), quiet=True)
        cls.forks = engine.run(WORLD, cls.tmp / "forks", seed=7, years=1, model_kind="fake", quiet=True)
        cls.life = engine.run(WORLD, cls.tmp / "life", seed=11, years=5, model_kind="none", quiet=True)
        cls.db = cls.tmp / "a" / "world.db"

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # ---- reproducibility --------------------------------------------------------------------
    def test_same_seed_gives_same_history(self):
        self.assertEqual(self.a["digest"], self.b["digest"])

    def test_replay_of_saved_replies_gives_same_history(self):
        self.assertEqual(self.a["digest"], self.c["digest"])

    def test_different_seed_gives_different_history(self):
        other = engine.run(WORLD, self.tmp / "d", seed=8, years=1, model_kind="fake", quiet=True)
        self.assertNotEqual(self.a["digest"], other["digest"])

    def test_replay_refuses_changed_input(self):
        src = self.tmp / "a" / "replies.jsonl"
        lines = src.read_text(encoding="utf-8").splitlines()
        first = json.loads(lines[0])
        first["sha"] = "0" * 64
        bad = self.tmp / "bad.jsonl"
        bad.write_text("\n".join([json.dumps(first, ensure_ascii=False)] + lines[1:]) + "\n", encoding="utf-8")
        with self.assertRaises(HistoryDiverged):
            engine.run(self.allw, self.tmp / "e", seed=7, years=1, model_kind="replay", replies_from=str(bad), quiet=True)

    def test_every_model_reply_is_saved(self):
        replies = (self.tmp / "a" / "replies.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(replies), self.a["decisions"])
        self.assertGreater(len(replies), 0)

    def test_only_forks_go_to_the_model_and_usage_is_counted(self):
        u = self.forks["ai_usage"]
        replies = (self.tmp / "forks" / "replies.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(replies), u["ai_decisions"])
        self.assertGreater(u["code_decisions"], u["ai_decisions"])  # most days are ordinary
        self.assertEqual(u["ai_decisions"] + u["code_decisions"], self.forks["decisions"])
        self.assertGreater(u["est_tokens"], 0)
        self.assertLessEqual(u["ai_calls"], 36)  # at most one batched call a turn
        # Replaying the forks' replies gives the same history (the code-made choices are deterministic).
        again = engine.run(WORLD, self.tmp / "forks2", seed=7, years=1, model_kind="replay",
                           replies_from=str(self.tmp / "forks" / "replies.jsonl"), quiet=True)
        self.assertEqual(again["digest"], self.forks["digest"])

    # ---- no money or food from nowhere ---------------------------------------------------------
    def test_no_account_ever_negative(self):
        for db in (self.db, self.tmp / "life" / "world.db"):
            self.assertEqual(q(db, "SELECT COUNT(*) FROM snapshots WHERE food < -1e-6 OR money < 0")[0][0], 0)
            self.assertEqual(q(db, "SELECT COUNT(*) FROM accounts WHERE food < -1e-6 OR money < 0")[0][0], 0)

    # ---- every event has a cause ---------------------------------------------------------------
    def test_every_event_names_earlier_causes(self):
        rows = q(self.db, "SELECT id, kind, causes, decision FROM events")
        for r in rows:
            causes = json.loads(r["causes"])
            if r["kind"] in ("turn", "seed"):
                continue
            self.assertTrue(causes or r["decision"], f"event {r['id']} has no cause")
            for c in causes:
                self.assertLess(c, r["id"], f"event {r['id']} cites a later event {c}")

    def test_causes_trace_back_to_a_root(self):
        con = sqlite3.connect(self.db)
        con.row_factory = sqlite3.Row
        ids = [r[0] for r in con.execute("SELECT id FROM events WHERE important = 1")]
        for eid in random.Random(1).sample(ids, min(60, len(ids))):
            frontier, seen, reached = [eid], set(), False
            while frontier and not reached:
                cur = frontier.pop()
                if cur in seen:
                    continue
                seen.add(cur)
                row = con.execute("SELECT kind, causes, decision FROM events WHERE id = ?", (cur,)).fetchone()
                if row["kind"] in ("turn", "seed"):
                    reached = True
                    break
                frontier += json.loads(row["causes"])
                if row["decision"]:
                    trig = con.execute("SELECT trigger_events FROM decisions WHERE id = ?", (row["decision"],)).fetchone()
                    frontier += json.loads(trig[0])
            self.assertTrue(reached, f"event {eid} does not trace back to a turn or the seed")
        con.close()

    # ---- nobody acts on what they do not know ------------------------------------------------------
    def test_accepted_decisions_only_use_known_facts(self):
        con = sqlite3.connect(self.db)
        con.row_factory = sqlite3.Row
        for d in con.execute("SELECT * FROM decisions WHERE status = 'accepted'"):
            parsed = json.loads(d["parsed"])
            first_ev = con.execute("SELECT MIN(id) FROM events WHERE decision = ?", (d["id"],)).fetchone()[0]
            facts = list(parsed.get("evidence", [])) + list((parsed.get("risk") or {}).get("facts", []))
            if (parsed.get("args") or {}).get("fact"):
                facts.append(parsed["args"]["fact"])
            for fid in facts:
                k = con.execute("SELECT via_event FROM knowledge WHERE person = ? AND fact = ?",
                                (d["person"], fid)).fetchone()
                self.assertIsNotNone(k, f"D{d['id']} used unknown fact {fid}")
                if k["via_event"] is not None:
                    self.assertLess(k["via_event"], first_ev, f"D{d['id']} used {fid} before learning it")
        con.close()

    def test_rejections_happen_for_each_reason(self):
        tags = set()
        for r in q(self.db, "SELECT reasons FROM decisions WHERE status = 'rejected'"):
            tags |= {p["tag"] for p in json.loads(r["reasons"])}
        self.assertTrue({"afford", "knowledge", "invalid"} <= tags, tags)

    # ---- life and death ------------------------------------------------------------------------
    def test_life_events_happen_in_five_years(self):
        self.assertGreater(self.life["marriages"], 0)
        self.assertGreater(self.life["births"], 0)
        self.assertGreater(self.life["deaths"], 0)

    def test_spouses_match_and_dead_have_no_spouse_left(self):
        db = self.tmp / "life" / "world.db"
        for p in q(db, "SELECT id, spouse FROM people WHERE alive = 1 AND spouse IS NOT NULL"):
            other = q(db, "SELECT spouse, alive FROM people WHERE id = ?", p["spouse"])[0]
            self.assertEqual(other["spouse"], p["id"])
            self.assertEqual(other["alive"], 1)

    def test_closed_households_have_no_living_members_and_nothing_left(self):
        db = self.tmp / "life" / "world.db"
        for a in q(db, "SELECT * FROM accounts WHERE closed = 1"):
            self.assertEqual(q(db, "SELECT COUNT(*) FROM people WHERE alive = 1 AND household = ?", a["id"])[0][0], 0)
            self.assertEqual(a["money"], 0)
            self.assertLess(a["food"], 1e-6)
            self.assertEqual(q(db, "SELECT COUNT(*) FROM debts WHERE status IN ('open','overdue') AND (lender = ? OR"
                                   " borrower = ?)", a["id"], a["id"])[0][0], 0)

    def test_children_have_living_or_recorded_parents(self):
        db = self.tmp / "life" / "world.db"
        for p in q(db, "SELECT * FROM people WHERE origin = 'born'"):
            self.assertIsNotNone(p["father"])
            self.assertIsNotNone(p["mother"])

    # ---- outputs --------------------------------------------------------------------------------
    def test_reports_and_site_build(self):
        from worldsim import report, site
        report.write_all(self.tmp / "a")
        index = site.write_site(self.tmp / "a")
        text = (self.tmp / "a" / "chronicle.md").read_text(encoding="utf-8")
        self.assertIn("总纲", text)
        self.assertIn("故事线", text)
        self.assertTrue(index.exists())
        follow = (self.tmp / "a" / "people_worth_following.md").read_text(encoding="utf-8")
        self.assertEqual(follow.count("**面临的抉择**"), 5)
        people = list((self.tmp / "a" / "site" / "people").glob("*.html"))
        self.assertGreaterEqual(len(people), 30)


class InterceptorTests(unittest.TestCase):
    """Hand-made decisions against a freshly built world."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="worldsim-int-"))
        self.w: World = load.build(WORLD, self.tmp / "w.db", seed=3)
        from worldsim import systems
        systems.start_turn(self.w, 1)
        systems.weather(self.w)
        systems.set_price(self.w)

    def tearDown(self):
        self.w.con.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def decision(self, action, args, **kw):
        d = {"action": action, "args": args, "evidence": kw.get("evidence", []), "reason": "测试",
             "expected_gain": {"serves_want": kw.get("serves", True), "text": "测试"},
             "risk": {"text": "测试", "facts": kw.get("risk_facts", [])},
             "rejected_alternative": kw.get("alt", {"action": "work", "args": {}, "why": "测试"})}
        return d

    def tags(self, pid, d):
        probs, _ = minds.validate(self.w, pid, d)
        return {p["tag"] for p in probs}

    def test_cannot_buy_what_you_cannot_afford(self):
        self.assertIn("afford", self.tags("goushen", self.decision("buy_food", {"qty": 3})))

    def test_cannot_act_on_unknown_fact(self):
        self.assertIn("knowledge", self.tags("wang_dayou", self.decision(
            "tell", {"target": "liu_chunni", "fact": "S_qian_shouye"})))
        self.assertIn("knowledge", self.tags("wang_dayou", self.decision("work", {}, evidence=["S_tao"])))

    def test_cannot_name_a_stranger(self):
        # Villagers all know each other by name; someone just arrived from outside is a stranger.
        self.w.con.execute("UPDATE people SET origin = 'outsider' WHERE id = 'lin_qing'")
        self.assertIn("knowledge", self.tags("wang_qiaoer", self.decision("give", {"target": "lin_qing", "money": 5})))

    def test_cannot_reach_far_places(self):
        self.assertIn("reach", self.tags("qian_shouye", self.decision("pray", {})))

    def test_only_the_lender_can_press(self):
        self.w.con.execute("UPDATE debts SET status = 'overdue' WHERE id = 1")
        self.assertIn("role", self.tags("cao_guizhi", self.decision("press_debt", {"debt": 1})))

    def test_hostile_act_without_reasons_fails_zhi_test(self):
        self.w.con.execute("UPDATE debts SET status = 'overdue' WHERE id = 1")
        d = self.decision("press_debt", {"debt": 1}, serves=False,
                          alt={"action": "press_debt", "args": {"debt": 1}, "why": ""})
        probs, checks = minds.validate(self.w, "qian_shouye", d)
        self.assertEqual({p["tag"] for p in probs}, {"降智"})
        self.assertFalse(checks["gain"]["ok"])
        self.assertFalse(checks["risk"]["ok"])
        self.assertFalse(checks["alternative"]["ok"])

    def test_reasoned_hostile_act_passes(self):
        self.w.con.execute("UPDATE debts SET status = 'overdue' WHERE id = 1")
        d = self.decision("press_debt", {"debt": 1}, risk_facts=["R5"],
                          alt={"action": "extend_debt", "args": {"debt": 1, "turns": 3}, "why": "宽限只会越拖越久"})
        probs, checks = minds.validate(self.w, "qian_shouye", d)
        self.assertEqual(probs, [])
        self.assertTrue(all(c["ok"] for c in checks.values()))

    def test_out_of_character_hostility_fails_consistency(self):
        # 王大有 is 老实、怕事、节俭: spreading a harmful rumour is not like him.
        self.w.learn("wang_dayou", "R5", None, None)
        d = self.decision("spread_rumor", {"fact": "R5"}, risk_facts=["R5"], evidence=["R5"],
                          alt={"action": "work", "args": {}, "why": "干活解决不了"})
        self.w.con.execute("UPDATE people SET location = 'cundong' WHERE id = 'wang_dayou'")
        probs, checks = minds.validate(self.w, "wang_dayou", d)
        self.assertFalse(checks["consistency"]["ok"])

    def test_bad_json_is_rejected(self):
        obj, err = minds.parse_reply("我想去买米")
        self.assertIsNone(obj)
        self.assertTrue(err)


class ContinueTests(unittest.TestCase):
    """A file-model run continued turn by turn from its saved database matches a replay from scratch."""

    def answer(self, run_dir: Path, turn: int) -> None:
        pending = json.loads((run_dir / "pending.json").read_text(encoding="utf-8"))
        self.assertEqual(pending["turn"], turn)
        answers = {}
        for i, p in enumerate(pending["people"]):
            act = "work" if (turn + i) % 3 else "ask_help"
            args = {} if act == "work" else {"target": "zhang_erniu", "need": "food", "qty": 1}
            answers[p["person"]] = {"action": act, "args": args, "evidence": [], "reason": "测试",
                                    "expected_gain": {"serves_want": True, "text": "测试"},
                                    "risk": {"text": "测试", "facts": []},
                                    "rejected_alternative": {"action": "work", "args": {}, "why": "测试"}}
        (run_dir / pending["answers_file"]).write_text(json.dumps({"turn": turn, "answers": answers},
                                                                  ensure_ascii=False), encoding="utf-8")

    def test_continuing_matches_fresh_replay(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            a = tmp / "a"
            res = engine.advance(WORLD, a, seed=3, years=1)
            steps = 0
            while res["status"] == "waiting":
                self.answer(a, res["turn"])
                res = engine.advance(WORLD, a, seed=3, years=1)
                steps += 1
            self.assertGreater(steps, 10)
            b = tmp / "b"
            shutil.copytree(a / "answers", b / "answers")
            fresh = engine.advance(WORLD, b, seed=3, years=1, fresh=True)
            self.assertEqual(fresh["status"], "done")
            self.assertEqual(res["digest"], fresh["digest"])
            self.assertEqual((a / "replies.jsonl").read_text(encoding="utf-8"),
                             (b / "replies.jsonl").read_text(encoding="utf-8"))
        finally:
            shutil.rmtree(tmp)


class TrendTests(unittest.TestCase):
    """Each outside trend runs, lands its events in the village, and replays the same."""

    def test_trends_run_and_replay(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            for name in ("甲", "乙", "丙"):
                a = engine.run(WORLD, tmp / f"a{name}", seed=5, years=2, model_kind="fake", quiet=True, trend=name)
                b = engine.run(WORLD, tmp / f"b{name}", seed=5, years=2, model_kind="replay", quiet=True, trend=name,
                               replies_from=str(tmp / f"a{name}" / "replies.jsonl"))
                self.assertEqual(a["digest"], b["digest"])
                self.assertEqual(a["trend"], name)
                self.assertGreater(q(tmp / f"a{name}" / "world.db", "SELECT COUNT(*) AS n FROM events WHERE kind = 'tax'")[0]["n"], 0)
        finally:
            shutil.rmtree(tmp)


class ArchitectureTests(unittest.TestCase):
    """Architecture 2 sends fewer forks to the model, puts a life sketch in the prompt, and still replays exactly;
    architecture 1 keeps working for old runs."""

    def test_arch2_rules_low_forks_and_replays(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            one = engine.run(WORLD, tmp / "one", seed=7, years=2, model_kind="fake", quiet=True, trend="丙", arch=1)
            two = engine.run(WORLD, tmp / "two", seed=7, years=2, model_kind="fake", quiet=True, trend="丙", arch=2)
            self.assertEqual(one["architecture"], 1)
            self.assertEqual(two["architecture"], 2)
            self.assertLess(two["ai_usage"]["ai_decisions"], one["ai_usage"]["ai_decisions"])
            self.assertGreater(two["ai_usage"]["forks_ruled_by_code"], 0)
            self.assertEqual(one["ai_usage"]["forks_ruled_by_code"], 0)
            rep = engine.run(WORLD, tmp / "rep", seed=7, years=2, model_kind="replay", quiet=True, trend="丙", arch=2,
                             replies_from=str(tmp / "two" / "replies.jsonl"))
            self.assertEqual(two["digest"], rep["digest"])
            w = engine.open_world(tmp / "two")
            texts = [minds.render_text(w, minds.observation(w, p["id"])) for p in w.people()[:40]]
            self.assertTrue(any("【小传】" in t for t in texts))
            self.assertTrue(any("【山外】" in t for t in texts))
            w.con.close()
            self.assertGreater(q(tmp / "two" / "world.db", "SELECT COUNT(*) AS n FROM regions WHERE updated > 0")[0]["n"], 0)
        finally:
            shutil.rmtree(tmp)

    def test_tunables_come_from_the_world_file(self):
        from worldsim import land, load
        tmp = Path(tempfile.mkdtemp())
        try:
            wdir = tmp / "w"
            shutil.copytree(WORLD, wdir)
            t = json.loads((wdir / "tunables.json").read_text(encoding="utf-8"))
            t["land"]["hire_per_mu"] = 1234
            (wdir / "tunables.json").write_text(json.dumps(t, ensure_ascii=False), encoding="utf-8")
            load.load_config(wdir)
            self.assertEqual(land.HIRE_PER_MU, 1234)
            load.load_config(WORLD)
            self.assertEqual(land.HIRE_PER_MU, 800)
        finally:
            shutil.rmtree(tmp)


    def test_routing_sends_a_fork_kind_to_another_backend(self):
        from worldsim.models import RoutedModel, FakeModel

        class Echo:
            name = "echo"

            def __init__(self):
                self.seen = []

            def complete(self, system, user, meta):
                self.seen.append(meta["fork"])
                return "{}"
        echo = Echo()
        r = RoutedModel(FakeModel(1), {"by_fork": {"债到了": "x"}}, lambda k: echo)
        out = r.complete_batch("s", [{"person": "a", "fork": "债到了要紧的时候", "user": "u", "turn": 1, "obs": {}}])
        self.assertEqual(echo.seen, ["债到了要紧的时候"])
        self.assertEqual(out["a"], "{}")


class FixTests(unittest.TestCase):
    """The four fixes after the second real run: re-asking when things turn worse, new fields in the prompt,
    new wishes that fit the person, and buying rice in the market town."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.summary = engine.run(WORLD, cls.tmp / "r", seed=42, years=3, model_kind="fake", quiet=True,
                                 trend="丙", arch=2)
        cls.w = engine.open_world(cls.tmp / "r")

    @classmethod
    def tearDownClass(cls):
        cls.w.con.close()
        shutil.rmtree(cls.tmp)

    def test_a_turn_for_the_worse_makes_an_old_answer_stale(self):
        from worldsim import importance
        w = self.w
        p = w.person("sun_dehou")
        now = importance.snapshot(w, p)
        calm = dict(now, price=max(1, int(now["price"] / 3)))
        memo = {"turn": w.turn, "situation": calm, "decision": {"action": "work"}}
        if now["price"] >= w.cfg["base_price"] * 1.5:
            self.assertIn("米价", importance.turned(w, p, memo) or "")
        self.assertIsNone(importance.turned(w, p, {"turn": w.turn, "situation": now}))
        same_price_more_debt = dict(now, overdue=now["overdue"] - 1)
        self.assertEqual(importance.turned(w, p, {"situation": same_price_more_debt}), "又有债到期没还")

    def test_new_fields_show_in_the_prompt(self):
        hh = {"land_mu": 1.0, "young_mu": 3.0, "young_share": 0.3, "young_since": "冬月中旬"}
        self.assertEqual(minds.field_text(hh),
                         "熟田1.0亩，另有新开荒地3.0亩（冬月中旬开的，还没熟，收成约平常的3成）")
        self.assertEqual(minds.field_text({"land_mu": 2.0, "young_mu": 0}), "田2.0亩")

    def test_new_wishes_follow_temperament_and_past_refusals(self):
        from worldsim import psyche
        w = self.w
        people = {p["id"]: p for p in w.people()}
        timid = next(p for p in people.values() if "怕事" in json.loads(p["traits"]) and p["age"] <= 45)
        weight = psyche.want_weight(w, timid, "freedom")
        self.assertLess(weight, psyche.want_tun(w)["base"])
        for _ in range(2):
            psyche.note_decision(w, timid["id"], "想走出山去", "work")
        self.assertEqual(psyche.want_weight(w, timid, "freedom"), 0)
        psyche.note_decision(w, timid["id"], "想走出山去", "venture")
        self.assertEqual(psyche.want_weight(w, timid, "freedom"), 0)

    def test_town_trips_happen_and_bring_rice_or_get_robbed(self):
        trips = q(self.tmp / "r" / "world.db",
                  "SELECT summary, data FROM events WHERE kind = 'venture' AND json_extract(data, '$.kind') = '出山买粮'")
        self.assertGreater(len(trips), 0)
        for t in trips:
            d = json.loads(t["data"])
            self.assertTrue(("背回" in t["summary"]) == d["ok"])

    def test_town_trip_is_checked(self):
        from worldsim.actions import ACTIONS
        w = self.w
        p = next(p for p in w.people() if 20 <= p["age"] <= 40 and not p["sick"] and p["away_until"] <= w.turn)
        too_much = ACTIONS["buy_outside"].check(w, p["id"], {"qty": 9})
        self.assertTrue(too_much)
        self.assertIn("最多背", too_much[0]["text"])


class SecondRoundTests(unittest.TestCase):
    """Second proposals, births after weddings, wishes that can be met, people marrying in, land sales and
    吃大户."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        engine.run(WORLD, cls.tmp / "r", seed=42, years=8, model_kind="fake", quiet=True, trend="丙", arch=2)
        cls.db = cls.tmp / "r" / "world.db"
        cls.w = engine.open_world(cls.tmp / "r")

    @classmethod
    def tearDownClass(cls):
        cls.w.con.close()
        shutil.rmtree(cls.tmp)

    def test_a_refused_match_is_put_to_the_one_who_refused(self):
        from worldsim import habits, life, match
        w = self.w
        grown = [p for p in w.people() if not w.is_child(p)]
        m = next(p for p in grown if p["gender"] == "M")
        f = next(p for p in grown if p["gender"] == "F" and not life._close_kin(m, p) and p["household"] != m["household"])
        match.remember_refusal(w, m["id"], f["id"], f["id"], "嫌他家穷")
        self.assertIsNotNone(match.ask_again(w, m["id"], f["id"], "媒人说合", [w.turn_event()]))
        why = habits.fork_reason(w, w.person(f["id"]), minds.observation(w, f["id"]))
        self.assertTrue(why.startswith("又有人来提亲"))
        self.assertIn("嫌他家穷", why)
        match.answer(w, f["id"], False, "还是不合适")
        self.assertEqual(match.refusal(w, m["id"], f["id"])["reason"], "还是不合适")
        self.assertNotIn(f["id"], match.pending(w))
        w.con.rollback()

    def test_no_child_born_within_nine_months_of_a_wedding(self):
        wed = {}
        for r in q(self.db, "SELECT turn, actors FROM events WHERE kind = 'marriage' ORDER BY turn"):
            for x in json.loads(r["actors"]):
                wed[x] = r["turn"]
        for r in q(self.db, "SELECT turn, actors FROM events WHERE kind = 'birth'"):
            mother = json.loads(r["actors"])[0]
            if mother in wed and r["turn"] >= wed[mother]:
                self.assertGreaterEqual(r["turn"] - wed[mother], 27)

    def test_wishes_already_met_at_the_start_do_not_count(self):
        early = q(self.db, "SELECT summary FROM events WHERE kind = 'want_met' AND turn <= 3")
        self.assertEqual([r["summary"] for r in early if "钱守业" in r["summary"]], [])
        for p in self.w.people():
            self.assertIn("since", self.w.want(p["id"]))

    def test_people_marrying_in_have_their_own_past(self):
        rows = q(self.db, "SELECT want, background FROM people WHERE origin = 'married_in'")
        self.assertGreater(len(rows), 0)
        pasts = {json.loads(r["background"])["past"] for r in rows}
        self.assertEqual(len(pasts), len(rows))
        for r in rows:
            want = json.loads(r["want"])
            if "was" not in want:  # the wish they came with; a widow may later wish to marry again
                self.assertNotEqual(want["category"], "love")
            self.assertNotIn("年年", json.loads(r["background"])["past"])

    def test_land_sale_moves_land_for_money(self):
        from worldsim.actions import ACTIONS, land_price
        w = self.w
        seller = next(p for p in w.people() if not w.is_child(p) and w.account(p["household"])["rice_mu"] >= 1
                      and w.controls(p["id"], p["household"]) and w.account(p["household"])["money"] < 20000)
        before = w.account(seller["household"])
        probs = ACTIONS["sell_land"].check(w, seller["id"], {"mu": 1.0})
        if probs:
            self.skipTest(probs[0]["text"])
        ACTIONS["sell_land"].resolve(w, seller["id"], {"mu": 1.0}, None, [w.turn_event()])
        after = w.account(seller["household"])
        self.assertAlmostEqual(after["rice_mu"], before["rice_mu"] - 1)
        self.assertEqual(after["money"], before["money"] + land_price(w))
        w.con.rollback()

    def test_hoarding_talk_theft_and_guards_are_checked(self):
        from worldsim.actions import ACTIONS
        w = self.w
        someone = next(p for p in w.people() if not w.is_child(p) and not p["sick"])
        other = next(p for p in w.people() if p["household"] != someone["household"] and not w.is_child(p))
        probs = ACTIONS["steal_grain"].check(w, someone["id"], {"target": other["id"]})
        self.assertTrue(any(x["tag"] in ("knowledge", "invalid") for x in probs))
        poor = min((p for p in w.people() if not w.is_child(p) and w.controls(p["id"], p["household"])),
                   key=lambda p: w.account(p["household"])["money"])
        if w.account(poor["household"])["money"] >= 6 * 40 * 9:
            self.skipTest("everyone can afford guards in this run")
        probs = ACTIONS["hire_guards"].check(w, poor["id"], {"count": 6})
        self.assertTrue(any(x["tag"] == "afford" for x in probs))


class ThirdRoundTests(unittest.TestCase):
    """Capped debts and ways to settle them, labour and tenancy, the village law, the groups of other
    villagers, and soldiers."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        engine.run(WORLD, cls.tmp / "r", seed=42, years=6, model_kind="fake", quiet=True, trend="丙", arch=2)
        cls.db = cls.tmp / "r" / "world.db"
        cls.w = engine.open_world(cls.tmp / "r")

    @classmethod
    def tearDownClass(cls):
        cls.w.con.close()
        shutil.rmtree(cls.tmp)

    def test_no_debt_grows_past_twice_its_principal(self):
        for d in q(self.db, "SELECT principal, balance FROM debts"):
            self.assertLessEqual(d["balance"], d["principal"] * 2 + 1)

    def test_harvest_follows_hands(self):
        from worldsim import tenancy
        w = self.w
        for acc in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0").fetchall():
            if not w.members(acc["id"]):
                continue
            mu, _ = tenancy.farmed(w, acc, "rice_mu", 0)
            self.assertLessEqual(mu, tenancy.capacity(w, acc["id"]) + 1e-6)

    def test_groups_keep_the_village_count_and_feel_hunger(self):
        from worldsim import villagers
        w = self.w
        self.assertTrue(villagers.enabled(w))
        self.assertEqual(sum(g["size"] for g in villagers.groups(w)), w.account("g_village")["size"])
        self.assertGreater(len(villagers.groups(w)), 2)

    def test_promoted_villager_becomes_a_named_person(self):
        from worldsim import villagers
        w = self.w
        g = villagers.groups(w)[0]
        before = g["size"]
        pid = villagers.promote(w, g["id"], random.Random(1), gender="M", age=(20, 30), job="种田", why="站了出来")
        self.assertEqual(w.account(g["id"])["size"], before - 1)
        self.assertEqual(w.person(pid)["origin"], "promoted")
        self.assertIn(g["name"], json.loads(w.person(pid)["background"])["past"])
        w.con.rollback()

    def test_village_law_punishes_a_caught_thief(self):
        from worldsim import law, refugee
        w = self.w
        head = refugee.headman(w)
        thief = next(p for p in w.people() if not w.is_child(p) and p["household"] != w.person(head)["household"])
        victim = next(p for p in w.people() if p["household"] not in (thief["household"],))
        before = w.account("h_yicang")["money"]
        ev = law.judge(w, "theft", thief["id"], victim["household"], w.turn_event())
        self.assertIsNotNone(ev)
        self.assertEqual(law.offences(w, thief["id"], "theft"), 1)
        self.assertGreaterEqual(w.account("h_yicang")["money"], before)
        w.con.rollback()

    def test_soldiers_get_an_answer_and_are_resolved(self):
        from worldsim import troops
        w = self.w
        troops.coming(w, "溃兵", random.Random(3), [w.turn_event()])
        p = troops.pending(w)
        self.assertIn("山外有", troops.fork_text(w))
        troops.answer(w, "sun_dehou" if w.person("sun_dehou")["alive"] else w.people()[0]["id"], "pay")
        p = troops.pending(w)
        w.set_ws("troops", dict(p, arrive=w.turn))
        troops.resolve(w)
        self.assertIsNone(troops.pending(w))
        self.assertIsNotNone(w.con.execute("SELECT 1 FROM events WHERE kind = 'troops' AND turn = ?",
                                           (w.turn,)).fetchone())
        w.con.rollback()


class FourthRoundTests(unittest.TestCase):
    """Adoption, gossip by temper, moods by household, and the county's reach in the good years."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        engine.run(WORLD, cls.tmp / "jia", seed=42, years=4, model_kind="fake", quiet=True, trend="甲", arch=2)
        engine.run(WORLD, cls.tmp / "bing", seed=42, years=3, model_kind="fake", quiet=True, trend="丙", arch=2)
        cls.jia = cls.tmp / "jia" / "world.db"
        cls.bing = cls.tmp / "bing" / "world.db"

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def test_county_names_a_lizhang_and_calls_corvee_only_when_it_reaches(self):
        self.assertGreater(len(q(self.jia, "SELECT id FROM events WHERE kind = 'lizhang'")), 0)
        self.assertEqual(len(q(self.jia, "SELECT id FROM events WHERE kind = 'corvee'")), 4)
        self.assertEqual(q(self.bing, "SELECT id FROM events WHERE kind IN ('lizhang', 'corvee', 'lawsuit')"), [])

    def test_lizhang_household_is_spared_corvee(self):
        w = engine.open_world(self.tmp / "jia")
        try:
            for r in q(self.jia, "SELECT turn, data FROM events WHERE kind = 'corvee'"):
                d = json.loads(r["data"])
                li = q(self.jia, "SELECT actors FROM events WHERE kind = 'lizhang' AND turn <= ? ORDER BY turn DESC"
                       " LIMIT 1", r["turn"])
                if li:
                    home = w.person(json.loads(li[0]["actors"])[0])["household"]
                    self.assertNotIn(home, d["sent"] + d["paid"])
        finally:
            w.con.close()

    def test_every_household_and_group_has_a_mood(self):
        w = engine.open_world(self.tmp / "bing")
        try:
            moods = w.ws("moods", {})
            for a in w.con.execute("SELECT id FROM accounts WHERE kind IN ('household', 'vgroup') AND closed = 0"
                                   " AND id != 'h_yicang'"):
                if a["id"].startswith("gv_") or w.members(a["id"]):
                    self.assertIn(a["id"], moods)
                    self.assertTrue(0 <= moods[a["id"]] <= 100)
        finally:
            w.con.close()

    def test_quiet_people_do_not_spread_gossip(self):
        w = engine.open_world(self.tmp / "bing")
        try:
            quiet = set(w.cfg["tunables"]["gossip"]["quiet_traits"])
            for r in q(self.bing, "SELECT data FROM events WHERE kind = 'gossip'"):
                for _, speaker, _ in json.loads(r["data"])["learned"]:
                    traits = set(json.loads(w.con.execute("SELECT traits FROM people WHERE id = ?",
                                                          (speaker,)).fetchone()[0]))
                    if not traits & {"嘴快", "泼辣", "爱说笑"}:
                        self.assertFalse(traits & quiet)
        finally:
            w.con.close()

    def test_lizhang_answers_for_unpaid_tax(self):
        w = engine.open_world(self.tmp / "jia")
        try:
            from worldsim import gov, trend
            li = gov.lizhang(w)
            self.assertIsNotNone(li)
            poor = next(a for a in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0"
                                                 " AND rice_mu > 0 AND id != ? ORDER BY id",
                                                 (w.person(li)["household"],)) if w.members(a["id"]))
            w.con.execute("UPDATE accounts SET money = 0, food = 0 WHERE id = ?", (poor["id"],))
            trend._tax(w, trend.stage(w))
            arrears = w.ws("arrears")
            self.assertIn(poor["id"], arrears["owed"])
            self.assertIn("官府催田赋", gov.arrears_fork(w, li))
            ev = gov.answer_arrears(w, li, "报官差")
            self.assertEqual(w.con.execute("SELECT kind FROM events WHERE id = ?", (ev,)).fetchone()[0], "gov_press")
            self.assertIsNone(w.ws("arrears"))
            w.con.rollback()
        finally:
            w.con.close()

    def test_a_household_about_to_die_out_adopts_a_nephew(self):
        w = engine.open_world(self.tmp / "bing")
        try:
            from worldsim import life
            accs = [a["id"] for a in w.con.execute("SELECT id FROM accounts WHERE kind = 'household' AND closed = 0"
                                                   " AND id != 'h_yicang' ORDER BY id")]
            donor = next(a for a in accs if len(w.members(a)) >= 2 and any(
                m["gender"] == "M" and m["age"] <= 25 and not m["spouse"] for m in w.members(a)))
            boy = next(m for m in w.members(donor) if m["gender"] == "M" and m["age"] <= 25 and not m["spouse"])
            w.con.execute("UPDATE people SET age = 17 WHERE id = ?", (boy["id"],))
            target = next(a for a in accs if a != donor and w.members(a))
            uncle = w.members(target)[0]
            dad = next(p for p in w.people() if p["id"] not in (boy["id"], uncle["id"]) and p["age"] >= 30)
            # Make the boy's father and the head of the other household brothers.
            w.con.execute("UPDATE people SET father = ? WHERE id = ?", (dad["id"], boy["id"]))
            w.con.execute("UPDATE people SET father = 'x_grand' WHERE id IN (?, ?)", (uncle["id"], dad["id"]))
            ev = w.event("seed", "测试", causes=[])
            out = life.adopt(w, target, w.person(uncle["id"]), ev)
            self.assertIsNotNone(out)
            heir = json.loads(w.con.execute("SELECT actors FROM events WHERE id = ?", (out,)).fetchone()[0])[0]
            self.assertEqual(w.person(heir)["household"], target)
            self.assertGreaterEqual(w.person(heir)["age"], 14)
            self.assertIn("亲侄子", w.con.execute("SELECT summary FROM events WHERE id = ?", (out,)).fetchone()[0])
            w.con.rollback()
        finally:
            w.con.close()


class GranaryTests(unittest.TestCase):
    """The clan granary's 义田 and 社仓."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        engine.run(WORLD, cls.tmp / "r", seed=42, years=3, model_kind="fake", quiet=True, trend="丙", arch=2)
        cls.db = cls.tmp / "r" / "world.db"

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def test_yitian_is_rented_out_each_year_and_rent_reaches_the_granary(self):
        self.assertEqual(len(q(self.db, "SELECT id FROM events WHERE kind = 'yitian'")), 3)
        rents = q(self.db, "SELECT summary FROM events WHERE kind = 'harvest' AND summary LIKE '%义仓租子%'")
        self.assertGreater(len(rents), 0)

    def test_shecang_loans_are_debts_to_the_granary_with_interest(self):
        loans = q(self.db, "SELECT * FROM debts WHERE note = '社仓借粮'")
        self.assertGreater(len(loans), 0)
        for d in loans:
            self.assertEqual(d["lender"], "h_yicang")
            self.assertAlmostEqual(d["balance"] if d["status"] == "open" else d["principal"] * 1.2,
                                   d["principal"] * 1.2, delta=1)

    def test_granary_keeps_a_reserve_when_it_lends(self):
        w = engine.open_world(self.tmp / "r")
        try:
            from worldsim import cal, granary
            from worldsim.db import set_meta
            set_meta(w.con, "turn", str(cal.abs_turn(2, 10)))  # a spring turn that has a price
            w.con.execute("UPDATE accounts SET food = 100 WHERE id = 'h_yicang'")
            w.con.execute("UPDATE accounts SET food = 0, money = 0 WHERE kind IN ('household', 'vgroup')"
                          " AND id != 'h_yicang'")
            w.set_ws("shecang_groups", {})
            granary.lend(w)
            self.assertGreaterEqual(w.account("h_yicang")["food"], 40 - 0.05)
            self.assertTrue(w.con.execute("SELECT 1 FROM events WHERE kind = 'shecang_lend' AND turn = ?",
                                          (w.turn,)).fetchone())
            w.con.rollback()
        finally:
            w.con.close()


class FifthRoundTests(unittest.TestCase):
    """Fixes from the third real five-year run: caravans, the old alone, gossip by motive, and the rest."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        engine.run(WORLD, cls.tmp / "r", seed=42, years=3, model_kind="fake", quiet=True, trend="丙", arch=2)
        cls.db = cls.tmp / "r" / "world.db"

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def _world(self):
        return engine.open_world(self.tmp / "r")

    def test_old_alone_are_fed_but_not_before_others_in_a_famine(self):
        w = self._world()
        try:
            from worldsim import systems, unrest
            old = next(p for p in w.people() if not w.is_child(p) and p["household"] != "h_yicang")
            hh = old["household"]
            for m in w.members(hh):
                w.con.execute("UPDATE people SET age = 70 WHERE id = ?", (m["id"],))
            w.con.execute("UPDATE accounts SET food = 0, money = 0 WHERE id = ?", (hh,))
            w.con.execute("UPDATE accounts SET food = 200 WHERE id = 'h_yicang'")
            unrest.famine = lambda _w: False
            systems.orphans(w)
            self.assertGreater(w.account(hh)["food"], 0)
            w.con.execute("UPDATE accounts SET food = 0 WHERE id = ?", (hh,))
            w.con.execute("UPDATE accounts SET food = 20 WHERE id = 'h_yicang'")
            unrest.famine = lambda _w: True
            systems.orphans(w)
            self.assertEqual(w.account(hh)["food"], 0)  # the last grain is kept for families with children
            w.con.rollback()
        finally:
            import importlib

            from worldsim import unrest as u
            importlib.reload(u)
            w.con.close()

    def test_good_news_is_not_turned_bad_without_a_motive_and_never_about_ones_own(self):
        w = self._world()
        try:
            import random

            from worldsim import psyche
            from worldsim.nature import rumor
            gt = w.cfg["tunables"]["gossip"]
            people = [p for p in w.people() if not w.is_child(p)]
            a = people[0]
            b = next(p for p in people if p["household"] != a["household"])
            w.con.execute("UPDATE people SET traits = ? WHERE id = ?", ('["嘴快", "爱说笑"]', a["id"]))
            w.con.execute("UPDATE relationships SET trust = 20 WHERE a = ? AND b = ?", (a["id"], b["id"]))
            w.con.execute("UPDATE accounts SET money = 100 WHERE id IN (?, ?)", (a["household"], b["household"]))
            a, b = w.person(a["id"]), w.person(b["id"])
            fid = w.new_fact("deed", f"{b['name']}办了喜事", subject=b["id"], spread=0.3)
            f = w.fact(fid)
            for i in range(300):
                out = rumor.retell(w, f, a, b, random.Random(i), gt, psyche.MOUTHY, 0)
                if out != fid:
                    self.assertIsNone(w.fact(out)["harm_to"])  # only made bigger, never turned bad
            mate = next((m for m in w.members(a["household"]) if m["id"] != a["id"]), a)
            fid2 = w.new_fact("deed", f"{mate['name']}办了喜事", subject=mate["id"], spread=0.3)
            for i in range(100):
                self.assertEqual(rumor.retell(w, w.fact(fid2), a, mate, random.Random(i), gt, psyche.MOUTHY, 0), fid2)
            w.con.rollback()
        finally:
            w.con.close()

    def test_children_alone_get_no_shecang_loan(self):
        w = self._world()
        try:
            from worldsim import cal, granary
            from worldsim.db import set_meta
            set_meta(w.con, "turn", str(cal.abs_turn(2, 10)))
            kid = next(p for p in w.people() if not w.is_child(p) and len(w.members(p["household"])) == 1)
            w.con.execute("UPDATE people SET age = 9 WHERE id = ?", (kid["id"],))
            w.con.execute("UPDATE accounts SET food = 500 WHERE id = 'h_yicang'")
            w.con.execute("UPDATE accounts SET food = 0, money = 0 WHERE id = ?", (kid["household"],))
            granary.lend(w)
            self.assertFalse(w.con.execute("SELECT 1 FROM debts WHERE borrower = ? AND note = '社仓借粮'"
                                           " AND status = 'open'", (kid["household"],)).fetchone())
            w.con.rollback()
        finally:
            w.con.close()

    def test_second_reclaim_keeps_the_older_plot_age(self):
        w = self._world()
        try:
            from worldsim import land
            acc = next(a for a in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0"))
            w.con.execute("UPDATE accounts SET young_mu = 2, young_turn = ? WHERE id = ?", (w.turn - 36, acc["id"]))
            land_before = w.ws("flats_left", 0)
            w.set_ws("flats_left", 10)
            land.reclaim(w, acc["id"], 1)
            row = w.account(acc["id"])
            self.assertEqual(row["young_mu"], 3)
            self.assertEqual(row["young_turn"], w.turn - 24)
            w.set_ws("flats_left", land_before)
            w.con.rollback()
        finally:
            w.con.close()

    def test_a_rice_trip_does_not_meet_a_wish_to_go_out(self):
        w = self._world()
        try:
            from worldsim import psyche
            p = next(p for p in w.people() if not w.is_child(p))
            w.con.execute("DELETE FROM ventures WHERE person = ?", (p["id"],))
            w.con.execute("INSERT INTO ventures (person, household, kind, cost, start, due, status, origin_event)"
                          " VALUES (?,?,?,?,?,?,?,?)", (p["id"], p["household"], "出山买粮", 0, w.turn, w.turn, "back", 1))
            self.assertFalse(psyche._went_out(w, w.person(p["id"]), {}))
            w.con.rollback()
        finally:
            w.con.close()

    def test_no_clashing_tempers(self):
        from worldsim.life import CLASHES
        for r in q(self.db, "SELECT traits FROM people"):
            ts = set(json.loads(r["traits"]))
            self.assertFalse(any(c <= ts for c in CLASHES), ts)


class MarriageCustomTests(unittest.TestCase):
    """Daughters marry out; only sonless families with means take in a son-in-law; child brides in famine."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        engine.run(WORLD, cls.tmp / "r", seed=42, years=3, model_kind="fake", quiet=True, trend="丙", arch=2)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def test_a_daughter_with_a_brother_marries_out_and_her_family_gets_the_bride_price(self):
        w = engine.open_world(self.tmp / "r")
        try:
            import random

            from worldsim import life
            p = next((p for p in w.people() if p["gender"] == "F" and not w.is_child(p) and not p["spouse"]), None)
            if p is None:
                self.skipTest("no unmarried woman")
            w.con.execute("UPDATE accounts SET money = 100 WHERE id = ?", (p["household"],))
            self.assertFalse(life.takes_son_in_law(w, w.person(p["id"])))  # a poor family never takes one in
            before = w.account(p["household"])["money"]
            size = w.account("g_village")["size"]
            ev = life.marry_out(w, random.Random(1), p["id"], w.turn_event())
            self.assertIsNotNone(ev)
            self.assertFalse(w.person(p["id"])["alive"])
            self.assertEqual(w.person(p["id"])["death_cause"], "出嫁")
            self.assertEqual(w.account("g_village")["size"], size + 1)
            if not w.account(p["household"])["closed"]:
                self.assertGreater(w.account(p["household"])["money"], before)  # bride price beats the dowry
            w.con.rollback()
        finally:
            w.con.close()

    def test_a_sonless_family_with_land_takes_in_a_son_in_law(self):
        w = engine.open_world(self.tmp / "r")
        try:
            from worldsim import life
            p = next((p for p in w.people() if p["gender"] == "F" and not w.is_child(p) and not p["spouse"]), None)
            if p is None:
                self.skipTest("no unmarried woman")
            for q in w.people():
                if q["id"] != p["id"] and q["gender"] == "M" and (
                        (p["father"] and q["father"] == p["father"]) or (p["mother"] and q["mother"] == p["mother"])
                        or q["household"] == p["household"]):
                    w.con.execute("UPDATE people SET alive = 0 WHERE id = ?", (q["id"],))
            w.con.execute("UPDATE accounts SET money = 5000 WHERE id = ?", (p["household"],))
            self.assertTrue(life.takes_son_in_law(w, w.person(p["id"])))
            w.con.rollback()
        finally:
            w.con.close()

    def test_famine_sends_a_daughter_to_a_household_with_food_as_child_bride(self):
        w = engine.open_world(self.tmp / "r")
        try:
            from worldsim import life, unrest
            girl = next((p for p in w.people() if p["gender"] == "F" and w.is_child(p)), None)
            if girl is None:
                self.skipTest("no girl")
            w.con.execute("UPDATE people SET age = 9 WHERE id = ?", (girl["id"],))
            w.con.execute("UPDATE accounts SET food = 0, money = 0 WHERE id = ?", (girl["household"],))
            host = next(p for p in w.people() if p["gender"] == "M" and not p["spouse"] and p["household"] != girl["household"]
                        and "道" not in p["job"])
            w.con.execute("UPDATE people SET age = 12 WHERE id = ?", (host["id"],))
            w.con.execute("UPDATE accounts SET food = 500 WHERE id = ?", (host["household"],))
            w.cfg["tunables"]["marriage"]["child_bride_chance"] = 1.0
            real = unrest.famine
            unrest.famine = lambda _w: True
            try:
                life.child_brides(w)
            finally:
                unrest.famine = real
            moved = w.person(girl["id"])
            self.assertTrue(moved["household"] != girl["household"] or not moved["alive"])
            if moved["alive"]:
                self.assertIn(girl["id"], w.ws("child_brides", {}))
            w.con.rollback()
        finally:
            w.con.close()


class SixthRoundTests(unittest.TestCase):
    """One test for each fault the fourth real run showed, so none of them comes back unseen."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        engine.run(WORLD, cls.tmp / "r", seed=42, years=3, model_kind="fake", quiet=True, trend="丙", arch=2)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def _world(self):
        return engine.open_world(self.tmp / "r")

    def test_checkup_finds_none_of_the_fixed_faults(self):
        from worldsim import checkup
        results = checkup.run(self.tmp / "r")
        for title in ("同一件事连着几旬问", "义仓同一旬问两个人", "女子被问说亲", "一家的事问到女人头上",
                      "社仓借给孤儿孤老", "当娘的出嫁丢下孩子", "心愿和身份不合", "闲话添的话对不上",
                      "一家几口同一旬都去买米", "在山外的人还在村里拿主意", "米价一年纹丝不动",
                      "一家几口同一旬办同一件事", "家底大主意问到晚辈头上", "粮铺送粮送到自家断粮",
                      "只剩老小的人家还交义仓", "照看弟妹的被不黑心的债主叫去做工", "佃了田却没交租",
                      "山口不通山外的钱照样进村", "家里没人能下地还佃着田"):
            self.assertEqual(results[title], [], title)

    def test_a_mother_of_young_children_does_not_marry_out(self):
        w = self._world()
        try:
            from worldsim import life
            mom = next(p for p in w.people() if p["gender"] == "F" and not w.is_child(p))
            kid = next(p for p in w.people() if w.is_child(p))
            w.con.execute("UPDATE people SET mother = ?, household = ?, age = 9 WHERE id = ?",
                          (mom["id"], mom["household"], kid["id"]))
            self.assertTrue(life.young_children(w, w.person(mom["id"])))
            w.con.execute("UPDATE accounts SET money = 100, rice_mu = 0, wheat_mu = 0 WHERE id = ?", (mom["household"],))
            self.assertFalse(life.takes_son_in_law(w, w.person(mom["id"]), mother=True))
            w.con.rollback()
        finally:
            w.con.close()

    def test_women_are_not_asked_to_propose_and_wives_not_about_the_household(self):
        w = self._world()
        try:
            from worldsim import habits, minds
            woman = next(p for p in w.people() if p["gender"] == "F" and not w.is_child(p) and not p["spouse"]
                         and 16 <= p["age"] <= 24)
            w.con.execute("UPDATE people SET want = ? WHERE id = ?", (json.dumps(
                {"text": "嫁个好人家", "category": "love", "goal": {"type": "married"}}, ensure_ascii=False), woman["id"]))
            p = w.person(woman["id"])
            self.assertNotEqual(habits.fork_reason(w, p, minds.observation(w, p["id"])), "到了说亲的年纪")
            w.con.rollback()
        finally:
            w.con.close()

    def test_the_granary_question_goes_to_one_keeper(self):
        w = self._world()
        try:
            from worldsim import habits, minds
            acc = w.account("h_yicang")
            keepers = json.loads(acc["controllers"])
            if len(keepers) < 2:
                self.skipTest("one keeper only")
            w.con.execute("UPDATE prices SET price = ? WHERE turn = ?", (w.cfg["base_price"] * 3, w.turn))
            asked = [k for k in keepers
                     if habits.fork_reason(w, w.person(k), minds.observation(w, k)) == "管着公家的粮，荒年要拿主意"]
            self.assertLessEqual(len(asked), 1)
            w.con.rollback()
        finally:
            w.con.close()

    def test_wishes_fit_calling_age_and_wealth(self):
        w = self._world()
        try:
            from worldsim import psyche
            priest = next(p for p in w.people() if "道士" in p["job"])
            self.assertEqual(psyche.want_weight(w, priest, "love"), 0)
            old = dict(next(p for p in w.people() if "道" not in p["job"] and not w.is_child(p)), age=70)
            self.assertEqual(psyche.want_weight(w, old, "love"), 0)
            rich = next(p for p in w.people() if w.account(p["household"])["money"] >= 8000)
            self.assertEqual(psyche.want_weight(w, rich, "money"), 0)
        finally:
            w.con.close()

    def test_shecang_spares_young_orphans_and_the_old_alone(self):
        w = self._world()
        try:
            from worldsim import granary
            people = [p for p in w.people() if not w.is_child(p)]
            fifteen = dict(people[0])
            fifteen["age"] = 15
            seventy = dict(people[1])
            seventy["age"] = 70
            self.assertTrue(granary.cared_for(w, [fifteen]))
            self.assertTrue(granary.cared_for(w, [seventy]))
            self.assertFalse(granary.cared_for(w, [fifteen, dict(people[2], age=30)]))
        finally:
            w.con.close()

    def test_a_shecang_debt_is_shown_as_grain(self):
        w = self._world()
        try:
            from worldsim import minds
            d = w.con.execute("SELECT * FROM debts WHERE note = '社仓借粮' AND status IN ('open','overdue')").fetchone()
            if d is None:
                w.con.execute("INSERT INTO debts (lender, borrower, principal, balance, rate, due, status, note,"
                              " created_turn, origin_event) VALUES ('h_yicang', ?, 400, 480, 0, ?, 'open', '社仓借粮', ?, 1)",
                              (next(p for p in w.people() if not w.is_child(p))["household"], w.turn + 5, w.turn))
                d = w.con.execute("SELECT * FROM debts ORDER BY id DESC LIMIT 1").fetchone()
                w.set_ws("shecang_grain", {str(d["id"]): 5.0})
            pid = next(p["id"] for p in w.people() if p["household"] == d["borrower"])
            text = minds.render_text(w, minds.observation(w, pid))
            self.assertIn("社仓的借粮", text)
            w.con.rollback()
        finally:
            w.con.close()

    def test_dealers_keep_cash_when_buying_the_harvest(self):
        w = self._world()
        try:
            from worldsim import systems
            seller = w.con.execute("SELECT * FROM accounts WHERE seller = 1 ORDER BY money DESC").fetchone()
            w.con.execute("UPDATE accounts SET food = food + 1000 WHERE id = 'g_village'")
            before = w.account(seller["id"])["money"]
            systems._sell_to_sellers(w, "g_village", 1000, 50)
            self.assertGreaterEqual(w.account(seller["id"])["money"], int(before * 0.4) - 50)
            w.con.rollback()
        finally:
            w.con.close()

    def test_no_feast_words_on_a_story_about_grain(self):
        w = self._world()
        try:
            import random

            from worldsim import psyche
            from worldsim.nature import rumor
            gt = w.cfg["tunables"]["gossip"]
            people = [p for p in w.people() if not w.is_child(p)]
            a = people[0]
            b = next(p for p in people if p["household"] != a["household"])
            w.con.execute("UPDATE people SET traits = ? WHERE id = ?", ('["嘴快"]', a["id"]))
            fid = w.new_fact("rumor", f"{b['name']}家仓里还堆着不少粮", subject=b["id"], spread=0.3)
            for i in range(300):
                out = rumor.retell(w, w.fact(fid), w.person(a["id"]), w.person(b["id"]), random.Random(i), gt,
                                   psyche.MOUTHY, 0)
                self.assertFalse(any(x in w.fact(out)["text"] for x in ("摆了好几桌酒", "全村都去看了", "办得很风光")))
            w.con.rollback()
        finally:
            w.con.close()

    def test_a_household_sends_one_buyer_a_turn(self):
        w = self._world()
        try:
            from worldsim import minds
            from worldsim.models import make_model
            hh = next(h for h in (p["household"] for p in w.people())
                      if sum(1 for m in w.members(h) if not w.is_child(m)) >= 2)
            w.con.execute("UPDATE accounts SET food = 0, money = 300 WHERE id = ?", (hh,))
            w.con.execute("UPDATE people SET hunger = 1 WHERE household = ?", (hh,))
            minds.decide_all(w, make_model("fake", 42))
            buys = w.con.execute("SELECT COUNT(*) FROM decisions d JOIN people p ON p.id = d.person WHERE d.turn = ? "
                                 "AND p.household = ? AND json_extract(d.parsed, '$.action') = 'buy_food' "
                                 "AND d.prompt_sha = 'code'", (w.turn, hh)).fetchone()[0]
            self.assertLessEqual(buys, 1)
            w.con.rollback()
        finally:
            w.con.close()

    def test_someone_away_is_not_a_key_person(self):
        w = self._world()
        try:
            from worldsim import minds
            p = next(q for q in w.people() if not w.is_child(q))
            w.con.execute("UPDATE people SET away_until = ?, hunger = 2 WHERE id = ?", (w.turn + 10, p["id"]))
            self.assertNotIn(p["id"], [pid for pid, _ in minds.select_key_people(w)])
            w.con.rollback()
        finally:
            w.con.close()

    def test_a_pressing_debt_is_asked_again_only_when_worse(self):
        w = self._world()
        try:
            from worldsim import importance
            p = next(q for q in w.people() if not w.is_child(q))
            memo = {"situation": importance.snapshot(w, p)}
            key = "债到了要紧的时候"
            self.assertIsNone(importance.turned(w, p, memo, key))
            w.con.execute("INSERT INTO debts (lender, borrower, principal, balance, rate, due, status, note, created_turn,"
                          " origin_event) VALUES ('g_village', ?, 5000, 5000, 0, ?, 'open', '', ?, 1)",
                          (p["household"], w.turn + 20, w.turn))
            self.assertIsNotNone(importance.turned(w, p, memo, key))
            # A match is not reopened by the household's store falling.
            w.con.execute("UPDATE accounts SET food = 0 WHERE id = ?", (p["household"],))
            memo["situation"]["food"] = 50
            self.assertIsNone(importance.turned(w, p, memo, "到了说亲的年纪"))
            w.con.rollback()
        finally:
            w.con.close()

    def _shop_world(self, traits):
        from worldsim import shop
        w = self._world()
        aid = shop.sellers(w)[0]["id"]
        w.con.execute("UPDATE people SET traits = ? WHERE id = ?", (json.dumps(traits, ensure_ascii=False), shop.head(w, aid)))
        w.con.execute("UPDATE accounts SET food = 3000 WHERE id = ?", (aid,))
        return w, aid

    def test_the_price_floor_follows_who_runs_the_shop(self):
        from worldsim import shop
        w, aid = self._shop_world(["心软", "重义"])
        try:
            self.assertEqual(shop.nature(w, aid), "kind")
            self.assertLess(shop.price_floor(w, {aid: 1000}), 0.6)
            w.con.execute("UPDATE people SET traits = '[\"吝啬\"]' WHERE id = ?", (shop.head(w, aid),))
            self.assertEqual(shop.price_floor(w, {aid: 1000}), 0.6)
            w.con.rollback()
        finally:
            w.con.close()

    def _needy(self, w, with_worker):
        hh = next(h for h in sorted({p["household"] for p in w.people()})
                  if not w.account(h)["seller"] and any(not w.is_child(m) for m in w.members(h)))
        w.con.execute("UPDATE accounts SET food = 0, money = 0 WHERE id = ?", (hh,))
        if not with_worker:
            w.con.execute("UPDATE people SET age = 70 WHERE household = ? AND age >= 16", (hh,))
        return hh

    def test_a_kind_shop_helps_and_a_greedy_one_does_not(self):
        from worldsim import shop
        w, _ = self._shop_world(["心软"])
        try:
            for other in shop.sellers(w)[1:]:
                w.con.execute("UPDATE people SET traits = '[\"吝啬\"]' WHERE id = ?", (shop.head(w, other["id"]),))
            hh = self._needy(w, with_worker=False)
            shop.relief(w)
            self.assertGreater(w.account(hh)["food"], 0)
            w.con.rollback()
            w.con.execute("UPDATE people SET traits = '[\"吝啬\"]' WHERE id IN (SELECT id FROM people WHERE household"
                          " IN (SELECT id FROM accounts WHERE seller = 1))")
            hh = self._needy(w, with_worker=False)
            shop.relief(w)
            self.assertEqual(w.account(hh)["food"], 0)
            w.con.rollback()
        finally:
            w.con.close()

    def test_stale_rice_is_lost_at_the_new_year(self):
        from worldsim import cal, shop
        w, aid = self._shop_world(["吝啬"])
        try:
            from worldsim.db import set_meta
            set_meta(w.con, "turn", str(cal.TURNS_PER_YEAR * 2 + 1))
            before = w.account(aid)["food"]
            shop.spoil(w)
            self.assertLess(w.account(aid)["food"], before)
            w.con.rollback()
        finally:
            w.con.close()

    def test_famine_is_judged_by_hunger_not_price(self):
        w = self._world()
        try:
            from worldsim import unrest
            homes = sorted({p["household"] for p in w.people() if not w.account(p["household"])["seller"]})[:4]
            w.con.execute(f"UPDATE people SET hunger = 2 WHERE household IN ({','.join('?' * len(homes))})", homes)
            w.set_ws("hunger_streak", 5)
            self.assertTrue(unrest.famine(w))
            w.set_ws("hunger_streak", 0)
            self.assertFalse(unrest.famine(w))
            w.con.rollback()
        finally:
            w.con.close()

    def test_shrewd_alone_is_not_greedy(self):
        from worldsim import shop
        w, aid = self._shop_world(["精明", "泼辣"])
        try:
            self.assertEqual(shop.nature(w, aid), "plain")
            w.con.execute("UPDATE people SET traits = ? WHERE id = ?", (json.dumps(["精明", "吝啬"], ensure_ascii=False),
                                                                         shop.head(w, aid)))
            self.assertEqual(shop.nature(w, aid), "greedy")
            w.con.execute("UPDATE people SET traits = ? WHERE id = ?", (json.dumps(["精明", "重义"], ensure_ascii=False),
                                                                         shop.head(w, aid)))
            self.assertEqual(shop.nature(w, aid), "kind")
            w.con.rollback()
        finally:
            w.con.close()

    def test_a_fourteen_year_old_can_work_for_grain(self):
        from worldsim import shop
        w, _ = self._shop_world(["温和"])
        try:
            for other in shop.sellers(w)[1:]:
                w.con.execute("UPDATE people SET traits = '[\"吝啬\"]' WHERE id = ?", (shop.head(w, other["id"]),))
            boy = next(p for p in w.people() if not w.account(p["household"])["seller"])
            w.con.execute("UPDATE people SET household = 'h_test', age = 14 WHERE id = ?", (boy["id"],))
            w.con.execute("INSERT INTO accounts (id, kind, name, money, food) VALUES ('h_test', 'household', '孤儿', 0, 0)")
            shop.relief(w)
            self.assertGreater(w.account("h_test")["food"], 0)
            w.con.rollback()
        finally:
            w.con.close()

    def test_help_is_not_asked_of_a_house_with_nothing(self):
        w = self._world()
        try:
            from worldsim import habits
            p = next(q for q in w.people() if not w.is_child(q))
            k = next(q for q in w.people() if q["household"] != p["household"] and not w.is_child(q))
            w.con.execute("UPDATE accounts SET food = 0, money = 0 WHERE id = ?", (k["household"],))
            self.assertTrue(habits._cannot_help(w, p["id"], {"id": k["id"], "household": k["household"]}))
            w.con.rollback()
        finally:
            w.con.close()

    def test_a_grain_loan_covered_by_the_store_raises_no_fork(self):
        w = self._world()
        try:
            from worldsim import habits, minds
            p = next(q for q in w.people() if not w.is_child(q) and not w.account(q["household"])["seller"])
            w.con.execute("DELETE FROM debts WHERE borrower = ?", (p["household"],))
            w.con.execute("UPDATE accounts SET food = 50, money = 0 WHERE id = ?", (p["household"],))
            w.con.execute("INSERT INTO debts (lender, borrower, principal, balance, rate, due, status, note, created_turn,"
                          " origin_event) VALUES ('h_yicang', ?, 500, 600, 0, ?, 'open', '社仓借粮', ?, 1)",
                          (p["household"], w.turn + 1, w.turn))
            did = w.con.execute("SELECT MAX(id) FROM debts").fetchone()[0]
            w.set_ws("shecang_grain", {str(did): 6.0})
            self.assertNotEqual(habits.fork_reason(w, w.person(p["id"]), minds.observation(w, p["id"])),
                                "债到了要紧的时候")
            w.con.rollback()
        finally:
            w.con.close()

    def test_the_prompt_splits_paddy_and_wheat_and_wheat_land_sells(self):
        w = self._world()
        try:
            from worldsim import minds
            from worldsim.actions import ACTIONS
            p = next(q for q in w.people() if not w.is_child(q) and w.controls(q["id"], q["household"]))
            w.con.execute("UPDATE accounts SET rice_mu = 0, wheat_mu = 1, young_mu = 0 WHERE id = ?", (p["household"],))
            text = minds.render_text(w, minds.observation(w, p["id"]))
            self.assertIn("麦地1亩", text)
            probs = ACTIONS["sell_land"].check(w, p["id"], {"mu": 1})
            self.assertFalse(any("熟田" in x["text"] for x in (probs or [])))
            w.con.rollback()
        finally:
            w.con.close()

    def test_a_rich_house_seldom_wishes_for_bread(self):
        w = self._world()
        try:
            from worldsim import psyche
            p = next(q for q in w.people() if not w.is_child(q))
            w.con.execute("UPDATE accounts SET money = 100 WHERE id = ?", (p["household"],))
            poor = psyche.want_weight(w, w.person(p["id"]), "food")
            w.con.execute("UPDATE accounts SET money = 50000 WHERE id = ?", (p["household"],))
            rich = psyche.want_weight(w, w.person(p["id"]), "food")
            self.assertGreater(rich, 0)
            self.assertLess(rich, poor * 0.5)
            w.con.rollback()
        finally:
            w.con.close()

    def test_saving_for_a_bride_is_met_only_by_marrying(self):
        w = self._world()
        try:
            from worldsim import psyche
            p = next(q for q in w.people() if not w.is_child(q) and not q["spouse"] and q["gender"] == "M")
            w.con.execute("UPDATE accounts SET money = 9000 WHERE id = ?", (p["household"],))
            goal = {"type": "money_at_least", "value": 5000, "then": "married"}
            self.assertFalse(psyche._money_enough(w, w.person(p["id"]), goal))
            w.con.rollback()
        finally:
            w.con.close()

    def test_a_junior_is_not_asked_the_big_decisions(self):
        w = self._world()
        try:
            from worldsim import importance, minds
            hh = next(h for h in sorted({p["household"] for p in w.people()})
                      if sum(1 for m in w.members(h) if not w.is_child(m)) >= 2)
            adults = sorted((m for m in w.members(hh) if not w.is_child(m)), key=lambda m: -m["age"])
            junior = adults[-1]
            w.con.execute("UPDATE people SET gender = 'M' WHERE id = ?", (junior["id"],))
            _, _, notes = importance.score(w, w.person(junior["id"]), "家底厚，有大主意要拿",
                                             minds.observation(w, junior["id"]))
            self.assertTrue(any("不归自己拿" in n for n in notes))
            w.con.rollback()
        finally:
            w.con.close()

    def test_a_shop_gives_only_from_what_it_can_spare(self):
        from worldsim import shop
        w, aid = self._shop_world(["心软"])
        try:
            money, food = shop.keep(w, aid)
            self.assertGreater(money, 0)
            # Short of cash no longer stops it giving grain (Lue, Dec 25); the family's year of food still does.
            w.con.execute("UPDATE accounts SET money = ?, food = ? WHERE id = ?", (money - 1, food, aid))
            self.assertEqual(shop.can_spare(w, aid), 0)
            w.con.execute("UPDATE accounts SET food = ? WHERE id = ?", (food + 1000, aid))
            self.assertGreater(shop.can_spare(w, aid), 0)
            w.con.rollback()
        finally:
            w.con.close()

    def test_work_for_grain_earns_the_shop_a_wage(self):
        from worldsim import shop
        w, aid = self._shop_world(["温和"])
        try:
            before = w.account(aid)["money"]
            shop._labour(w, aid, 2)
            self.assertEqual(w.account(aid)["money"] - before, 2 * shop.tun(w)["work_wage"])
            w.con.rollback()
        finally:
            w.con.close()

    def test_no_porters_on_the_family_money(self):
        from worldsim import caravan, shop
        w, aid = self._shop_world(["心软"])
        try:
            w.con.execute("UPDATE accounts SET money = ? WHERE seller = 1", (shop.keep(w, aid)[0] - 1,))
            w.con.execute("UPDATE prices SET price = 2000 WHERE turn = ?", (w.turn,))
            caravan.send(w)
            self.assertFalse(w.ws("caravans", {}))
            w.con.rollback()
        finally:
            w.con.close()

    def _debt_case(self, lender_traits, kids):
        """A borrower household of one 16-year-old and (optionally) two small siblings, owing a lender whose head
        has the given traits."""
        from worldsim import actions
        w = self._world()
        people = w.people()
        lender = people[0]
        borrower = next(p for p in people if p["household"] != lender["household"])
        hh = borrower["household"]
        for m in w.members(hh):
            if m["id"] != borrower["id"]:
                w.con.execute("UPDATE people SET household = ? WHERE id = ?", (lender["household"], m["id"]))
        w.con.execute("UPDATE people SET age = 16, sick = 0, away_until = 0 WHERE id = ?", (borrower["id"],))
        row = dict(w.person(borrower["id"]))
        for i in range(kids):
            kid = dict(row, id=f"kid{i}", name=f"小妹{i}", age=6, gender="F", spouse=None, traits="[]")
            cols = ", ".join(kid)
            w.con.execute(f"INSERT INTO people ({cols}) VALUES ({', '.join('?' * len(kid))})", list(kid.values()))
        from worldsim import shop
        w.con.execute("UPDATE people SET traits = ? WHERE id = ?", (json.dumps(lender_traits), shop.head(w, lender["household"])))
        debt = {"lender": lender["household"], "borrower": hh, "id": 0}
        return w, actions, debt

    def test_a_kind_creditor_leaves_children_more_grain(self):
        for traits, want in ((["心软"], 3), ([], 2), (["贪财"], 1)):
            w, actions, debt = self._debt_case(traits, kids=2)
            try:
                self.assertEqual(actions._press_keep_turns(w, debt), want)
            finally:
                w.con.rollback(); w.con.close()
        w, actions, debt = self._debt_case(["心软"], kids=0)
        try:
            self.assertEqual(actions._press_keep_turns(w, debt), 1)
        finally:
            w.con.rollback(); w.con.close()

    def test_only_the_greedy_take_the_one_carer_for_debt_labour(self):
        for traits, taken in ((["心软"], False), ([], False), (["贪财"], True)):
            w, actions, debt = self._debt_case(traits, kids=2)
            try:
                self.assertEqual(actions._bond_worker(w, debt) is not None, taken)
            finally:
                w.con.rollback(); w.con.close()

    def _old_and_child_household(self, w):
        old = next(p for p in w.people() if not w.is_child(p) and p["household"] != "h_yicang"
                   and len(w.members(p["household"])) >= 2)
        hh = old["household"]
        members = w.members(hh)
        w.con.execute("UPDATE people SET age = 70 WHERE id = ?", (members[0]["id"],))
        for m in members[1:]:
            w.con.execute("UPDATE people SET age = 8 WHERE id = ?", (m["id"],))
        return hh

    def test_an_old_man_with_a_child_is_fed_by_the_granary(self):
        w = self._world()
        try:
            from worldsim import systems
            hh = self._old_and_child_household(w)
            w.con.execute("UPDATE accounts SET food = 0, money = 0 WHERE id = ?", (hh,))
            w.con.execute("UPDATE accounts SET food = 200 WHERE id = 'h_yicang'")
            systems.orphans(w)
            self.assertGreater(w.account(hh)["food"], 0)
        finally:
            w.con.rollback(); w.con.close()

    def test_old_and_young_pay_no_autumn_levy(self):
        w = self._world()
        try:
            from worldsim import systems
            hh = self._old_and_child_household(w)
            self.assertTrue(systems.dependents_only(w, hh))
            w.con.execute("UPDATE accounts SET rice_mu = 3, food = 50, money = 1000 WHERE id = ?", (hh,))
            from worldsim.db import set_meta
            set_meta(w.con, "turn", str(w.cfg["granary_turn"]))
            before = w.account(hh)
            systems.granary(w)
            after = w.account(hh)
            self.assertEqual((before["food"], before["money"]), (after["food"], after["money"]))
        finally:
            w.con.rollback(); w.con.close()

    def test_whoever_is_back_from_outside_is_settled_before_anyone_decides(self):
        w = self._world()
        try:
            from worldsim import economy
            p = next(p for p in w.people() if not w.is_child(p))
            w.con.execute("INSERT INTO ventures (person, household, kind, cost, start, due, status, origin_event)"
                          " VALUES (?, ?, '外出做工', 0, ?, ?, 'away', 1)", (p["id"], p["household"], w.turn - 36, w.turn))
            w.con.execute("UPDATE people SET away_until = ? WHERE id = ?", (w.turn, p["id"]))
            economy.term_ends(w)
            v = w.con.execute("SELECT status, due FROM ventures WHERE person = ? AND kind = '外出做工'"
                              " ORDER BY id DESC", (p["id"],)).fetchone()
            q = w.person(p["id"])
            self.assertTrue(v["status"] in ("back", "lost") or (v["due"] > w.turn and q["away_until"] > w.turn))
        finally:
            w.con.rollback(); w.con.close()

    def test_a_tenant_with_no_land_of_his_own_reaps_and_pays_rent(self):
        w = self._world()
        try:
            from worldsim import cal, systems
            from worldsim.db import set_meta
            acc = next(a for a in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0"
                                                " AND rice_mu > 0 ORDER BY id").fetchall()
                       if any(not w.is_child(m) for m in w.members(a["id"])) and a["id"] != "h_yicang")
            w.con.execute("UPDATE accounts SET rice_mu = 0, young_mu = 0, food = 0, landlord = NULL WHERE id = ?",
                          (acc["id"],))
            w.con.execute("UPDATE tenancies SET ended = 0 WHERE ended IS NULL")
            w.con.execute("INSERT INTO tenancies (landlord, tenant, mu, rent_share, start, origin_event)"
                          " VALUES ('h_yicang', ?, 3, 0.5, 0, 1)", (acc["id"],))
            set_meta(w.con, "turn", str(cal.abs_turn(2, w.cfg["rice_harvest_turn"])))
            before = w.account("h_yicang")["food"]
            systems.harvest(w)
            self.assertGreater(w.account(acc["id"])["food"], 0)
            self.assertGreater(w.account("h_yicang")["food"], before)
        finally:
            w.con.rollback(); w.con.close()

    def test_no_takings_from_outside_while_the_pass_is_shut(self):
        w = self._world()
        try:
            from worldsim import systems
            w.con.execute("UPDATE weather SET pass_open = 0 WHERE turn = ?", (w.turn,))
            self.assertEqual(systems.outside_share(w), 0.0)
        finally:
            w.con.rollback(); w.con.close()

    def test_someone_working_outside_draws_no_village_pay(self):
        w = self._world()
        try:
            from worldsim import systems
            p = next(p for p in w.people() if p["income"] > 0 and not p["sick"]
                     and not w.account(p["household"])["temple_income"])
            w.con.execute("UPDATE people SET away_until = ? WHERE household = ?", (w.turn + 20, p["household"]))
            w.con.execute("UPDATE people SET income = 0 WHERE household = ? AND id != ?", (p["household"], p["id"]))
            w.con.execute("UPDATE accounts SET money = 0 WHERE id = ?", (p["household"],))
            w.con.execute("UPDATE accounts SET money = 10000000 WHERE id = 'g_village'")
            w.phase = "测试"
            systems.income(w)
            got = w.con.execute("SELECT COALESCE(SUM(money), 0) FROM flows WHERE turn = ? AND account = ? AND money > 0"
                                " AND phase = '测试'", (w.turn, p["household"])).fetchone()[0]
            self.assertEqual(got, 0)
        finally:
            w.con.rollback(); w.con.close()

    def test_unpaid_daily_costs_go_on_credit_until_nobody_gives_more(self):
        w = self._world()
        try:
            from worldsim import systems
            hh = next(p["household"] for p in w.people() if p["household"] != "h_yicang"
                      and not w.account(p["household"])["temple_income"])
            w.con.execute("UPDATE people SET income = 0 WHERE household = ?", (hh,))
            w.con.execute("UPDATE accounts SET money = 0 WHERE id = ?", (hh,))
            systems.income(w)
            owed = (w.ws("living_owed", {}) or {}).get(hh, 0)
            self.assertGreater(owed, 0)
            for _ in range(10):
                w.con.execute("UPDATE accounts SET money = 0 WHERE id = ?", (hh,))
                systems.income(w)
            self.assertIn(hh, w.ws("credit_cut", []))
            cost = owed  # one turn's cost
            self.assertLessEqual(w.ws("living_owed", {})[hh], cost * 6)
        finally:
            w.con.rollback(); w.con.close()

    def test_rent_owed_is_kept_and_settled_by_the_landlords_nature(self):
        from worldsim import shop, tenancy
        for traits, kept, lease_ends in ((["心软"], False, False), ([], True, False), (["贪财"], True, True)):
            w = self._world()
            try:
                people = w.people()
                landlord = people[0]["household"]
                tenant = next(p for p in people if p["household"] not in (landlord, "h_yicang"))["household"]
                w.con.execute("UPDATE people SET traits = ? WHERE id = ?",
                              (json.dumps(traits), shop.head(w, landlord)))
                w.con.execute("INSERT INTO tenancies (landlord, tenant, mu, rent_share, start, origin_event)"
                              " VALUES (?, ?, 2, 0.5, 0, 1)", (landlord, tenant))
                tenancy.set_arrears(w, landlord, tenant, 3.0)
                tenancy.settle_arrears(w)
                self.assertEqual(tenancy.arrears_of(w, landlord, tenant) > 0, kept, traits)
                open_lease = w.con.execute("SELECT 1 FROM tenancies WHERE landlord = ? AND tenant = ? AND ended IS NULL",
                                           (landlord, tenant)).fetchone()
                self.assertEqual(open_lease is None, lease_ends, traits)
            finally:
                w.con.rollback(); w.con.close()

    def test_nobody_rents_back_land_they_cannot_work(self):
        w = self._world()
        try:
            from worldsim import tenancy
            hh = self._old_and_child_household(w)
            for m in w.members(hh):
                w.con.execute("UPDATE people SET age = 75 WHERE id = ?", (m["id"],))
            self.assertTrue(tenancy.no_hands(w, hh))
            landlord = next(a["id"] for a in w.con.execute("SELECT id FROM accounts WHERE kind = 'household' AND"
                                                           " closed = 0 AND id NOT IN (?, 'h_yicang')", (hh,)))
            w.con.execute("UPDATE accounts SET rice_mu = 500 WHERE id = ?", (landlord,))
            self.assertIsNone(tenancy.rent_back(w, landlord, hh, 3, None))
        finally:
            w.con.rollback(); w.con.close()

    def test_a_neighbour_asking_for_help_does_not_reopen_a_debt(self):
        w = self._world()
        try:
            from worldsim import importance
            p = next(p for p in w.people() if not w.is_child(p))
            memo = {"turn": w.turn - 1}
            w.set_ws("fork_memo", {p["id"]: {"债到了要紧的时候": dict(memo, price=w.price(), food=10, hunger=0,
                                                                    overdue=0, owed=100, mood=60)}})
            w.event("help", "有人来求助。", causes=[w.turn_event()], actors=[p["id"]], important=True)
            self.assertIsNotNone(importance.fresh_memo(w, w.person(p["id"]), "债到了要紧的时候"))
            w.event("theft", "家里被偷了。", causes=[w.turn_event()], actors=[p["id"]], important=True)
            self.assertIsNone(importance.fresh_memo(w, w.person(p["id"]), "债到了要紧的时候"))
        finally:
            w.con.rollback(); w.con.close()

    def _two_shops_with_stance(self, w, **over):
        from worldsim import shop
        st = {}
        for a in shop.sellers(w):
            s = dict(shop.default_stance(w, a["id"]), **over)
            s.update(turn=w.turn, head=shop.head(w, a["id"]), situation={})
            st[a["id"]] = s
        w.set_ws("price_stance", st)
        return [a["id"] for a in shop.sellers(w)]

    def test_a_glut_nobody_can_buy_pulls_the_price_down_to_what_the_heads_will_take(self):
        w = self._world()
        try:
            from worldsim import systems
            ids = self._two_shops_with_stance(w, floor=0.3, level=1.0)
            for aid in ids:
                w.con.execute("UPDATE accounts SET food = 5000, reserve = 0, hoard_until = 0 WHERE id = ?", (aid,))
            w.con.execute("UPDATE accounts SET money = 0 WHERE (kind = 'household' AND seller = 0) OR id LIKE 'gv_%'")
            old = w.price(w.turn - 1)
            w.con.execute("DELETE FROM prices WHERE turn = ?", (w.turn,))
            systems.set_price(w)
            mult = w.ws("price_mult", 1.0) or 1.0
            self.assertLessEqual(w.price(), round(0.5 * old + 0.5 * w.cfg["base_price"] * mult * 0.32))
        finally:
            w.con.rollback(); w.con.close()

    def test_kin_pay_less_and_only_allowed_houses_get_credit(self):
        w = self._world()
        try:
            from worldsim import shop
            ids = self._two_shops_with_stance(w, kin_off=0.2, friend_off=0.1, credit="kin", credit_cap=3)
            sid = ids[0]
            kin_house = other = None
            for a in w.con.execute("SELECT id FROM accounts WHERE kind = 'household' AND seller = 0 AND closed = 0"
                                   " AND id != 'h_yicang' ORDER BY id"):
                if not w.members(a["id"]):
                    continue
                rel = shop.relation(w, sid, a["id"])
                if rel == "kin" and not kin_house:
                    kin_house = a["id"]
                if rel == "other" and not other:
                    other = a["id"]
            self.assertIsNotNone(other)
            self.assertEqual(shop.price_for(w, sid, other, 100), 100)
            self.assertEqual(shop.credit_room(w, sid, other, 100), 0)
            if kin_house:
                self.assertEqual(shop.price_for(w, sid, kin_house, 100), 80)
                self.assertEqual(shop.credit_room(w, sid, kin_house, 100), 3)
                shop.on_credit(w, sid, kin_house, 2, 100)
                self.assertEqual(shop.credit_room(w, sid, kin_house, 100), 1)
        finally:
            w.con.rollback(); w.con.close()

    def test_an_out_of_range_stance_is_turned_away(self):
        w = self._world()
        try:
            from worldsim import actions, shop
            sid = shop.sellers(w)[0]["id"]
            pid = shop.head(w, sid)
            good = {"level": 1.0, "floor": 0.5, "kin_off": 0.1, "friend_off": 0, "credit": "kin", "credit_cap": 2,
                    "work": True}
            self.assertFalse(actions.check_price_stance(w, pid, good))
            self.assertTrue(actions.check_price_stance(w, pid, dict(good, level=3)))
            self.assertTrue(actions.check_price_stance(w, pid, dict(good, credit="everyone")))
            other = next(p["id"] for p in w.people() if not w.account(p["household"])["seller"])
            self.assertTrue(actions.check_price_stance(w, other, good))
        finally:
            w.con.rollback(); w.con.close()

    def test_falling_ill_does_not_reopen_a_match_but_a_refusal_does(self):
        w = self._world()
        try:
            from worldsim import importance
            p = next(p for p in w.people() if not w.is_child(p))
            w.set_ws("fork_memo", {p["id"]: {"到了说亲的年纪": {"turn": w.turn - 1, "situation": {}, "decision": {}}}})
            w.event("sick", "病了。", causes=[w.turn_event()], actors=[p["id"]], important=True)
            self.assertIsNotNone(importance.fresh_memo(w, w.person(p["id"]), "到了说亲的年纪"))
            w.event("refused", "回绝了。", causes=[w.turn_event()], actors=[p["id"]], important=True)
            self.assertIsNone(importance.fresh_memo(w, w.person(p["id"]), "到了说亲的年纪"))
        finally:
            w.con.rollback(); w.con.close()

    def test_money_made_from_nothing_stops_the_run(self):
        w = self._world()
        try:
            from worldsim import systems
            from worldsim.state import InvariantError
            start = systems.totals(w)
            acc = next(p for p in w.people())["household"]
            w.con.execute("UPDATE accounts SET money = money + 100 WHERE id = ?", (acc,))
            with self.assertRaises(InvariantError):
                systems.check_invariants(w, start)
            w.con.rollback()
        finally:
            w.con.close()

    def test_the_coverage_table_counts_every_cell(self):
        from worldsim import checkup
        cells = checkup.run_coverage(self.tmp / "r")
        self.assertEqual(len(cells), len(checkup.NATURES) * len(checkup.SITUATIONS) * len(checkup.YEARS))
        self.assertGreater(sum(cells.values()), 0)

    def test_small_texts(self):
        w = self._world()
        try:
            from worldsim import life, match
            man = next(p for p in w.people() if p["gender"] == "M" and not w.is_child(p) and not p["spouse"])
            woman = next(p for p in w.people() if p["gender"] == "F" and not w.is_child(p) and not p["spouse"])
            match.remember_refusal(w, woman["id"], man["id"], man["id"], "不合适")
            match.ask_again(w, woman["id"], man["id"], "媒人说合", [w.turn_event()])
            text = match.fork_for(w, man["id"]) or ""
            self.assertIn(f"{man['name']}家托人向", text.replace("你家", f"{man['name']}家"))
            baby = next((p for p in w.people() if p["age"] == 0), None) or next(p for p in w.people() if w.is_child(p))
            w.con.execute("UPDATE people SET age = 0 WHERE id = ?", (baby["id"],))
            ev = life.die(w, baby["id"], "夭折", [w.turn_event()])
            self.assertIn("生下不久", w.con.execute("SELECT summary FROM events WHERE id = ?", (ev,)).fetchone()[0])
            w.con.rollback()
        finally:
            w.con.close()


if __name__ == "__main__":
    unittest.main()

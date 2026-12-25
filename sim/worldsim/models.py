"""Model adapters. Every adapter takes (system, user, meta) and returns the raw reply text.

- FakeModel: a rule-based stand-in that reads the same input a real model would. No network.
- ReplayModel: returns replies saved from an earlier run, and stops if the input has changed.
- Recorder: wraps any model and appends each reply to replies.jsonl.
- OpenAICompatModel / AnthropicModel: real models (untested here: no API key was available)."""

from __future__ import annotations

import json
import os
import random
import urllib.request
from pathlib import Path

from .db import jdump


class HistoryDiverged(RuntimeError):
    """The saved reply was made for a different input, so a replay cannot be exact."""


# ---- fake model -------------------------------------------------------------------------------

def _fake_stance(obs: dict, fork: str, rng) -> dict:
    """A shop head's stance by temper: the soft-hearted sell cheaper, let kin and friends off and give credit;
    the grasping raise prices in a famine and give nothing; a stock that would last a year makes all but the
    grasping lower what they will take."""
    import re
    traits = set(obs.get("you", {}).get("traits") or [])
    kind = bool(traits & {"心软", "重义", "好客", "温和"})
    greedy = bool(traits & {"贪财", "吝啬"})
    m = re.search(r"够卖(\d+)旬", fork)
    glut = int(m.group(1)) >= 36 if m else False
    famine = "闹饥荒" in fork
    if greedy and not kind:
        a = {"level": 1.3 if famine else 1.1, "floor": 0.7 if glut else 0.9, "kin_off": 0.0, "friend_off": 0.0,
             "credit": "none", "credit_cap": 0, "work": False}
        why = "荒年米金贵，不能贱卖" if famine else "粮是自家的本钱，不急着出手"
    elif kind and not greedy:
        a = {"level": 0.9, "floor": 0.35 if glut else 0.5, "kin_off": 0.2, "friend_off": 0.1, "credit": "known",
             "credit_cap": 3, "work": True}
        why = "乡里乡亲，都不容易，便宜些卖，熟人先赊着"
    else:
        a = {"level": 1.0, "floor": 0.45 if glut else 0.6, "kin_off": 0.1, "friend_off": 0.0, "credit": "kin",
             "credit_cap": 2, "work": True}
        why = "跟着行情卖，亲戚照应一点"
    if glut and not greedy:
        why += "；仓里压的粮多，再不卖要成陈米"
    return _d("price_stance", a, why, "粮卖得出去，人情也顾到",
              alt=("price_stance", {**a, "level": 1.2, "credit": "none"}, "趁机涨价会被人戳脊梁骨"
                   if not greedy else "压着不卖也是烂在仓里"))


class FakeModel:
    """Deterministic rule-based decisions. About one reply in ten is deliberately wrong
    (unaffordable, unknown fact, unreachable, or a hostile act with no real alternative)
    so that the interceptors get exercised."""

    name = "fake"

    def __init__(self, seed: int, mistake_rate: float = 0.1):
        self.seed = seed
        self.mistake_rate = mistake_rate

    def complete(self, system: str, user: str, meta: dict) -> str:
        obs = meta["obs"]
        rng = random.Random(f"{self.seed}:fake:{meta['turn']}:{meta['person']}")
        fork = obs.get("fork") or ""
        # The fake model's answers to the land forks: reclaim what the household can, or go out to work.
        if "求在村里落户" in fork:
            accept = ("快饿死" not in fork and rng.random() < 0.6) or rng.random() < 0.2
            return jdump(_d("answer_refugees", {"accept": accept},
                            "能帮一把是一把，村里还有地" if accept else "村里粮也紧，多几张嘴养不起",
                            "落个好名声，多几个劳力" if accept else "保住村里的口粮"))
        if fork.startswith("山外有"):
            r = rng.random()
            choice = "pay" if r < 0.5 else "hide" if r < 0.8 and "来不及" not in fork else "resist"
            return jdump(_d("answer_troops", {"choice": choice}, "保村子平安要紧", "少死人、少丢粮"))
        if fork.startswith("家里的") and "拉了壮丁" in fork:
            r = rng.random()
            if r < 0.5:
                return jdump(_d("ransom", {"way": "赎" if r < 0.25 else "顶替"}, "不能看着家里人去送死", "人回来"))
        if fork.startswith("官府催田赋"):
            way = "垫上" if obs["household"]["money"] >= 6000 and rng.random() < 0.6 else "报官差"
            return jdump(_d("answer_arrears", {"way": way},
                            "都是乡里乡亲，先替他们垫上" if way == "垫上" else "我也垫不起，只能让官差去催",
                            "交了差，不得罪人" if way == "垫上" else "交了差，自家不赔钱"))
        if fork.startswith("县里可以告状"):
            go = obs["household"]["money"] >= 4000 and rng.random() < 0.5
            return jdump(_d("report_to_county", {"go": go},
                            "吃了亏不能不吭声" if go else "打官司花钱又结仇，算了",
                            "把东西要回来，叫人不敢再犯" if go else "省下打点钱"))
        if fork.startswith("粮铺这一季怎么卖粮"):
            return jdump(_fake_stance(obs, fork, rng))
        if fork.startswith("族里要你来断一桩事"):
            level = rng.choice(["从轻", "罚钱", "罚钱", "责打"])
            return jdump(_d("judge_case", {"level": level}, "族长家里人犯了规，不能偏袒，也不能逼人太甚",
                            "族里人心服"))
        if fork.startswith("饿急了"):
            target = _hoard_head(obs)
            r = rng.random()
            if target and r < 0.25:
                return jdump(_d("steal_grain", {"target": target}, "家里断粮了，他家仓里堆着粮，夜里去拿一点",
                                "家里人先活下来", risk="被抓住要挨打", risk_facts=_hoard_facts(obs),
                                alt=("ask_help", {"target": target, "need": "food", "qty": 1.0}, "求过了，人家不给")))
            if target and r < 0.4:
                return jdump(_d("rally_seize", {"target": target}, "饿死的人越来越多，大伙一起去逼他开仓",
                                "全村饿着的人家都分点粮", risk="人家有人有乡勇", risk_facts=_hoard_facts(obs),
                                alt=("ask_help", {"target": target, "need": "food", "qty": 1.0}, "一家一家去求没用")))
        if fork.startswith("村里饿的人多"):
            r = rng.random()
            if r < 0.4:
                return jdump(_d("relief", {"account": obs["household"]["id"], "qty": 10.0, "to": "village"},
                                "村里饿的人多，施点粥，免得出乱子", "邻里念好，也少些人打仓的主意"))
            if r < 0.75:
                return jdump(_d("hire_guards", {"count": 3}, "荒年人心乱，雇几个乡勇守仓", "仓里的粮守得住"))
        if fork.startswith("又有人来提亲"):
            accept = rng.random() < (0.6 if "没有什么变化" not in fork else 0.15)
            return jdump(_d("answer_proposal", {"accept": accept},
                            "这几年变了不少，这门亲可以结" if accept else "和上回一样，还是不合适",
                            "成个家" if accept else "不委屈自己"))
        if "开荒" in fork and rng.random() < 0.6:
            return jdump(_d("reclaim", {"mu": 1.0}, "田少人多，趁冬闲开一亩荒", "几年后多一亩田"))
        if "出山" in fork and rng.random() < 0.35:
            return jdump(_d("venture", {"kind": "外出做工"}, "家里田不够种，出山做工挣钱捎回来", "家里少一张嘴，还能捎钱"))
        if rng.random() < self.mistake_rate:
            d = _mistake(obs, rng)
            if d:
                return jdump(d)
        return jdump(_decide(obs, rng))


def _hoard_facts(obs: dict) -> list:
    return [f["id"] for f in obs.get("facts", []) if "仓里还堆着" in f.get("text", "")][:1]


def _hoard_head(obs: dict) -> str | None:
    """The head of the household the village talks about, if this person knows them."""
    names = [f["text"].split("仓里")[0] for f in obs.get("facts", []) if "仓里还堆着" in f.get("text", "")]
    for k in obs.get("people_you_know", []):
        if names and k.get("household_name") == names[0]:
            return k["id"]
    for f in obs.get("facts", []):
        if "仓里还堆着" in f.get("text", "") and f.get("about"):
            return f["about"]
    return None


def _d(action, args, reason, gain, risk="", risk_facts=(), alt=("work", {}, "眼下不划算"), evidence=(),
       serves=True):
    return {"action": action, "args": args, "evidence": list(evidence), "reason": reason,
            "expected_gain": {"serves_want": serves, "text": gain},
            "risk": {"text": risk or "没什么大风险", "facts": list(risk_facts)},
            "rejected_alternative": {"action": alt[0], "args": alt[1], "why": alt[2]}}


def _fact(obs, pred):
    for f in obs["facts"]:
        if pred(f):
            return f
    return None


def _person(obs, pid):
    for k in obs["people_you_know"]:
        if k["id"] == pid:
            return k
    return None


def _decide(obs, rng) -> dict:
    you, hh = obs["you"], obs["household"]
    price, food, money = obs["price"], hh["food"], hh["money"]
    need = hh["need_per_turn"] or 1
    want = you["want"]
    traits = set(you["traits"])
    errands = set(obs["errand_places"])
    shop_ok = bool({"cundong", "qianjia"} & errands)
    my_debts = [d for d in obs["debts"] if d["role"] == "欠债"]
    owed = [d for d in obs["debts"] if d["role"] == "债主"]
    options = []  # (weight, decision)

    # 1. Food first.
    if food < need * 2 and shop_ok:
        qty = int(min(need * 4, money / max(price, 1) - 0.1) * 10) / 10
        if qty >= 0.5:
            options.append((10, _d("buy_food", {"qty": qty}, f"家里只剩{food}斗米，不够两旬吃", "家里能吃到下一旬",
                                   "米价还在涨，花掉的钱就没了")))
    if food < need and money < price * need:
        friends = sorted([k for k in obs["people_you_know"] if k["trust"] >= 20 and k["household"] != hh["id"]],
                         key=lambda k: -k["trust"])
        reach = [k for k in friends if k["where"] in errands]
        if reach:
            k = reach[0]
            options.append((9, _d("ask_help", {"target": k["id"], "need": "food", "qty": need * 2},
                                  f"实在揭不开锅了，{k['name']}平日待我不薄", "借几斗米渡过难关", "怕欠下人情",
                                  alt=("work", {}, "多做活计也来不及填肚子"))))
        lenders = [k for k in obs["people_you_know"] if k["household"] == "h_qian" and k["where"] in errands]
        if lenders and hh["id"] != "h_qian":
            options.append((6, _d("borrow", {"lender": lenders[0]["id"], "amount": int(price * need * 3)},
                                  "家里断粮，只能先向钱家借", "先买米活下去", "钱家利息高，秋后要连本带利还")))

    # 2. Debts.
    for d in my_debts:
        if d["due_in_turns"] <= 2 or d["status"] == "overdue":
            spare = money - int(price * need * 2)
            if spare > 50:
                options.append((8, _d("repay", {"debt": d["id"], "amount": min(spare, d["balance"])},
                                      f"欠{d['other']}的债快到期了", "少欠一点，免得被逼债", "手头会紧")))
            else:
                options.append((5, _d("work", {}, f"欠{d['other']}的债快到期，得多挣些钱", "攒钱还债", "累病了更糟")))
    for d in owed:
        if d["status"] != "overdue":
            continue
        harsh = traits & {"精明", "强硬", "贪财", "泼辣"}
        if -d["due_in_turns"] >= 18:
            # Long overdue: take land, have someone work it off, or ask the elder to rule.
            facts = [f["id"] for f in obs["facts"]][:1]
            if harsh:
                options.append((8, _d("take_land_for_debt", {"debt": d["id"]}, f"{d['other']}拖了一年多，拿田抵债",
                                      "把账了结", "会被人说刻薄", facts,
                                      alt=("ask_elder", {"debt": d["id"]}, "族长多半偏着穷人"),
                                      serves=want["category"] in ("money", "safety", "family", "status"))))
            options.append((6, _d("take_labor_for_debt", {"debt": d["id"]}, f"{d['other']}家拿不出钱，叫人来做工抵",
                                  "债慢慢抵掉，家里也多个帮手")))
            options.append((5, _d("ask_elder", {"debt": d["id"]}, "拖了这么久，请族长评个理", "有个说法")))
        if harsh:
            facts = [f["id"] for f in obs["facts"]][:1]
            options.append((7, _d("press_debt", {"debt": d["id"]}, f"{d['other']}拖欠不还，再宽限就收不回来了",
                                  "把本钱收回来", "会被人说刻薄", facts,
                                  alt=("extend_debt", {"debt": d["id"], "turns": 3}, "宽限只会让他越拖越久"),
                                  serves=want["category"] in ("money", "safety", "family"))))
        options.append((4 if harsh else 7, _d("extend_debt", {"debt": d["id"], "turns": 3},
                                               f"{d['other']}一时还不上，逼急了也没用", "落个好名声，钱迟早能回来",
                                               "可能真收不回来")))

    # 3. Grain sellers.
    if hh["seller"] and you["id"] in ("qian_shouye", "cao_guizhi"):
        if price >= 120 and food > 100 and traits & {"精明", "贪财", "吝啬"}:
            r5 = _fact(obs, lambda f: f["id"] == "R5") or (obs["facts"][0] if obs["facts"] else None)
            options.append((5, _d("hoard", {}, "粮价还会再涨，晚些卖更划算", "多赚些钱",
                                  "村里人会骂为富不仁", [r5["id"]] if r5 else [],
                                  alt=("relief", {"account": hh["id"], "qty": 5, "to": "village"},
                                       "施粥只能得个名声，粮价高时少卖才赚钱"),
                                  serves=want["category"] in ("money", "status"))))
        if obs["village_mood"] < 35 and food > 50:
            options.append((6, _d("relief", {"account": hh["id"], "qty": 10, "to": "village"},
                                  "村里怨气太重，再不拿点粮出来要出事", "平息怨气，保住名声", "少赚一些")))

    # 4. Granary and temple.
    for acc in obs["also_controls"]:
        if obs["village_mood"] < 40 and acc["food"] >= 10:
            options.append((7, _d("relief", {"account": acc["id"], "qty": min(20, acc["food"]), "to": "village"},
                                  "村里缺粮，义仓本来就是备荒的", "大家熬过荒年，族里不出乱子", "义仓空了明年怎么办")))
    if hh["id"] == "h_guan" and food < need * 2:
        friends = [k for k in obs["people_you_know"] if k["trust"] >= 40]
        if friends:
            k = friends[0]
            options.append((6, _d("ask_help", {"target": k["id"], "need": "food", "qty": 3},
                                  "庙里快断炊了", "让徒弟吃上饭", "怕给人添麻烦")))

    # 5. Love and marriage.
    if want["category"] == "love" and not you["spouse"]:
        goal = want.get("goal", {})
        target = _person(obs, goal.get("person")) if goal.get("person") else None
        if target is None:
            cands = [k for k in obs["people_you_know"] if k["gender"] != you["gender"] and not k["married"]
                     and k["trust"] >= 40 and 16 <= k["age"] <= 45]
            target = cands[0] if cands else None
        if target and not target["married"] and target["where"] in errands:
            if you["gender"] == "M" and money < 800:
                options.append((6, _d("work", {}, f"想娶{target['name']}，得先攒够彩礼", "攒彩礼", "")))
            else:
                options.append((8, _d("propose", {"target": target["id"]}, f"和{target['name']}情投意合，该提亲了",
                                      "成个家", "对方家里未必答应")))
            if rng.random() < 0.3:
                options.append((3, _d("give", {"target": target["id"], "money": 30}, f"给{target['name']}捎点心意",
                                      "让对方知道我的心意", "")))

    # 6. Doctor.
    if "郎中" in you["job"]:
        sick = [k for k in obs["people_you_know"] if k["sick"] and k["where"] in errands]
        if sick:
            options.append((8, _d("treat", {"target": sick[0]["id"]}, f"{sick[0]['name']}病了", "治好病人",
                                  "药不一定管用")))

    # 7. Talkers and the curious.
    if traits & {"嘴快", "爱说笑"} or "讲古" in you["job"]:
        spread_before = {r.get("fact") for r in obs.get("my_recent", [])}
        rumor = _fact(obs, lambda f: f["kind"] == "rumor" and not f["harmful_to"] and f["id"] not in spread_before)
        if rumor and you["where"] in ("cunkou", "citang", "qianjia", "cundong"):
            options.append((4, _d("spread_rumor", {"fact": rumor["id"]}, "这事大家都该听听", "大家听得高兴，我也有面子",
                                  evidence=[rumor["id"]])))
    if traits & {"记仇", "泼辣"}:
        enemies = [k for k in obs["people_you_know"] if k["trust"] <= -30]
        for k in enemies:
            sec = _fact(obs, lambda f: f["kind"] == "secret" and f["about"] == k["id"])
            if sec and you["where"] in ("cunkou", "citang", "qianjia", "cundong"):
                options.append((4, _d("expose_secret", {"fact": sec["id"]}, f"{k['name']}欺人太甚，该让大家知道他的底细",
                                      "出一口气，也让他收敛些", f"{k['name']}会记恨", [sec["id"]],
                                      alt=("tell", {"target": obs["people_you_know"][0]["id"], "fact": sec["id"]},
                                           "私下说没用"),
                                      evidence=[sec["id"]], serves=want["category"] in ("status", "safety", "money"))))
                break
    harmful = _fact(obs, lambda f: f["harmful_to"] and f["harmful_to"] != you["id"] and f["kind"] != "secret")
    if harmful and traits & {"嘴快", "记仇"} and rng.random() < 0.4:
        alt_target = next((k["id"] for k in obs["people_you_know"] if k["where"] in errands), None)
        options.append((3, _d("spread_rumor", {"fact": harmful["id"]}, "这事不能只有我一个人知道", "让大家看清这人",
                              "被当成嚼舌根的", [harmful["id"]],
                              alt=("work", {}, "闷头干活咽不下这口气"), evidence=[harmful["id"]],
                              serves=want["category"] in ("status", "money", "love", "knowledge"))))

    # 8. Faith.
    if "shanmiao" in errands and money > 300 and rng.random() < 0.3 and hh["id"] != "h_guan":
        options.append((3, _d("pray", {}, "心里不踏实，去山神庙上炷香", "求个平安", "")))
    if any("仙人" in f["text"] and f["kind"] == "rumor" for f in obs["facts"]) and "shanmiao" not in errands \
            and "shanmiao" in obs["travel_places"] and rng.random() < 0.15 and not obs["debts"]:
        options.append((3, _d("travel", {"place": "shanmiao"}, "听说后山有仙人，想上山看看", "也许能碰上仙缘",
                              "山路难走", evidence=[next(f["id"] for f in obs["facts"] if "仙人" in f["text"])])))

    # 9. Kindness.
    if traits & {"心软", "重义"} and money > 1500:
        poor = [k for k in obs["people_you_know"] if k["trust"] >= 30 and k["where"] in errands
                and k["household"] != hh["id"]]
        if poor and rng.random() < 0.4:
            k = poor[0]
            options.append((4, _d("give", {"target": k["id"], "food": 1} if food > need * 4 else
                                  {"target": k["id"], "money": 100}, f"{k['name']}日子不好过，帮一把",
                                  "人情冷暖，总得相互照应", "")))

    options.append((2, _d("work", {}, "日子还得过，多干点活", "多挣些钱", "")))
    total = sum(wt for wt, _ in options)
    r = rng.random() * total
    for wt, d in options:
        r -= wt
        if r <= 0:
            return d
    return options[-1][1]


def _mistake(obs, rng) -> dict | None:
    you, hh = obs["you"], obs["household"]
    kind = rng.choice(["afford", "unknown_fact", "far", "no_alternative", "stranger"])
    if kind == "afford":
        qty = round(hh["money"] / max(obs["price"], 1) * 3 + 20, 1)
        return _d("buy_food", {"qty": min(qty, 200)}, "多囤点粮总没错", "一年都不愁吃", "")
    if kind == "unknown_fact":
        known = {f["id"] for f in obs["facts"]}
        for fid in ("S_qian_shouye", "S_sun_dehou", "S_tao", "R5", "S_hu"):
            if fid not in known:
                return _d("tell", {"target": obs["people_you_know"][0]["id"] if obs["people_you_know"] else "x",
                                   "fact": fid}, "这件事得让人知道", "大家提防着点", evidence=[fid])
        return None
    if kind == "far":
        if "shanmiao" not in obs["errand_places"]:
            return _d("pray", {}, "去山神庙上炷香", "求个平安", "")
        return None
    if kind == "no_alternative":
        owed = [d for d in obs["debts"] if d["role"] == "债主"]
        if owed:
            return _d("press_debt", {"debt": owed[0]["id"]}, "欠债还钱天经地义", "收回本钱", "",
                      alt=("press_debt", {"debt": owed[0]["id"]}, "没别的办法"))
        harmful = _fact(obs, lambda f: f["harmful_to"] and f["harmful_to"] != you["id"])
        if harmful:
            return _d("spread_rumor", {"fact": harmful["id"]}, "就是看不惯", "出口气", "", evidence=[harmful["id"]],
                      alt=("spread_rumor", {"fact": harmful["id"]}, ""))
        return None
    return _d("give", {"target": "n999", "money": 10}, "送点心意", "结个善缘", "")


# ---- replay and recording -----------------------------------------------------------------

class ReplayModel:
    name = "replay"

    def __init__(self, path: str | Path):
        self.replies = {}
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                self.replies[(r["turn"], r["person"])] = r

    def complete(self, system: str, user: str, meta: dict) -> str:
        key = (meta["turn"], meta["person"])
        if key not in self.replies:
            raise HistoryDiverged(f"第{meta['turn']}回合没有保存{meta['person']}的回复")
        r = self.replies[key]
        if r["sha"] != meta["sha"]:
            raise HistoryDiverged(f"第{meta['turn']}回合给{meta['person']}的输入和当初不一样，历史分叉")
        return r["reply"]


class NeedAnswers(RuntimeError):
    """A file model has written this turn's prompts and is waiting for the answers."""

    def __init__(self, turn: int, path: Path):
        super().__init__(f"第{turn}回合等待回答：{path}")
        self.turn = turn
        self.path = path


class FileModel:
    """The model is whoever answers files: the engine writes each turn's prompts to pending.json,
    someone (here, Claude in Claude Duet) writes answers/turn-NNNN.json, and the run is advanced again.
    The answers file maps person id to that person's JSON decision."""

    name = "file"

    def __init__(self, run_dir: str | Path, label: str = "claude-duet"):
        self.dir = Path(run_dir)
        (self.dir / "answers").mkdir(parents=True, exist_ok=True)
        self.label = label
        self.waiting: dict[int, list] = {}
        self.system = None

    def answers_for(self, turn: int) -> dict:
        p = self.dir / "answers" / f"turn-{turn:04d}.json"
        if not p.exists():
            return {}
        return json.loads(p.read_text(encoding="utf-8")).get("answers", {})

    def complete(self, system: str, user: str, meta: dict) -> str:
        ans = self.answers_for(meta["turn"]).get(meta["person"])
        if ans is not None:
            return ans if isinstance(ans, str) else jdump(ans)
        self.system = system
        self.waiting.setdefault(meta["turn"], []).append(
            {"person": meta["person"], "name": meta.get("name", ""), "sha": meta["sha"], "prompt": user})
        return ""

    def check_complete(self, turn: int) -> None:
        if not self.waiting.get(turn):
            return
        path = self.dir / "pending.json"
        path.write_text(json.dumps({"turn": turn, "answers_file": f"answers/turn-{turn:04d}.json",
                                    "system": self.system, "people": self.waiting[turn]},
                                   ensure_ascii=False, indent=1), encoding="utf-8")
        raise NeedAnswers(turn, path)


class Recorder:
    def __init__(self, model, path: str | Path, append: bool = False):
        self.model = model
        self.name = getattr(model, "name", "model")
        self.path = Path(path)
        if not append:
            self.path.write_text("", encoding="utf-8")

    def check_complete(self, turn: int) -> None:
        if hasattr(self.model, "check_complete"):
            self.model.check_complete(turn)

    def complete_batch(self, system: str, items: list[dict]) -> dict:
        """All of a turn's forks at once: one call where the model can take a batch, else one by one."""
        if hasattr(self.model, "complete_batch"):
            replies = self.model.complete_batch(system, items)
            for it in items:
                self._record(it, replies.get(it["person"], ""))
            return replies
        return {it["person"]: self.complete(system, it["user"], it) for it in items}

    def _record(self, meta: dict, reply: str) -> None:
        if reply == "":
            return
        with self.path.open("a", encoding="utf-8") as f:
            f.write(jdump({"turn": meta["turn"], "person": meta["person"], "sha": meta["sha"],
                           "model": self.name, "reply": reply}) + "\n")

    def complete(self, system: str, user: str, meta: dict) -> str:
        reply = self.model.complete(system, user, meta)
        if reply == "":
            return reply  # a file model still waiting; nothing to record yet
        with self.path.open("a", encoding="utf-8") as f:
            f.write(jdump({"turn": meta["turn"], "person": meta["person"], "sha": meta["sha"],
                           "model": self.name, "reply": reply}) + "\n")
        return reply


# ---- real models (need a key; untested in this build) ----------------------------------------

def _post(url: str, headers: dict, body: dict, timeout: int = 120) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


class OpenAICompatModel:
    """Any OpenAI-compatible chat endpoint: DeepSeek, Kimi (Moonshot), OpenAI, OpenRouter...
    Set WORLDSIM_API_BASE (e.g. https://api.deepseek.com), WORLDSIM_API_KEY and WORLDSIM_MODEL."""

    def __init__(self, base=None, key=None, model=None, temperature=0.7):
        self.base = (base or os.environ["WORLDSIM_API_BASE"]).rstrip("/")
        self.key = key or os.environ["WORLDSIM_API_KEY"]
        self.model = model or os.environ["WORLDSIM_MODEL"]
        self.temperature = temperature
        self.name = f"openai-compat:{self.model}"

    def complete(self, system: str, user: str, meta: dict) -> str:
        body = {"model": self.model, "temperature": self.temperature,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        data = _post(f"{self.base}/chat/completions",
                     {"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"}, body)
        return data["choices"][0]["message"]["content"]


class AnthropicModel:
    """Claude through the Messages API. Set ANTHROPIC_API_KEY and WORLDSIM_MODEL."""

    def __init__(self, key=None, model=None):
        self.key = key or os.environ["ANTHROPIC_API_KEY"]
        self.model = model or os.environ["WORLDSIM_MODEL"]
        self.name = f"anthropic:{self.model}"

    def complete(self, system: str, user: str, meta: dict) -> str:
        body = {"model": self.model, "max_tokens": 800, "system": system,
                "messages": [{"role": "user", "content": user}]}
        data = _post("https://api.anthropic.com/v1/messages",
                     {"x-api-key": self.key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                     body)
        return "".join(b.get("text", "") for b in data["content"])


BACKENDS = {
    # name -> how to make it. A new backend (another API, a local model) is one more line here.
    "file": lambda seed, run_dir, replies: FileModel(run_dir),
    "fake": lambda seed, run_dir, replies: FakeModel(seed),
    "replay": lambda seed, run_dir, replies: ReplayModel(replies),
    "openai": lambda seed, run_dir, replies: OpenAICompatModel(),
    "anthropic": lambda seed, run_dir, replies: AnthropicModel(),
}


class RoutedModel:
    """Different decisions to different backends. `routing` comes from the world's config.json:
    {"by_fork": {"债到了要紧的时候": "openai", ...}}; anything not listed goes to the default backend.
    Each fork's reply is still recorded with its prompt's fingerprint, so a replay needs no model at all."""

    def __init__(self, default, routing: dict, make):
        self.default = default
        self.routes = {k: make(v) for k, v in (routing.get("by_fork") or {}).items()}
        self.name = getattr(default, "name", "model")

    def _pick(self, item: dict):
        fork = item.get("fork") or ""
        for key, backend in sorted(self.routes.items(), key=lambda kv: -len(kv[0])):
            if fork.startswith(key):
                return backend
        return self.default

    def complete(self, system: str, user: str, meta: dict) -> str:
        return self._pick(meta).complete(system, user, meta)

    def complete_batch(self, system: str, items: list[dict]) -> dict:
        groups: dict[int, tuple] = {}
        for it in items:
            b = self._pick(it)
            groups.setdefault(id(b), (b, []))[1].append(it)
        out = {}
        for b, group in groups.values():
            if hasattr(b, "complete_batch"):
                out.update(b.complete_batch(system, group))
            else:
                out.update({it["person"]: b.complete(system, it["user"], it) for it in group})
        return out

    def check_complete(self, turn: int) -> None:
        for b in [self.default, *self.routes.values()]:
            if hasattr(b, "check_complete"):
                b.check_complete(turn)


def make_model(kind: str, seed: int, replies: str | None = None, run_dir=None, routing: dict | None = None):
    if kind not in BACKENDS:
        raise ValueError(f"unknown model kind: {kind}")
    make = lambda k: BACKENDS[k](seed, run_dir, replies)  # noqa: E731
    model = make(kind)
    if routing and routing.get("by_fork") and kind != "replay":
        return RoutedModel(model, routing, make)
    return model

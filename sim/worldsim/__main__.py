"""Command line: python -m worldsim <command> ...  (run from the sim/ folder)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import engine


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="worldsim", description="世界模拟引擎")
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="从世界文件开始跑一次模拟")
    r.add_argument("--world", default="../world/example")
    r.add_argument("--out", required=True, help="输出文件夹，比如 runs/seed42")
    r.add_argument("--seed", type=int, default=42)
    r.add_argument("--years", type=int, default=None)
    r.add_argument("--model", default="fake", choices=["none", "fake", "openai", "anthropic"])
    r.add_argument("--trend", default=None, help="世界大势：甲、乙或丙（见 world/example/trends.json）")
    r.add_argument("--arch", type=int, default=None, help="引擎架构：1 旧的，2 新的（岔路口按重要度筛、人物小传、分层时间）")

    p = sub.add_parser("replay", help="用保存的模型回复重跑，检查历史是否一字不差")
    p.add_argument("--from", dest="src", required=True, help="原来那次运行的文件夹")
    p.add_argument("--out", required=True)
    p.add_argument("--world", default="../world/example")

    v = sub.add_parser("advance", help="文件模型：按已写好的回答往前跑，停在需要回答的那一旬")
    v.add_argument("--world", default="../world/example")
    v.add_argument("--run", required=True)
    v.add_argument("--seed", type=int, default=42)
    v.add_argument("--years", type=int, default=5)
    v.add_argument("--fresh", action="store_true", help="不接着存档跑，从头重放")
    v.add_argument("--trend", default=None, help="世界大势：甲、乙或丙")
    v.add_argument("--arch", type=int, default=None, help="引擎架构：1 或 2")

    o = sub.add_parser("report", help="生成编年史、HTML 和值得关注的人物")
    o.add_argument("--run", required=True)

    k = sub.add_parser("checkup", help="体检：扫一遍跑完的存档，找以前真跑里出过的老毛病")
    k.add_argument("--run", required=True)

    a = ap.parse_args(argv)
    if a.cmd == "run":
        info = engine.run(a.world, a.out, seed=a.seed, years=a.years, model_kind=a.model, trend=a.trend, arch=a.arch)
        print(json.dumps(info, ensure_ascii=False, indent=1))
    elif a.cmd == "replay":
        src = json.loads((Path(a.src) / "run.json").read_text(encoding="utf-8"))
        info = engine.run(a.world, a.out, seed=src["seed"], years=src["years"], model_kind="replay",
                          replies_from=str(Path(a.src) / "replies.jsonl"), trend=src.get("trend"),
                          arch=src.get("architecture", 1))
        same = info["digest"] == src["digest"]
        print(f"原运行哈希：{src['digest']}\n重放哈希：  {info['digest']}\n{'完全一致' if same else '不一致！'}")
        return 0 if same else 1
    elif a.cmd == "advance":
        res = engine.advance(a.world, a.run, seed=a.seed, years=a.years, fresh=a.fresh, trend=a.trend, arch=a.arch)
        if res["status"] == "waiting":
            print(f"WAITING turn={res['turn']} pending={res['pending']}")
            return 3
        print(f"DONE digest={res['digest']} seconds={res['seconds']}")
    elif a.cmd == "report":
        from . import report, site
        report.write_all(a.run)
        site.write_site(a.run)
        print(f"已生成：{a.run}/chronicle.md、{a.run}/people_worth_following.md、{a.run}/site/index.html")
    elif a.cmd == "checkup":
        from . import checkup
        results = checkup.run(a.run)
        print(checkup.report(results))
        print("\n覆盖表（每格是这样的人在这样的处境下拿主意的次数；0 的格子是规则还没被试过的地方）：")
        print(checkup.coverage_report(checkup.run_coverage(a.run)))
        return 1 if any(results.values()) else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())

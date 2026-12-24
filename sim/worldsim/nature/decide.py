"""When people need to think hard, in any world: most days people do what they usually do, and the code
decides that from their temperament and situation; only at a real fork in someone's life (to lend or
not, to press a debt, to marry, to leave, to twist a story) does a language model decide. A setting
says what counts as a fork and what the usual choices are.

Also the token estimate: the engine counts the size of every prompt it sends a model and every reply
it reads, so each run's report can say what the AI cost. It is an estimate, made by code."""

from __future__ import annotations


def estimate_tokens(text: str) -> int:
    """A rough count: Chinese characters about 0.7 tokens each, other characters about a quarter."""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f" or "\uff00" <= ch <= "\uffef")
    return int(round(cjk * 0.7 + (len(text) - cjk) * 0.25))


def record_usage(w, *, calls: int, ai_decisions: int, code_decisions: int, prompt_tokens: int,
                 reply_tokens: int, kind: str = "decisions", forks_ruled: int = 0) -> None:
    w.con.execute("INSERT INTO usage (turn, kind, calls, ai_decisions, code_decisions, prompt_tokens, reply_tokens,"
                  " forks_ruled) VALUES (?,?,?,?,?,?,?,?)",
                  (w.turn, kind, calls, ai_decisions, code_decisions, prompt_tokens, reply_tokens, forks_ruled))


def usage_summary(con, turns_per_year: int) -> dict:
    rows = con.execute("SELECT turn, calls, ai_decisions, code_decisions, prompt_tokens, reply_tokens, forks_ruled"
                       " FROM usage ORDER BY turn").fetchall()
    total = {"ai_calls": 0, "ai_decisions": 0, "code_decisions": 0, "forks_ruled_by_code": 0,
             "est_prompt_tokens": 0, "est_reply_tokens": 0}
    years: dict[int, dict] = {}
    for r in rows:
        y = (r["turn"] - 1) // turns_per_year + 1
        yr = years.setdefault(y, {"ai_calls": 0, "ai_decisions": 0, "code_decisions": 0, "est_tokens": 0})
        for k, col in (("ai_calls", "calls"), ("ai_decisions", "ai_decisions"), ("code_decisions", "code_decisions")):
            total[k] += r[col]
            yr[k] += r[col]
        total["forks_ruled_by_code"] += r["forks_ruled"]
        total["est_prompt_tokens"] += r["prompt_tokens"]
        total["est_reply_tokens"] += r["reply_tokens"]
        yr["est_tokens"] += r["prompt_tokens"] + r["reply_tokens"]
    total["est_tokens"] = total["est_prompt_tokens"] + total["est_reply_tokens"]
    total["by_year"] = {str(k): v for k, v in sorted(years.items())}
    total["note"] = "token 数是代码按字数估算的，不是模型账单"
    return total

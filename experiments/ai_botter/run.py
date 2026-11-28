"""Run one bounded experiment or replay frozen proposals without an AI call."""
import argparse
import json
from pathlib import Path
import sqlite3

from engine import simulate
from market import URL, dataset
from research import BASE, check, propose

ROOT = Path(__file__).resolve().parent
FOLDS = {"development": (1, 182), "Q3": (182, 274), "Q4": (274, 366)}
BASELINES = {"fixed": BASE, "hold": {"template": "hold"}, "cash": {"template": "cash"}}
TOKEN_BUDGET = 30000


def dump(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=True)


def experiment(out, cache, rounds=2, frozen=None, provider=propose):
    if rounds not in (1, 2):
        raise ValueError("one or two proposals only")
    out.mkdir(parents=True, exist_ok=False)
    rows, digest = dataset(cache)
    if frozen and digest != frozen["sha256"]:
        raise ValueError("dataset version mismatch")
    db = sqlite3.connect(out / "ledger.sqlite")
    try:
        db.executescript("""
            CREATE TABLE attempts (id INTEGER PRIMARY KEY, feedback TEXT, proposal TEXT,
                                   metadata TEXT, status TEXT);
            CREATE TABLE accounts (fold TEXT, strategy TEXT, result TEXT, orders TEXT,
                                   daily_equity TEXT, PRIMARY KEY (fold,strategy));
        """)
        versions, attempts, results = [], [], {}
        def evaluate(fold, name, strategy):
            score, orders, daily = simulate(rows, *FOLDS[fold], strategy)
            db.execute("INSERT INTO accounts VALUES (?,?,?,?,?)",
                       (fold, name, dump(score), dump(orders), dump(daily)))
            results.setdefault(fold, {})[name] = score
            return score

        feedback = {"task": "initial hypothesis, no sample results yet"}
        spent = 0
        for i in range(rounds):
            if spent >= TOKEN_BUDGET:
                raise ValueError("no token allowance for another proposal")
            db.execute("INSERT INTO attempts VALUES (?,?,NULL,NULL,'started')", (i, dump(feedback)))
            db.commit()
            try:
                if frozen:
                    saved = frozen["attempts"][i]
                    if saved["feedback"] != feedback:
                        raise ValueError("replay feedback mismatch")
                    proposal, meta = saved["proposal"], saved["metadata"]
                else:
                    proposal, meta = provider(feedback)
                db.execute("UPDATE attempts SET proposal=?,metadata=? WHERE id=?",
                           (dump(proposal), dump(meta), i))
                proposal = check(proposal, versions)
                spent += sum(meta["usage"][k] for k in ("input_tokens", "output_tokens"))
                if spent > TOKEN_BUDGET:
                    raise ValueError("reported token allowance exhausted")
                score = evaluate("development", f"ai{i+1}", proposal)
                versions.append(proposal)
                attempts.append(dict(proposal=proposal, metadata=meta, feedback=feedback))
                feedback = {"previous": proposal, "development": score,
                            "task": "revise using observed PnL, drawdown, costs or trade count"}
                db.execute("UPDATE attempts SET status='validated' WHERE id=?", (i,))
                db.commit()
            except Exception as error:
                db.execute("UPDATE attempts SET status=? WHERE id=?", (str(error)[:600], i))
                db.commit()
                raise
        for fold in FOLDS:
            for name, spec in BASELINES.items():
                evaluate(fold, name, spec)
            if fold != "development":
                for i, spec in enumerate(versions, 1):
                    evaluate(fold, f"ai{i}", spec)
        # Predeclared review gate. No approval or parameter search on validation folds.
        gate = {}
        for i in range(1, len(versions) + 1):
            name = f"ai{i}"
            gate[name] = all(scores[name]["pnl"] > max(0, scores["fixed"]["pnl"])
                             and scores[name]["dd_pct"] <= scores["hold"]["dd_pct"]
                             and scores[name]["closed"] >= 1
                             for f, scores in results.items() if f != "development")
        report = dict(source=URL, sha256=digest, attempts=attempts, results=results,
                      eligible_for_review=gate)
        if frozen and report != frozen:
            raise ValueError("replay differs from frozen report")
        db.commit()
        (out / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        return report
    finally:
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="new run directory")
    parser.add_argument("--rounds", type=int, choices=(1, 2), default=2)
    parser.add_argument("--replay", type=Path)
    args = parser.parse_args()
    frozen = json.loads(args.replay.read_text(encoding="utf-8")) if args.replay else None
    result = experiment(args.out, ROOT / "inbox/2024.json",
                        len(frozen["attempts"]) if frozen else args.rounds, frozen)
    print(dump(result["eligible_for_review"]))

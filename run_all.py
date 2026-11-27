"""
Run every screener in config.yaml and write the dashboard data.

    python run_all.py                      # all screeners -> docs/data/
    python run_all.py --only gdx_puts      # one screener (others keep their last JSON)
    python run_all.py --stdout             # also print a text report
    python run_all.py --fake               # synthetic prices, no network (testing)

Output
    docs/data/<id>.json                    latest result per screener
    docs/data/manifest.json                list of screeners + verdicts (the page reads this)
    docs/data/history/<YYYY-MM-DD>/<id>.json   last result of each New York day

If a screener fails, its previous result is kept and marked with the error,
so the dashboard still shows the last good numbers (flagged as stale).
Exit code 1 if any screener failed (lets GitHub send you a failure e-mail).
"""
import argparse
import importlib
import json
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

import yaml

from screeners.base import to_jsonable, today_ny

ROOT = Path(__file__).parent


def load_json(path: Path):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def write_json(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    # allow_nan=False: guarantees valid JSON for the browser (NaN is not JSON)
    path.write_text(json.dumps(to_jsonable(obj), indent=1, allow_nan=False))


def run_one(entry, data, prev):
    """Run a screener; on failure return the previous result flagged with the error."""
    t0 = time.time()
    envelope = {"id": entry["id"], "title": entry["title"], "group": entry.get("group", ""),
                "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    try:
        mod = importlib.import_module(f"screeners.{entry['module']}")
        body = mod.run(entry.get("params", {}), data, prev)
        return {**body, **envelope, "error": None, "stale": False,
                "runtime_s": round(time.time() - t0, 1)}
    except Exception as e:
        traceback.print_exc()
        err = f"{type(e).__name__}: {e}"
        if prev and not prev.get("error_only"):
            # keep the last good numbers, but keep ITS generated_at so the age is visible
            # Never show an old "trade" verdict as if it were current
            good = prev.get("last_good_verdict") or prev.get("verdict") or {}
            return {**prev, "error": err, "stale": True, "failed_at": envelope["generated_at"],
                    "last_good_verdict": good,
                    "verdict": {"level": "caution",
                                "text": f"STALE - last result: {good.get('text', '-')}"}}
        return {**envelope, "error": err, "error_only": True, "stale": True,
                "verdict": {"level": "error", "text": "No data - screener failed"}}


def print_report(res):
    """Plain-text version of a result, for the terminal."""
    print("=" * 84)
    print(f"{res['title']}  ({res.get('data_as_of')})"
          + ("  [PROVISIONAL]" if res.get("provisional") else ""))
    if res.get("error"):
        print(f"  ERROR: {res['error']}")
    v = res.get("verdict", {})
    print(f"  >>> {v.get('text')}")
    for m in res.get("metrics", []):
        val = m["value"]
        if isinstance(val, float):
            val = f"{val:.1%}" if m["fmt"].startswith("pct") else f"{val:,.2f}"
        print(f"  {m['label']:28s} {val}" + (f"   ({m['hint']})" if m.get("hint") else ""))
    for n in res.get("notes", []):
        print(f"  * {n}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=ROOT / "config.yaml", type=Path)
    ap.add_argument("--out", default=ROOT / "docs" / "data", type=Path)
    ap.add_argument("--only", nargs="*", help="screener ids to run")
    ap.add_argument("--stdout", action="store_true", help="print a text report")
    ap.add_argument("--fake", action="store_true", help="synthetic data, no network")
    args = ap.parse_args()

    cfg = yaml.safe_load(args.config.read_text())
    entries = cfg["screeners"]
    ids = [e["id"] for e in entries]
    if len(ids) != len(set(ids)):
        sys.exit("config.yaml: screener ids must be unique")

    if args.fake:
        from tests.fake_data import FakeData
        data = FakeData()
    else:
        from screeners.base import YahooData
        data = YahooData()

    failed = []
    for entry in entries:
        if args.only and entry["id"] not in args.only:
            continue
        path = args.out / f"{entry['id']}.json"
        print(f"running {entry['id']} ...", flush=True)
        res = run_one(entry, data, load_json(path))
        if res.get("error"):
            failed.append(entry["id"])
        write_json(path, res)
        if not res.get("error"):
            # one snapshot per New York day; later runs that day overwrite it
            snap = {k: v for k, v in res.items() if k != "cache"}
            write_json(args.out / "history" / str(today_ny()) / f"{entry['id']}.json", snap)
        if args.stdout:
            print_report(res)

    # Manifest lists ALL configured screeners (also those not run this time)
    summary = []
    for entry in entries:
        r = load_json(args.out / f"{entry['id']}.json") or {}
        summary.append({"id": entry["id"], "title": entry["title"],
                        "group": entry.get("group", ""),
                        "verdict": r.get("verdict"), "data_as_of": r.get("data_as_of"),
                        "provisional": r.get("provisional"), "error": r.get("error"),
                        "generated_at": r.get("generated_at")})
    write_json(args.out / "manifest.json",
               {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "screeners": summary})

    print(f"done. failed: {failed or 'none'}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()

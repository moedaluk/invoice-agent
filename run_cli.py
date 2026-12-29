"""Run invoices from the terminal:  python run_cli.py samples/*.pdf   (add --reset to clear history)"""
import sys
from app import db
from app.pipeline import run

args = [a for a in sys.argv[1:] if a != "--reset"]
if "--reset" in sys.argv:
    db.reset()
for path in args:
    print(f"\n=== {path}")
    for kind, p in run(open(path, "rb").read(), path.split("/")[-1]):
        if kind == "stage":
            print(f"  [{p['status'].upper():4}] {p['name']:<18} {p['summary']}  ({p['ms']} ms)")
        elif kind == "done":
            print(f"  >>> {p['decision']}")
            for lvl, r in p["reasons"]:
                print(f"      {lvl}: {r}")
            print(f"      Next: {p['next_action']}")

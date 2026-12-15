"""CLI: python -m kalshibot {scan,run,settle,report}"""
import argparse

from .bot import Bot
from .config import Config


def main():
    ap = argparse.ArgumentParser(prog="kalshibot", description=__doc__)
    ap.add_argument("command", choices=["scan", "run", "settle", "report"], nargs="?", default="scan")
    ap.add_argument("--series", help="comma-separated series tickers (default: all)")
    ap.add_argument("--quiet", action="store_true", help="don't print every event")
    args = ap.parse_args()
    cfg = Config.from_env()
    if args.series:
        cfg.series = tuple(s.strip() for s in args.series.split(","))
    bot = Bot(cfg)
    if args.command == "scan":
        signals, arbs, _ = bot.scan(verbose=not args.quiet)
        print(f"\n{len(signals)} signal(s):")
        for s in signals:
            print("  " + s.describe())
        for a in arbs:
            print(f"  ARB {a}")
    elif args.command == "run":
        bot.run(verbose=not args.quiet)
    elif args.command == "settle":
        bot.settle()
    else:
        bot.report()


if __name__ == "__main__":
    main()

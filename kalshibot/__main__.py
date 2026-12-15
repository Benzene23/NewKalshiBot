"""Kalshi weather bot.

  scan        show model vs market for every open temperature market (no account needed)
  run         settle, scan, paper/live trade, bracket-gap scan, rebuild dashboard
  report      P&L summary and review-gate status
  review      nightly: backtest rule variants + advice-only daily review + dashboard
  dashboard   rebuild data/site/index.html (--serve to open it on http://localhost:8000)
  arbscan     exchange-wide bracket-gap scan only
"""
import argparse

from .config import Config


def main():
    ap = argparse.ArgumentParser(prog="kalshibot", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["scan", "run", "settle", "report", "review", "backtest", "dashboard", "arbscan"],
                    nargs="?", default="scan")
    ap.add_argument("--series", help="comma-separated series tickers (default: all)")
    ap.add_argument("--quiet", action="store_true", help="don't print every event")
    ap.add_argument("--serve", action="store_true", help="dashboard: serve it locally")
    args = ap.parse_args()
    cfg = Config.from_env()
    if args.series:
        cfg.series = tuple(s.strip() for s in args.series.split(","))

    from .bot import Bot
    bot = Bot(cfg)
    if args.command == "scan":
        signals, arbs = bot.scan(verbose=not args.quiet)
        print(f"\n{len(signals)} signal(s):")
        for s in signals:
            print(f"  [{s.strategy}] " + s.describe())
        for a in arbs:
            print(f"  ARB {a}")
    elif args.command == "run":
        bot.run(verbose=not args.quiet)
        from .dashboard import build
        build(bot.db, cfg)
    elif args.command == "settle":
        bot.settle()
    elif args.command == "report":
        bot.report()
    elif args.command in ("review", "backtest"):
        from .backtest import run_backtests
        run_backtests(bot.db, cfg)
        if args.command == "review":
            from .review import daily_review
            from .dashboard import build
            daily_review(bot.db, cfg)
            build(bot.db, cfg)
    elif args.command == "arbscan":
        from .arbscan import scan_all
        scan_all(bot.kalshi, bot.db, max_seconds=cfg.arb_scan_seconds)
    if args.command == "dashboard" or args.serve:
        from .dashboard import build
        out = build(bot.db, cfg)
        if args.serve:
            import functools
            import http.server
            handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(out.parent))
            print("Serving dashboard on http://localhost:8000 (Ctrl-C to stop)")
            http.server.ThreadingHTTPServer(("127.0.0.1", 8000), handler).serve_forever()


if __name__ == "__main__":
    main()

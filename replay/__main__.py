"""Command line interface: python -m replay <command>"""
import argparse
import json
import logging
import sys

from . import ingest, plexapi, server, store, sync


def main(argv=None):
    p = argparse.ArgumentParser(prog="replay")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="run the web server (also syncs on a schedule)")
    s = sub.add_parser("sync", help="pull new plays from Plex, analyse them and refresh reports")
    s.add_argument("--full", action="store_true", help="re-read the whole Plex history and library")
    s.add_argument("--rebuild", action="store_true", help="discard processed data and rebuild everything")
    i = sub.add_parser("ingest", help="import from the local extract only (advanced)")
    i.add_argument("--rebuild", action="store_true")
    r = sub.add_parser("report", help="(re)generate stored reports")
    r.add_argument("--year", type=int, action="append", help="year to regenerate (repeatable)")
    r.add_argument("--all", action="store_true", help="regenerate every year")
    sub.add_parser("status", help="show processed-data status")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.cmd == "serve":
        server.serve()
    elif args.cmd == "sync":
        try:
            print(json.dumps(sync.run_sync(full=args.full, rebuild=args.rebuild), indent=2))
        except plexapi.PlexError as exc:
            print(f"Sync failed: {exc}", file=sys.stderr)
            return 1
    elif args.cmd == "ingest":
        print(json.dumps(ingest.ingest(rebuild=args.rebuild), indent=2))
    elif args.cmd == "report":
        if not args.all and not args.year:
            p.error("give --year YEAR (repeatable) or --all")
        built = sync.regenerate_reports(None if args.all else set(args.year))
        print("reports generated:", ", ".join(f"{y} (account {a})" for y, a in built) or "none")
    elif args.cmd == "status":
        conn = store.connect()
        for k in ("last_ingest", "total_events"):
            print(f"{k}: {store.get_meta(conn, k)}")
        for row in conn.execute("SELECT year, account_id, generated_at, partial FROM reports ORDER BY year DESC"):
            print("report:", dict(row))
    return 0


if __name__ == "__main__":
    sys.exit(main())

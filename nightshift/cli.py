"""Command line: run the server, or drive incidents by hand.

  nightshift serve [--host 0.0.0.0 --port 8000]
  nightshift trigger examples/generic_alert.json    # gathers, hypothesises, posts, then pauses
  nightshift reply <incident-id> "we deployed v2.31 at 10:02"   # resumes from the checkpoint
  nightshift status <incident-id>
"""

from __future__ import annotations

import argparse
import json
import logging
import sys


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="nightshift")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("serve")
    sp.add_argument("--host", default="0.0.0.0")
    sp.add_argument("--port", type=int, default=8000)

    tp = sub.add_parser("trigger", help="start incidents from an alert payload file ('-' for stdin)")
    tp.add_argument("file")

    rp = sub.add_parser("reply", help="send a human reply to a paused incident")
    rp.add_argument("incident_id")
    rp.add_argument("text")
    rp.add_argument("--user", default="cli")

    st = sub.add_parser("status")
    st.add_argument("incident_id")

    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    if args.cmd == "serve":
        import uvicorn

        uvicorn.run("nightshift.server:app", host=args.host, port=args.port)
        return 0

    from .app import Responder
    from .normalize import normalize

    r = Responder()
    try:
        if args.cmd == "trigger":
            raw = sys.stdin.read() if args.file == "-" else open(args.file, encoding="utf-8").read()
            alerts = normalize(json.loads(raw))
            if not alerts:
                print("payload contains no firing alerts")
            for alert in alerts:
                print(json.dumps(r.start(alert), indent=2))
        elif args.cmd == "reply":
            print(json.dumps(r.resume(args.incident_id, args.text, args.user), indent=2))
        elif args.cmd == "status":
            print(json.dumps(r.status(args.incident_id), indent=2))
    except KeyError as e:
        print(e.args[0], file=sys.stderr)
        return 1
    finally:
        r.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

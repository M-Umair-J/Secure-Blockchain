"""Command line: run everything on one machine, or each part on its own.

    python -m secure_blockchain demo        three nodes and the dashboard together
    python -m secure_blockchain init        create the network settings and wallets
    python -m secure_blockchain node        one bank's node
    python -m secure_blockchain dashboard   the dashboard for nodes that already run

Secrets come from environment variables, so they never show up in process lists.
"""

import argparse
import logging
import os
import secrets
import shutil
import sys
import threading
import time
import webbrowser
from pathlib import Path

from waitress import serve

from . import dashboard as web
from . import node as bank
from .network import ROOT, Keystore, KeystoreError, LocalNodes, create_network, lan_address, load_network, port_in_use
from .service import Service


def setting(name: str, default: str | None = None) -> str | None:
    return os.environ.get(f"SECURE_BLOCKCHAIN_{name}") or default


def public_address() -> str | None:
    return setting("PUBLIC_URL") or os.environ.get("RENDER_EXTERNAL_URL")


def difficulty() -> int:
    """Zero bits a block hash needs. Lower it on servers with a slow processor."""
    return int(setting("DIFFICULTY", "17"))


def required(name: str) -> str:
    value = setting(name)
    if not value:
        sys.exit(f"Set the environment variable SECURE_BLOCKCHAIN_{name} first.")
    return value


def exit_with_parent() -> None:
    """Stop when the launcher goes away: its end of our stdin closes."""
    sys.stdin.buffer.read()
    os._exit(0)


def report_visitors(service: Service) -> None:
    """Tell the operator that the site is in use.

    GitHub Codespaces stops after 30 minutes without typing or terminal output. Visitors
    alone do not count, so without these lines the site would go offline while in use.
    """
    while True:
        time.sleep(600)
        if line := service.status_line():
            print(line, flush=True)


def serve_dashboard(service: Service, host: str, port: int, password: str, public_url: str | None, lan: bool = False) -> None:
    service.start()
    threading.Thread(target=report_visitors, args=(service,), daemon=True).start()
    trust_proxy = setting("TRUST_PROXY") == "1"
    app = web.create_app(service, password, public_url, trust_proxy, port if lan else None)
    # Short queues are normal with many phones. The warnings would push the password off the screen.
    logging.getLogger("waitress.queue").setLevel(logging.ERROR)
    # The default of 100 connections is too few for a lecture hall. Windows cannot watch more than 512.
    serve(
        app, host=host, port=port, threads=24, connection_limit=450, ident=None, clear_untrusted_proxy_headers=not trust_proxy
    )


def run_init(args) -> None:
    create_network(args.network, args.keystore, required("KEYSTORE_PASSWORD"), difficulty())
    print("Network settings and wallets are ready.")


def run_node(args) -> None:
    if args.exit_with_parent:
        threading.Thread(target=exit_with_parent, daemon=True).start()
    genesis, banks = load_network(args.network)
    if args.name not in banks:
        sys.exit(f"Unknown bank. Choose one of: {', '.join(banks)}")
    if args.store:
        args.store.parent.mkdir(parents=True, exist_ok=True)
    node = bank.Node(args.name, banks[args.name], genesis, args.peer, args.store, required("NETWORK_TOKEN"))
    node.sync()
    serve(bank.create_app(node), host=args.host, port=args.port, threads=12, ident=None)


def run_dashboard(args) -> None:
    genesis, _ = load_network(args.network)
    keystore = Keystore(args.keystore, required("KEYSTORE_PASSWORD"))
    service = Service(args.node, required("NETWORK_TOKEN"), genesis, keystore, args.pace)
    serve_dashboard(service, args.host, args.port, required("ADMIN_PASSWORD"), public_address())


def run_demo(args) -> None:
    if port_in_use(args.port):
        sys.exit(f"Port {args.port} is already in use. The demo may already be running at http://127.0.0.1:{args.port}")
    exposed = args.host not in ("127.0.0.1", "localhost")
    if exposed and not args.lan and not setting("ADMIN_PASSWORD"):
        sys.exit("Set SECURE_BLOCKCHAIN_ADMIN_PASSWORD before opening the demo to the internet.")

    if args.reset:
        shutil.rmtree(args.data, ignore_errors=True)
    public, private = args.data / "network.json", args.data / "keystore.json"
    create_network(public, private, setting("KEYSTORE_PASSWORD"), difficulty())
    genesis, _ = load_network(public)
    keystore = Keystore(private, setting("KEYSTORE_PASSWORD"))
    token = setting("NETWORK_TOKEN") or secrets.token_urlsafe(24)
    password = setting("ADMIN_PASSWORD") or secrets.token_urlsafe(9)

    print("Starting three banks...", flush=True)
    nodes = LocalNodes(args.data, public, token)
    try:
        nodes.start_all()
        service = Service(nodes.urls, token, genesis, keystore, args.pace)
        public_url = public_address()
        local = f"http://127.0.0.1:{args.port}"
        print(f"\nSecure Blockchain is running at {local}/room")
        if public_url:
            print(f"Phones can open {public_url}")
        elif args.lan:
            print(f"Phones on the same Wi-Fi or hotspot can open http://{lan_address()}:{args.port}")
        else:
            print("Phones cannot join in this mode. Use start_demo_phones.bat (or --lan) for that.")
        if not setting("ADMIN_PASSWORD"):
            print(f"Operator password for this run: {password}")
        print("Press Ctrl+C to stop.", flush=True)
        if args.browser:
            # The part after # stays in the browser and is never sent or logged.
            threading.Timer(1.5, webbrowser.open, [f"{local}/room#operator={password}"]).start()
        serve_dashboard(service, args.host, args.port, password, public_url, args.lan)
    except RuntimeError as error:
        sys.exit(str(error))
    finally:
        nodes.stop_all()


def main(arguments=None) -> None:
    parser = argparse.ArgumentParser(prog="secure_blockchain")
    commands = parser.add_subparsers(dest="command", required=True)

    demo = commands.add_parser("demo", help="run everything on this computer")
    demo.add_argument("--reset", action="store_true", help="delete the saved ledger and wallets first")
    demo.add_argument("--lan", action="store_true", help="let phones on the same network join")
    demo.add_argument("--host", help="address to listen on (default 127.0.0.1, or all with --lan)")
    demo.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8100)))
    demo.add_argument("--data", type=Path, default=Path(setting("DATA", str(ROOT / "data"))))
    demo.add_argument("--no-browser", dest="browser", action="store_false")
    demo.add_argument("--pace", type=float, default=1.5, help="seconds between scenario steps")
    demo.set_defaults(run=run_demo)

    init = commands.add_parser("init", help="create network.json and keystore.json")
    init.set_defaults(run=run_init)

    node = commands.add_parser("node", help="run one bank's node")
    node.add_argument("--name", required=True)
    node.add_argument("--host", default="127.0.0.1")
    node.add_argument("--port", type=int, required=True)
    node.add_argument("--store", type=Path, help="file to keep the chain in")
    node.add_argument("--peer", action="append", default=[], help="URL of another bank (repeatable)")
    node.add_argument("--exit-with-parent", action="store_true", help=argparse.SUPPRESS)
    node.set_defaults(run=run_node)

    dashboard = commands.add_parser("dashboard", help="run the dashboard")
    dashboard.add_argument("--node", action="append", required=True, help="URL of a bank, in the order A, B, C")
    dashboard.add_argument("--host", default="127.0.0.1")
    dashboard.add_argument("--port", type=int, default=8100)
    dashboard.add_argument("--pace", type=float, default=1.5)
    dashboard.set_defaults(run=run_dashboard)

    for command in (init, node, dashboard):
        command.add_argument("--network", type=Path, required=True, help="path to network.json (public)")
    for command in (init, dashboard):
        command.add_argument("--keystore", type=Path, required=True, help="path to keystore.json (secret)")

    args = parser.parse_args(arguments)
    if args.command == "demo" and args.host is None:
        args.host = "0.0.0.0" if args.lan else "127.0.0.1"
    try:
        args.run(args)
    except KeystoreError as error:
        sys.exit(str(error))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

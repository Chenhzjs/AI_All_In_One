"""aihub hub | node | init {hub,node}"""
from __future__ import annotations

import argparse
import logging
import sys

from . import config


def main() -> None:
    ap = argparse.ArgumentParser(prog="aihub")
    ap.add_argument("-c", "--config", help="config file (default: ~/.config/aihub/<role>.toml)")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("hub", help="run the hub (web app, node relay, MCP)")
    sub.add_parser("node", help="run the node daemon on a machine with agents")
    ini = sub.add_parser("init", help="write a starter config")
    ini.add_argument("role", choices=["hub", "node"])
    for opt in ("listen", "token", "workspace", "name", "hub", "join-url", "network-api"):
        ini.add_argument("--" + opt)
    ini.add_argument("--network", action=argparse.BooleanOptionalAction, default=None,
                     help="hub only: this machine also runs the private network's services (join site, graphWAN "
                          "controller). Asked interactively when not given.")
    a = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    if a.cmd == "init":
        network, join_url, network_api = a.network, a.join_url, a.network_api
        if a.role == "hub" and network is None:
            network = _ask_network()
        if a.role == "hub" and network and sys.stdin.isatty():
            join_url = join_url or input("  Join site URL (the page that puts new machines on the network, empty to skip): ").strip()
            network_api = network_api or input("  Its backend on this machine [http://127.0.0.1:8781]: ").strip() \
                or "http://127.0.0.1:8781"
        p = config.init(a.role, a.config, listen=a.listen, token=a.token, workspace=a.workspace,
                        name=a.name, hub=a.hub, network=network, join_url=join_url, network_api=network_api)
        print(f"wrote {p}")
    elif a.cmd == "hub":
        from . import hub
        hub.main(config.load(a.config, "hub"))
    else:
        from . import node
        node.main(config.load(a.config, "node"))


def _ask_network() -> bool:
    """Is this hub also the private network's service machine? Off unless confirmed (a plain AIHub)."""
    if not sys.stdin.isatty():
        return False
    print("Does this machine also run your private network's services (a join site / graphWAN controller)?\n"
          "  Yes: AIHub shows a Network page and links new machines to the join site.\n"
          "  No:  a plain AIHub; nothing about the network is set up or shown.")
    return input("Network service node? [y/N] ").strip().lower() in ("y", "yes")


if __name__ == "__main__":
    main()

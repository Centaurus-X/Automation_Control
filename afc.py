#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# afc.py

"""Automation Frontend Control (AFC) - HMI/SCADA Virtual Web Controller entry point.

Usage:
    python3 afc.py                         # cfg/afc_config.yaml, simulator upstream
    python3 afc.py --config my.yaml        # custom configuration
    python3 afc.py --upstream proxy        # connect to the Proxy Gateway
    python3 afc.py --print-config          # show the effective configuration

Environment overrides use double underscores, e.g.
    AFC_SERVER__WEB__PORT=8443 AFC_UPSTREAM__MODE=proxy python3 afc.py
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import argparse
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src.core.server import serve  # noqa: E402
from src.library.config_loader import config_summary, load_config  # noqa: E402
from src.library.log_setup import configure_logging  # noqa: E402


# =============================================================================
# ARGUMENTS
# =============================================================================

def parse_arguments(argv):
    parser = argparse.ArgumentParser(description="Automation Frontend Control server")
    parser.add_argument("--config", default="cfg/afc_config.yaml", help="YAML configuration file")
    parser.add_argument("--upstream", choices=("simulator", "proxy"), help="override upstream mode")
    parser.add_argument("--port", type=int, help="override Control-Web port")
    parser.add_argument("--host", help="override bind host for both listeners")
    parser.add_argument("--no-wss-listener", action="store_true", help="serve WS only on the Control-Web port")
    parser.add_argument("--print-config", action="store_true", help="print the effective configuration")
    parser.add_argument("--log-level", default=None, help="DEBUG, INFO, WARNING, ERROR")
    return parser.parse_args(argv)


def apply_arguments(config, arguments):
    if arguments.upstream:
        config["upstream"]["mode"] = arguments.upstream
    if arguments.port:
        config["server"]["web"]["port"] = int(arguments.port)
    if arguments.host:
        config["server"]["web"]["host"] = arguments.host
        config["server"]["wss"]["host"] = arguments.host
    if arguments.no_wss_listener:
        config["server"]["wss"]["enabled"] = False
    if arguments.log_level:
        config["afc"]["log_level"] = arguments.log_level
    return config


# =============================================================================
# MAIN
# =============================================================================

def main(argv=None):
    arguments = parse_arguments(argv if argv is not None else sys.argv[1:])
    config = apply_arguments(load_config(arguments.config), arguments)
    logger = configure_logging(config["afc"]["log_level"])
    if arguments.print_config:
        print(json.dumps(config_summary(config), indent=2, ensure_ascii=False))
        return 0
    logger.info("starting Automation Frontend Control %s", json.dumps(config_summary(config), ensure_ascii=False))
    try:
        asyncio.run(serve(config))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""LoopRunner entry point and compatibility imports.

Copyright (c) 2026 Dipesh Karmakar. All rights reserved. License: GPL3.
"""

from __future__ import annotations

import logging
from http.server import ThreadingHTTPServer
from pathlib import Path

from looprunner.common import *
from looprunner.jira import JiraClient
from looprunner.jenkins import JenkinsClient
from looprunner.storage import RunStore
from looprunner.runner import AgentRunner
from looprunner.orchestrator import Orchestrator
from looprunner.accounts import AccountManager
from looprunner.http import make_handler


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        config = Config.from_env()
        accounts = AccountManager(config)
        server = ThreadingHTTPServer(
            (config.host, config.port),
            make_handler(accounts, Path(__file__).resolve().parent / "web", config.port),
        )
    except (AppError, OSError) as exc:
        LOG.error("%s", exc)
        raise SystemExit(1) from exc
    LOG.info("Dashboard listening on http://%s:%s", config.host, config.port)
    LOG.info("Account profiles are stored under %s", config.state_dir / "users")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        LOG.info("Shutting down.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

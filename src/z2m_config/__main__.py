"""Run the z2m-config web server."""

from __future__ import annotations

import argparse
import ipaddress
import logging
import sys
from pathlib import Path
from types import FrameType

import pydantic
import uvicorn
import yaml

from . import config
from .app import create_app
from .z2m import Z2M


class Server(uvicorn.Server):
    """uvicorn server that ends the live event streams (/api/events) on shutdown.

    uvicorn waits for open connections before it stops, and an event stream
    never ends by itself. A second Ctrl+C does not help either: uvicorn then
    still waits in ``asyncio.Server.wait_closed()``, which waits for all
    connections since Python 3.12.
    """

    def __init__(self, config: uvicorn.Config, z2m: Z2M) -> None:
        super().__init__(config)
        self.z2m = z2m

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        super().handle_exit(sig, frame)
        self.z2m.close_subscribers()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-c", "--config", type=Path, default=config.DEFAULT_PATH,
                        help="YAML config file (default: %(default)s)")
    parser.add_argument("-n", "--dry-run", action="store_true",
                        help="read from devices, but only log writes instead of publishing them")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s:     %(name)s: %(message)s")
    try:
        cfg = config.load(args.config)
    except (OSError, yaml.YAMLError, pydantic.ValidationError) as e:
        parser.error(f"{args.config}: {e}")
    try:
        loopback = ipaddress.ip_address(cfg.host).is_loopback
    except ValueError:
        loopback = cfg.host == "localhost"
    if not loopback and cfg.oidc is None:
        logging.warning("listening on %s without authentication: anyone who can reach this "
                        "address can change device settings", cfg.host)

    z2m = Z2M(cfg.base_topic, dry_run=args.dry_run, mqtt=cfg.mqtt)
    server = Server(uvicorn.Config(create_app(z2m, cfg.oidc, cfg.scene_presets),
                                   host=cfg.host, port=cfg.port), z2m)
    try:
        server.run()
    except KeyboardInterrupt:  # uvicorn re-raises the captured Ctrl+C after shutdown
        pass
    if not server.started:
        sys.exit(3)  # like uvicorn.run: startup failed, e.g. port in use


if __name__ == "__main__":
    main()

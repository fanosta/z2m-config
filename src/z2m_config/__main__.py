"""Run the z2m-config web server."""

from __future__ import annotations

import argparse
import ipaddress
import logging
from pathlib import Path

import pydantic
import uvicorn
import yaml

from . import config
from .app import create_app
from .z2m import Z2M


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
    uvicorn.run(create_app(z2m, cfg.oidc), host=cfg.host, port=cfg.port)


if __name__ == "__main__":
    main()

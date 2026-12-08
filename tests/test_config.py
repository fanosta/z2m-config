from pathlib import Path

import pytest
from pydantic import ValidationError

from z2m_config import config

EXAMPLE = """
host: 127.0.0.1
port: 8000
base_topic: zigbee2mqtt
mqtt:
  host: mqtt.example.com
  username: z2m-config
  password: hunter2
  tls: true
  cafile: /etc/ssl/ca.pem
oidc:
  issuer: https://id.example.com/
  client_id: abc
  client_secret: xyz
  public_url: https://z2m.example.com
"""


def write(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "config.yaml"
    p.write_text(text)
    return p


def test_example(tmp_path: Path) -> None:
    cfg = config.load(write(tmp_path, EXAMPLE))
    assert cfg.mqtt.effective_port == 8883
    assert cfg.mqtt.password is not None and cfg.mqtt.password.get_secret_value() == "hunter2"
    assert "hunter2" not in repr(cfg)
    assert cfg.oidc is not None and cfg.oidc.issuer == "https://id.example.com"


def test_defaults(tmp_path: Path) -> None:
    cfg = config.load(write(tmp_path, ""))
    assert cfg.host == "127.0.0.1"
    assert cfg.mqtt.effective_port == 1883
    assert cfg.oidc is None


@pytest.mark.parametrize("text", [
    "hots: 0.0.0.0",                                 # typo
    "mqtt: {cafile: /ca.pem}",                       # cafile without tls
    "mqtt: {password: x}",                           # password without username
    "oidc: {issuer: id.example.com, client_id: a, client_secret: b, public_url: https://x}",
])
def test_invalid(tmp_path: Path, text: str) -> None:
    with pytest.raises(ValidationError):
        config.load(write(tmp_path, text))

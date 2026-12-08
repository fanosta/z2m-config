"""YAML configuration file: listen address, MQTT connection and optional OIDC login."""

from __future__ import annotations

from pathlib import Path
from typing import Self

import yaml
from pydantic import BaseModel, ConfigDict, SecretStr, field_validator, model_validator

DEFAULT_PATH = Path("~/.config/z2m-config/config.yaml").expanduser()


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Mqtt(Model):
    host: str = "localhost"
    port: int | None = None  # default: 8883 with TLS, 1883 without
    username: str | None = None
    password: SecretStr | None = None
    tls: bool = False
    cafile: Path | None = None  # CA bundle for TLS; system CAs if unset

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.cafile is not None and not self.tls:
            raise ValueError("cafile requires tls: true")
        if self.password is not None and self.username is None:
            raise ValueError("password requires username")
        return self

    @property
    def effective_port(self) -> int:
        return self.port or (8883 if self.tls else 1883)


class Oidc(Model):
    issuer: str  # e.g. https://id.example.com
    client_id: str
    client_secret: SecretStr
    public_url: str  # URL the browser uses; the redirect URI is public_url + /auth/callback
    session_secret: SecretStr | None = None  # random per start if unset: users log in again

    @field_validator("issuer", "public_url")
    @classmethod
    def _url(cls, v: str) -> str:
        if not v.startswith(("https://", "http://")):
            raise ValueError("must be an http(s) URL")
        return v.rstrip("/")


class ScenePresets(Model):
    url: str  # e.g. https://ha.example.com/assets/scene_presets/scene_presets.json

    @field_validator("url")
    @classmethod
    def _url(cls, v: str) -> str:
        if not v.startswith(("https://", "http://")):
            raise ValueError("must be an http(s) URL")
        return v


class Config(Model):
    host: str = "127.0.0.1"
    port: int = 8000
    base_topic: str = "zigbee2mqtt"
    mqtt: Mqtt = Mqtt()
    oidc: Oidc | None = None  # no authentication if unset
    scene_presets: ScenePresets | None = None  # no scene editor if unset


def load(path: Path) -> Config:
    return Config.model_validate(yaml.safe_load(path.read_text()) or {})

"""Scene presets from Home Assistant's scene_presets integration.

The integration (https://github.com/Hypfer/hass-scene_presets) serves its
presets, including custom ones, without authentication at
``/assets/scene_presets/scene_presets.json``, and each preset's image (``img``)
next to it, also without authentication. Only the data is used: the scenes
are written to the bulbs over MQTT by z2m-config itself.
"""

from __future__ import annotations

from urllib.parse import quote, urljoin

import httpx2
from pydantic import BaseModel, ConfigDict, Field


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)


class Category(_Model):
    id: str
    name: str


class Color(_Model):
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)


class Preset(_Model):
    id: str
    category_id: str = Field(alias="categoryId")
    name: str
    bri: int = Field(255, ge=0, le=255)
    lights: list[Color] = Field(min_length=1)
    img: str | None = None  # file name, served next to the presets JSON


class PresetData(_Model):
    categories: list[Category] = []
    presets: list[Preset] = []

    def find(self, preset_id: str) -> Preset | None:
        return next((p for p in self.presets if p.id == preset_id), None)


# Preset categories offered for lights without colour (``devices.Capability``); colour
# lights get every preset. Brightness-only lights only use ``bri``: the Defaults (the
# Hue app's white settings) differ in it. Colour-temperature lights also get Daily,
# whose palettes are mostly whites.
CATEGORIES_FOR = {"color_temp": ("Defaults", "Daily"), "brightness": ("Defaults",)}


def suits(preset: Preset, data: PresetData) -> list[str]:
    """Light capabilities the preset is offered for (see ``CATEGORIES_FOR``)."""
    category = next((c.name for c in data.categories if c.id == preset.category_id), None)
    return ["color", *(cap for cap, names in CATEGORIES_FOR.items() if category in names)]


def image_url(presets_url: str, img: str) -> str:
    """URL of a preset image: the integration serves custom and stock images
    at ``/assets/scene_presets/<img>``, next to the presets JSON."""
    return urljoin(presets_url, quote(img))


async def fetch(url: str, timeout: float = 10) -> PresetData:
    async with httpx2.AsyncClient(timeout=timeout) as client:
        response = await client.get(url)
        response.raise_for_status()
        return PresetData.model_validate(response.json())

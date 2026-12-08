# z2m-config

Small local web UI for long-term [zigbee2mqtt](https://www.zigbee2mqtt.io/) settings: the kind you set once and forget, not day-to-day on/off.

- **Lights:** a table of Philips Hue bulbs.
  - Device attributes: `power_on_behavior` and `color_temp_startup`.
  - zigbee2mqtt options: `optimistic`, `transition` and `hue_native_control`.
  - Firmware and LQI are shown read-only.
  - A second table shows groups with their `optimistic` and `retain` options.
  - Bulk edit applies one value to all selected bulbs.
  - Each bulb and group name links to its own page with the Zigbee scenes stored in it.
- **Scenes:** one page per light or group, at `/light/<name>`.
  - Lists the scenes stored in the bulbs, with **Recall** and **Delete**.
  - **Preview** shows a preset on the lights before it is stored, and restores their previous state afterwards.
  - Adds scenes from the presets of [hass-scene_presets](https://github.com/Hypfer/hass-scene_presets) (see [Scenes](#scenes)).
- **Thermostat:** for the SONOFF TP-WGZBA.
  - Weekly schedule for all 3 schedule groups, edited directly on the day bars:
    - click a period to open a popover: temperature (type it or use the spinner), **Add transition** (splits the period in the middle), **Delete**; Esc or a click outside closes it
    - drag a boundary to move it, in 15-minute steps (5 with Shift)
    - double-click a boundary, or drag it onto a neighbour, to delete it
    - the ⋯ menu on each day copies it to other days or reverts it
  - Colours follow the ColorBrewer RdYlBu scale, from blue (≤ 16 °C) through yellow (22 °C) to red (≥ 25 °C).
  - Sets the active schedule group.
  - Long-term settings: heating, protection, display and radar.

The pages have their own URLs: `/lights`, `/thermostat` and `/light/<name>`. `/` redirects to `/lights`, and `/lights/<name>` redirects to `/light/<name>`.

Edits are staged first. **Apply** publishes them and reports a result for each change.

## Run

```sh
uv run z2m-config            # http://127.0.0.1:8000
uv run z2m-config --dry-run  # read from devices, only log writes
uv run z2m-config --config path/to/config.yaml
```

Settings come from a YAML file. The default is `~/.config/z2m-config/config.yaml`. All sections are optional. If `oidc` is present, every key in it except `session_secret` is required. Unknown keys are an error.

```yaml
host: 127.0.0.1             # listen address
port: 8000
base_topic: zigbee2mqtt

mqtt:
  host: mqtt.example.com
  port: 8883                # default: 8883 with tls, 1883 without
  username: z2m-config
  password: "..."
  tls: true
  cafile: /etc/ssl/certs/my-ca.pem   # optional; system CAs otherwise

scene_presets:              # optional; without it scenes can't be added
  url: https://ha.example.com/assets/scene_presets/scene_presets.json

oidc:                       # optional; without it there is no login
  issuer: https://id.example.com
  client_id: "..."
  client_secret: "..."
  public_url: https://z2m.example.com   # the URL the browser uses
  session_secret: "..."     # optional; if unset, a restart logs everyone out
```

The file holds passwords. Make it readable only by the user that runs the server (`chmod 600`).

### Login with Pocket ID

1. In Pocket ID, add an OIDC client.
2. Set its callback URL to `<public_url>/auth/callback`, e.g. `https://z2m.example.com/auth/callback`.
3. Restrict access with the client's allowed user groups. z2m-config lets in every user that Pocket ID authenticates.
4. Copy the client ID and secret into the `oidc` section.

Any OIDC provider with discovery (`<issuer>/.well-known/openid-configuration`) should work the same way.

Without a session, API requests get `401` and every other request redirects to the login. Sessions last 7 days, in a signed cookie (`SameSite=Lax`; `Secure` when `public_url` is https). **Log out** only ends the z2m-config session; the Pocket ID session stays.

Run it behind a reverse proxy that terminates TLS, and keep `host` on 127.0.0.1.

> **Security:** without `oidc` the server has no authentication. With a non-loopback `host`, anyone who can reach that address can change device settings.

### Container

```sh
podman build -t z2m-config .
podman run --rm -p 127.0.0.1:8090:8000 \
  -v ./config.yaml:/etc/z2m-config/config.yaml:ro z2m-config
```

Inside the container the config must set `host: 0.0.0.0`. The server runs as uid 65534, so that uid must be able to read the config file.

## Scenes

Scenes are stored in the bulbs (Zigbee Scenes cluster), so remotes, zigbee2mqtt and Home Assistant can recall them without z2m-config or Home Assistant's integration.

- **Light:** a scene is stored with group 0 and recalled on the light.
- **Group:** every light in the group stores its own state with the group's ID, so each light can have a different colour. The group recalls it.

The presets come from the Home Assistant integration [hass-scene_presets](https://github.com/Hypfer/hass-scene_presets) (Apache-2.0). It serves them, custom presets included, without login at `/assets/scene_presets/scene_presets.json`; set that URL as `scene_presets.url`. The preset images are served next to it, also without login; the browser loads them from there, so that URL must be reachable from the browser too. Only the data is used; z2m-config writes the scenes itself. The colours are assigned like the integration does without shuffle:

- light *i* (sorted by name) gets preset colour *i* mod *n*
- lights with colour get the xy colour
- colour-temperature-only lights get the closest colour temperature on the Planckian locus, within their range
- dimmable-only lights get brightness only

The presets offered depend on the most capable light of the light or group (by category, see `CATEGORIES_FOR` in `presets.py`):

- colour: all presets
- colour temperature: Defaults and Daily (mostly whites); **Show all** shows the rest too
- brightness only: Defaults (they differ in brightness)

A scene ID that is already in use is replaced. Scene IDs go from 1 to 255.

Saving works like zigbee2mqtt's frontend, so the bulbs choose the scene's transition themselves (`scene_add` would store 0 s unless given one):

1. An existing scene with the same ID is removed: `scene_store` would keep its transition.
2. All lights are set to the preset at once, without transition, and each must report the new state.
3. Each light gets `scene_store` (with the group's ID for a group scene).
4. All lights are set back to their state from before, like after a preview.

The lights visibly change while a scene is saved. A light that does not report the new state within 10 s is not stored; a light without a reported state is not restored.

**Preview** sets the chosen preset on all lights at once, without storing a scene; changing the preset or brightness updates it. It sends no `transition`, so each light uses its own `transition` option (Lights page). The server remembers each light's last reported state (on/off, brightness, colour) from before the first preview. **End preview** restores it, **Keep lights** leaves the lights as they are. Leaving the page also restores it. Limits:

- A light without a reported state is not restored.
- A light that was off is only switched off again. It shows the previewed colour when it is next switched on.

## How it talks to zigbee2mqtt

| What | MQTT |
|---|---|
| Device list, groups, current options | retained `bridge/devices`, `bridge/groups`, `bridge/info` |
| Read attributes | `<name>/get`, then state on `<name>` |
| Device attributes, schedules | `<name>/set`, confirmed by the next matching state message |
| Options | `bridge/request/{device,group}/options`, confirmed by `bridge/response/...` |
| Scenes | `scene_store`/`scene_remove` on `<name>/set`, confirmed by the next `bridge/groups` (zigbee2mqtt logs failures to `bridge/logging`); the lights are set to the scene's state first and restored afterwards |
| Preview | `state`/`brightness`/`color`/`color_temp` on each light's `<name>/set`, all at once, not confirmed |

Device state is not retained. On startup and on **Refresh**/**Reload** the server sends `/get` requests, 100 ms apart, so the Zigbee mesh is not flooded.

Thermostat schedule groups work like this:

- zigbee2mqtt only keeps the schedule of the group selected with `schedule_group_to_edit`. That setting lives in zigbee2mqtt and is never written to the device.
- To read a group, the server selects it. The device then answers with one message per day.
- A group counts as loaded once all 7 days have arrived (about 3.6 s), told by zigbee2mqtt's `parsed scheduleGroup read response` log lines (needs `log_level: info`). A read that misses a day fails instead of keeping a stale day.
- Without those log lines, a group counts as loaded once the device has been quiet for 1.5 s.
- If a group looks stale, use **Reload group**.

## Development

```sh
uv run pytest
```

- `src/z2m_config/z2m.py`: MQTT bridge. It runs the paho thread, hands messages to asyncio, and holds the caches and the request/response matching.
- `src/z2m_config/devices.py`: device discovery, view models, and change validation and batching.
- `src/z2m_config/schedule.py`: parsing and validating schedule strings.
- `src/z2m_config/app.py`: FastAPI routes and server-sent events.
- `src/z2m_config/auth.py`: OIDC login, session cookie and the login-required middleware.
- `src/z2m_config/config.py`: the YAML config file.
- `src/z2m_config/presets.py`: loads the scene presets from Home Assistant.
- `src/z2m_config/static/`: Bootstrap 5.3 frontend in vanilla JS ES modules, with no build step.

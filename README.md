# z2m-config

Small local web UI for long-term [zigbee2mqtt](https://www.zigbee2mqtt.io/) settings: the kind you set once and forget, not day-to-day on/off.

- **Lights:** a table of Philips Hue bulbs.
  - Device attributes: `power_on_behavior` and `color_temp_startup`.
  - zigbee2mqtt options: `optimistic`, `transition` and `hue_native_control`.
  - Firmware and LQI are shown read-only.
  - A second table shows groups with their `optimistic` and `retain` options.
  - Bulk edit applies one value to all selected bulbs.
- **Thermostat:** for the SONOFF TP-WGZBA.
  - Weekly schedule for all 3 schedule groups, edited directly on the day bars:
    - click a period to open a popover: temperature (type it or use the spinner), **Add transition** (splits the period in the middle), **Delete**; Esc or a click outside closes it
    - drag a boundary to move it, in 15-minute steps (5 with Shift)
    - double-click a boundary, or drag it onto a neighbour, to delete it
    - the ⋯ menu on each day copies it to other days or reverts it
  - Colours follow the ColorBrewer RdYlBu scale, from blue (≤ 16 °C) through yellow (22 °C) to red (≥ 25 °C).
  - Sets the active schedule group.
  - Long-term settings: heating, protection, display and radar.

The two pages have their own URLs: `/lights` and `/thermostat`. `/` redirects to `/lights`.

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

## How it talks to zigbee2mqtt

| What | MQTT |
|---|---|
| Device list, groups, current options | retained `bridge/devices`, `bridge/groups`, `bridge/info` |
| Read attributes | `<name>/get`, then state on `<name>` |
| Device attributes, schedules | `<name>/set`, confirmed by the next matching state message |
| Options | `bridge/request/{device,group}/options`, confirmed by `bridge/response/...` |

Device state is not retained. On startup and on **Refresh**/**Reload** the server sends `/get` requests, 100 ms apart, so the Zigbee mesh is not flooded.

Thermostat schedule groups work like this:

- zigbee2mqtt only keeps the schedule of the group selected with `schedule_group_to_edit`. That setting lives in zigbee2mqtt and is never written to the device.
- To read a group, the server selects it. The device then answers with one message per day.
- A group counts as loaded once the device has been quiet for 1.5 s.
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
- `src/z2m_config/static/`: Bootstrap 5.3 frontend in vanilla JS ES modules, with no build step.

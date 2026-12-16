# Home Assistant

CarolSync shows up in Home Assistant as a device called **CarolSync**, through Home Assistant's
[MQTT integration](https://www.home-assistant.io/integrations/mqtt/) and its discovery. There is no
integration to install and no YAML to write. You need an MQTT broker; most Home Assistant setups
already have one (the **Mosquitto broker** add-on, or one you run yourself).

## Set it up

1. In Home Assistant, make a user for CarolSync (Settings > People > Users; a plain user, not an
   administrator). The Mosquitto add-on accepts Home Assistant users. With your own broker, add a
   user to it instead.
2. In CarolSync's web page, on the **Connections** card, choose **Home Assistant**. Type the
   broker's address (your Home Assistant's address for the add-on, with `:port` if it isn't 1883),
   the user name and the password, then **Test**.
3. **Save**, then **Restart now**. The tile turns green: "Connected; CarolSync is in Home Assistant".

In Home Assistant the device appears under Settings > Devices & services > MQTT, with:

| Entity | What it is |
|---|---|
| Running | On while CarolSync is connected. The broker turns it off by itself if CarolSync stops without a word. |
| Faces singing | On while your radio playlist plays in FPP and the faces move |
| Now playing | The song on the radio, as the station names it |
| On time | Face updates on time in the last minute, in percent |
| Face offset | The running face offset in milliseconds, as the Sync card sets it. A restart goes back to `config.yaml`'s value; the Sync card's **Save** keeps it. |
| Restart | CarolSync's own clean restart, as **Restart now** on its web page |
| Stream restarts, FPP errors, Version | Diagnostic entities, under the device |

State updates every 5 seconds. Add the entities to a dashboard card like any other device, or use
Running and Faces singing in automations.

When CarolSync itself is stopped, its own web page can't say so, since the same container serves it.
Home Assistant's Running entity can: it turns off when CarolSync stops.

## Where things are kept

`config.yaml` holds the address and user name:

```yaml
mqtt:
  host: "homeassistant.local"
  port: 1883
  username: "carolsync"
  topic: carolsync                 # topics start with this; change it to run two CarolSyncs
  discovery_prefix: homeassistant  # Home Assistant's default
  tls: false                       # true for a broker that needs TLS (port 8883, usually)
```

The password is not in `config.yaml`. The Connections card saves it in `mqtt_password` in the
config folder, readable only by CarolSync; `MQTT_PASSWORD` in `.env` takes precedence. An empty
`host` turns MQTT off.

## Topics

For other MQTT tools, under the `topic` setting (`carolsync`):

| Topic | |
|---|---|
| `carolsync/availability` | `online` / `offline`, retained. `offline` is the last will. |
| `carolsync/state` | JSON, retained: `singing`, `now_playing`, `on_time`, `offset_ms`, `stream_restarts`, `fpp_errors`, `version` |
| `carolsync/offset/set` | Publish a number of milliseconds (0 to 10000) to change the face offset |
| `carolsync/restart` | Publish `RESTART` to restart CarolSync |

CarolSync reads only those two command topics. Anyone who can publish to your broker can use them,
as with every MQTT device, so keep the broker's user names to yourself.

## Without MQTT: the REST sensor

If you'd rather not run a broker, Home Assistant's
[RESTful integration](https://www.home-assistant.io/integrations/rest/) can read CarolSync's
`/status` directly. It only reads; there is no offset or restart this way.

In CarolSync's web page, under **Connected apps**, type a name (`Home Assistant`) and press
**Add key**. Copy the key; it is shown once. It can read status and change the sync offset, nothing
else, and **Remove** takes it away. CarolSync must listen where Home Assistant can reach it
(`server.host: 0.0.0.0`, which the setup wizard sets).

In `secrets.yaml`, the word `Bearer`, a space, then the key:

```yaml
carolsync_key: "Bearer paste-the-key-here"
```

In `configuration.yaml`, with your CarolSync address in place of `carolsync-host`:

```yaml
rest:
  - resource: http://carolsync-host:8020/status
    headers:
      Authorization: !secret carolsync_key
    scan_interval: 15
    sensor:
      - name: "CarolSync now playing"
        unique_id: carolsync_now_playing
        value_template: "{{ value_json.now_playing.title or 'Nothing' }}"
      - name: "CarolSync on time"
        unique_id: carolsync_on_time
        unit_of_measurement: "%"
        value_template: "{{ value_json.faces.window.hit_pct }}"
    binary_sensor:
      - name: "CarolSync faces on"
        unique_id: carolsync_faces_on
        value_template: "{{ value_json.gate is not none and value_json.gate.open }}"
```

Every field `/status` returns is listed in [monitoring.md](monitoring.md).

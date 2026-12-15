# Home Assistant

Home Assistant can show what CarolSync is doing (the song on the radio, whether the faces are on,
how well they keep time) with its built-in
[RESTful integration](https://www.home-assistant.io/integrations/rest/). Nothing to install on
either side.

## 1. Make a key

In CarolSync's web UI, under **Connected apps**, type a name (`Home Assistant`) and press
**Add key**. Copy the key it shows; it is shown once. The key can read CarolSync's status and
change the sync offset, nothing else, and **Remove** takes it away.

CarolSync must listen where Home Assistant can reach it: `server.host: 0.0.0.0` in `config.yaml`,
which the setup wizard sets.

## 2. Add it to Home Assistant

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
      - name: "CarolSync voice finder"
        unique_id: carolsync_mode
        value_template: "{{ value_json.mode }}"
    binary_sensor:
      - name: "CarolSync faces on"
        unique_id: carolsync_faces_on
        value_template: "{{ value_json.gate is not none and value_json.gate.open }}"
```

Restart Home Assistant (or reload the RESTful integration). The four entities appear; if CarolSync
stops answering, they show as unavailable, which you can use in an automation.

## What else is in /status

Every field `/status` returns is listed in [monitoring.md](monitoring.md). Common ones:

| Field | What it is |
|---|---|
| `now_playing.title` | The song on the radio, as the station names it |
| `gate.open` | `true` while your radio playlist plays in FPP and the faces move |
| `faces.window.hit_pct` | Face updates on time in the last minute, in percent |
| `mode` | `demucs` (graphics card), `midside` (processor) or `energy` (loudness only) |
| `director.singers` | Who is singing now: `low`, `high` or `all` |
| `uptime_s` | Seconds since CarolSync started |

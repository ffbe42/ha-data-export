# ha-data-export: data export from Home Assistant

A Home Assistant app that writes a fixed, filtered export to a network share, so that the data can be analysed on another computer. The repository holds the export app and the test app that came before it.

## Export app "HA Data Export"
Folder `ha_data_export/`. It runs once per start and writes one new JSON file `ha-export-<UTC time>Z.json` to the network share (see "Network share" below). After a complete export it keeps the newest `keep_files` export files and deletes older ones; other files stay.

| In the export | Fields |
|---|---|
| Header | schema version (2), time, versions, counts (also of what was left out and replaced), error types, number of dashboards |
| Floors, areas | ID, name, aliases, floor, labels |
| Devices | registry ID, name, area, labels, integration and its title, Zigbee2MQTT kind and group number, parent device, disabled, reachable, manufacturer, model, model ID, Zigbee2MQTT description |
| Entities | entity ID, registry ID, name as shown, own part of the name (`name_own`), aliases, device, area, labels, platform, category, disabled, hidden, available, date of the last report; battery level or "battery low" |
| Labels | ID, name, description, assignments |
| Zigbee2MQTT groups | group ID, name, description, members (registry device ID, endpoint) |
| Scenes | entity ID, name, area, platform, entities and where this comes from: the members of a Home Assistant scene; all lights of the Zigbee2MQTT device, or of every device in the group; the lights of the Hue room or zone; unknown. For Zigbee2MQTT and Hue it is not known whether the scene switches every one of them. Zigbee2MQTT group number or device of the scene; date of the last activation |
| Automations | entity ID, name, description, on/off/unavailable, configuration readable, currently not provided by an integration, date of the last trigger, references (see below) |
| Scripts | the same without on/off; available |

### References of automations and scripts
The app reads the configuration of every automation and script and keeps only the description and what is derived here. The configuration is neither written nor logged.

| Field | Content |
|---|---|
| `references` | `entity_ids`, `device_ids`, `area_ids`, `floor_ids`, `label_ids` named directly: targets, triggers, conditions, `action: script.<name>`, `scene:` and the `entities` of `scene.apply`, an entity ID as `above`, `below`, `at`, `after` or `before`; registry IDs of device automations are translated. Not recognised: entity IDs under other keys of an action, for example `media_player_entity_id` or `snapshot_entities` |
| `template_entity_ids` | existing entity IDs that appear in a template |
| `missing_entity_ids` | targets in the form of an entity ID that does not exist (names replaced as everywhere) |
| `references_incomplete` | `template`: there is a template, it may name more; `unresolved_id`: an ID of an entity, device, area, floor or label that is not in the registries, or `script.<name>` called by the entity ID of a script whose key differs |

Only IDs that exist in the states or registries are written, except `missing_entity_ids`; event data never add to those. References to excluded entities and devices are left out and counted. Disabled steps count. A script calling another one is not followed: each has its own references. Variables, input fields and blueprint inputs are not read as references; if Home Assistant cannot fill in a blueprint, its references are missing without a mark. Empty references say nothing when `config_readable` is not `true`.

### Left out and replaced
- **Dates** are given without a time of day, in the time zone of Home Assistant. They show on which day, for example, a motion sensor or a phone last reported. After a restart of Home Assistant the date of the last report is probably the date of that start.
- **Not in the export:** entities of the domains `person` and `zone`, current values (except battery and the state of automations), history, times of day, the contents of automations and scripts (except description and references; no template texts, messages, event types, MQTT topics, webhook IDs, schedules or blueprint paths) and of dashboards, network and hardware addresses, serial numbers, `unique_id`, `identifiers`, configuration URLs, pictures, icons, access tokens, firmware versions.
- **Replaced in all text:** every entry of `redact_names` (any case, with or without separators, umlauts also written out or without dots) and whatever looks like a URL, e-mail, MAC, Zigbee or IP address. Addresses become numbered placeholders such as `[mac-1]`; the same address gets the same number within one file.
- **Not caught:** anything else in free text, for example a phone number or a postal address, host names without `http://` or `www.`, e-mail addresses already turned into an entity ID (`..._example_com`), and MAC addresses without separators that consist of digits only.
- **Replaced too much:** a short entry in `redact_names` also replaces parts of longer words, and four short numbers in a row (`_1_2_3_4`) count as an IP address.
- A label that appears unused may still be used inside an automation, script or dashboard.
- The log contains only counts, version numbers and error types.

| Option | Meaning |
|---|---|
| `redact_names` | names to replace, for example a family name. Enter them **with** umlauts and accents; the other spellings are derived from that, not the other way round. **Empty: the app writes nothing** |
| `exclude_integrations` | integration domains whose devices and entities are left out; with `mqtt` also the Zigbee2MQTT groups |
| `z2m_base_topic` | Zigbee2MQTT base topic |
| `share_folder` | name of the network storage below `/share` |
| `keep_files` | number of export files to keep |

| Reads | How |
|---|---|
| Core version and time zone, states, floor, area, label, device and entity registry, integrations, configuration of automations and scripts, list of dashboards | WebSocket access of the app (`homeassistant_api`) |
| Zigbee2MQTT version, groups and devices | MQTT, subscribes only to `bridge/info`, `bridge/groups` and `bridge/devices`, publishes nothing |
| Versions of Supervisor and OS | `GET http://supervisor/info` |

The rights are those of the test app below: the token counts as administrator and the app can write all of `/share`. Only the code limits what it does. Read it before you install it.

**Exit:** if Home Assistant or the share fails, nothing is written. If only a part is missing (Zigbee2MQTT, Supervisor, aliases, dashboards, the time zone and with it all dates, the references of a configuration), the file is written, lists the missing part under `errors`, and the app still ends with an error. As long as that lasts, no old exports are removed.

**Starting it:** by hand, or from an automation with the action `hassio.app_start` and the app's slug. A dashboard button can trigger that automation.

Self-check with made-up data, without Home Assistant:
```bash
python3 -B ha-data-export-selfcheck.py
```

## Test app "HA Data Export Test" (stages 1 and 2)
Folder `ha_data_export_test/`. It runs once and exits: it reads Home Assistant (stage 1) and writes a small test file to a network share (stage 2, since 0.2.0). The app log contains only counts, version numbers, yes/no, file system types and error types, no names, IDs or contents.

| Reads | How |
|---|---|
| States, area, device and entity registry, scenes, automations, dashboards | WebSocket access of the app (`homeassistant_api`) |
| Zigbee2MQTT version and groups | MQTT, subscribes only to `<z2m_base_topic>/bridge/info` (only the version is used) and `.../bridge/groups`, publishes nothing |
| Versions of Home Assistant Core, Supervisor and OS | WebSocket `get_config`, `GET http://supervisor/info` |
| Versions of its Python packages (`aiohttp`, `paho-mqtt`) | inside the app container |

- No access to the configuration folder.
- **The app token counts as administrator in Home Assistant**, and the MQTT credentials are not limited to one topic. Only the code makes sure that the app just reads Home Assistant. Read it before you install it.

| Writes | Where |
|---|---|
| `ha-data-export-test.json` (app name, app version, time), via the temporary file `.ha-data-export-test.tmp` | folder `/share/<share_folder>`, only if it is a mounted CIFS or NFS share |

- **The app can read and write all of `/share`** (`map: share`), including other network storage of usage "Share". Home Assistant offers no way to map a single subfolder. Only the code limits the app to the one folder.
- If the folder is missing or not a network mount, the app writes nothing and never creates the folder.

## Network share for both apps
1. Create a share on your NAS that is used for nothing else, with one user that may read and write it (for Home Assistant) and one that may only read it (for the computer that analyses the data).
2. In Home Assistant, add it as network storage with usage "Share" and the name `ha_data_export`, or set the app option `share_folder` to your name.
3. Home Assistant keeps the password of the network storage, and it is part of Home Assistant backups. Use the dedicated user and encrypted backups.

## Tested versions of the ha-data-export apps
Only versions with a successful run are listed here.

| App version | Home Assistant Core | Supervisor | Home Assistant OS | Zigbee2MQTT | Python packages | Tested on |
|---|---|---|---|---|---|---|
| Test app 0.1.0 | 2026.11.3 | 2026.12.0 | 18.4 | 2.14.4 | aiohttp 3.14.5, paho-mqtt 2.2.0 | 2026-12-04 |
| Test app 0.1.1 | 2026.11.3 | 2026.12.0 | 18.4 | 2.14.4 | aiohttp 3.14.5, paho-mqtt 2.2.0 | 2026-12-04 |
| Test app 0.2.0 | 2026.11.3 | 2026.12.0 | 18.4 | 2.14.4 | aiohttp 3.14.5, paho-mqtt 2.2.0 | 2026-12-04 |
| Export app 0.1.0 | 2026.11.3 | 2026.12.0 | 18.4 | 2.14.4 | aiohttp 3.14.5, paho-mqtt 2.2.0 | 2026-12-04 |
| Export app 0.1.1 | 2026.11.3 | 2026.12.0 | 18.4 | 2.14.4 | aiohttp 3.14.5, paho-mqtt 2.2.0 | 2026-12-04 |
| Export app 0.2.0 | 2026.11.3 | 2026.12.0 | 18.4 | 2.14.4 | aiohttp 3.14.5, paho-mqtt 2.2.0 | 2026-12-05 |
| Export app 0.2.0 | 2026.12.0 | 2026.12.0 | 18.4 | 2.14.4 | aiohttp 3.14.5, paho-mqtt 2.2.0 | 2026-12-05 |

With export app 0.1.0: installed, one complete export written to a CIFS network storage and read from another computer. The Zigbee2MQTT group scenes came without lights, and Hue scenes had no source. With 0.1.1: updated, a complete export, Zigbee2MQTT group scenes and Hue scenes with their lights, and a second file beside the first. Also with 0.1.1: started by an automation with `hassio.app_start`, triggered from a dashboard; a complete export and a new file on the share. Not tested: a start by a time trigger, removing old exports, a share that becomes unreachable. With 0.2.0: updated from 0.1.1, a complete export by button with references of automations and scripts and the new fields on Core 2026.11.3, and again after the update to Core 2026.12.0. Directly after that update every `last_reported_date` was the day of the restart. Not seen in the data: a scene that belongs to a single Zigbee2MQTT device, a reference to a missing entity, a script call that cannot be resolved.

Test app tested: installation from the repository URL, image build, updates and runs with all checks passed. With 0.2.0 also: nothing written while the network storage was missing, and with a CIFS network storage the test file written, then replaced, and read with a read-only user from another computer. Not tested: a share that becomes unreachable, replacing the file while it is being read, NFS. The versions of the MQTT broker and of the file server are not read by the app.

## Installing, updating and removing the test app
- **Install:** in the Home Assistant app store, add `https://github.com/ffbe42/ha-data-export` as a repository, install "HA Data Export Test", start it once and read its log. Afterwards it shows as stopped; that is expected.
- **Update:** reload the app store, then update the app.
- **Remove:** uninstall the app and remove the repository (not tried yet).

## Self-check of the test app without Home Assistant
In the repository folder:
```bash
python3 -B ha-data-export-test-selfcheck.py
```
Checks the evaluation and the share checks with made-up data and a local folder. It does **not** check the WebSocket connection, the Supervisor queries, MQTT, a real network share or the image.

## Rules for the ha-data-export repository
- Everything in this repository is in English: documentation, code, comments, log output and commit messages.
- No tokens, passwords, keys, network addresses, real exports, logs or device names.
- Everything that depends on a particular installation belongs in the app options.
- Changes to code or configuration are reviewed before they are pushed.
- Raise `version` in `config.yaml` before every update in Home Assistant.
- After a successful run, add the versions from the app log to "Tested versions". This also applies to every further component an app depends on.
- After the first successful run, set `homeassistant` in `config.yaml` (minimum Core version) to the oldest tested Core version.

## License
No license has been granted. All rights reserved; please ask if you would like to use the code.

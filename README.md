# ha-data-export: data export from Home Assistant

A Home Assistant app that is meant to write a fixed, filtered export to a network share, so that the data can be analysed on another computer. So far there is only the test app.

## Test app "HA Data Export Test" (stage 1)
Folder `ha_data_export_test/`. It runs once, reads and exits. The app log contains only counts, version numbers, yes/no and error types, no names, IDs or contents.

| Reads | How |
|---|---|
| States, area, device and entity registry, scenes, automations, dashboards | WebSocket access of the app (`homeassistant_api`) |
| Zigbee2MQTT version and groups | MQTT, subscribes only to `<z2m_base_topic>/bridge/info` (only the version is used) and `.../bridge/groups`, publishes nothing |
| Versions of Home Assistant Core, Supervisor and OS | WebSocket `get_config`, `GET http://supervisor/info` |
| Versions of its Python packages (`aiohttp`, `paho-mqtt`) | inside the app container |

- No access to the configuration folder or network shares (no `map`).
- **The app token counts as administrator in Home Assistant**, and the MQTT credentials are not limited to one topic. Only the code makes sure that the app just reads. Read it before you install it.

## Tested versions of the ha-data-export apps
Only versions with a successful run are listed here.

| App version | Home Assistant Core | Supervisor | Home Assistant OS | Zigbee2MQTT | Python packages | Tested on |
|---|---|---|---|---|---|---|
| Test app 0.1.0 | 2026.11.3 | 2026.12.0 | 18.4 | 2.14.4 | aiohttp 3.14.5, paho-mqtt 2.2.0 | 2026-12-04 |
| Test app 0.1.1 | 2026.11.3 | 2026.12.0 | 18.4 | 2.14.4 | aiohttp 3.14.5, paho-mqtt 2.2.0 | 2026-12-04 |

Tested: installation from the repository URL, image build, update to 0.1.1 and runs with all checks passed. The MQTT broker version is not read by the app.

## Installing, updating and removing the test app
- **Install:** in the Home Assistant app store, add `https://github.com/ffbe42/ha-data-export` as a repository, install "HA Data Export Test", start it once and read its log. Afterwards it shows as stopped; that is expected.
- **Update:** reload the app store, then update the app.
- **Remove:** uninstall the app and remove the repository (not tried yet).

## Self-check of the test app without Home Assistant
In the repository folder:
```bash
python3 -B ha-data-export-test-selfcheck.py
```
Checks the evaluation with made-up data. It does **not** check the WebSocket connection, the Supervisor queries, MQTT or the image.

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

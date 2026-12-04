"""Checks the HA Data Export app with made-up data.

No Home Assistant, no network, no extra packages:
    python3 -B ha-data-export-selfcheck.py   (in the repository folder)
WebSocket connection, Supervisor queries, MQTT, a real network share and the
image are not checked.
"""

import asyncio
import datetime
import errno
import importlib.util
import json
import pathlib
import sys
import tempfile

source = pathlib.Path(__file__).parent / "ha_data_export" / "ha-data-export.py"
spec = importlib.util.spec_from_file_location("ha_data_export", source)
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)

SURNAME = "Müstermann"
HIDDEN = "HIDDEN-CONTENT"  # stands for everything that must never reach the file
IEEE = "0x00112233445566aa"
IEEE_2 = "0x00112233445566bb"
TOPIC = "zigbee2mqtt"
GROUP_IDENTIFIER = "zigbee2mqtt_1221051039810110150109113116116_1"
LAMP, PLUG, GROUP, PHONE = ("a" * 32), ("b" * 32), ("c" * 32), ("d" * 32)
NOW = datetime.datetime(2000, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc)


def entity(entity_id, **more):
    return {"entity_id": entity_id, "unique_id": HIDDEN, "options": {HIDDEN: HIDDEN},
            "labels": [], **more}


def state(entity_id, value="on", /, **attributes):
    return {"entity_id": entity_id, "state": value, "attributes": attributes,
            "last_changed": HIDDEN, "context": {"id": HIDDEN}}


ENTITIES = [
    entity("light.hall_mustermann", device_id=LAMP, platform="mqtt", labels=["old"],
           name=None, original_name="Lamp entity"),
    entity("sensor.hall_battery", device_id=LAMP, platform="mqtt"),
    entity("binary_sensor.plug_battery", device_id=PLUG, platform="zha"),
    entity("scene.group", platform="mqtt", unique_id=f"1_scene_2_{TOPIC}"),
    entity("scene.single", platform="mqtt", unique_id=f"{IEEE}_scene_3_{TOPIC}"),
    entity("scene.foreign", platform="mqtt", unique_id="something else"),
    entity("scene.own", platform="homeassistant"),
    entity("light.hue_room", device_id=GROUP, platform="hue"),
    entity("scene.hue", device_id=GROUP, platform="hue"),
    entity("scene.hue_without_group", platform="hue"),
    entity("automation.ok", platform="automation"),
    entity("automation.gone", platform="automation"),
    entity("automation.off_by_user", platform="automation", disabled_by="user"),
    entity("person.someone", platform="person"),
    entity("sensor.phone", device_id=PHONE, platform="secretive"),
]
STATES = [
    state("light.hall_mustermann", "on", friendly_name="Hall Muestermann"),
    state("sensor.hall_battery", "55.4", device_class="battery", unit_of_measurement="%"),
    state("binary_sensor.plug_battery", "unavailable", device_class="battery"),
    state("scene.group", HIDDEN),
    state("scene.single", HIDDEN),
    state("scene.foreign", HIDDEN),
    state("scene.own", HIDDEN, entity_id=["light.hall_mustermann", "person.someone"]),
    state("light.hue_room", "on", is_hue_group=True, entity_id=["light.hall_mustermann", "light.missing"],
          lights=[HIDDEN], hue_scenes=[HIDDEN]),
    state("scene.hue", HIDDEN, group_name=HIDDEN),
    state("scene.hue_without_group", HIDDEN),
    state("automation.ok", "on", last_triggered=HIDDEN),
    state("automation.gone", "unavailable", restored=True),
    state("person.someone", HIDDEN),
    state("zone.home", HIDDEN),
    state("camera.door", "idle", access_token=HIDDEN, entity_picture=HIDDEN),
    state("sensor.temperature", HIDDEN, device_class="temperature"),
]
DEVICES = [
    {"id": LAMP, "name": "x", "name_by_user": f"Lamp {SURNAME.upper()}", "config_entry_id": "m",
     "identifiers": [["mqtt", f"zigbee2mqtt_{IEEE}"]], "connections": [["mac", HIDDEN]],
     "serial_number": HIDDEN, "configuration_url": HIDDEN, "sw_version": HIDDEN, "area_id": "hall"},
    {"id": PLUG, "name": IEEE_2, "config_entries": ["m"],
     "identifiers": [["mqtt", f"zigbee2mqtt_{IEEE_2}"]]},
    {"id": GROUP, "name": "Group", "config_entry_id": "m",
     "identifiers": [["mqtt", GROUP_IDENTIFIER]]},
    {"id": PHONE, "name": "Phone", "config_entry_id": "s", "identifiers": [[HIDDEN, HIDDEN]]},
]
ANSWERS = {
    "get_config": {"version": "2000.1.2", "location_name": HIDDEN, "latitude": HIDDEN},
    "get_states": STATES,
    "config/floor_registry/list": [{"floor_id": "ground", "name": "Ground", "aliases": [], "icon": HIDDEN}],
    "config/area_registry/list": [{"area_id": "hall", "name": "Hall", "aliases": ["b", "a"],
                                   "floor_id": "ground", "labels": ["old"], "picture": HIDDEN}],
    "config/label_registry/list": [{"label_id": "old", "name": "Old", "color": HIDDEN,
                                    "description": f"Mail to someone@example.org, {SURNAME}"}],
    "config/device_registry/list": DEVICES,
    "config/entity_registry/list": ENTITIES,
    "config_entries/get": [
        {"entry_id": "m", "domain": "mqtt", "title": "Broker 192.0.2.7", "reason": HIDDEN},
        {"entry_id": "s", "domain": "secretive", "title": HIDDEN}],
    "lovelace/dashboards/list": [{"url_path": "lovelace", "title": HIDDEN}, {"url_path": "x"}],
}
GROUPS = [{"id": 1, "friendly_name": f"Group {SURNAME}", "description": "see http://example.org/x",
           "scenes": [{"id": 2, "name": HIDDEN}],
           "members": [{"ieee_address": IEEE, "endpoint": 1}, {"ieee_address": IEEE_2, "endpoint": 1}]}]
Z2M_DEVICES = [
    {"ieee_address": IEEE, "network_address": HIDDEN, "friendly_name": HIDDEN,
     "description": "Lamp", "endpoints": {"1": {"scenes": [{"id": 3}], "bindings": [HIDDEN]}}},
    {"ieee_address": IEEE_2, "endpoints": {"1": {"scenes": []}}},
]


def expect(condition, what):
    if not condition:
        print(f"ERROR: {what}")
        sys.exit(1)


async def fake_call(command_type, **params):
    if command_type == "config/entity_registry/get_entries":
        return {i: {"aliases": ["Second name", None], "capabilities": HIDDEN} for i in params["entity_ids"]}
    if command_type == "automation/config":
        if params["entity_id"] == "automation.gone":
            raise app.HaError("not_found")
        return {"config": {"alias": HIDDEN, "description": "Description", "action": [HIDDEN]}}
    return ANSWERS[command_type]


async def fake_read_ha(raw):
    await app.collect_websocket(fake_call, raw)


def fake_supervisor():
    return {"supervisor": "1.2.3", "hassos": "4.5", "hostname": HIDDEN}


def fake_z2m(name):
    return json.dumps({"info": {"version": "9.8.7", "config": HIDDEN},
                       "groups": GROUPS, "devices": Z2M_DEVICES}[name])


def mount_line(path, kind):
    return f"36 35 0:44 / {path} rw,relatime shared:1 - {kind} //server/share rw\n"


def check_redactor():
    redactor = app.Redactor([SURNAME, "Meyer-Lüd"])
    for text in (SURNAME, SURNAME.lower(), SURNAME.upper(), "muestermann", "mustermann",
                 "Meyer Lüd", "meyer_lued", "meyerlud", "Müstermann"):
        expect(redactor.text(f"x {text} y") == "x [name] y", f"name kept: {text}")
    for text, shown in (("http://host/a?b=1", "[url-1]"), ("x_http://host/c", "x_[url-1]"),
                        ("a.b@example.org", "[email-1]"),
                        ("AA:BB:CC:DD:EE:FF", "[mac-1]"), ("aa_bb_cc_dd_ee_ff", "[mac-1]"),
                        ("shelly-a4cf12f45678", "shelly-[mac-1]"), (IEEE, "[mac-1]"),
                        ("192.0.2.1", "[ip-1]"), ("ip_192_0_2_1", "ip_[ip-1]"),
                        ("addr:fe80::1ff:fe23:4567:890a", "addr:[ip-1]")):
        fresh = app.Redactor([SURNAME])
        expect(fresh.text(text) == shown, f"{text} -> {fresh.text(text)}")
    numbered = app.Redactor([SURNAME])
    expect([numbered.text(f"light.{a}") for a in (IEEE, IEEE_2, IEEE)] ==
           ["light.[mac-1]", "light.[mac-2]", "light.[mac-1]"], "numbered addresses")
    for text in (LAMP, "12:30:00", "2000-01-02", "Version 1.2.3", "Plug 123456789012"):
        expect(redactor.text(text) == text, f"changed: {text} -> {redactor.text(text)}")


def check_options(folder):
    path = folder / "options.json"
    good = {"redact_names": [SURNAME], "z2m_base_topic": "/zigbee2mqtt/",
            "share_folder": "ha_data_export", "keep_files": 2}
    path.write_text(json.dumps(good), encoding="utf-8")
    expect(app.read_options(path)["z2m_base_topic"] == TOPIC, "base topic")
    for change in ({"redact_names": []}, {"redact_names": [" "]}, {"redact_names": ["x"]},
                   {"z2m_base_topic": "#"}, {"share_folder": ".."}, {"share_folder": "a/b"},
                   {"keep_files": 0}):
        path.write_text(json.dumps({**good, **change}), encoding="utf-8")
        try:
            app.read_options(path)
        except app.OptionsError:
            continue
        expect(False, f"options accepted: {change}")


async def check_run(root):
    options = {"redact_names": [SURNAME], "z2m_base_topic": TOPIC, "share_folder": "export",
               "keep_files": 2, "exclude_integrations": {"secretive"}}
    folder = root / "export"
    lines = []

    async def run(table, minutes=0, read_ha=fake_read_ha, z2m=fake_z2m):
        lines.clear()
        code = await app.run(options, read_ha, fake_supervisor, z2m,
                             NOW + datetime.timedelta(minutes=minutes), lines.append,
                             str(root), lambda: table)
        text = "\n".join(lines)
        for secret in (HIDDEN, SURNAME, "hall", "Lamp entity"):
            expect(secret not in text, f"{secret} in the log: {text}")
        return code, text

    code, text = await run("")
    expect(code == 1 and "folder missing" in text and not folder.exists(), text)
    folder.mkdir()
    code, text = await run(mount_line(folder, "ext4"))
    expect(code == 1 and "(ext4)" in text and not list(folder.iterdir()), text)

    table = mount_line(folder, "cifs")
    code, text = await run(table)
    expect(code == 0 and "Export complete" in text, text)
    first = folder / "ha-export-20000102-030405Z.json"
    expect([p.name for p in folder.iterdir()] == [first.name], "unexpected files")
    content = first.read_text(encoding="utf-8")
    for secret in (HIDDEN, "ustermann", "uestermann", "üstermann", "someone@", "192.0.2.7",
                   "example.org", "00112233445566", "person.someone", "zone.home", "secretive", "Phone"):
        expect(secret.lower() not in content.lower(), f"{secret} in the export")
    data = json.loads(content)
    check_content(data)

    (folder / "keep-me.json").write_text("{}", encoding="utf-8")
    for minutes in (1, 2):
        code, text = await run(table, minutes)
        expect(code == 0, text)
    expect(sorted(p.name for p in folder.iterdir()) ==
           ["ha-export-20000102-030505Z.json", "ha-export-20000102-030605Z.json", "keep-me.json"],
           "wrong files removed")
    code, text = await run(table, 2)
    expect(code == 1 and "exists already" in text, text)

    def broken_z2m(name):
        raise app.MqttError("subscribed, no message")

    code, text = await run(table, 3, z2m=broken_z2m)
    expect(code == 1 and "Incomplete: Zigbee2MQTT groups" in text, text)
    expect(len(list(folder.glob("ha-export-*.json"))) == 3, "incomplete export removed an older one")
    data = json.loads((folder / "ha-export-20000102-030705Z.json").read_text(encoding="utf-8"))
    expect(len(data["errors"]) == 3 and data["zigbee2mqtt_groups"] == [], str(data["errors"]))

    before = sorted(p.name for p in folder.iterdir())
    original = app.pathlib.Path.read_text
    app.pathlib.Path.read_text = lambda path, **_: "broken" if path.name == app.TEMP_FILE else original(path, **_)
    try:
        code, text = await run(table, 5)
    finally:
        app.pathlib.Path.read_text = original
    expect(code == 1 and "read back differs" in text, text)
    expect(sorted(p.name for p in folder.iterdir()) == before, "broken file left")

    options["exclude_integrations"] = {"mqtt"}
    document = app.new_raw(NOW)
    await fake_read_ha(document)
    app.collect_other(document, fake_supervisor, fake_z2m)
    expect(app.build_export(document, options)["zigbee2mqtt_groups"] == [], "groups despite excluded mqtt")
    options["exclude_integrations"] = {"secretive"}

    async def failing_read(raw):
        raise OSError(errno.ECONNRESET, HIDDEN)

    before = sorted(p.name for p in folder.iterdir())
    code, text = await run(table, 4, read_ha=failing_read)
    expect(code == 1 and "nothing written: Home Assistant" in text, text)
    expect(sorted(p.name for p in folder.iterdir()) == before, "wrote after a failure")


def check_content(data):
    def by(section, key="entity_id"):
        return {item[key]: item for item in data[section]}

    expect(data["versions"] == {"app": app.APP_VERSION, "core": "2000.1.2", "supervisor": "1.2.3",
                                "os": "4.5", "zigbee2mqtt": "9.8.7"}, str(data["versions"]))
    counts = data["counts"]
    expect(counts["dashboards"] == 2 and counts["devices"] == 3, str(counts))
    expect(counts["excluded"] == {"entities_by_domain": 2, "devices_by_integration": 1,
                                  "entities_by_integration": 1, "scene_members": 2}, str(counts))
    entities = by("entities")
    lamp = entities["light.hall_[name]"]
    expect(lamp["name"] == "Hall [name]" and lamp["aliases"] == ["Second name"], str(lamp))
    expect(entities["sensor.hall_battery"]["battery"] == {"percent": 55}, "battery percent")
    expect("battery" not in entities["binary_sensor.plug_battery"], "battery of an unavailable entity")
    expect("camera.door" in entities, "camera")
    expect("battery" not in entities["sensor.temperature"], "temperature value")
    devices = by("devices", "device_id")
    expect(devices[LAMP]["reachable"] == "yes" and devices[PLUG]["reachable"] == "no", "reachable")
    expect(devices[LAMP]["zigbee2mqtt"] == "device" and devices[GROUP]["zigbee2mqtt"] == "group", "z2m")
    expect(devices[LAMP]["integration_title"] == "Broker [ip-1]", "title")
    expect(devices[LAMP]["description"] == "Lamp" and devices[PLUG]["name"] == "[mac-1]", "device text")
    group = data["zigbee2mqtt_groups"][0]
    expect([m["device_id"] for m in group["members"]] == [LAMP, PLUG], "group members")
    expect(sorted(group) == ["description", "group_id", "members", "name"], str(group))
    expect(group["description"] == "see [url-1]", str(group))
    scenes = by("scenes")
    expect(scenes["scene.group"]["source"] == "zigbee2mqtt_group", "group scene")
    expect(scenes["scene.group"]["entity_ids"] == ["light.hall_[name]"], "group scene lights")
    expect(sorted(scenes["scene.group"]) ==
           ["area_id", "entity_id", "entity_ids", "name", "platform", "source"], "scene fields")
    expect(scenes["scene.single"]["source"] == "zigbee2mqtt_device", "device scene")
    expect(scenes["scene.single"]["entity_ids"] == ["light.hall_[name]"], "device scene lights")
    expect(scenes["scene.hue"]["source"] == "hue_group"
           and scenes["scene.hue"]["entity_ids"] == ["light.hall_[name]"], str(scenes["scene.hue"]))
    expect(scenes["scene.hue_without_group"]["source"] == "unknown", "hue scene without group")
    expect(scenes["scene.foreign"]["source"] == "unknown", "foreign scene")
    expect(scenes["scene.own"]["entity_ids"] == ["light.hall_[name]"], "own scene")
    automations = by("automations")
    expect(automations["automation.ok"]["description"] == "Description", "description")
    gone = automations["automation.gone"]
    expect(gone["config_error"] == "not_found" and gone["not_provided"], str(gone))
    expect(automations["automation.off_by_user"]["config_readable"] is None, "disabled automation")
    label = data["labels"][0]
    expect(label["area_ids"] == ["hall"] and label["entity_ids"] == ["light.hall_[name]"], str(label))
    expect(label["description"] == "Mail to [email-1], [name]", label["description"])
    expect(data["areas"][0]["aliases"] == ["a", "b"] and data["floors"][0]["area_ids"] == ["hall"], "areas")


async def main():
    check_redactor()
    expect(app.z2m_encoded_topic(TOPIC) == "1221051039810110150109113116116", "group identifier")
    expect(app.count_dashboards([]) == 1, "default dashboard")
    expect(app.describe_error(app.HaError(f"text {HIDDEN}")) == "HA error unknown", "error text")
    # If there is a folder tmp next to the repository, the test files stay there.
    local_tmp = pathlib.Path(__file__).resolve().parents[1] / "tmp"
    with tempfile.TemporaryDirectory(dir=local_tmp if local_tmp.is_dir() else None) as folder:
        check_options(pathlib.Path(folder))
        await check_run(pathlib.Path(folder))
    config = source.with_name("config.yaml").read_text(encoding="utf-8")
    expect(f'version: "{app.APP_VERSION}"' in config, "APP_VERSION differs from config.yaml")
    print("OK: self-check passed")


asyncio.run(main())

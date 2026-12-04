"""Checks the evaluation of the HA Data Export test app with made-up data.

No Home Assistant, no network, no extra packages:
    python3 -B ha-data-export-test-selfcheck.py   (in the repository folder)
WebSocket connection, Supervisor queries, MQTT and the image are not checked.
"""

import asyncio
import datetime
import errno
import importlib.util
import json
import pathlib
import sys
import tempfile

source = pathlib.Path(__file__).parent / "ha_data_export_test" / "ha-data-export-test.py"
spec = importlib.util.spec_from_file_location("ha_data_export_test", source)
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)

SECRET = "SECRET-NAME"

STATES = [
    {"entity_id": f"light.{SECRET}", "state": "unavailable", "attributes": {}},
    {"entity_id": f"scene.{SECRET}", "state": "x", "attributes": {"entity_id": ["light.a"]}},
    {"entity_id": "scene.empty", "state": "x", "attributes": {}},
    {"entity_id": f"automation.{SECRET}", "state": "on"},
    {"entity_id": "automation.yaml_without_id", "state": "on"},
]
DEVICES = [
    {"name": SECRET, "identifiers": [["zha", "00:11"]], "area_id": SECRET},
    {"identifiers": [["mqtt", "zigbee2mqtt_0x0011"]]},
    {"identifiers": [["mqtt", "zigbee2mqtt_bridge_0x0022"]]},
    {"identifiers": [["mqtt", "other"]]},
    {},
]


async def fake_call(command_type, **params):
    if command_type == "get_config":
        return {"version": "2000.1.2", "location_name": SECRET}
    if command_type == "get_states":
        return STATES
    if command_type == "config/area_registry/list":
        return [{"name": SECRET}]
    if command_type == "config/device_registry/list":
        return DEVICES
    if command_type == "config/entity_registry/list":
        return [{"disabled_by": "user"}, {"disabled_by": None}]
    if command_type == "automation/config":
        if params["entity_id"] == "automation.yaml_without_id":
            raise app.HaError("not_found")
        return {"config": {"alias": SECRET}}
    if command_type == "lovelace/dashboards/list":
        return [{"url_path": SECRET}, {"url_path": "lovelace"}]
    if command_type == "lovelace/config":
        if params["url_path"] is None:
            raise app.HaError("config_not_found")
        return {"views": [SECRET]}
    raise AssertionError(command_type)


async def broken_call(command_type, **params):
    raise app.HaError(f"message with {SECRET}")


def expect(condition, what):
    if not condition:
        print(f"ERROR: {what}")
        sys.exit(1)


def mount_line(path, kind):
    return f"36 35 0:44 / {path} rw,relatime shared:1 - {kind} //{SECRET} rw\n"


async def check_share(root):
    folder = root / "export"
    lines = []

    async def run(table):
        lines.clear()
        report = app.Report(lines.append)
        await app.run_share_checks(lambda: "export", report, str(root), lambda: table)
        expect(SECRET not in "\n".join(lines), "name in the share log")
        return report, "\n".join(lines)

    report, text = await run("")
    expect(len(report.failed) == 2 and "folder missing" in text, text)
    expect(not folder.exists(), "missing folder was created")

    folder.mkdir()

    def unreachable(*_):
        raise OSError(errno.EHOSTDOWN, SECRET)

    original, app.os.stat = app.os.stat, unreachable
    try:
        report, text = await run("")
    finally:
        app.os.stat = original
    expect("OSError (EHOSTDOWN)" in text and "folder missing" not in text, text)

    for table, part in (("", "not a mount"),
                        (mount_line(folder, "autofs"), "(autofs)"),
                        (mount_line(folder, "ext4"), "(ext4)"),
                        (mount_line(root, "cifs"), "not a mount"),
                        (mount_line(folder, "cifs") + mount_line(folder, "ext4"), "(ext4)")):
        report, text = await run(table)
        expect(len(report.failed) == 2 and part in text, text)
        expect(not list(folder.iterdir()), "wrote without a network share")

    table = mount_line(folder, "autofs") + mount_line(folder, "cifs")
    for part in ("new file", "replaced the earlier file"):
        report, text = await run(table)
        expect(not report.failed and part in text, text)
    expect([p.name for p in folder.iterdir()] == [app.TEST_FILE], "unexpected files")
    written = json.loads((folder / app.TEST_FILE).read_text(encoding="utf-8"))
    expect(sorted(written) == ["app", "app_version", "written_at"], "test file fields")

    def refuse(*_):
        raise PermissionError(errno.EACCES, SECRET)

    original, app.os.replace = app.os.replace, refuse
    try:
        report, text = await run(table)
    finally:
        app.os.replace = original
    expect("PermissionError (EACCES)" in text, text)
    expect([p.name for p in folder.iterdir()] == [app.TEST_FILE], "temporary file left")

    options = root / "options.json"
    options.write_text(json.dumps({"share_folder": "ha_data_export"}), encoding="utf-8")
    expect(app.read_share_folder(options) == "ha_data_export", "share_folder")
    for bad in ("", "..", "a/b", "/share", "a b"):
        options.write_text(json.dumps({"share_folder": bad}), encoding="utf-8")
        try:
            app.read_share_folder(options)
        except ValueError:
            continue
        expect(False, f"share_folder accepted: {bad!r}")


async def main():
    lines = []
    report = app.Report(lines.append)
    await app.run_websocket_checks(fake_call, report)
    text = "\n".join(lines)
    expect(not report.failed, f"failed unexpectedly: {report.failed}\n{text}")
    for part in (
        "Home Assistant Core version: 2000.1.2",
        "States: 5, unavailable 1",
        "Area registry: 1",
        "total 5, ZHA 1, Zigbee2MQTT 1, Zigbee2MQTT bridge/groups 1, with area 1",
        "Entity registry: 2, disabled 1",
        "Scenes: 2, with members 1",
        "Automations: 2, configuration readable 1, errors: not_found 1",
        "Dashboards: 3 including default, readable 2, without stored configuration 1",
    ):
        expect(part in text, f"missing: {part}\n{text}")
    expect(SECRET not in text, "name in the log")

    lines.clear()
    report = app.Report(lines.append)
    await app.run_websocket_checks(broken_call, report)
    expect(len(report.failed) == 8, f"expected 8 failures: {report.failed}")
    expect(SECRET not in "\n".join(lines), "error text in the log")

    groups = json.dumps([{"friendly_name": SECRET, "members": [{}, {}]}, {"members": []}])
    summary = app.summarize_groups(groups)
    expect(summary == "2, memberships 2, empty groups 1", summary)
    info = json.dumps({"version": "9.8.7", "config": {"name": SECRET}})
    expect(app.summarize_z2m_version(info) == "9.8.7", "Zigbee2MQTT version")
    expect(app.summarize_supervisor({"supervisor": "1.2.3", "hassos": SECRET})
           == "Supervisor 1.2.3, OS unknown", "supervisor version")
    for bad in (None, SECRET, "1 " + SECRET):
        try:
            app.required_version(bad)
        except ValueError:
            continue
        expect(False, f"version accepted: {bad!r}")

    async def raise_key_error(command_type, **params):
        raise KeyError(SECRET)

    lines.clear()
    await app.run_websocket_checks(raise_key_error, app.Report(lines.append))
    expect(SECRET not in "\n".join(lines), "exception text in the log")
    expect(app.describe_error(app.MqttError("subscription refused")) == "MQTT: subscription refused", "MQTT text")

    # If there is a folder tmp next to the repository, the test files stay there.
    local_tmp = pathlib.Path(__file__).resolve().parents[1] / "tmp"
    with tempfile.TemporaryDirectory(dir=local_tmp if local_tmp.is_dir() else None) as folder:
        options = pathlib.Path(folder) / "options.json"
        options.write_text(json.dumps({"z2m_base_topic": "/zigbee2mqtt/"}), encoding="utf-8")
        expect(app.read_base_topic(options) == "zigbee2mqtt", "base_topic")
        for bad in ("", "a/#", "+"):
            options.write_text(json.dumps({"z2m_base_topic": bad}), encoding="utf-8")
            try:
                app.read_base_topic(options)
            except ValueError:
                continue
            expect(False, f"base_topic accepted: {bad!r}")
        await check_share(pathlib.Path(folder))
    config = source.with_name("config.yaml").read_text(encoding="utf-8")
    expect(f'version: "{app.APP_VERSION}"' in config, "APP_VERSION differs from config.yaml")
    print("OK: self-check passed")


asyncio.run(main())

"""HA Data Export Test (stages 1 and 2): checks what the app can read in Home
Assistant and whether it can write to the network share.

Home Assistant is only read. The one thing written is a small test file on the
network share. The log gets nothing but counts, version numbers, yes/no, file
system types and error types, never names, IDs, contents or credentials.
"""

import asyncio
import datetime
import errno
import importlib.metadata
import json
import os
import pathlib
import re
import stat
import sys
import threading
import urllib.request

# Keep equal to "version" in config.yaml (checked by the self-check).
APP_VERSION = "0.2.0"
WS_URL = "ws://supervisor/core/websocket"
MQTT_SERVICE_URL = "http://supervisor/services/mqtt"
SUPERVISOR_INFO_URL = "http://supervisor/info"
OPTIONS_FILE = "/data/options.json"
SHARE_ROOT = "/share"
MOUNT_TABLE = "/proc/self/mountinfo"
NETWORK_FILE_SYSTEMS = ("cifs", "smb3", "nfs", "nfs4")
TEST_FILE = "ha-data-export-test.json"
TEMP_FILE = ".ha-data-export-test.tmp"
MAX_MESSAGE_BYTES = 64 * 1024 * 1024
REQUEST_TIMEOUT = 30
MQTT_TIMEOUT = 15


class HaError(Exception):
    """Error answer from HA. Carries only the error code, not the message text."""

    def __init__(self, code):
        # Let only plain codes through, so that no free text reaches the log.
        code = str(code)
        self.code = code if re.fullmatch(r"[a-z0-9_]{1,40}", code) else "unknown"
        super().__init__(self.code)


class MqttError(Exception):
    """MQTT failure. The text is always one of the fixed texts in read_retained."""


def describe_error(error):
    if isinstance(error, HaError):
        return f"HA error {error.code}"
    if isinstance(error, MqttError):
        return f"MQTT: {error}"
    if isinstance(error, ShareError):
        return f"share: {error}"
    if isinstance(error, OSError) and error.errno in errno.errorcode:
        return f"{type(error).__name__} ({errno.errorcode[error.errno]})"
    return type(error).__name__


class ShareError(Exception):
    """Network share failure. The text is always one of the fixed texts below."""


class Report:
    def __init__(self, out=print):
        self.out = out
        self.failed = []

    def ok(self, label, detail):
        self.out(f"yes  {label}: {detail}")

    def fail(self, label, detail):
        self.failed.append(label)
        self.out(f"NO   {label}: {detail}")

    async def check(self, label, action):
        try:
            self.ok(label, await action())
        except Exception as error:  # every check may fail on its own
            self.fail(label, describe_error(error))


def clean_version(value):
    """Returns the value only if it looks like a version number."""
    text = str(value)
    return text if re.fullmatch(r"[0-9][0-9A-Za-z.+_-]{0,39}", text) else "unknown"


def required_version(value):
    version = clean_version(value)
    if version == "unknown":
        raise ValueError()
    return version


def summarize_supervisor(info):
    supervisor = required_version(info.get("supervisor"))
    return f"Supervisor {supervisor}, OS {clean_version(info.get('hassos'))}"


def summarize_z2m_version(payload):
    # bridge/info also holds configuration and network data: take the version only.
    return required_version(json.loads(payload).get("version"))


def package_versions(names=("aiohttp", "paho-mqtt")):
    return ", ".join(f"{name} {clean_version(importlib.metadata.version(name))}" for name in names)


def domain_of(entity_id):
    return str(entity_id).split(".", 1)[0]


def classify_devices(devices):
    counts = {"total": len(devices), "ZHA": 0, "Zigbee2MQTT": 0,
              "Zigbee2MQTT bridge/groups": 0, "with area": 0}
    for device in devices:
        pairs = [p for p in device.get("identifiers") or [] if len(p) == 2]
        if any(domain == "zha" for domain, _ in pairs):
            counts["ZHA"] += 1
        z2m = [str(value) for domain, value in pairs
               if domain == "mqtt" and str(value).startswith("zigbee2mqtt_")]
        if z2m:
            if any(value.startswith("zigbee2mqtt_0x") for value in z2m):
                counts["Zigbee2MQTT"] += 1
            else:
                counts["Zigbee2MQTT bridge/groups"] += 1
        if device.get("area_id"):
            counts["with area"] += 1
    return counts


def format_counts(counts):
    return ", ".join(f"{key} {value}" for key, value in counts.items())


async def run_websocket_checks(call, report):
    """call(command_type, **params) returns the result field or raises HaError."""
    states = []

    async def check_core_version():
        return required_version((await call("get_config")).get("version"))

    await report.check("Home Assistant Core version", check_core_version)

    async def check_states():
        states.extend(await call("get_states"))
        unavailable = sum(1 for s in states if s.get("state") == "unavailable")
        return f"{len(states)}, unavailable {unavailable}"

    await report.check("States", check_states)

    async def check_areas():
        return str(len(await call("config/area_registry/list")))

    await report.check("Area registry", check_areas)

    async def check_devices():
        return format_counts(classify_devices(await call("config/device_registry/list")))

    await report.check("Device registry", check_devices)

    async def check_entities():
        entities = await call("config/entity_registry/list")
        disabled = sum(1 for e in entities if e.get("disabled_by"))
        return f"{len(entities)}, disabled {disabled}"

    await report.check("Entity registry", check_entities)

    async def check_scenes():
        scenes = [s for s in states if domain_of(s.get("entity_id")) == "scene"]
        with_members = sum(1 for s in scenes if (s.get("attributes") or {}).get("entity_id"))
        if not states:
            raise RuntimeError("no states")
        return f"{len(scenes)}, with members {with_members}"

    await report.check("Scenes", check_scenes)

    async def check_automations():
        ids = [s["entity_id"] for s in states if domain_of(s.get("entity_id")) == "automation"]
        if not states:
            raise RuntimeError("no states")
        readable, errors = 0, {}
        for entity_id in ids:
            try:
                await call("automation/config", entity_id=entity_id)
                readable += 1
            except HaError as error:
                errors[error.code] = errors.get(error.code, 0) + 1
        if ids and not readable:
            raise HaError(next(iter(errors)))
        detail = f"{len(ids)}, configuration readable {readable}"
        return detail + (f", errors: {format_counts(errors)}" if errors else "")

    await report.check("Automations", check_automations)

    async def check_dashboards():
        listed = await call("lovelace/dashboards/list")
        # A listed entry "lovelace" is queried in addition to the default;
        # whether both are the same dashboard is not documented.
        paths = [None] + [d["url_path"] for d in listed]
        readable, generated, errors = 0, 0, {}
        for path in paths:
            try:
                await call("lovelace/config", url_path=path)
                readable += 1
            except HaError as error:
                if error.code == "config_not_found":
                    generated += 1
                else:
                    errors[error.code] = errors.get(error.code, 0) + 1
        if errors and not readable:
            raise HaError(next(iter(errors)))
        detail = (f"{len(paths)} including default, readable {readable}, "
                  f"without stored configuration {generated}")
        return detail + (f", errors: {format_counts(errors)}" if errors else "")

    await report.check("Dashboards", check_dashboards)


async def websocket_checks(token, report):
    import aiohttp

    async with aiohttp.ClientSession() as session:
        async with session.ws_connect(WS_URL, max_msg_size=MAX_MESSAGE_BYTES) as socket:

            async def receive():
                return await socket.receive_json(timeout=REQUEST_TIMEOUT)

            if (await receive()).get("type") != "auth_required":
                raise RuntimeError("unexpected greeting")
            await socket.send_json({"type": "auth", "access_token": token})
            if (await receive()).get("type") != "auth_ok":
                raise HaError("auth_invalid")

            last_id = 0

            async def call(command_type, **params):
                nonlocal last_id
                last_id += 1
                await socket.send_json({"id": last_id, "type": command_type, **params})
                while True:
                    answer = await receive()
                    if answer.get("id") == last_id and answer.get("type") == "result":
                        break
                if not answer.get("success"):
                    raise HaError((answer.get("error") or {}).get("code"))
                return answer.get("result")

            await run_websocket_checks(call, report)


def supervisor_data(token, url):
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
        return json.load(response)["data"]


def read_retained(service, topic):
    """Subscribes to exactly one topic and returns the first message. Publishes nothing."""
    import paho.mqtt.client as mqtt

    done = threading.Event()
    payload = []
    problem = ["not connected"]

    def on_connect(client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            problem[0] = "login refused"
            done.set()
        else:
            problem[0] = "connected, subscription not confirmed"
            client.subscribe(topic)

    def on_subscribe(client, userdata, mid, reason_codes, properties):
        if any(code.is_failure for code in reason_codes):
            problem[0] = "subscription refused"
            done.set()
        else:
            problem[0] = "subscribed, no message"

    def on_message(client, userdata, message):
        payload.append(message.payload)
        done.set()

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_message = on_message
    if service.get("username"):
        client.username_pw_set(service["username"], service.get("password"))
    if service.get("ssl"):
        client.tls_set()
    client.connect(service["host"], int(service["port"]))
    client.loop_start()
    try:
        done.wait(MQTT_TIMEOUT)
    finally:
        client.disconnect()
        client.loop_stop()
    if not payload:
        raise MqttError(problem[0])
    return payload[0]


def summarize_groups(payload):
    groups = json.loads(payload)
    members = sum(len(g.get("members") or []) for g in groups)
    empty = sum(1 for g in groups if not g.get("members"))
    return f"{len(groups)}, memberships {members}, empty groups {empty}"


def read_base_topic(path=OPTIONS_FILE):
    with open(path, encoding="utf-8") as file:
        topic = json.load(file)["z2m_base_topic"].strip("/")
    if not topic or "#" in topic or "+" in topic:
        raise ValueError()
    return topic


def read_share_folder(path=OPTIONS_FILE):
    with open(path, encoding="utf-8") as file:
        name = json.load(file)["share_folder"]
    # One plain folder name below /share, as Home Assistant allows for network storage.
    if not re.fullmatch(r"[A-Za-z0-9_]{1,64}", name):
        raise ValueError()
    return name


def file_system_type(mount_table, path):
    """File system type of the last mount on exactly this path, or None."""
    found = None
    for line in mount_table.splitlines():
        before, separator, after = line.partition(" - ")
        fields = before.split()
        if separator and len(fields) > 4 and fields[4] == str(path) and after.split():
            found = after.split()[0]
    return found


def read_mount_table():
    with open(MOUNT_TABLE, encoding="utf-8", errors="replace") as file:
        return file.read()


def require_network_share(folder, mount_table=read_mount_table):
    """Raises unless the folder is a mounted network share. Never creates it."""
    try:  # other errors, e.g. of an unreachable share, keep their error code
        mode = os.stat(folder).st_mode
    except FileNotFoundError:
        mode = 0
    if not stat.S_ISDIR(mode):
        raise ShareError("folder missing, no network storage with this name")
    with os.scandir(folder) as entries:  # opening it triggers an automount
        next(entries, None)
    kind = file_system_type(mount_table(), folder)
    if kind is None:
        raise ShareError("not a mount, nothing written")
    if kind not in NETWORK_FILE_SYSTEMS:
        shown = kind if re.fullmatch(r"[a-z0-9._-]{1,20}", kind) else "unknown"
        raise ShareError(f"not a network file system ({shown}), nothing written")
    return kind


def write_test_file(folder, now):
    """Writes a temporary file, renames it onto the test file and reads it back."""
    folder = pathlib.Path(folder)
    target, temporary = folder / TEST_FILE, folder / TEMP_FILE
    content = json.dumps({"app": "ha-data-export-test", "app_version": APP_VERSION,
                          "written_at": now.isoformat(timespec="seconds")}) + "\n"
    replaced = target.exists()
    try:
        with open(temporary, "w", encoding="utf-8") as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, target)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass  # do not hide the first error
    if target.read_text(encoding="utf-8") != content:
        raise ShareError("file read back differs")
    return "written and read back, " + ("replaced the earlier file" if replaced else "new file")


async def run_share_checks(folder_name, report, root=SHARE_ROOT, mount_table=read_mount_table):
    """folder_name() returns the folder below root. Writes only if it is a network share."""
    usable = []

    async def check_mount():
        folder = os.path.join(root, folder_name())
        kind = require_network_share(folder, mount_table)
        usable.append(folder)
        return kind

    await report.check("Network share mounted", check_mount)
    if not usable:
        report.fail("Network share test file", "share: skipped, nothing written")
        return

    async def check_write():
        return write_test_file(usable[0], datetime.datetime.now(datetime.timezone.utc))

    await report.check("Network share test file", check_write)


async def main():
    print(f"HA Data Export Test {APP_VERSION}, stages 1 and 2 "
          "(reads Home Assistant, writes one test file to the network share)")
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        print("NO   Start: SUPERVISOR_TOKEN missing (is the app running in Home Assistant?)")
        return 1
    report = Report()

    try:
        await websocket_checks(token, report)
    except Exception as error:
        report.fail("WebSocket connection", describe_error(error))

    async def check_package_versions():
        return package_versions()

    await report.check("Python packages", check_package_versions)

    async def check_supervisor_version():
        return summarize_supervisor(supervisor_data(token, SUPERVISOR_INFO_URL))

    await report.check("Supervisor and OS version", check_supervisor_version)

    def read_z2m(name):
        topic = f"{read_base_topic()}/bridge/{name}"
        return read_retained(supervisor_data(token, MQTT_SERVICE_URL), topic)

    async def check_z2m_version():
        return summarize_z2m_version(read_z2m("info"))

    await report.check("Zigbee2MQTT version", check_z2m_version)

    async def check_groups():
        return summarize_groups(read_z2m("groups"))

    await report.check("Zigbee2MQTT groups via MQTT", check_groups)

    await run_share_checks(read_share_folder, report)

    print("--- Result ---")
    if report.failed:
        print(f"Failed: {', '.join(report.failed)}")
        return 1
    print("All checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

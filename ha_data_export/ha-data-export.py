"""HA Data Export: writes a filtered inventory of Home Assistant as JSON to a
network share. Runs once per start.

Only the fields built in build_export reach the file; everything else that Home
Assistant or Zigbee2MQTT returns is dropped. All text in the file passes through
the Redactor. Home Assistant is only read. The log gets nothing but counts,
version numbers and error types, never names, IDs, contents or credentials.
"""

import asyncio
import datetime
import errno
import importlib.metadata
import ipaddress
import json
import os
import pathlib
import re
import stat
import sys
import threading
import unicodedata
import urllib.request
import zoneinfo

# Keep equal to "version" in config.yaml (checked by the self-check).
APP_VERSION = "0.2.0"
SCHEMA_VERSION = 2
WS_URL = "ws://supervisor/core/websocket"
MQTT_SERVICE_URL = "http://supervisor/services/mqtt"
SUPERVISOR_INFO_URL = "http://supervisor/info"
OPTIONS_FILE = "/data/options.json"
SHARE_ROOT = "/share"
MOUNT_TABLE = "/proc/self/mountinfo"
NETWORK_FILE_SYSTEMS = ("cifs", "smb3", "nfs", "nfs4")
FILE_PATTERN = re.compile(r"ha-export-\d{8}-\d{6}Z\.json")
TEMP_FILE = ".ha-export.tmp"
EXCLUDED_DOMAINS = ("person", "zone")
# What may be referenced by an automation or script, by the key that names it.
ID_KEYS = {"device_id": "device_ids", "area_id": "area_ids", "floor_id": "floor_ids",
           "label_id": "label_ids"}
REFERENCE_KINDS = ("entity_ids", *ID_KEYS.values())
# Keys whose value may be a number or time, or the ID of an entity that holds one.
VALUE_OR_ENTITY_KEYS = ("above", "below", "at", "after", "before")
# Actions of the script integration itself; every other script.<name> calls one script.
SCRIPT_SERVICES = ("reload", "toggle", "turn_off", "turn_on")
ENTITY_ID_FORM = re.compile(r"(?=[0-9_]*[a-z])[a-z0-9_]+\.[a-z0-9_]+")
ENTITY_ID_IN_TEMPLATE = re.compile(r"(?<![a-z0-9_])(?=([a-z0-9_]+\.[a-z0-9_]+))")
REGISTRY_ID_FORM = re.compile(r"[0-9a-f]{32}")
ENTRY_BATCH = 500
MAX_MESSAGE_BYTES = 64 * 1024 * 1024
REQUEST_TIMEOUT = 30
MQTT_TIMEOUT = 30


class HaError(Exception):
    """Error answer from HA. Carries only the error code, not the message text."""

    def __init__(self, code):
        # Let only plain codes through, so that no free text reaches the log.
        code = str(code)
        self.code = code if re.fullmatch(r"[a-z0-9_]{1,40}", code) else "unknown"
        super().__init__(self.code)


class MqttError(Exception):
    """MQTT failure. The text is always one of the fixed texts in read_retained."""


class ShareError(Exception):
    """Network share failure. The text is always one of the fixed texts below."""


class OptionsError(Exception):
    """Wrong app options. The text is always one of the fixed texts below."""


def describe_error(error):
    if isinstance(error, HaError):
        return f"HA error {error.code}"
    if isinstance(error, MqttError):
        return f"MQTT: {error}"
    if isinstance(error, ShareError):
        return f"share: {error}"
    if isinstance(error, OptionsError):
        return f"options: {error}"
    if isinstance(error, OSError) and error.errno in errno.errorcode:
        return f"{type(error).__name__} ({errno.errorcode[error.errno]})"
    return type(error).__name__


def clean_version(value):
    """Returns the value only if it looks like a version number."""
    text = str(value)
    return text if re.fullmatch(r"[0-9][0-9A-Za-z.+_-]{0,39}", text) else "unknown"


# --- Options -----------------------------------------------------------------

def read_options(path=OPTIONS_FILE):
    with open(path, encoding="utf-8") as file:
        raw = json.load(file)
    names = [str(n).strip() for n in raw.get("redact_names") or [] if str(n).strip()]
    if not names:
        raise OptionsError("redact_names is empty, nothing written")
    if any(len(re.sub(r"[\s_.-]", "", n)) < 2 for n in names):
        raise OptionsError("an entry in redact_names is shorter than two characters")
    topic = str(raw.get("z2m_base_topic") or "").strip("/")
    if not topic or "#" in topic or "+" in topic:
        raise OptionsError("z2m_base_topic is invalid")
    folder = str(raw.get("share_folder") or "")
    # One plain folder name below /share, as Home Assistant allows for network storage.
    if not re.fullmatch(r"[A-Za-z0-9_]{1,64}", folder):
        raise OptionsError("share_folder is invalid")
    keep = raw.get("keep_files", 14)
    if not isinstance(keep, int) or keep < 1:
        raise OptionsError("keep_files is invalid")
    excluded = {str(d).strip() for d in raw.get("exclude_integrations") or [] if str(d).strip()}
    return {"redact_names": names, "z2m_base_topic": topic, "share_folder": folder,
            "keep_files": keep, "exclude_integrations": excluded}


# --- Redaction ---------------------------------------------------------------

UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "ae", "Ö": "oe", "Ü": "ue",
                         "ß": "ss", "ẞ": "ss"})


def name_variants(name):
    """The name as entered, with umlauts written out and with accents dropped."""
    name = unicodedata.normalize("NFC", name)
    written_out = name.translate(UMLAUTS)
    plain = "".join(c for c in unicodedata.normalize("NFKD", name.replace("ß", "ss"))
                    if not unicodedata.combining(c))
    return {name, written_out, plain}


class Redactor:
    """Replaces the configured names and anything that looks like an address."""

    OPAQUE_ID = re.compile(r"[0-9a-f]{32}|[0-9A-HJKMNP-TV-Z]{26}")
    PATTERNS = (
        ("url", re.compile(r"(?i)(?<![a-z0-9])(?:[a-z][a-z0-9+.-]*://|www\.)[^\s\"'<>]+")),
        ("email", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
        ("mac", re.compile(r"(?i)0x[0-9a-f]{16}")),
        ("mac", re.compile(r"(?i)(?<![0-9a-f])(?:[0-9a-f]{2}[:_-]){5,7}[0-9a-f]{2}(?![0-9a-f])")),
        # Without separators: twelve or sixteen hex digits that mix digits and letters.
        ("mac", re.compile(r"(?i)(?<![0-9a-z])(?=[a-f]*[0-9])(?=[0-9]*[a-f])"
                           r"(?:[0-9a-f]{16}|[0-9a-f]{12})(?![0-9a-z])")),
        ("ip", re.compile(r"(?<![0-9])(?:[0-9]{1,3}[._-]){3}[0-9]{1,3}(?![0-9])")),
    )
    IPV6_CANDIDATE = re.compile(r"(?i)(?<![0-9a-z])[0-9a-f]{0,4}(?::[0-9a-f]{0,4}){2,7}(?![0-9a-z:])")

    def __init__(self, names):
        variants = set()
        for name in names:
            variants |= name_variants(name)
        parts = []
        for variant in sorted(variants, key=len, reverse=True):
            words = [re.escape(w) for w in re.split(r"[\s_.-]+", variant) if w]
            parts.append(r"[\s_.-]*".join(words))
        self.names = re.compile("|".join(parts), re.IGNORECASE)
        self.counts = {}
        self.numbers = {}

    def _count(self, kind, number):
        if number:
            self.counts[kind] = self.counts.get(kind, 0) + number

    def _address(self, kind, found):
        """The same address gets the same number within one export, so IDs stay distinct."""
        known = self.numbers.setdefault(kind, {})
        number = known.setdefault(re.sub(r"[:_-]", "", found.lower()), len(known) + 1)
        self._count(kind, 1)
        return f"[{kind}-{number}]"

    def _ipv6(self, match):
        try:
            ipaddress.IPv6Address(match.group(0))
        except ValueError:
            return match.group(0)
        return self._address("ip", match.group(0))

    def text(self, value):
        if self.OPAQUE_ID.fullmatch(value):
            return value  # random registry IDs carry no information
        value = unicodedata.normalize("NFC", value)
        for kind, pattern in self.PATTERNS:
            value = pattern.sub(lambda match, kind=kind: self._address(kind, match.group(0)), value)
        value = self.IPV6_CANDIDATE.sub(self._ipv6, value)
        value, number = self.names.subn("[name]", value)
        self._count("name", number)
        return value

    def clean(self, data):
        """Redacts every string value. The keys are fixed by build_export."""
        if isinstance(data, str):
            return self.text(data)
        if isinstance(data, list):
            return [self.clean(item) for item in data]
        if isinstance(data, dict):
            return {key: self.clean(item) for key, item in data.items()}
        return data


# --- References of automations and scripts -----------------------------------

class KnownIds:
    """Every ID that exists in the registries or states. Only these can be referenced."""

    def __init__(self, raw):
        registry = raw["entities"]
        self.entities = {e["entity_id"] for e in registry} | {s["entity_id"] for s in raw["states"]}
        self.registry_ids = {e["id"]: e["entity_id"] for e in registry if e.get("id")}
        # A script is called by its key (unique_id), which stays when the entity ID changes.
        self.script_keys = {str(e.get("unique_id")): e["entity_id"] for e in registry
                            if e.get("platform") == "script"}
        self.ids = {"device_ids": {d["id"] for d in raw["devices"]},
                    "area_ids": {a["area_id"] for a in raw["areas"]},
                    "floor_ids": {f["floor_id"] for f in raw["floors"]},
                    "label_ids": {entry["label_id"] for entry in raw["labels"]}}


def is_template(text):
    return "{{" in text or "{%" in text


def listed_strings(value):
    """The strings of a value that is one ID, a list of IDs or a comma separated text."""
    if isinstance(value, str):
        return [value] if is_template(value) else [v.strip() for v in value.split(",") if v.strip()]
    if isinstance(value, list):
        return [text for item in value for text in listed_strings(item)]
    return []


def references_of(config, known):
    """Which known IDs a configuration names. Nothing else of the configuration is returned,
    except targets in the form of an entity ID that does not exist (missing_entity_ids)."""
    found = {kind: set() for kind in REFERENCE_KINDS}
    in_templates, missing, incomplete = set(), set(), set()
    in_event_data = False

    def entity_target(value):
        for text in listed_strings(value):
            if is_template(text):
                continue  # found by the template search
            text = text.lower()
            if text in ("all", "none"):
                continue
            if text in known.entities:
                found["entity_ids"].add(text)
            elif REGISTRY_ID_FORM.fullmatch(text):  # device automations use registry IDs
                if text in known.registry_ids:
                    found["entity_ids"].add(known.registry_ids[text])
                else:
                    incomplete.add("unresolved_id")
            elif (not in_event_data and ENTITY_ID_FORM.fullmatch(text)
                  and domain_of(text) not in EXCLUDED_DOMAINS):
                missing.add(text)

    def id_target(kind, value):
        for text in listed_strings(value):
            if is_template(text) or text in ("all", "none"):
                continue
            if text in known.ids[kind]:
                found[kind].add(text)
            else:
                incomplete.add("unresolved_id")

    def script_call(action):
        domain, _, name = action.partition(".")
        if domain != "script" or name in SCRIPT_SERVICES or is_template(action):
            return
        if name in known.script_keys:
            found["entity_ids"].add(known.script_keys[name])
        elif action in known.script_keys.values():
            # The script with this entity ID has another key: there is no such action.
            incomplete.add("unresolved_id")
        else:
            entity_target(action)

    def walk(node, direct, event_data=False):
        """direct is False below variables: there only templates count. Event data are
        matched against known IDs, but never reported as missing."""
        nonlocal in_event_data
        in_event_data = event_data
        if isinstance(node, str):
            if is_template(node):
                incomplete.add("template")
                in_templates.update(m.group(1) for m in ENTITY_ID_IN_TEMPLATE.finditer(node)
                                    if m.group(1) in known.entities)
        elif isinstance(node, list):
            for item in node:
                walk(item, direct, event_data)
        elif isinstance(node, dict):
            if direct:  # before the recursion below, which sets in_event_data anew
                for key, value in node.items():
                    if key in ("entity_id", "scene"):
                        entity_target(value)
                    elif key in ID_KEYS:
                        id_target(ID_KEYS[key], value)
                    elif key in VALUE_OR_ENTITY_KEYS:
                        entity_target([t for t in listed_strings(value)
                                       if ENTITY_ID_FORM.fullmatch(t.lower())])
                    elif key in ("action", "service", "service_template") and isinstance(value, str):
                        script_call(value)
                        data = node.get("data") or node.get("data_template")
                        if value == "scene.apply" and isinstance(data, dict):
                            if isinstance(data.get("entities"), dict):
                                entity_target(list(data["entities"]))
            for key, value in node.items():
                walk(value, direct and key not in ("variables", "trigger_variables"),
                     event_data or key == "event_data")

    # Texts about the item, input fields and blueprint inputs are not looked at.
    walk({k: v for k, v in config.items()
          if k not in ("alias", "description", "fields", "use_blueprint")}, True)
    return {"references": {kind: sorted(values) for kind, values in found.items()},
            "template_entity_ids": sorted(in_templates), "missing_entity_ids": sorted(missing),
            "references_incomplete": sorted(incomplete)}


def no_references():
    return {"references": {kind: [] for kind in REFERENCE_KINDS}, "template_entity_ids": [],
            "missing_entity_ids": [], "references_incomplete": []}


# --- Building the export -----------------------------------------------------

def domain_of(entity_id):
    return str(entity_id).split(".", 1)[0]


def text_or_none(value):
    return value if isinstance(value, str) and value else None


def sorted_strings(values):
    return sorted(v for v in values or [] if isinstance(v, str) and v)


def date_of(value, zone):
    """Only the date of a time stamp, in the time zone of Home Assistant; else None."""
    if zone is None or not isinstance(value, str):
        return None
    try:
        moment = datetime.datetime.fromisoformat(value)
        if moment.tzinfo is None:
            return None
        return moment.astimezone(zone).date().isoformat()
    except (ValueError, OverflowError):
        return None


def z2m_encoded_topic(topic):
    """Zigbee2MQTT puts the UTF-16 codes of the base topic into group identifiers."""
    data = topic.encode("utf-16-be")
    return "".join(str(int.from_bytes(data[i:i + 2], "big")) for i in range(0, len(data), 2))


def z2m_identity(device, topic):
    """(kind, key) of a Zigbee2MQTT device in the device registry, else (None, None)."""
    group_prefix = f"zigbee2mqtt_{z2m_encoded_topic(topic)}_"
    for pair in device.get("identifiers") or []:
        if len(pair) != 2 or pair[0] != "mqtt":
            continue
        value = str(pair[1])
        if not value.startswith("zigbee2mqtt_"):
            continue
        if re.fullmatch(r"zigbee2mqtt_0x[0-9a-fA-F]{16}", value):
            return "device", value[len("zigbee2mqtt_"):].lower()
        if value.startswith(group_prefix) and value[len(group_prefix):].isdigit():
            return "group", int(value[len(group_prefix):])
        return "bridge", None
    return None, None


def device_entry_ids(device):
    ids = [device.get("config_entry_id"), device.get("primary_config_entry")]
    ids += list(device.get("config_entries") or [])
    return [i for i in ids if i]


def battery_of(domain, state):
    attributes = state.get("attributes") or {}
    if attributes.get("device_class") != "battery":
        return None
    value = state.get("state")
    if domain == "binary_sensor" and value in ("on", "off"):
        return {"low": value == "on"}
    if domain == "sensor" and attributes.get("unit_of_measurement") == "%":
        try:
            percent = float(value)
        except (TypeError, ValueError):
            return None
        if 0 <= percent <= 100:
            return {"percent": round(percent)}
    return None


def reachability(availability):
    if not availability:
        return None
    if all(availability):
        return "yes"
    return "partly" if any(availability) else "no"


def hue_group_members(device_id, registry, states):
    """Member lights of the Hue room or zone that is this device; None if not known."""
    if not device_id:
        return None
    for entity_id, entry in registry.items():
        if entry.get("device_id") != device_id or domain_of(entity_id) != "light":
            continue
        attributes = (states.get(entity_id) or {}).get("attributes") or {}
        members = attributes.get("entity_id")
        if attributes.get("is_hue_group") and isinstance(members, list) and members:
            return members
    return None


def build_export(raw, options):
    """Turns the raw answers into the export. Only what is named here is kept."""
    topic = options["z2m_base_topic"]
    excluded_integrations = options["exclude_integrations"]
    excluded = {"entities_by_domain": 0, "devices_by_integration": 0,
                "entities_by_integration": 0, "scene_members": 0, "references": 0}
    zone = raw["time_zone"]
    entries = {e.get("entry_id"): e for e in raw["config_entries"]}
    states = {s["entity_id"]: s for s in raw["states"]}

    z2m_devices = {str(d.get("ieee_address", "")).lower(): d for d in raw["z2m_devices"] or []}
    z2m_groups = {g.get("id"): g for g in raw["z2m_groups"] or []}
    if "mqtt" in excluded_integrations:  # Zigbee2MQTT reaches Home Assistant through MQTT
        z2m_devices, z2m_groups = {}, {}

    kept_devices, dropped_devices = [], set()
    for device in raw["devices"]:
        domains = {entries.get(i, {}).get("domain") for i in device_entry_ids(device)}
        if domains & excluded_integrations:
            dropped_devices.add(device["id"])
            excluded["devices_by_integration"] += 1
        else:
            kept_devices.append(device)
    kept_device_ids = {d["id"] for d in kept_devices}
    ieee_to_device = {}
    for device in kept_devices:
        kind, key = z2m_identity(device, topic)
        if kind == "device":
            ieee_to_device[key] = device["id"]

    registry = {e["entity_id"]: e for e in raw["entities"]}
    entities, exported = [], {}
    availability = {}
    for entity_id in sorted(set(registry) | set(states)):
        entry = registry.get(entity_id) or {}
        state = states.get(entity_id)
        domain = domain_of(entity_id)
        if domain in EXCLUDED_DOMAINS:
            excluded["entities_by_domain"] += 1
            continue
        if entry.get("platform") in excluded_integrations or entry.get("device_id") in dropped_devices:
            excluded["entities_by_integration"] += 1
            continue
        attributes = (state or {}).get("attributes") or {}
        available = None if state is None else state.get("state") != "unavailable"
        device_id = entry.get("device_id") if entry.get("device_id") in kept_device_ids else None
        if device_id and available is not None:
            availability.setdefault(device_id, []).append(available)
        aliases = (raw["entity_details"].get(entity_id) or {}).get("aliases")
        own_name = text_or_none(entry.get("name")) or text_or_none(entry.get("original_name"))
        item = {
            "entity_id": entity_id,
            "registry_id": text_or_none(entry.get("id")),
            "name": text_or_none(attributes.get("friendly_name")) or own_name,
            "name_own": own_name,
            "aliases": sorted_strings(aliases),
            "device_id": device_id,
            "area_id": entry.get("area_id"),
            "labels": sorted_strings(entry.get("labels")),
            "platform": entry.get("platform"),
            "category": entry.get("entity_category"),
            "disabled_by": entry.get("disabled_by"),
            "hidden_by": entry.get("hidden_by"),
            "available": available,
            "last_reported_date": date_of((state or {}).get("last_reported"), zone),
        }
        battery = battery_of(domain, state) if state else None
        if battery:
            item["battery"] = battery
        entities.append(item)
        exported[entity_id] = item

    devices = []
    for device in kept_devices:
        kind, key = z2m_identity(device, topic)
        ids = device_entry_ids(device)
        entry = entries.get(ids[0], {}) if ids else {}
        parent = device.get("parent_device_id") or device.get("via_device_id")
        description = None
        if kind == "device":
            description = text_or_none(z2m_devices.get(key, {}).get("description"))
        elif kind == "group":
            description = text_or_none(z2m_groups.get(key, {}).get("description"))
        devices.append({
            "device_id": device["id"],
            "name": text_or_none(device.get("name_by_user")) or text_or_none(device.get("name")),
            "area_id": device.get("area_id"),
            "labels": sorted_strings(device.get("labels")),
            "integration": entry.get("domain"),
            "integration_title": text_or_none(entry.get("title")),
            "zigbee2mqtt": kind,
            "zigbee2mqtt_group_id": key if kind == "group" else None,
            "parent_device_id": parent if parent in kept_device_ids else None,
            "disabled_by": device.get("disabled_by"),
            "reachable": reachability(availability.get(device["id"])),
            "manufacturer": device.get("manufacturer"),
            "model": device.get("model"),
            "model_id": device.get("model_id"),
            "description": description,
        })

    areas = [{"area_id": a["area_id"], "name": a.get("name"), "aliases": sorted_strings(a.get("aliases")),
              "floor_id": a.get("floor_id"), "labels": sorted_strings(a.get("labels"))}
             for a in raw["areas"]]
    floors = [{"floor_id": f["floor_id"], "name": f.get("name"), "aliases": sorted_strings(f.get("aliases")),
               "area_ids": sorted(a["area_id"] for a in areas if a["floor_id"] == f["floor_id"])}
              for f in raw["floors"]]

    def assigned(items, key, label_id):
        return [i[key] for i in items if label_id in i["labels"]]

    labels = [{"label_id": entry["label_id"], "name": entry.get("name"),
               "description": text_or_none(entry.get("description")),
               "area_ids": assigned(areas, "area_id", entry["label_id"]),
               "device_ids": assigned(devices, "device_id", entry["label_id"]),
               "entity_ids": assigned(entities, "entity_id", entry["label_id"])}
              for entry in raw["labels"]]

    groups = []
    for group_id, group in sorted(z2m_groups.items(), key=lambda pair: str(pair[0])):
        members = [{"device_id": ieee_to_device.get(str(m.get("ieee_address", "")).lower()),
                    "endpoint": m.get("endpoint")} for m in group.get("members") or []]
        groups.append({"group_id": group_id, "name": group.get("friendly_name"),
                       "description": text_or_none(group.get("description")),
                       "members": members})

    lights = {}
    for item in entities:
        if item["device_id"] and domain_of(item["entity_id"]) == "light":
            lights.setdefault(item["device_id"], []).append(item["entity_id"])
    scene_id_pattern = re.compile(r"(0x[0-9a-fA-F]{16}|[0-9]+)_scene_[0-9]+_" + re.escape(topic))

    def lights_of(addresses):
        """Light entities of the Zigbee2MQTT devices with these addresses."""
        return sorted({light for ieee in addresses
                       for light in lights.get(ieee_to_device.get(str(ieee).lower()), [])})

    scenes = []
    for item in entities:
        entity_id = item["entity_id"]
        if domain_of(entity_id) != "scene":
            continue
        attributes = (states.get(entity_id) or {}).get("attributes") or {}
        scene = {"entity_id": entity_id, "name": item["name"], "area_id": item["area_id"],
                 "platform": item["platform"], "source": "unknown", "entity_ids": [],
                 "zigbee2mqtt_group_id": None, "zigbee2mqtt_device_id": None,
                 "last_activated_date": date_of((states.get(entity_id) or {}).get("state"), zone)}
        match = scene_id_pattern.fullmatch(str((registry.get(entity_id) or {}).get("unique_id")))
        listed = None
        if item["platform"] in ("homeassistant", None):
            listed, source_name = attributes.get("entity_id"), "home_assistant"
        elif item["platform"] == "hue":
            listed, source_name = hue_group_members(item["device_id"], registry, states), "hue_group"
        if isinstance(listed, list) and listed:
            scene["source"] = source_name
            scene["entity_ids"] = sorted(m for m in listed if m in exported)
            excluded["scene_members"] += len(listed) - len(scene["entity_ids"])
        elif item["platform"] == "mqtt" and match:
            # Zigbee2MQTT does not tell which members of a group stored a scene.
            key = match.group(1)
            if key.lower().startswith("0x"):
                if key.lower() in z2m_devices:
                    scene["source"] = "zigbee2mqtt_device"
                    scene["zigbee2mqtt_device_id"] = ieee_to_device.get(key.lower())
                    scene["entity_ids"] = lights_of([key])
            elif int(key) in z2m_groups:
                scene["source"] = "zigbee2mqtt_group"
                scene["zigbee2mqtt_group_id"] = int(key)
                scene["entity_ids"] = lights_of(
                    m.get("ieee_address") for m in z2m_groups[int(key)].get("members") or [])
        scenes.append(scene)

    exportable = {"entity_ids": set(exported), "device_ids": kept_device_ids}

    def only_exported(kind, values):
        """Drops references to what the options or the excluded domains keep out."""
        if kind not in exportable:
            return values
        kept = [v for v in values if v in exportable[kind]]
        excluded["references"] += len(values) - len(kept)
        return kept

    def configured(item):
        """The fields that automations and scripts have in common."""
        entity_id = item["entity_id"]
        state = states.get(entity_id) or {}
        attributes = state.get("attributes") or {}
        result = raw["configs"].get(entity_id) or {}
        derived = result.get("derived") or no_references()
        return {
            "entity_id": entity_id,
            "name": item["name"],
            "description": text_or_none(result.get("description")),
            "config_readable": result.get("readable"),
            "config_error": result.get("error"),
            "not_provided": bool(attributes.get("restored")),
            "last_triggered_date": date_of(attributes.get("last_triggered"), zone),
            "references": {kind: only_exported(kind, values)
                           for kind, values in derived["references"].items()},
            "template_entity_ids": only_exported("entity_ids", derived["template_entity_ids"]),
            "missing_entity_ids": derived["missing_entity_ids"],
            "references_incomplete": derived["references_incomplete"],
        }

    automations, scripts = [], []
    for item in entities:
        domain = domain_of(item["entity_id"])
        if domain == "automation":
            value = (states.get(item["entity_id"]) or {}).get("state")
            automations.append({**configured(item),
                                "state": value if value in ("on", "off", "unavailable") else None})
        elif domain == "script":
            scripts.append({**configured(item), "available": item["available"]})

    redactor = Redactor(options["redact_names"])
    body = redactor.clean({
        "floors": floors, "areas": areas, "labels": labels, "devices": devices,
        "entities": entities, "zigbee2mqtt_groups": groups, "scenes": scenes,
        "automations": automations, "scripts": scripts,
    })
    counts = {key: len(value) for key, value in body.items()}
    counts["dashboards"] = raw["dashboards"]
    counts["scenes_without_source"] = sum(1 for s in scenes if s["source"] == "unknown")
    users = automations + scripts
    counts["configs_not_readable"] = sum(1 for u in users if u["config_readable"] is False)
    counts["references_incomplete"] = {
        reason: sum(1 for u in users if reason in u["references_incomplete"])
        for reason in ("template", "unresolved_id")}
    counts["missing_entity_ids"] = sum(len(u["missing_entity_ids"]) for u in users)
    counts["excluded"] = excluded
    counts["redactions"] = redactor.counts
    header = {"schema_version": SCHEMA_VERSION, "created_at": raw["created_at"],
              "versions": raw["versions"], "counts": counts, "errors": raw["errors"]}
    return {**header, **body}


# --- Reading Home Assistant --------------------------------------------------

def count_dashboards(listed):
    """The default dashboard is part of the list only as entry "lovelace"."""
    return len(listed) + (0 if any(d.get("url_path") == "lovelace" for d in listed) else 1)


async def collect_websocket(call, raw):
    """call(command_type, **params) returns the result field or raises HaError."""
    config = await call("get_config")
    raw["versions"]["core"] = clean_version(config.get("version"))
    try:  # dates are given in the time zone of Home Assistant
        raw["time_zone"] = zoneinfo.ZoneInfo(config.get("time_zone"))
    except Exception as error:
        raw["errors"].append(f"time zone, no dates: {describe_error(error)}")
    # Without these there is no usable export: errors are not caught.
    raw["states"] = await call("get_states")
    raw["floors"] = await call("config/floor_registry/list")
    raw["areas"] = await call("config/area_registry/list")
    raw["labels"] = await call("config/label_registry/list")
    raw["devices"] = await call("config/device_registry/list")
    raw["entities"] = await call("config/entity_registry/list")
    raw["config_entries"] = await call("config_entries/get")

    try:  # aliases of entities
        ids = [e["entity_id"] for e in raw["entities"]
               if domain_of(e["entity_id"]) not in EXCLUDED_DOMAINS]
        for start in range(0, len(ids), ENTRY_BATCH):
            raw["entity_details"].update(await call("config/entity_registry/get_entries",
                                                    entity_ids=ids[start:start + ENTRY_BATCH]))
    except HaError as error:
        raw["errors"].append(f"entity aliases: {describe_error(error)}")

    await collect_configs(call, raw)

    try:
        raw["dashboards"] = count_dashboards(await call("lovelace/dashboards/list"))
    except HaError as error:
        raw["errors"].append(f"dashboards: {describe_error(error)}")


async def collect_configs(call, raw):
    """Reads the configuration of every automation and script. It holds triggers, actions and
    messages: only the description and the derived references are kept."""
    known = KnownIds(raw)
    for state in raw["states"]:
        entity_id = state["entity_id"]
        domain = domain_of(entity_id)
        if domain not in ("automation", "script"):
            continue
        try:
            config = (await call(f"{domain}/config", entity_id=entity_id)).get("config") or {}
        except HaError as error:
            raw["configs"][entity_id] = {"readable": False, "error": error.code}
            continue
        result = {"readable": True}
        try:
            result["description"] = config.get("description")
            result["derived"] = references_of(config, known)
        except Exception as error:  # the error text could quote the configuration
            result = {"readable": False, "error": "not_understood"}
            raw["errors"].append(f"references: {type(error).__name__}")
        raw["configs"][entity_id] = result


async def read_websocket(token, raw):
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

            await collect_websocket(call, raw)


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


def collect_other(raw, supervisor, z2m):
    """supervisor() returns the Supervisor info, z2m(name) the payload of bridge/<name>."""

    def attempt(label, action):
        try:
            action()
        except Exception as error:  # every source may fail on its own
            raw["errors"].append(f"{label}: {describe_error(error)}")

    def read_supervisor():
        info = supervisor()
        raw["versions"]["supervisor"] = clean_version(info.get("supervisor"))
        raw["versions"]["os"] = clean_version(info.get("hassos"))

    def read_z2m_version():
        # bridge/info also holds configuration and network data: take the version only.
        raw["versions"]["zigbee2mqtt"] = clean_version(json.loads(z2m("info")).get("version"))

    def read_z2m_list(name):
        data = json.loads(z2m(name))
        if not isinstance(data, list):
            raise ValueError()
        raw[f"z2m_{name}"] = data

    attempt("Supervisor", read_supervisor)
    attempt("Zigbee2MQTT version", read_z2m_version)
    attempt("Zigbee2MQTT groups", lambda: read_z2m_list("groups"))
    attempt("Zigbee2MQTT devices", lambda: read_z2m_list("devices"))


def new_raw(now):
    return {"created_at": now.isoformat(timespec="seconds"), "errors": [],
            "versions": {"app": APP_VERSION}, "entity_details": {}, "configs": {},
            "time_zone": None,
            "z2m_groups": None, "z2m_devices": None, "dashboards": None}


# --- Network share -----------------------------------------------------------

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


def write_export(folder, document, now):
    """Writes under a new name: a file that is being read is never replaced."""
    folder = pathlib.Path(folder)
    name = f"ha-export-{now.astimezone(datetime.timezone.utc):%Y%m%d-%H%M%S}Z.json"
    target, temporary = folder / name, folder / TEMP_FILE
    if target.exists():
        raise ShareError("a file with this time stamp exists already")
    content = json.dumps(document, ensure_ascii=False, indent=1) + "\n"
    try:
        with open(temporary, "w", encoding="utf-8") as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        # Checked before the rename: a file under an export name is always complete.
        if temporary.read_text(encoding="utf-8") != content:
            raise ShareError("file read back differs")
        os.rename(temporary, target)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass  # do not hide the first error
    return len(content.encode("utf-8"))


def remove_old_exports(folder, keep):
    """Deletes only export files, oldest first. Returns (removed, failed)."""
    files = sorted(p for p in pathlib.Path(folder).iterdir() if FILE_PATTERN.fullmatch(p.name))
    removed = failed = 0
    for path in files[:-keep]:
        try:
            path.unlink()
            removed += 1
        except OSError:  # e.g. still open on another computer: try again next time
            failed += 1
    return removed, failed


# --- Run ---------------------------------------------------------------------

async def run(options, read_ha, supervisor, z2m, now, out=print,
              root=SHARE_ROOT, mount_table=read_mount_table):
    """read_ha(raw) fills raw from the WebSocket. Returns the exit code."""
    step = "Network share"
    try:
        folder = os.path.join(root, options["share_folder"])
        out(f"Network share: {require_network_share(folder, mount_table)}")
        raw = new_raw(now)
        step = "Home Assistant"
        await read_ha(raw)
        collect_other(raw, supervisor, z2m)
        step = "Export"
        document = build_export(raw, options)
        step = "Network share"
        require_network_share(folder, mount_table)
        size = write_export(folder, document, now)
    except Exception as error:
        out(f"Failed, nothing written: {step}: {describe_error(error)}")
        return 1
    out(f"Versions: {', '.join(f'{k} {v}' for k, v in document['versions'].items())}")
    for key, value in document["counts"].items():
        if isinstance(value, dict):
            value = ", ".join(f"{k} {v}" for k, v in value.items()) or "none"
        out(f"{key}: {value}")
    out(f"Export written: {size} bytes")
    if raw["errors"]:  # incomplete exports must not push out complete ones
        out("Old exports removed: none, this export is incomplete")
    else:
        try:
            removed, failed = remove_old_exports(folder, options["keep_files"])
            out(f"Old exports removed: {removed}, not removable: {failed}")
        except OSError as error:
            raw["errors"].append(f"old exports: {describe_error(error)}")
    out("--- Result ---")
    if raw["errors"]:
        for line in raw["errors"]:
            out(f"Incomplete: {line}")
        return 1
    out("Export complete")
    return 0


async def main():
    print(f"HA Data Export {APP_VERSION}")
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        print("Failed, nothing written: SUPERVISOR_TOKEN missing (is the app running in Home Assistant?)")
        return 1
    try:
        options = read_options()
    except Exception as error:
        print(f"Failed, nothing written: {describe_error(error)}")
        return 1
    packages = ", ".join(f"{n} {clean_version(importlib.metadata.version(n))}"
                         for n in ("aiohttp", "paho-mqtt"))
    print(f"Python packages: {packages}")

    def z2m(name):
        service = supervisor_data(token, MQTT_SERVICE_URL)
        return read_retained(service, f"{options['z2m_base_topic']}/bridge/{name}")

    return await run(options,
                     lambda raw: read_websocket(token, raw),
                     lambda: supervisor_data(token, SUPERVISOR_INFO_URL),
                     z2m,
                     datetime.datetime.now(datetime.timezone.utc))


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

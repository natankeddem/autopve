from typing import Any, Dict
import json
import os
import shutil
from nicegui import app
import logging

logger = logging.getLogger(__name__)
configs_version = int(100)
configs_version_string = f"config_{configs_version}"
root = app.storage.general.get(configs_version_string, None)
if root is None:
    logger.warning(f"Storage version not found, updating version to {configs_version}.")
    logger.warning(f"Connections cleared, repeat setup procedure.")
    app.storage.general[configs_version_string] = {}
answers: Dict[str, Any] = app.storage.general[configs_version_string]

if "Default" not in answers:
    answers["Default"] = {
        "global": {
            "keyboard": "de",
            "country": "at",
            "fqdn": "pveauto.testinstall",
            "mailto": "mail@no.invalid",
            "timezone": "Europe/Vienna",
            "root-password": "123456",
        },
        "network": {
            "source": "from-dhcp",
        },
        "disk-setup": {
            "filesystem": "zfs",
            "zfs.raid": "raid1",
            "disk-list": ["sda", "sdb"],
        },
    }


def answer(name: str, copy: bool = False) -> dict:
    if name not in answers:
        answers[name] = {}
    if copy is False:
        return answers[name]
    else:
        return json.loads(json.dumps(answers[name]))


_BOOL_KEYS = {
    "global": ("reboot-on-error",),
    "network.interface-name-pinning": ("enabled",),
}
_TRUE_VALUES = ("true", "1", "yes", "on")
_FALSE_VALUES = ("false", "0", "no", "off")


def coerce_bool(value: Any) -> Any:
    """Convert common boolean representations to bool, leaving other values alone."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in _TRUE_VALUES:
            return True
        if normalized in _FALSE_VALUES:
            return False
    elif isinstance(value, int) and value in (0, 1):
        return bool(value)
    return value


def has_value(value: Any) -> bool:
    """Return True when an answer field holds a meaningful non-empty value (keeps False and 0)."""
    if value is None:
        return False
    if isinstance(value, bool):
        return True
    if isinstance(value, (int, float)):
        return True
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, dict):
        return any(has_value(item) for item in value.values())
    if isinstance(value, list):
        return any(has_value(item) for item in value)
    return bool(value)


def _coerce_str_scalar(value: Any) -> Any:
    """Convert bool/int/float filter or mapping values to TOML string representations."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return value


def _stringify_str_map(mapping: Any) -> None:
    if not isinstance(mapping, dict):
        return
    for key, value in list(mapping.items()):
        mapping[key] = _coerce_str_scalar(value)


def _stringify_filter_entries(section: Any, *, include_nested_subsections: bool = False) -> None:
    if not isinstance(section, dict):
        return
    _stringify_str_map(section.get("filter"))
    for key, value in list(section.items()):
        if not isinstance(key, str):
            continue
        if key.startswith("filter."):
            section[key] = _coerce_str_scalar(value)
        elif include_nested_subsections:
            if key in ("vlan.filter", "bond.filter", "interface-name-pinning.mapping"):
                _stringify_str_map(value)
            elif key.startswith(("vlan.filter.", "bond.filter.", "interface-name-pinning.mapping.")):
                section[key] = _coerce_str_scalar(value)
    if include_nested_subsections:
        for sub_name in ("vlan", "bond"):
            _stringify_filter_entries(section.get(sub_name))
        nested_pinning = section.get("interface-name-pinning")
        if isinstance(nested_pinning, dict):
            _stringify_str_map(nested_pinning.get("mapping"))
            for key, value in list(nested_pinning.items()):
                if isinstance(key, str) and key.startswith("mapping."):
                    nested_pinning[key] = _coerce_str_scalar(value)


def _normalize_bool_field(container: Dict[str, Any], key: str) -> None:
    if key not in container:
        return
    coerced = coerce_bool(container[key])
    if isinstance(coerced, bool):
        container[key] = coerced
    elif not has_value(coerced):
        del container[key]


def resolve_fqdn_conflict(global_data: Dict[str, Any]) -> None:
    """Resolve mutually exclusive static fqdn vs dynamic fqdn.* keys in place."""
    if not isinstance(global_data, dict):
        return
    fqdn_dotted = [key for key in global_data if isinstance(key, str) and key.startswith("fqdn.")]
    has_dynamic_dotted = any(has_value(global_data.get(key)) for key in fqdn_dotted)
    fqdn_val = global_data.get("fqdn")
    if fqdn_dotted:
        if has_dynamic_dotted:
            if "fqdn" in global_data and not isinstance(fqdn_val, dict):
                del global_data["fqdn"]
        elif "fqdn" in global_data and (isinstance(fqdn_val, dict) or has_value(fqdn_val)):
            for key in fqdn_dotted:
                del global_data[key]
    nested_has_source = isinstance(global_data.get("fqdn"), dict) and has_value(global_data["fqdn"].get("source"))
    if has_value(global_data.get("fqdn.domain")) and not has_value(global_data.get("fqdn.source")) and not nested_has_source:
        global_data["fqdn.source"] = "from-dhcp"
    elif isinstance(global_data.get("fqdn"), dict) and has_value(global_data["fqdn"].get("domain")) and not has_value(global_data["fqdn"].get("source")):
        global_data["fqdn"]["source"] = "from-dhcp"
    for dotted_key in ("fqdn.domain", "fqdn.source"):
        if dotted_key in global_data and not has_value(global_data.get(dotted_key)):
            del global_data[dotted_key]
    if isinstance(global_data.get("fqdn"), dict):
        for sub_key in ("domain", "source"):
            if sub_key in global_data["fqdn"] and not has_value(global_data["fqdn"].get(sub_key)):
                del global_data["fqdn"][sub_key]


def normalize_answer(data: Dict[str, Any]) -> Dict[str, Any]:
    """Resolve conflicting or legacy answer values in place.

    Older autopve versions and the settings UI could save combinations that
    Proxmox rejects, such as both ``fqdn`` and ``fqdn.source``, both
    ``disk-list`` and ``filter``, or a plain password next to a hashed one.
    This keeps generated answers valid even for configurations saved before
    the corresponding UI validation existed.
    """
    if not isinstance(data, dict):
        return data

    global_data = data.get("global")
    if isinstance(global_data, dict):
        for key in _BOOL_KEYS["global"]:
            _normalize_bool_field(global_data, key)

        # fqdn = "..." and fqdn.source/fqdn.domain are mutually exclusive.
        # Prefer the dynamic variant when non-empty, since fqdn.domain is only valid with it.
        resolve_fqdn_conflict(global_data)

        # Either root-password or root-password-hashed may be set, never both.
        if "root-password" in global_data and "root-password-hashed" in global_data:
            if has_value(global_data["root-password-hashed"]):
                del global_data["root-password"]
            else:
                del global_data["root-password-hashed"]

    _normalize_bool_field(data, "network.interface-name-pinning.enabled")

    pinning = data.get("network.interface-name-pinning")
    if isinstance(pinning, dict):
        for key in _BOOL_KEYS["network.interface-name-pinning"]:
            _normalize_bool_field(pinning, key)
        _stringify_str_map(pinning.get("mapping"))
        for key, value in list(pinning.items()):
            if isinstance(key, str) and key.startswith("mapping."):
                pinning[key] = _coerce_str_scalar(value)

    for top_map_key in (
        "network.filter",
        "network.vlan.filter",
        "network.bond.filter",
        "network.interface-name-pinning.mapping",
        "disk-setup.filter",
    ):
        _stringify_str_map(data.get(top_map_key))
    for top_sub_key in ("network.vlan", "network.bond"):
        _stringify_filter_entries(data.get(top_sub_key))
    for key, value in list(data.items()):
        if isinstance(key, str) and key.startswith(
            (
                "network.filter.",
                "network.vlan.filter.",
                "network.bond.filter.",
                "network.interface-name-pinning.mapping.",
                "disk-setup.filter.",
            )
        ):
            data[key] = _coerce_str_scalar(value)

    network = data.get("network")
    if isinstance(network, dict):
        _normalize_bool_field(network, "interface-name-pinning.enabled")
        nested_pinning = network.get("interface-name-pinning")
        if isinstance(nested_pinning, dict):
            _normalize_bool_field(nested_pinning, "enabled")
        _stringify_filter_entries(network, include_nested_subsections=True)

    # Proxmox rejects orphaned [network.interface-name-pinning.mapping] without enabled = true.
    pinning_enabled_values = []
    if "network.interface-name-pinning.enabled" in data:
        pinning_enabled_values.append(data["network.interface-name-pinning.enabled"])
    if isinstance(pinning, dict) and "enabled" in pinning:
        pinning_enabled_values.append(pinning["enabled"])
    if isinstance(network, dict):
        if "interface-name-pinning.enabled" in network:
            pinning_enabled_values.append(network["interface-name-pinning.enabled"])
        nested_pinning = network.get("interface-name-pinning")
        if isinstance(nested_pinning, dict) and "enabled" in nested_pinning:
            pinning_enabled_values.append(nested_pinning["enabled"])
    if not any(v is True for v in pinning_enabled_values):
        data.pop("network.interface-name-pinning.mapping", None)
        for key in list(data):
            if isinstance(key, str) and key.startswith("network.interface-name-pinning.mapping."):
                del data[key]
        if isinstance(pinning, dict):
            pinning.pop("mapping", None)
            for key in list(pinning):
                if isinstance(key, str) and key.startswith("mapping."):
                    del pinning[key]
        if isinstance(network, dict):
            network.pop("interface-name-pinning.mapping", None)
            for key in list(network):
                if isinstance(key, str) and key.startswith("interface-name-pinning.mapping."):
                    del network[key]
            nested_pinning = network.get("interface-name-pinning")
            if isinstance(nested_pinning, dict):
                nested_pinning.pop("mapping", None)
                for key in list(nested_pinning):
                    if isinstance(key, str) and key.startswith("mapping."):
                        del nested_pinning[key]

    network_source = network.get("source") if isinstance(network, dict) else None
    if network_source is None:
        network_source = data.get("network.source")
    if network_source == "from-dhcp":
        # Proxmox rejects static network settings and a management VLAN when
        # the network is sourced from DHCP.
        if isinstance(network, dict):
            for key in ("cidr", "dns", "gateway", "filter-match"):
                network.pop(key, None)
            for key in list(network):
                if key == "filter" or key.startswith("filter.") or key == "vlan" or key.startswith("vlan."):
                    del network[key]
        # The same keys can also be stored as flat top-level answer keys
        # (for example "network.vlan.vid"). They must be removed as well,
        # while "network.bond" and "network.interface-name-pinning" stay.
        forbidden = ("cidr", "dns", "gateway", "filter", "vlan")
        for key in list(data):
            if not isinstance(key, str) or not key.startswith("network."):
                continue
            leaf = key[len("network."):]
            if leaf == "filter-match" or any(leaf == name or leaf.startswith(name + ".") for name in forbidden):
                del data[key]

    disk = data.get("disk-setup")
    if isinstance(disk, dict):
        # Migrate the old snake_case key and keep only one disk selector.
        if "disk_list" in disk:
            if "disk-list" not in disk or (not has_value(disk.get("disk-list")) and has_value(disk["disk_list"])):
                disk["disk-list"] = disk["disk_list"]
            del disk["disk_list"]

        filter_keys = [key for key in disk if key == "filter" or key == "filter-match" or key.startswith("filter.")]
        if "disk-list" in disk and filter_keys:
            if has_value(disk.get("disk-list")):
                for key in filter_keys:
                    del disk[key]
            elif any(has_value(disk.get(key)) for key in filter_keys if key != "filter-match"):
                del disk["disk-list"]
            else:
                for key in filter_keys:
                    del disk[key]

        # Filesystem-specific options are only valid for their filesystem.
        filesystem = disk.get("filesystem")
        if filesystem in ("ext4", "xfs", "zfs", "btrfs"):
            for key in list(disk):
                if (key == "zfs" or key.startswith("zfs.")) and filesystem != "zfs":
                    del disk[key]
                elif (key == "btrfs" or key.startswith("btrfs.")) and filesystem != "btrfs":
                    del disk[key]
                elif (key == "lvm" or key.startswith("lvm.")) and filesystem not in ("ext4", "xfs"):
                    del disk[key]

        _stringify_filter_entries(disk)

    return data


_LITERAL_KEY_PATHS = {
    ("network", "interface-name-pinning", "mapping"),
}


_is_nonempty_value = has_value


def merge_nested(
    target: Dict[str, Any],
    incoming: Dict[str, Any],
    *,
    override_tables: bool = False,
    preserve_nonempty: bool = False,
) -> None:
    for key, value in incoming.items():
        existing = target.get(key)
        if isinstance(existing, dict) and isinstance(value, dict):
            merge_nested(
                existing,
                value,
                override_tables=override_tables,
                preserve_nonempty=preserve_nonempty,
            )
        elif preserve_nonempty and has_value(existing) and not has_value(value):
            continue
        elif isinstance(existing, dict) and not isinstance(value, dict) and not override_tables:
            # Preserve a non-empty nested table over a plain scalar, but let a
            # non-empty scalar replace an all-empty placeholder table.
            if _is_nonempty_value(existing) or not _is_nonempty_value(value):
                continue
            target[key] = value
        else:
            target[key] = value


_merge_nested = merge_nested


def _clean_list(items: list[Any]) -> list[Any]:
    cleaned: list[Any] = []
    for item in items:
        if item is None:
            continue
        if isinstance(item, dict):
            pruned_item = _prune_empty_tables(item)
            if pruned_item:
                cleaned.append(pruned_item)
        elif isinstance(item, list):
            cleaned.append(_clean_list(item))
        else:
            cleaned.append(item)
    return cleaned


def _prune_empty_tables(data: Dict[str, Any]) -> Dict[str, Any]:
    pruned: Dict[str, Any] = {}
    for key, value in data.items():
        if value is None:
            continue
        if isinstance(value, dict):
            cleaned = _prune_empty_tables(value)
            if cleaned:
                pruned[key] = cleaned
        elif isinstance(value, list):
            pruned[key] = _clean_list(value)
        else:
            pruned[key] = value
    return pruned


def _nested_answer(data: Dict[str, Any], path: tuple[str, ...] = ()) -> Dict[str, Any]:
    if path in _LITERAL_KEY_PATHS:
        literal_result: Dict[str, Any] = {}
        for key, value in data.items():
            if value is None:
                continue
            str_key = str(key)
            if isinstance(value, dict):
                nested_value = _nested_answer(value, path + (str_key,))
                if nested_value:
                    literal_result[str_key] = nested_value
            elif isinstance(value, list):
                literal_result[str_key] = _clean_list(value)
            else:
                literal_result[str_key] = value
        return literal_result

    result: Dict[str, Any] = {}

    def assign(target: Dict[str, Any], parts: list[str], value: Any) -> None:
        for part in parts[:-1]:
            child = target.get(part)
            if not isinstance(child, dict):
                if child is not None and _is_nonempty_value(child) and not _is_nonempty_value(value):
                    # Do not clobber a non-empty scalar with an empty dotted sibling.
                    return
                child = {}
                target[part] = child
            target = child
        leaf = parts[-1]
        existing = target.get(leaf)
        if isinstance(existing, dict) and not isinstance(value, dict):
            # A non-empty table already exists from a more specific dotted key.
            if _is_nonempty_value(existing) or not _is_nonempty_value(value):
                return
            target[leaf] = value
        elif isinstance(existing, dict) and isinstance(value, dict):
            _merge_nested(existing, value, preserve_nonempty=True)
        elif _is_nonempty_value(existing) and not _is_nonempty_value(value):
            return
        else:
            target[leaf] = value

    for key, value in data.items():
        if value is None:
            continue
        parts = str(key).split(".")
        if isinstance(value, dict):
            nested_value = _nested_answer(value, path + tuple(parts))
            if not nested_value:
                continue
        elif isinstance(value, list):
            nested_value = _clean_list(value)
        else:
            nested_value = value
        assign(result, parts, nested_value)
    return result


def nested_answer(data: Dict[str, Any]) -> Dict[str, Any]:
    """Expand flat dotted answer keys (``zfs.raid``) into nested tables.

    Answers are stored as flat keys so the UI can edit them individually, but
    TOML represents them as nested tables. Expanding them before serialization
    avoids invalid output such as a ``network.vlan.vid`` dotted key followed by
    a ``[network]`` table. More specific dotted keys win over a plain scalar
    with the same name, literal mapping keys are preserved unsplit, and empty
    nested tables are pruned.
    """
    if not isinstance(data, dict):
        return data
    return _prune_empty_tables(_nested_answer(data))


def playbooks():
    try:
        names = os.listdir("data/playbooks")
    except FileNotFoundError:
        return []
    return [name for name in names if os.path.isdir(os.path.join("data", "playbooks", name))]


def safe_name(name: str) -> str:
    """Return a safe single path component, or an empty string if unsafe."""
    if not isinstance(name, str):
        return ""
    if name in ("", ".", "..") or "\x00" in name or "/" in name or "\\" in name:
        return ""
    return name


def get_playbook(name: str, file: str):
    name = safe_name(name)
    file = safe_name(file)
    if not name or not file:
        return None
    path = f"data/playbooks/{name}/{file}"
    if os.path.isfile(path):
        with open(path, "r") as f:
            return f.read()


def set_playbook(name: str, file: str, data: str) -> bool:
    name = safe_name(name)
    file = safe_name(file)
    if not name or not file or not isinstance(data, str):
        return False
    path = f"data/playbooks/{name}/{file}"
    if not os.path.isdir(f"data/playbooks/{name}"):
        return False
    with open(path, "w") as f:
        f.write(data)
    return True


ansible_cfg_template = """[defaults]
# --- Output & Logging ---
# Use the "unixy" callback plugin for to fix some output buffering/flushing issues.
stdout_callback = community.general.unixy
# ensure ad-hoc commands also use the callback
bin_ansible_callbacks = True
# Force color output even when running inside a subprocess/pipe
force_color = True
# Don't show "Skipping" messages to keep logs cleaner
display_skipped_hosts = False
# Hide warnings about Python interpreters
interpreter_python = auto_silent

# --- Automation / Non-Interactive ---
# Disable host key checking (CRITICAL for Docker/Automation to prevent prompts)
host_key_checking = False
# Do not create .retry files on failure (clutters the file system)
retry_files_enabled = False
# Default timeout for connections (default is 10, often too short)
timeout = 30

# --- Performance & Parallelism ---
# Number of hosts to process in parallel (adjust based on your CPU/Network)
forks = 10
# Gather facts only when needed (smart) or implicitly (implicit)
gathering = smart

[ssh_connection]
# --- Speed Optimization ---
# Pipelining reduces the number of SSH operations required. 
# Significant speed improvement.
# NOTE: "requiretty" must be disabled in /etc/sudoers on target hosts.
pipelining = True

# --- Resilience ---
# Retry SSH connections if they fail (helps with network blips)
retries = 3

# --- Connection Reuse ---
# reuse existing SSH connections for faster execution
ssh_args = -o ControlMaster=auto -o ControlPersist=60s -o PreferredAuthentications=publickey
# Shorten the control path socket location to avoid "Unix domain socket too long" errors
control_path = /tmp/ansible-ssh-%%h-%%p-%%r

[privilege_escalation]
# Default to sudo
become_method = sudo
# Don't prompt for password (assumes passwordless sudo or SSH key setup)
become_ask_pass = False

[persistent_connection]
# For network devices (switches/routers), increase timeout
connect_timeout = 30
command_timeout = 30
"""


def mk_playbook(name: str) -> bool:
    name = safe_name(name)
    if not name:
        return False
    path = f"data/playbooks/{name}"
    if os.path.lexists(path):
        return os.path.isdir(path)
    os.makedirs(path)
    open(f"{path}/playbook.yaml", "x").close()
    open(f"{path}/inventory.yaml", "x").close()
    open(f"{path}/requirements.yaml", "x").close()
    with open(f"{path}/ansible.cfg", "w") as f:
        f.write(ansible_cfg_template)
    return True


def rm_playbook(name: str) -> bool:
    name = safe_name(name)
    if not name:
        return False
    path = f"data/playbooks/{name}"
    if os.path.islink(path):
        os.unlink(path)
        return True
    if os.path.isdir(path):
        shutil.rmtree(path, ignore_errors=True)
        return True
    return False


def cp_playbook(src_name: str, dest_name: str, overwrite: bool = False) -> bool:
    src_name = safe_name(src_name)
    dest_name = safe_name(dest_name)
    if not src_name or not dest_name or src_name == dest_name:
        return False
    src_path = f"data/playbooks/{src_name}"
    dest_path = f"data/playbooks/{dest_name}"
    if os.path.isdir(src_path):
        if os.path.lexists(dest_path):
            if not overwrite or not os.path.isdir(dest_path) or os.path.islink(dest_path):
                return False
            rm_playbook(dest_name)
        shutil.copytree(src_path, dest_path)
        return True
    return False


def files():
    try:
        names = os.listdir("data/files")
    except FileNotFoundError:
        return []
    return [name for name in names if os.path.isfile(os.path.join("data", "files", name))]


def safe_filename(name: str) -> str:
    if not isinstance(name, str):
        return ""
    # Browsers on Windows may include a fake drive path in the filename.
    name = name.replace("\\", "/")
    safe_name = os.path.basename(name)
    if safe_name in ("", ".", "..") or "\x00" in safe_name:
        return ""
    return safe_name


def mk_file(name: str, data) -> bool:
    safe_name = safe_filename(name)
    if not safe_name:
        return False
    os.makedirs(os.path.join("data", "files"), exist_ok=True)
    path = os.path.join("data", "files", safe_name)
    if os.path.isdir(path) or os.path.islink(path):
        return False
    with open(path, "wb") as dest:
        if isinstance(data, (bytes, bytearray, memoryview)):
            dest.write(data)
        else:
            shutil.copyfileobj(data, dest)
    return True


def rm_file(name: str) -> bool:
    if not isinstance(name, str) or "/" in name or "\\" in name:
        return False
    safe_name = safe_filename(name)
    if not safe_name:
        return False
    path = os.path.join("data", "files", safe_name)
    if os.path.isfile(path) or os.path.islink(path):
        os.remove(path)
        return True
    return False

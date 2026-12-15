from typing import Any, Dict, Optional, Union
from nicegui import ui
from . import Tab
from autopve import elements as el
from autopve import storage
import logging

logger = logging.getLogger(__name__)


class Setting(Tab):
    def __init__(self, answer: str, type: Optional[str] = None, keys: Dict[str, Dict[str, Any]] = {}) -> None:
        self.keys: Dict[str, Dict[str, Any]] = keys
        super().__init__(answer, type=type)

    def _build(self):
        self.keys_controls()

    def keys_controls(self):
        with ui.column() as col:
            col.classes("w-[560px] items-center")
            with ui.card() as card:
                card.classes("w-full")
                default_input_hint_text = '''hint="Select from pulldown; or type to filter and enter unique key."'''

                def on_input_value(e):
                    select: ui.select = e.sender
                    value = e.args
                    is_value_unique = True
                    for option in select.options:
                        if value in option:
                            is_value_unique = False
                            break
                    if value and is_value_unique:
                        key_select.props('''hint="Press enter key to accept unique key value."''')
                    else:
                        key_select.props(default_input_hint_text)

                key_select = ui.select(list(self.keys.keys()), label="key", new_value_mode="add", with_input=True)
                key_select.on("input-value", lambda e: on_input_value(e))
                key_select.classes("w-full")
                key_select.props(add=default_input_hint_text, remove="hide-bottom-space")
                with ui.row() as row:
                    row.classes("w-full items-center justify-between")
                    row.bind_visibility_from(key_select, target_name="value")
                    with ui.row() as inner_row:
                        inner_row.classes("items-center")
                        self.help = None
                        key = el.FInput(label="key", on_change=lambda e: self.key_changed(e.value), read_only=True)
                        key.bind_value_from(key_select)
                        with ui.button(icon="help"):
                            self.help = ui.tooltip("NA")
                    ui.button(icon="add", on_click=lambda key=key: self.add_key(key.value)).tooltip("Add Key")
            ui.separator()
            self._scroll = ui.scroll_area()
            self._scroll.classes("w-full h-[480px]")
        self._hydrate_keys()

    def _hydrate_keys(self):
        items = storage.answer(self.answer)
        section = items.get(self.type) if self.type is not None else None
        if isinstance(section, dict):
            for key, value in list(section.items()):
                if value is None or isinstance(value, dict):
                    continue
                if isinstance(value, list):
                    self.add_key(key, "[" + ",".join(str(v) for v in value if v is not None) + "]", validate=False, hydrating=True)
                elif isinstance(value, bool):
                    self.add_key(key, str(value).lower(), validate=False, hydrating=True)
                elif key in self.keys and self.keys[key].get("type") == "bool":
                    coerced = storage.coerce_bool(value)
                    self.add_key(key, str(coerced).lower() if isinstance(coerced, bool) else str(value), validate=False, hydrating=True)
                else:
                    self.add_key(key, str(value), validate=False, hydrating=True)

    def add_key(self, key: str, value: str = "", validate: bool = True, hydrating: bool = False):
        is_valid = self.key_valid(key) if validate else Setting.key_valid(self, key)
        if is_valid is True:
            with self._scroll:
                with ui.row() as key_row:
                    key_row.classes("w-full items-center justify-between")
                    with ui.row() as row:
                        row.classes("items-center")
                        if key in self.keys and "options" in self.keys[key]:
                            options = self.keys[key]["options"]
                            if value != "" and value not in self.keys[key]["options"]:
                                options.append(value)
                            on_select_change = lambda e, key=key: self.set_key(key, e.value) if e.value is not None else None
                            control = el.FSelect(
                                label=key,
                                options=options,
                                with_input=True,
                                new_value_mode="add-unique",
                                on_change=None if hydrating else on_select_change,
                            )
                        else:
                            on_input_change = lambda e, key=key: self.set_key(key, e.value)
                            control = el.FInput(
                                label=key,
                                password=True if key == "root-password" else False,
                                password_toggle_button=False,
                                on_change=None if hydrating else on_input_change,
                            )
                        self._elements[key] = {
                            "control": control,
                            "row": key_row,
                        }
                        if isinstance(control, el.FSelect):
                            if hydrating:
                                control.value = None if value == "" else value
                                control.on_value_change(on_select_change)
                            else:
                                control.value = self.keys[key]["options"][0] if value == "" else value
                        else:
                            control.value = value
                            if hydrating:
                                control.on_value_change(on_input_change)
                        if key in self.keys:
                            with ui.button(icon="help"):
                                ui.tooltip(self.keys[key]["description"])

                        async def open_edit_dialog(control: Union[el.FInput, el.FSelect]):
                            with ui.dialog() as dialog, el.Card():
                                with el.DBody(height="[90vh]", width="[90vw]"):
                                    with el.WColumn() as col:
                                        col.classes("w-full h-full")
                                        ui.label(control.label).classes("text-secondary text-h4")
                                        editor = ui.codemirror(control.value or "", language="JSON", theme="vscodeDark", on_change=lambda e: self.set_key(control.label, e.value))
                                        editor.classes("w-full h-full")
                                    with el.WRow() as row:
                                        row.classes("h-[40px]")
                                        el.DButton("Exit", on_click=lambda: dialog.submit("exit"))
                            await dialog
                            editor_value = editor.value or ""
                            if editor_value != (control.value or ""):
                                if isinstance(control, el.FSelect):
                                    if control.label in self.keys and self.keys[control.label].get("type") == "bool":
                                        section = storage.answer(self.answer).get(self.type)
                                        stored = section.get(control.label, False) if isinstance(section, dict) else False
                                        control.value = "true" if storage.coerce_bool(stored) is True else "false"
                                    else:
                                        if editor_value and editor_value not in control.options:
                                            control.options.append(editor_value)
                                        control.value = editor_value if editor_value else None
                                else:
                                    control.value = editor_value

                        ui.button(icon="edit", on_click=lambda _, control=control: open_edit_dialog(control)).tooltip("Open Editor")
                    ui.button(icon="remove", on_click=lambda _, key=key: self.remove_key(key)).tooltip("Remove")

    def key_valid(self, key: str) -> bool:
        if key is not None and key != "" and key not in self._elements.keys():
            return True
        return False

    def remove_key(self, key: str):
        if key not in self._elements:
            return
        self._scroll.remove(self._elements[key]["row"])
        del self._elements[key]
        answer_data = storage.answer(self.answer)
        if isinstance(answer_data.get(self.type), dict) and key in answer_data[self.type]:
            del answer_data[self.type][key]
            if len(answer_data[self.type]) == 0:
                del answer_data[self.type]

    def _is_string_only_key(self, key: str) -> bool:
        if self.type == "network.interface-name-pinning.mapping":
            return True
        if self.type in ("disk-setup", "network") and isinstance(key, str):
            return key.startswith("filter.") or ".filter." in key
        return False

    def set_key(self, key: str, value: Optional[str]):
        if value is None:
            value = ""
        stripped = value.strip()
        v: Any = ""
        if len(value) > 0:
            if self._is_string_only_key(key):
                v = value
            elif key in self.keys and "type" in self.keys[key]:
                key_type = self.keys[key]["type"]
                if key_type == "list" and len(stripped) >= 2 and stripped[0] == "[" and stripped[-1] == "]":
                    inner = stripped[1:-1].strip()
                    if not inner:
                        v = []
                    else:
                        l = inner.replace('"', "").replace("'", "").split(",")
                        v = [item.strip() for item in l]
                elif key_type == "int":
                    try:
                        v = int(stripped)
                    except ValueError:
                        v = value
                elif key_type == "bool":
                    coerced = storage.coerce_bool(value)
                    v = coerced if isinstance(coerced, bool) else False
                else:
                    v = value
            else:
                if len(stripped) >= 2 and stripped[0] == "[" and stripped[-1] == "]":
                    inner = stripped[1:-1].strip()
                    if not inner:
                        v = []
                    else:
                        l = inner.replace('"', "").replace("'", "").split(",")
                        v = [item.strip() for item in l]
                elif value.isascii() and value.isdigit():
                    v = int(value)
                elif stripped.lower() in ("true", "false"):
                    v = stripped.lower() == "true"
                else:
                    v = value
        elif key in self.keys and self.keys[key].get("type") == "bool":
            v = False
        answer_data = storage.answer(self.answer)
        if not isinstance(answer_data.get(self.type), dict):
            answer_data[self.type] = {}
        answer_data[self.type][key] = v

    def key_changed(self, value: str):
        if self.help is not None:
            if value in self.keys:
                self.help.text = self.keys[value]["description"]
            else:
                self.help.text = "NA"


class Global(Setting):
    def __init__(self, answer: str) -> None:
        keys = {
            "keyboard": {
                "description": "The keyboard layout with the following possible options",
                "options": [
                    "de",
                    "de-ch",
                    "dk",
                    "en-gb",
                    "en-us",
                    "es",
                    "fi",
                    "fr",
                    "fr-be",
                    "fr-ca",
                    "fr-ch",
                    "hu",
                    "is",
                    "it",
                    "jp",
                    "lt",
                    "mk",
                    "nl",
                    "no",
                    "pl",
                    "pt",
                    "pt-br",
                    "se",
                    "si",
                    "tr",
                ],
            },
            "country": {"description": "The country code in the two letter variant. For example, at, us or fr."},
            "fqdn": {"description": "The fully qualified domain name of the host. The domain part will be used as the search domain."},
            "fqdn.source": {
                "description": "Must be set to 'from-dhcp'. Retrieves the host name (option 12) and, if available, domain name (option 15) from the DHCP lease configuration. In this mode, the DHCP server must provide a host name, otherwise the installation will fail.",
                "options": ["from-dhcp"],
            },
            "fqdn.domain": {"description": " Fallback (search) domain name to use if the DHCP server does not provide one."},
            "mailto": {"description": "The default email address for the user root."},
            "timezone": {"description": "The timezone in tzdata format. For example, Europe/Vienna or America/New_York."},
            "root-password": {"description": "The password for the root user.", "type": "str"},
            "root-password-hashed": {
                "description": "The pre-hashed password for the root user, which will be written verbatim to /etc/passwd. May be used instead of root-password and can be generated using the mkpasswd tool, for example.",
                "type": "str",
            },
            "root-ssh-keys": {"description": "Optional. SSH public keys to add to the root users authorized_keys file after the installation."},
            "reboot-on-error": {
                "description": "If set to true, the installer will reboot automatically when an error is encountered. The default behavior is to wait to give the administrator a chance to investigate why the installation failed.",
                "type": "bool",
                "options": ["true", "false"],
            },
            "reboot-mode": {
                "description": "Optional. Specifies whether the target machine should be rebooted or powered off after a successful installation. Options are reboot (default) and power-off.",
                "options": ["reboot", "power-off"],
            },
        }
        super().__init__(answer, type="global", keys=keys)

    def key_valid(self, key: str) -> bool:
        if super().key_valid(key) is True:
            if key.startswith("fqdn.") and "fqdn" in self._elements.keys():
                el.Notification(f"Can not add {key} when fqdn is utilized!", type="negative", timeout=5)
                return False
            elif key == "fqdn" and any(k.startswith("fqdn.") for k in self._elements.keys()):
                el.Notification("Can not add fqdn when fqdn.source or fqdn.domain is utilized!", type="negative", timeout=5)
                return False
            elif key == "root-password" and "root-password-hashed" in self._elements.keys():
                el.Notification("Can not add root-password when root-password-hashed is utilized!", type="negative", timeout=5)
                return False
            elif key == "root-password-hashed" and "root-password" in self._elements.keys():
                el.Notification("Can not add root-password-hashed when root-password is utilized!", type="negative", timeout=5)
                return False
            return True
        return False


class Network(Setting):
    def __init__(self, answer: str) -> None:
        keys = {
            "source": {"description": "Where to source the static network configuration from. This can be from-dhcp or from-answer.", "options": ["from-dhcp", "from-answer"]},
            "cidr": {"description": "The IP address in CIDR notation. For example, 192.168.1.10/24."},
            "dns": {"description": "The IP address of the DNS server."},
            "gateway": {"description": "The IP address of the default gateway."},
            "filter.ID_NET_NAME_MAC": {"description": "Filter against the ID_NET_NAME_MAC property to select the network card. See filters."},
        }
        super().__init__(answer, type="network", keys=keys)


class Disk(Setting):
    def __init__(self, answer: str) -> None:
        keys = {
            "filesystem": {"description": "One of the following options: ext4, xfs, zfs, or btrfs.", "options": ["ext4", "xfs", "zfs", "btrfs"]},
            "disk-list": {"description": 'List of disks to use. Useful if you are sure about the disk names. For example: disk-list = ["sda", "sdb"].'},
            "filter": {"description": "Filter against UDEV properties to select the disks for the installation. See filters."},
            "filter-match": {
                "description": 'Can be "any" or "all". Decides if a match of any filter is enough of if all filters need to match for a disk to be selected. Default is "any".',
                "options": ["any", "all"],
            },
            "zfs.raid": {
                "description": "The RAID level that should be used. Options are raid0, raid1, raid10, raidz-1, raidz-2, or raidz-3.",
                "options": ["raid0", "raid1", "raid10", "raidz-1", "raidz-2", "raidz-3"],
            },
            "zfs.ashift": {
                "description": "Defines the ashift value for the created pool. The ashift needs to be set at least to the sector-size of the underlying disks (2 to the power of ashift is the sector-size), or any disk which might be put in the pool (for example the replacement of a defective disk)."
            },
            "zfs.arc-max": {
                "description": "Defines the maximum size the ARC can grow to and thus limits the amount of memory ZFS will use. See also the section on how to limit ZFS memory usage for more details."
            },
            "zfs.checksum": {"description": "Defines which checksumming algorithm should be used for rpool."},
            "zfs.compress": {"description": "Defines whether compression is enabled for rpool."},
            "zfs.copies": {
                "description": "Defines the copies parameter for rpool. Check the zfs(8) manpage for the semantics, and why this does not replace redundancy on disk-level."
            },
            "zfs.hdsize": {
                "description": "Defines the total hard disk size to be used. This is useful to save free space on the hard disk(s) for further partitioning (for example to create a swap-partition). hdsize is only honored for bootable disks, that is only the first disk or mirror for RAID0, RAID1 or RAID10, and all disks in RAID-Z[123]."
            },
            "lvm.hdsize": {
                "description": "Defines the total hard disk size to be used. This way you can reserve free space on the hard disk for further partitioning (for example for an additional PV and VG on the same hard disk that can be used for LVM storage)."
            },
            "lvm.swapsize": {
                "description": "Defines the size of the swap volume. The default is the size of the installed memory, minimum 4 GB and maximum 8 GB. The resulting value cannot be greater than hdsize/8."
            },
            "lvm.maxroot": {
                "description": "Defines the maximum size of the root volume, which stores the operation system. The maximum limit of the root volume size is hdsize/4."
            },
            "lvm.maxvz": {
                "description": "Defines the maximum size of the data volume. The actual size of the data volume is: datasize = hdsize - rootsize - swapsize - minfree Where datasize cannot be bigger than maxvz."
            },
            "lvm.minfree": {
                "description": "Defines the amount of free space that should be left in the LVM volume group pve. With more than 128GB storage available, the default is 16GB, otherwise hdsize/8 will be used."
            },
            "btrfs.raid": {
                "description": "The RAID level that should be used. Options are raid0, raid1, and raid10",
                "options": ["raid0", "raid1", "raid10"],
            },
            "btrfs.hdsize": {"description": ""},
            "btrfs.compress": {
                "description": "The compression type to use. Possible options are on, off, zlib, lzo and zstd. Defaults to off. See also the btrfs(5) manpage.",
                "options": ["on", "off", "zlib", "lzo", "zstd"],
            },
        }
        super().__init__(answer, type="disk-setup", keys=keys)

    def key_valid(self, key: str) -> bool:
        if super().key_valid(key) is True:
            if "filter" in key and "disk-list" in self._elements.keys():
                el.Notification(f"Can not add {key} when disk-list is utilized!", type="negative", timeout=5)
                return False
            elif key == "disk-list" and any("filter" in k for k in self._elements.keys()):
                el.Notification("Can not add disk-list when a filter is utilized!", type="negative", timeout=5)
                return False
            return True
        return False


class PostInstallWebhook(Setting):
    def __init__(self, answer: str) -> None:
        keys = {
            "url": {"description": "The URL the information about the installed system should be sent to as HTTP POST request."},
            "cert-fingerprint": {"description": "Optional. SHA256 certificate fingerprint if certificate pinning should be used."},
        }
        super().__init__(answer, type="post-installation-webhook", keys=keys)


class FirstBootHook(Setting):
    def __init__(self, answer: str) -> None:
        keys = {
            "source": {
                "description": "Where to source the executable for running at first boot from. It can either be from-iso or from-url.",
                "options": ["from-iso", "from-url"],
            },
            "ordering": {
                "description": "Optional. At what stage of the boot to run the hook. It can be one of before-network, network-online or fully-up.",
                "options": ["before-network", "network-online", "fully-up"],
            },
            "url": {"description": 'Required when source = "from-url". The URL of the executable file to download.'},
            "cert-fingerprint": {"description": "Optional. SHA256 certificate fingerprint if certificate pinning should be used for the download of the executable file."},
        }
        super().__init__(answer, type="first-boot", keys=keys)


class NetworkInterfacePinning(Setting):
    def __init__(self, answer: str) -> None:
        super().__init__(answer, type="network.interface-name-pinning.mapping")

    def keys_controls(self):
        def control_pinning(enabled: bool):
            answer_data = storage.answer(self.answer)
            if enabled is True:
                if not isinstance(answer_data.get("network.interface-name-pinning"), dict):
                    answer_data["network.interface-name-pinning"] = {}
                answer_data["network.interface-name-pinning"]["enabled"] = True
            else:
                if "network.interface-name-pinning" in answer_data:
                    del answer_data["network.interface-name-pinning"]

        with ui.column() as col:
            col.classes("w-[560px] items-center")
            with ui.card() as card:
                card.classes("w-full")
                pinning_cfg = storage.answer(self.answer).get("network.interface-name-pinning")
                enabled = storage.coerce_bool(pinning_cfg.get("enabled", False)) if isinstance(pinning_cfg, dict) else False
                ui.checkbox(
                    text="Enable",
                    value=enabled is True,
                    on_change=lambda e: control_pinning(e.value),
                )
                with ui.row() as row:
                    row.classes("w-full items-center justify-between")
                    with ui.row() as row:
                        row.classes("items-center")
                        self.help = None
                        key = el.FInput(label="MAC", on_change=lambda e: self.key_changed(e.value))
                    ui.button(icon="add", on_click=lambda key=key: self.add_key(key.value)).tooltip("Add MAC")
            ui.separator()
            self._scroll = ui.scroll_area()
            self._scroll.classes("w-full h-[480px]")
        self._hydrate_keys()

import mylogging
import logging

logger = logging.getLogger(__name__)
from typing import Any, Dict
import json
import os
import shlex
import sys
import tomlkit

_venv_bin = os.path.dirname(sys.executable)
if _venv_bin and _venv_bin not in os.environ.get("PATH", "").split(os.pathsep):
    os.environ["PATH"] = _venv_bin + (os.pathsep + os.environ["PATH"] if os.environ.get("PATH") else "")

os.environ.setdefault("NICEGUI_STORAGE_PATH", "data")
if not os.path.exists("data"):
    logger.warning("Could not find 'data' directory, verify bind mounts.")
    if os.path.exists(".nicegui"):
        logger.warning("Creating 'data' directory symlink.")
        os.symlink(".nicegui", "data", target_is_directory=True)
    else:
        logger.warning("Creating 'data' directory, settings will not be persistent.")
        os.makedirs("data")
else:
    logger.warning("Found 'data' directory.")

if not os.path.exists("data/playbooks"):
    os.makedirs("data/playbooks")

if not os.path.exists("data/files"):
    os.makedirs("data/files")

from fastapi import Request
from fastapi.responses import PlainTextResponse
from nicegui import app, Client, ui  # type: ignore

if os.path.isdir("static"):
    app.add_static_files("/static", "static")
app.add_static_files("/files", "data/files")


@ui.page("/", response_timeout=30)
# async def page(client: Client) -> None:
def page() -> None:
    ui.card.default_style("max-width: none")
    ui.card.default_props("flat bordered")
    ui.input.default_props("outlined dense hide-bottom-space")
    ui.button.default_props("outline dense")
    ui.select.default_props("outlined dense dense-options")
    ui.checkbox.default_props("dense")
    ui.stepper.default_props("flat")
    ui.stepper.default_classes("full-size-stepper")

    import autopve.elements as el
    from autopve.drawer import Drawer
    from autopve.content import Content

    ui.add_head_html('<link href="static/xterm.css" rel="stylesheet">')
    el.load_element_css()
    ui.colors(
        primary=el.orange,
        secondary=el.orange,
        accent=el.orange,
        dark=el.dark,
        positive="#21BA45",
        negative="#C10015",
        info="#5C8984",
        warning="#F2C037",
    )
    content = Content()
    drawer = Drawer(content.selected, content.hide)
    drawer.build()


@app.post("/answer")
async def post_answer(request: Request) -> PlainTextResponse:
    import autopve.elements as el
    from autopve import storage
    from autopve.tabs import history

    def response(answer: str, system_info: Dict[str, Any], data: Dict[str, Any]):
        # Autopve-internal matching keys never belong in the Proxmox answer.
        data.pop("must_contain", None)
        data.pop("must_not_contain", None)
        storage.normalize_answer(data)
        nested = storage.nested_answer(data)
        storage.normalize_answer(nested)
        toml_fixed = tomlkit.dumps(storage.nested_answer(nested))
        r = history.AnswerRequest(answer=answer, response=toml_fixed, system_info=system_info)
        history.Answer.add_history(r)
        history.update_grids()
        for client in Client.instances.values():
            if not client.has_socket_connection:
                continue
            with client:
                el.Notification(f"New answer request from {r.name} served by {r.answer}!", type="positive", timeout=15)
        return PlainTextResponse(toml_fixed)

    system_info = await request.json()
    system_info_raw = json.dumps(system_info)
    default_data = storage.answer("Default", copy=True)
    answers = list(storage.answers.keys())
    if "Default" in answers:
        answers.remove("Default")
    for answer in answers:
        answer_data = storage.answer(answer, copy=True)
        match = False
        must_contain = answer_data.get("must_contain")
        if isinstance(must_contain, list):
            for entry in must_contain:
                if isinstance(entry, str) and entry.strip() != "" and entry in system_info_raw:
                    match = True
        must_not_contain = answer_data.get("must_not_contain")
        if isinstance(must_not_contain, list):
            for entry in must_not_contain:
                if isinstance(entry, str) and entry.strip() != "" and entry in system_info_raw:
                    match = False
        if match is True:
            answer_data.pop("must_contain", None)
            answer_data.pop("must_not_contain", None)
            default_data.pop("must_contain", None)
            default_data.pop("must_not_contain", None)
            if isinstance(default_data.get("global"), dict):
                storage.resolve_fqdn_conflict(default_data["global"])
            if isinstance(answer_data.get("global"), dict):
                storage.resolve_fqdn_conflict(answer_data["global"])
            merged = storage.nested_answer(default_data)
            child_nested = storage.nested_answer(answer_data)
            if isinstance(merged.get("global"), dict) and isinstance(child_nested.get("global"), dict):
                default_global = merged["global"]
                child_global = child_nested["global"]
                if "fqdn" in child_global:
                    child_fqdn = child_global["fqdn"]
                    default_fqdn = default_global.get("fqdn")
                    if isinstance(child_fqdn, dict):
                        if storage.has_value(child_fqdn):
                            if not isinstance(default_fqdn, dict):
                                default_global.pop("fqdn", None)
                        elif storage.has_value(default_fqdn):
                            child_global.pop("fqdn", None)
                    elif isinstance(child_fqdn, str) and child_fqdn.strip():
                        if isinstance(default_fqdn, dict):
                            default_global.pop("fqdn", None)
                    elif storage.has_value(default_fqdn):
                        child_global.pop("fqdn", None)
                if storage.has_value(child_global.get("root-password")):
                    default_global.pop("root-password-hashed", None)
                elif "root-password" in child_global and storage.has_value(default_global.get("root-password-hashed")):
                    child_global.pop("root-password", None)
                if storage.has_value(child_global.get("root-password-hashed")):
                    default_global.pop("root-password", None)
                elif "root-password-hashed" in child_global and storage.has_value(default_global.get("root-password")):
                    child_global.pop("root-password-hashed", None)
            if isinstance(merged.get("network"), dict) and isinstance(child_nested.get("network"), dict):
                default_net = merged["network"]
                child_net = child_nested["network"]
                if "source" in child_net and not storage.has_value(child_net.get("source")) and storage.has_value(default_net.get("source")):
                    child_net.pop("source", None)
                default_pinning = default_net.get("interface-name-pinning")
                child_pinning = child_net.get("interface-name-pinning")
                if (
                    isinstance(default_pinning, dict)
                    and isinstance(child_pinning, dict)
                    and storage.coerce_bool(default_pinning.get("enabled")) is not True
                    and storage.coerce_bool(child_pinning.get("enabled")) is True
                ):
                    default_pinning.pop("mapping", None)
            if isinstance(merged.get("disk-setup"), dict) and isinstance(child_nested.get("disk-setup"), dict):
                default_disk = merged["disk-setup"]
                child_disk = child_nested["disk-setup"]
                for section in (default_disk, child_disk):
                    if "disk_list" in section:
                        if "disk-list" not in section or (
                            not storage.has_value(section.get("disk-list")) and storage.has_value(section["disk_list"])
                        ):
                            section["disk-list"] = section["disk_list"]
                        del section["disk_list"]
                child_has_filter = storage.has_value(child_disk.get("filter"))
                child_has_disk_list = storage.has_value(child_disk.get("disk-list"))
                if child_has_filter:
                    default_disk.pop("disk-list", None)
                elif "filter" in child_disk and storage.has_value(default_disk.get("disk-list")):
                    child_disk.pop("filter", None)
                if child_has_disk_list:
                    default_disk.pop("filter", None)
                    default_disk.pop("filter-match", None)
                elif "disk-list" in child_disk and storage.has_value(default_disk.get("filter")):
                    child_disk.pop("disk-list", None)
                new_fs = child_disk.get("filesystem")
                if isinstance(new_fs, str) and new_fs.strip():
                    if new_fs != default_disk.get("filesystem"):
                        if new_fs != "zfs":
                            default_disk.pop("zfs", None)
                        if new_fs != "btrfs":
                            default_disk.pop("btrfs", None)
                        if new_fs not in ("ext4", "xfs"):
                            default_disk.pop("lvm", None)
                elif "filesystem" in child_disk and storage.has_value(default_disk.get("filesystem")):
                    child_disk.pop("filesystem", None)
            storage.merge_nested(merged, child_nested, override_tables=True, preserve_nonempty=True)
            return response(answer, system_info, merged)
    return response("Default", system_info, default_data)


@app.post("/playbook/{name}")
async def post_playbook(request: Request, name: str):
    import autopve.elements as el
    from autopve import storage
    from autopve.tabs import history
    from autopve.interfaces import cli

    system_info = await request.json()
    cli_instance = cli.Cli()
    playbook_request = history.PlaybookRequest(playbook=name, cli=cli_instance, system_info=system_info)
    if name not in storage.playbooks():
        return PlainTextResponse(f"Playbook '{name}' not found", status_code=404)
    system_info = {"system_info": system_info}
    playbook_path = shlex.quote(f"data/playbooks/{name}/playbook.yaml")
    inventory_path = shlex.quote(f"data/playbooks/{name}/inventory.yaml")
    system_info_arg = shlex.quote(json.dumps(system_info))
    command = f"ansible-playbook {playbook_path} -i {inventory_path} --private-key data/id_rsa -e {system_info_arg}"
    await cli_instance.execute(command, wait=False, env={"ANSIBLE_CONFIG": f"data/playbooks/{name}/ansible.cfg"})
    history.Playbook.add_history(playbook_request)
    history.update_grids()
    for client in Client.instances.values():
        if not client.has_socket_connection:
            continue
        with client:
            el.Notification(f"New playbook request '{name}' executed!", type="positive", timeout=15)
    return PlainTextResponse("done")


if __name__ in {"__main__", "__mp_main__"}:
    from autopve import logo

    app.on_startup(lambda: print(f"Starting autopve, bound to the following addresses {', '.join(app.urls)}.", flush=True))
    ui.run(title="autopve", favicon=logo.logo, dark=True, reload=False, show=False, show_welcome_message=False)

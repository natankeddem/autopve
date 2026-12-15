import mylogging
import logging

logger = logging.getLogger(__name__)
from typing import Any, Dict
import json
import os
import shlex
import tomlkit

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
        storage.normalize_answer(data)
        # Autopve-internal matching keys never belong in the Proxmox answer.
        data.pop("must_contain", None)
        data.pop("must_not_contain", None)
        toml_fixed = tomlkit.dumps(storage.nested_answer(data))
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
                if isinstance(entry, str) and len(entry) > 0 and entry in system_info_raw:
                    match = True
        must_not_contain = answer_data.get("must_not_contain")
        if isinstance(must_not_contain, list):
            for entry in must_not_contain:
                if isinstance(entry, str) and len(entry) > 0 and entry in system_info_raw:
                    match = False
        if match is True:
            if isinstance(default_data.get("global"), dict) and isinstance(answer_data.get("global"), dict):
                default_global = default_data["global"]
                child_global = dict(answer_data["global"])
                child_fqdn_dotted = [k for k in child_global if k.startswith("fqdn.")]
                child_has_dynamic_fqdn = any(child_global.get(k) for k in child_fqdn_dotted) or (
                    isinstance(child_global.get("fqdn"), dict) and any(child_global["fqdn"].values())
                )
                default_has_dynamic_fqdn = any(k.startswith("fqdn.") for k in default_global) or isinstance(default_global.get("fqdn"), dict)
                if child_has_dynamic_fqdn:
                    default_global.pop("fqdn", None)
                elif child_fqdn_dotted and default_global.get("fqdn") and not isinstance(default_global.get("fqdn"), dict):
                    for key in child_fqdn_dotted:
                        child_global.pop(key, None)
                if isinstance(child_global.get("fqdn"), str) and child_global["fqdn"]:
                    for key in list(default_global.keys()):
                        if key.startswith("fqdn.") or (key == "fqdn" and isinstance(default_global[key], dict)):
                            del default_global[key]
                elif "fqdn" in child_global and not child_global["fqdn"] and default_has_dynamic_fqdn:
                    child_global.pop("fqdn", None)
                if child_global.get("root-password"):
                    default_global.pop("root-password-hashed", None)
                elif "root-password" in child_global and default_global.get("root-password-hashed"):
                    child_global.pop("root-password")
                if child_global.get("root-password-hashed"):
                    default_global.pop("root-password", None)
                elif "root-password-hashed" in child_global and default_global.get("root-password"):
                    child_global.pop("root-password-hashed")
                answer_data["global"] = child_global
            if isinstance(default_data.get("disk-setup"), dict) and isinstance(answer_data.get("disk-setup"), dict):
                default_disk = default_data["disk-setup"]
                child_disk = dict(answer_data["disk-setup"])
                if "disk_list" in default_disk:
                    if "disk-list" not in default_disk:
                        default_disk["disk-list"] = default_disk["disk_list"]
                    del default_disk["disk_list"]
                if "disk_list" in child_disk:
                    if "disk-list" not in child_disk:
                        child_disk["disk-list"] = child_disk["disk_list"]
                    del child_disk["disk_list"]
                child_filters = [k for k in child_disk if k == "filter" or k.startswith("filter.")]
                if child_filters:
                    default_disk.pop("disk-list", None)
                if "disk-list" in child_disk:
                    for key in list(default_disk.keys()):
                        if key == "filter" or key == "filter-match" or key.startswith("filter."):
                            del default_disk[key]
                new_fs = child_disk.get("filesystem")
                if new_fs and new_fs != default_disk.get("filesystem"):
                    for key in list(default_disk.keys()):
                        if (
                            (new_fs != "zfs" and (key == "zfs" or key.startswith("zfs.")))
                            or (new_fs != "btrfs" and (key == "btrfs" or key.startswith("btrfs.")))
                            or (new_fs not in ("ext4", "xfs") and (key == "lvm" or key.startswith("lvm.")))
                        ):
                            del default_disk[key]
                answer_data["disk-setup"] = child_disk
            answer_data.pop("must_contain", None)
            answer_data.pop("must_not_contain", None)
            default_data.pop("must_contain", None)
            default_data.pop("must_not_contain", None)
            merged = storage.nested_answer(default_data)
            child_nested = storage.nested_answer(answer_data)
            storage.merge_nested(merged, child_nested, override_tables=True)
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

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
    app.add_static_files("/static", "static")
    el.load_element_css()
    app.add_static_files("/files", "data/files")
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
        global_data = data.get("global")
        if isinstance(global_data, dict) and "root-password" in global_data and "root-password-hashed" in global_data:
            if global_data["root-password-hashed"]:
                del global_data["root-password"]
            else:
                del global_data["root-password-hashed"]
        network_data = data.get("network")
        network_source = network_data.get("source") if isinstance(network_data, dict) else None
        if network_source is None:
            network_source = data.get("network.source")
        if network_source == "from-dhcp":
            if isinstance(network_data, dict):
                for key in ("cidr", "dns", "gateway", "filter-match"):
                    network_data.pop(key, None)
                for key in list(network_data):
                    if key == "filter" or key.startswith("filter.") or key == "vlan" or key.startswith("vlan."):
                        del network_data[key]
            forbidden_network = ("cidr", "dns", "gateway", "filter", "vlan")
            for key in list(data):
                if not isinstance(key, str) or not key.startswith("network."):
                    continue
                leaf = key[len("network."):]
                if leaf == "filter-match" or any(leaf == name or leaf.startswith(name + ".") for name in forbidden_network):
                    del data[key]
        for section in ["global", "network", "first-boot", "network.interface-name-pinning", "network.interface-name-pinning.mapping", "post-installation-webhook", "disk-setup"]:
            if section in data and len(data[section]) == 0:
                del data[section]
        tomls = tomlkit.dumps(data)
        toml_fixed = ""
        for line in tomls.splitlines():
            if len(line) > 0 and ((line[0] == '"' and line.split("=")[0].count(".") > 0) or (line[:2] == '["')):
                line = line.replace('"', "", 2)
            toml_fixed = toml_fixed + line + "\n"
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
        if "must_contain" in answer_data:
            for entry in answer_data["must_contain"]:
                if len(entry) > 0 and entry in system_info_raw:
                    match = True
        if "must_not_contain" in answer_data:
            for entry in answer_data["must_not_contain"]:
                if len(entry) > 0 and entry in system_info_raw:
                    match = False
        if match is True:
            if "global" in default_data and "global" in answer_data:
                child_global = dict(answer_data["global"])
                if any(k.startswith("fqdn.") for k in child_global):
                    default_data["global"].pop("fqdn", None)
                if "fqdn" in child_global:
                    for key in list(default_data["global"].keys()):
                        if key.startswith("fqdn."):
                            del default_data["global"][key]
                if child_global.get("root-password"):
                    default_data["global"].pop("root-password-hashed", None)
                elif "root-password" in child_global and default_data["global"].get("root-password-hashed"):
                    child_global.pop("root-password")
                if child_global.get("root-password-hashed"):
                    default_data["global"].pop("root-password", None)
                elif "root-password-hashed" in child_global and default_data["global"].get("root-password"):
                    child_global.pop("root-password-hashed")
                default_data["global"].update(child_global)
            elif "global" not in default_data and "global" in answer_data:
                default_data["global"] = answer_data["global"]
            if "network" in default_data and "network" in answer_data:
                default_data["network"].update(answer_data["network"])
            elif "network" not in default_data and "network" in answer_data:
                default_data["network"] = answer_data["network"]
            if "network.interface-name-pinning" in default_data and "network.interface-name-pinning" in answer_data:
                default_data["network.interface-name-pinning"].update(answer_data["network.interface-name-pinning"])
            elif "network.interface-name-pinning" not in default_data and "network.interface-name-pinning" in answer_data:
                default_data["network.interface-name-pinning"] = answer_data["network.interface-name-pinning"]
            if "network.interface-name-pinning.mapping" in default_data and "network.interface-name-pinning.mapping" in answer_data:
                default_data["network.interface-name-pinning.mapping"].update(answer_data["network.interface-name-pinning.mapping"])
            elif "network.interface-name-pinning.mapping" not in default_data and "network.interface-name-pinning.mapping" in answer_data:
                default_data["network.interface-name-pinning.mapping"] = answer_data["network.interface-name-pinning.mapping"]
            if "first-boot" in default_data and "first-boot" in answer_data:
                default_data["first-boot"].update(answer_data["first-boot"])
            elif "first-boot" not in default_data and "first-boot" in answer_data:
                default_data["first-boot"] = answer_data["first-boot"]
            if "post-installation-webhook" in default_data and "post-installation-webhook" in answer_data:
                default_data["post-installation-webhook"].update(answer_data["post-installation-webhook"])
            elif "post-installation-webhook" not in default_data and "post-installation-webhook" in answer_data:
                default_data["post-installation-webhook"] = answer_data["post-installation-webhook"]
            if "disk-setup" in default_data and "disk-setup" in answer_data:
                child_disk = dict(answer_data["disk-setup"])
                child_filters = [k for k in child_disk if k == "filter" or k.startswith("filter.")]
                if child_filters:
                    default_data["disk-setup"].pop("disk-list", None)
                    default_data["disk-setup"].pop("disk_list", None)
                if "disk-list" in child_disk or "disk_list" in child_disk:
                    for key in list(default_data["disk-setup"].keys()):
                        if key == "filter" or key == "filter-match" or key.startswith("filter."):
                            del default_data["disk-setup"][key]
                new_fs = child_disk.get("filesystem")
                if new_fs and new_fs != default_data["disk-setup"].get("filesystem"):
                    for key in list(default_data["disk-setup"].keys()):
                        if (
                            (new_fs != "zfs" and key.startswith("zfs."))
                            or (new_fs != "btrfs" and key.startswith("btrfs."))
                            or (new_fs not in ("ext4", "xfs") and key.startswith("lvm."))
                        ):
                            del default_data["disk-setup"][key]
                default_data["disk-setup"].update(child_disk)
                if ("disk-list" in default_data["disk-setup"] or "disk_list" in default_data["disk-setup"]) and not any(
                    k == "filter" or k.startswith("filter.") for k in default_data["disk-setup"]
                ):
                    default_data["disk-setup"].pop("filter-match", None)
            elif "disk-setup" not in default_data and "disk-setup" in answer_data:
                default_data["disk-setup"] = answer_data["disk-setup"]
            return response(answer, system_info, default_data)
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

import asyncio
import io
import tomllib
from types import SimpleNamespace

from nicegui import ui
from nicegui.elements.upload_files import SmallFileUpload
from nicegui.events import UploadEventArguments

from autopve.content import Content
from autopve.drawer import Drawer
from autopve.interfaces.cli import Cli
from autopve.tabs.history import Answer, AnswerRequest, Playbook, PlaybookRequest
from autopve.tabs.settings import Disk, Global, Network, NetworkInterfacePinning, PostInstallWebhook
from tests.conftest import FakeRequest


async def test_drawer_file_upload_overwrite_and_sanitization(isolated_env, nicegui_client):
    tmp_path = isolated_env["tmp_path"]
    storage = isolated_env["storage"]

    with nicegui_client:
        drawer = Drawer(None, lambda: None)
        drawer.build()
        upload_el = [e for e in nicegui_client.elements.values() if isinstance(e, ui.upload)][0]

        async def trigger_upload(name: str, payload: bytes):
            ev = UploadEventArguments(sender=upload_el, client=nicegui_client, file=SmallFileUpload(name, "text/plain", payload))
            for fn in upload_el._upload_handlers:
                res = fn(ev)
                if asyncio.iscoroutine(res):
                    await res

        # Initial upload
        await trigger_upload("first-boot.sh", b"#!/bin/bash\necho v1\n")
        assert (tmp_path / "data" / "files" / "first-boot.sh").read_bytes() == b"#!/bin/bash\necho v1\n"
        assert [r["name"] for r in drawer._files_table.rows] == ["first-boot.sh"]

        # Overwrite existing file without duplicating table rows
        await trigger_upload("first-boot.sh", b"#!/bin/bash\necho v2\n")
        assert (tmp_path / "data" / "files" / "first-boot.sh").read_bytes() == b"#!/bin/bash\necho v2\n"
        assert [r["name"] for r in drawer._files_table.rows] == ["first-boot.sh"]

        # Path-traversal filename stays inside data/files/
        await trigger_upload("../../escape.sh", b"safe\n")
        assert (tmp_path / "data" / "files" / "escape.sh").read_bytes() == b"safe\n"
        assert not (tmp_path / "escape.sh").exists()

        # Windows fakepath filename strips backslash path components
        await trigger_upload(r"C:\fakepath\win-script.sh", b"win\n")
        assert (tmp_path / "data" / "files" / "win-script.sh").read_bytes() == b"win\n"
        assert "win-script.sh" in [r["name"] for r in drawer._files_table.rows]

        # Special/invalid filenames (., .., NUL) are rejected and still reset upload widget
        reset_calls = 0
        orig_reset = upload_el.reset

        def counted_reset():
            nonlocal reset_calls
            reset_calls += 1
            return orig_reset()

        upload_el.reset = counted_reset
        await trigger_upload("..", b"bad")
        await trigger_upload("bad\x00name.sh", b"bad")
        assert reset_calls == 2
        assert storage.mk_file(".", b"bad") is False
        assert storage.mk_file("..", b"bad") is False
        assert storage.mk_file("bad\x00name.sh", b"bad") is False

        # Directory collision returns False, does not add row, and still resets upload widget
        (tmp_path / "data" / "files" / "subdir").mkdir()
        assert storage.mk_file("subdir", b"data") is False
        await trigger_upload("subdir", b"data")
        assert reset_calls == 3
        assert "subdir" not in [r["name"] for r in drawer._files_table.rows]
        assert "subdir" not in storage.files()

        # Upload read exception notifies and still resets upload widget
        class FailingUpload:
            name = "boom.sh"

            async def read(self):
                raise RuntimeError("disk error")

        fail_ev = UploadEventArguments(sender=upload_el, client=nicegui_client, file=FailingUpload())
        for fn in upload_el._upload_handlers:
            res = fn(fail_ev)
            if asyncio.iscoroutine(res):
                await res
        assert reset_calls == 4
        assert "boom.sh" not in [r["name"] for r in drawer._files_table.rows]

        # Stream & memoryview compatibility in storage.mk_file
        assert storage.mk_file("stream.txt", io.BytesIO(b"streamed")) is True
        assert (tmp_path / "data" / "files" / "stream.txt").read_bytes() == b"streamed"
        assert storage.mk_file("mem.bin", memoryview(b"membytes")) is True
        assert (tmp_path / "data" / "files" / "mem.bin").read_bytes() == b"membytes"

        # rm_file refuses path traversal and directories, removes normal files
        outside = tmp_path / "data" / "outside.txt"
        outside.write_text("keep")
        assert storage.mk_file("outside.txt", b"inside") is True
        assert storage.rm_file("../outside.txt") is False
        assert outside.exists()
        assert (tmp_path / "data" / "files" / "outside.txt").exists()
        assert storage.rm_file("subdir") is False
        assert (tmp_path / "data" / "files" / "subdir").is_dir()
        assert storage.rm_file("mem.bin") is True
        assert not (tmp_path / "data" / "files" / "mem.bin").exists()

        # files() returns empty list if data/files is missing, and mk_file recreates it
        import shutil

        shutil.rmtree(tmp_path / "data" / "files")
        assert storage.files() == []
        assert storage.mk_file("recreated.txt", b"ok") is True
        assert storage.files() == ["recreated.txt"]


def test_global_and_disk_key_validation(isolated_env, nicegui_client):
    storage = isolated_env["storage"]
    storage.answers["StaticHost"] = {"global": {"fqdn": "pve1.lab.local", "root-password": "secret"}}
    storage.answers["DhcpHost"] = {"global": {"fqdn.source": "from-dhcp", "root-password-hashed": "$6$hash"}}
    storage.answers["DiskFilter"] = {"disk-setup": {"filter.ID_SERIAL": "NVME*"}}

    with nicegui_client:
        g_static = Global(answer="StaticHost")
        assert g_static.key_valid("fqdn.source") is False
        assert g_static.key_valid("fqdn.domain") is False
        assert g_static.key_valid("root-password-hashed") is False
        assert g_static.key_valid("mailto") is True

        g_dhcp = Global(answer="DhcpHost")
        assert g_dhcp.key_valid("fqdn") is False
        assert g_dhcp.key_valid("fqdn.domain") is True
        assert g_dhcp.key_valid("root-password") is False

        d_default = Disk(answer="Default")
        assert d_default.key_valid("filter.ID_SERIAL") is False
        d_filter = Disk(answer="DiskFilter")
        assert d_filter.key_valid("disk-list") is False

        # Legacy answers containing conflicting keys still render all saved keys
        # so upgrading users can see and remove stale entries, while new conflicting
        # additions remain blocked.
        storage.answers["LegacyGlobalConflict"] = {
            "global": {
                "fqdn": "stale.local",
                "fqdn.source": "from-dhcp",
                "root-password": "plain",
                "root-password-hashed": "$6$hash",
            }
        }
        g_legacy = Global(answer="LegacyGlobalConflict")
        assert {"fqdn", "fqdn.source", "root-password", "root-password-hashed"}.issubset(g_legacy._elements.keys())
        g_legacy.add_key("fqdn.domain", "lab.local")
        assert "fqdn.domain" not in g_legacy._elements

        storage.answers["LegacyDiskConflict"] = {
            "disk-setup": {
                "filter.ID_SERIAL": "NVME*",
                "disk-list": ["sda", "sdb"],
            }
        }
        d_legacy = Disk(answer="LegacyDiskConflict")
        assert {"filter.ID_SERIAL", "disk-list"}.issubset(d_legacy._elements.keys())
        d_legacy.add_key("filter-match", "all")
        assert "filter-match" not in d_legacy._elements


async def test_boolean_serialization_and_empty_section_pruning(isolated_env, nicegui_client):
    main = isolated_env["main"]
    storage = isolated_env["storage"]
    storage.answers["BoolAns"] = {"must_contain": ["bool-host"]}

    with nicegui_client:
        g = Global(answer="BoolAns")
        g.set_key("reboot-on-error", "false")
        g.set_key("custom-bool", "true")
        g.set_key("root-password", "true")  # type: str must stay string

        assert storage.answers["BoolAns"]["global"]["reboot-on-error"] is False
        assert storage.answers["BoolAns"]["global"]["custom-bool"] is True
        assert storage.answers["BoolAns"]["global"]["root-password"] == "true"

        # Reload into fresh UI controls renders lowercase bool strings
        g_reloaded = Global(answer="BoolAns")
        assert g_reloaded._elements["reboot-on-error"]["control"].value == "false"
        assert g_reloaded._elements["custom-bool"]["control"].value == "true"

        resp = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "bool-host"}}}))
        text = resp.body.decode()
        parsed = tomllib.loads(text)
        assert parsed["global"]["reboot-on-error"] is False
        assert parsed["global"]["custom-bool"] is True
        assert parsed["global"]["root-password"] == "true"
        assert "reboot-on-error = false" in text

        # NIC pinning checkbox reflects enabled=False and legacy string "false"/"true" accurately
        storage.answers["PinOff"] = {"network.interface-name-pinning": {"enabled": False}}
        NetworkInterfacePinning(answer="PinOff")
        checkboxes = [e for e in nicegui_client.elements.values() if isinstance(e, ui.checkbox)]
        assert checkboxes[-1].value is False

        storage.answers["PinLegacyFalse"] = {"network.interface-name-pinning": {"enabled": "false"}}
        NetworkInterfacePinning(answer="PinLegacyFalse")
        checkboxes = [e for e in nicegui_client.elements.values() if isinstance(e, ui.checkbox)]
        assert checkboxes[-1].value is False

        storage.answers["PinLegacyTrue"] = {"network.interface-name-pinning": {"enabled": "true"}}
        NetworkInterfacePinning(answer="PinLegacyTrue")
        checkboxes = [e for e in nicegui_client.elements.values() if isinstance(e, ui.checkbox)]
        assert checkboxes[-1].value is True

        # Setting.set_key uses coerce_bool for typed bool keys and handles edge-case inputs safely
        g.set_key("reboot-on-error", "yes")
        assert storage.answers["BoolAns"]["global"]["reboot-on-error"] is True
        g.set_key("reboot-on-error", "0")
        assert storage.answers["BoolAns"]["global"]["reboot-on-error"] is False
        g.set_key("reboot-on-error", "")
        assert storage.answers["BoolAns"]["global"]["reboot-on-error"] is False
        g.set_key("fqdn", "   ")
        assert storage.answers["BoolAns"]["global"]["fqdn"] == "   "
        g.set_key("fqdn", "²")
        assert storage.answers["BoolAns"]["global"]["fqdn"] == "²"
        g.set_key("fqdn", None)
        assert storage.answers["BoolAns"]["global"]["fqdn"] == ""
        g.set_key("custom-int", "42")
        assert storage.answers["BoolAns"]["global"]["custom-int"] == 42

        # Opening a settings tab must NOT destructively strip saved fields in storage.answers
        storage.answers["DhcpSavedStatic"] = {
            "network": {
                "source": "from-dhcp",
                "cidr": "10.0.0.2/24",
                "dns": "1.1.1.1",
                "gateway": "10.0.0.1",
            }
        }
        Network(answer="DhcpSavedStatic")
        assert storage.answers["DhcpSavedStatic"]["network"]["cidr"] == "10.0.0.2/24"
        assert storage.answers["DhcpSavedStatic"]["network"]["dns"] == "1.1.1.1"
        assert storage.answers["DhcpSavedStatic"]["network"]["gateway"] == "10.0.0.1"

        # Removing last key prunes empty section dict
        wh = PostInstallWebhook(answer="BoolAns")
        wh.add_key("url", "http://example/hook")
        assert "post-installation-webhook" in storage.answers["BoolAns"]
        wh.remove_key("url")
        assert "post-installation-webhook" not in storage.answers["BoolAns"]


async def test_filter_tabs_refresh_on_tab_change(isolated_env, nicegui_client):
    storage = isolated_env["storage"]

    with nicegui_client:
        content = Content()

        # Safe before filter tabs exist
        await content._tab_changed_answer(SimpleNamespace(value="Contains"))

        storage.answer("Custom1")
        await content.selected("answer", "Custom1")

        Answer.add_history(AnswerRequest(answer="Default", response="[global]\n", system_info={"dmi": {"system": {"name": "box"}}}))
        assert content._must_contain.last_update_timestamp == 0
        assert content._must_not_contain.last_update_timestamp == 0

        await content._tab_changed_answer(SimpleNamespace(value="Contains"))
        assert content._must_contain.last_update_timestamp == Answer._share.last_timestamp
        assert content._must_not_contain.last_update_timestamp == 0

        await content._tab_changed_answer(SimpleNamespace(value="Doesn't Contain"))
        assert content._must_not_contain.last_update_timestamp == Answer._share.last_timestamp


def test_filter_tabs_ignore_malformed_stored_entries(isolated_env, nicegui_client):
    from autopve.tabs.system import MustContain, MustNotContain

    storage = isolated_env["storage"]
    storage.answers["NullFilters"] = {
        "must_contain": None,
        "must_not_contain": "not-a-list",
    }
    storage.answers["MixedFilters"] = {
        "must_contain": [None, 123, {"k": "v"}, "   ", "valid-match"],
        "must_not_contain": [456, "valid-block"],
    }

    with nicegui_client:
        mc_null = MustContain(answer="NullFilters")
        mnc_null = MustNotContain(answer="NullFilters")
        assert list(mc_null._elements.keys()) == []
        assert list(mnc_null._elements.keys()) == []

        mc_mixed = MustContain(answer="MixedFilters")
        mnc_mixed = MustNotContain(answer="MixedFilters")
        assert list(mc_mixed._elements.keys()) == ["valid-match"]
        assert list(mnc_mixed._elements.keys()) == ["valid-block"]


async def test_playbook_history_dialog_guards_missing_cli_instance(isolated_env, nicegui_client):
    with nicegui_client:
        pb = Playbook(answer=None)
        listener = [l for l in pb.grid._event_listeners.values() if l.type == "cellClicked"][0]

        async def fire(ev):
            with nicegui_client:
                await listener.handler(ev)

        # Missing cli_instance should not crash
        ev_missing = SimpleNamespace(args={"data": {"system_info": {"k": "v"}, "timestamp": 123456.0}})
        t1 = asyncio.create_task(fire(ev_missing))
        await asyncio.sleep(0.05)
        assert not t1.done(), f"Dialog raised: {t1.exception()}"
        dialogs = [e for e in nicegui_client.elements.values() if isinstance(e, ui.dialog)]
        dialogs[-1].submit("exit")
        await t1

        # Matching cli_instance registers and releases terminal cleanly
        c = Cli()
        req = PlaybookRequest(playbook="pb1", cli=c, system_info={"k": "v"})
        Playbook.add_history(req)
        ev_found = SimpleNamespace(args={"data": {"system_info": {"k": "v"}, "timestamp": req.timestamp}})
        t2 = asyncio.create_task(fire(ev_found))
        await asyncio.sleep(0.05)
        assert not t2.done(), f"Dialog raised: {t2.exception()}"
        assert len(c._stdout_terminals) == 1
        dialogs = [e for e in nicegui_client.elements.values() if isinstance(e, ui.dialog)]
        dialogs[-1].submit("exit")
        await t2
        assert len(c._stdout_terminals) == 0

        # Cancelling the dialog task (e.g. client disconnect) still releases the terminal
        t3 = asyncio.create_task(fire(ev_found))
        await asyncio.sleep(0.05)
        assert len(c._stdout_terminals) == 1
        t3.cancel()
        try:
            await t3
        except asyncio.CancelledError:
            pass
        assert len(c._stdout_terminals) == 0
        assert len(c._stderr_terminals) == 0


async def test_playbook_dialog_blocks_whitespace_collision_overwrite(isolated_env, nicegui_client):
    from autopve import elements as el

    storage = isolated_env["storage"]
    storage.mk_playbook("my pb")
    storage.set_playbook("my pb", "playbook.yaml", "ORIGINAL")
    storage.mk_playbook("other")
    storage.set_playbook("other", "playbook.yaml", "OTHER")

    with nicegui_client:
        drawer = Drawer(None, lambda: None)
        drawer.build()

        async def open_dialog(name: str, cp: bool):
            with nicegui_client:
                await drawer._display_playbook_dialog(name=name, cp=cp)

        # Renaming "other" to " my pb " or "mypb" must fail validation
        t_rename = asyncio.create_task(open_dialog("other", cp=False))
        await asyncio.sleep(0.05)
        pb_input = [e for e in nicegui_client.elements.values() if isinstance(e, el.VInput)][-1]
        dialog = [e for e in nicegui_client.elements.values() if isinstance(e, ui.dialog)][-1]
        for candidate in (" my pb ", "my pb", "mypb", " mypb "):
            pb_input.value = candidate
            assert all(v(pb_input.value) for v in pb_input.validation.values()) is False
        pb_input.value = "other-renamed"
        assert all(v(pb_input.value) for v in pb_input.validation.values()) is True
        dialog.close()
        await t_rename
        assert storage.get_playbook("my pb", "playbook.yaml") == "ORIGINAL"

        # Copying "my pb" must reject "my pb", " my pb ", and "mypb"
        t_copy = asyncio.create_task(open_dialog("my pb", cp=True))
        await asyncio.sleep(0.05)
        pb_input = [e for e in nicegui_client.elements.values() if isinstance(e, el.VInput)][-1]
        dialog = [e for e in nicegui_client.elements.values() if isinstance(e, ui.dialog)][-1]
        for candidate in ("my pb", " my pb ", "mypb"):
            pb_input.value = candidate
            assert all(v(pb_input.value) for v in pb_input.validation.values()) is False
        pb_input.value = "my pb copy"
        assert all(v(pb_input.value) for v in pb_input.validation.values()) is True
        dialog.close()
        await t_copy

        # When both "my pb" and "mypb" exist, renaming "my pb" still rejects "mypb"
        storage.mk_playbook("mypb")
        t_rename_both = asyncio.create_task(open_dialog("my pb", cp=False))
        await asyncio.sleep(0.05)
        pb_input = [e for e in nicegui_client.elements.values() if isinstance(e, el.VInput)][-1]
        dialog = [e for e in nicegui_client.elements.values() if isinstance(e, ui.dialog)][-1]
        pb_input.value = "mypb"
        assert all(v(pb_input.value) for v in pb_input.validation.values()) is False
        dialog.close()
        await t_rename_both


def test_settings_hydration_handles_none_sections_none_values_and_empty_lists(isolated_env, nicegui_client):
    storage = isolated_env["storage"]
    storage.answers["HydrateEdge"] = {
        "global": {"mailto": None, "fqdn": "a.b"},
        "disk-setup": {"disk-list": []},
        "network.interface-name-pinning": None,
        "network.interface-name-pinning.mapping": None,
    }
    storage.answers["NullSection"] = {
        "global": None,
        "disk-setup": "invalid",
    }

    with nicegui_client:
        g = Global(answer="HydrateEdge")
        d = Disk(answer="HydrateEdge")
        NetworkInterfacePinning(answer="HydrateEdge")

        # None key value is skipped instead of being mutated to literal "None"
        assert "mailto" not in g._elements
        assert storage.answers["HydrateEdge"]["global"]["mailto"] is None
        assert storage.answers["HydrateEdge"]["global"]["fqdn"] == "a.b"

        # Empty list stays [] instead of being mutated to literal "[]"
        assert storage.answers["HydrateEdge"]["disk-setup"]["disk-list"] == []
        d.set_key("disk-list", "[ ]")
        assert storage.answers["HydrateEdge"]["disk-setup"]["disk-list"] == []

        # String-typed keys preserve literal "[]"
        g.set_key("root-password", "[]")
        assert storage.answers["HydrateEdge"]["global"]["root-password"] == "[]"

        # None/non-dict sections do not crash hydration or set_key
        g_null = Global(answer="NullSection")
        Disk(answer="NullSection")
        g_null.set_key("fqdn", "recovered.local")
        assert storage.answers["NullSection"]["global"] == {"fqdn": "recovered.local"}

        # Opening a settings tab must NOT corrupt nested dicts or blank select values
        storage.answers["NonDestructiveHydrate"] = {
            "global": {
                "fqdn": {"source": "from-dhcp", "domain": "lab.local"},
                "reboot-on-error": "",
            },
            "disk-setup": {
                "lvm": {"hdsize": 50},
                "filesystem": "",
            },
        }
        g_nd = Global(answer="NonDestructiveHydrate")
        d_nd = Disk(answer="NonDestructiveHydrate")
        assert storage.answers["NonDestructiveHydrate"]["global"]["fqdn"] == {
            "source": "from-dhcp",
            "domain": "lab.local",
        }
        assert storage.answers["NonDestructiveHydrate"]["global"]["reboot-on-error"] == ""
        assert g_nd._elements["reboot-on-error"]["control"].value is None
        assert storage.answers["NonDestructiveHydrate"]["disk-setup"]["lvm"] == {"hdsize": 50}
        assert storage.answers["NonDestructiveHydrate"]["disk-setup"]["filesystem"] == ""
        assert d_nd._elements["filesystem"]["control"].value is None
        # Subsequent user edit still persists normally
        g_nd._elements["reboot-on-error"]["control"].value = "false"
        assert storage.answers["NonDestructiveHydrate"]["global"]["reboot-on-error"] is False


async def test_settings_edit_dialog_preserves_blank_select_on_unchanged_exit(isolated_env, nicegui_client, monkeypatch):
    from nicegui import core

    storage = isolated_env["storage"]
    storage.answers["BlankSelect"] = {"global": {"reboot-on-error": ""}}
    monkeypatch.setattr(core, "loop", asyncio.get_running_loop())

    with nicegui_client:
        g = Global(answer="BlankSelect")
        row = g._elements["reboot-on-error"]["row"]
        control = g._elements["reboot-on-error"]["control"]
        edit_btn = [e for e in row.descendants() if isinstance(e, ui.button) and e._props.get("icon") == "edit"][0]
        click_listener = [l for l in edit_btn._event_listeners.values() if l.type == "click"][0]

        click_listener.handler(SimpleNamespace(sender=edit_btn, client=nicegui_client))
        for _ in range(30):
            dialogs = [e for e in nicegui_client.elements.values() if isinstance(e, ui.dialog)]
            if dialogs:
                break
            await asyncio.sleep(0.02)
        assert dialogs
        dialogs[-1].submit("exit")
        await asyncio.sleep(0.05)

        assert storage.answers["BlankSelect"]["global"]["reboot-on-error"] == ""
        assert control.value is None
        assert "" not in control.options

        # Editing a bool select in CodeMirror (clearing or entering "yes") keeps UI and storage in sync
        storage.answers["BoolEditSync"] = {"global": {"reboot-on-error": True}}
        g2 = Global(answer="BoolEditSync")
        row2 = g2._elements["reboot-on-error"]["row"]
        control2 = g2._elements["reboot-on-error"]["control"]
        edit_btn2 = [e for e in row2.descendants() if isinstance(e, ui.button) and e._props.get("icon") == "edit"][0]
        click_listener2 = [l for l in edit_btn2._event_listeners.values() if l.type == "click"][0]

        click_listener2.handler(SimpleNamespace(sender=edit_btn2, client=nicegui_client))
        await asyncio.sleep(0.05)
        cm = [e for e in nicegui_client.elements.values() if isinstance(e, ui.codemirror)][-1]
        dlg = [e for e in nicegui_client.elements.values() if isinstance(e, ui.dialog)][-1]
        cm.value = ""
        dlg.submit("exit")
        await asyncio.sleep(0.05)
        assert storage.answers["BoolEditSync"]["global"]["reboot-on-error"] is False
        assert control2.value == "false"
        assert control2.options == ["true", "false"]

        click_listener2.handler(SimpleNamespace(sender=edit_btn2, client=nicegui_client))
        await asyncio.sleep(0.05)
        cm = [e for e in nicegui_client.elements.values() if isinstance(e, ui.codemirror)][-1]
        dlg = [e for e in nicegui_client.elements.values() if isinstance(e, ui.dialog)][-1]
        cm.value = "yes"
        dlg.submit("exit")
        await asyncio.sleep(0.05)
        assert storage.answers["BoolEditSync"]["global"]["reboot-on-error"] is True
        assert control2.value == "true"
        assert control2.options == ["true", "false"]


def test_editor_handles_missing_playbook_file_without_crashing(isolated_env, nicegui_client):
    from autopve.tabs.editor import Editor

    storage = isolated_env["storage"]
    tmp_path = isolated_env["tmp_path"]
    (tmp_path / "data" / "playbooks" / "legacy_pb").mkdir(parents=True)

    with nicegui_client:
        ed = Editor(playbook="legacy_pb", file="requirements.yaml")
        assert ed.codemirror.value == ""


async def test_answer_dialog_blocks_copy_and_rename_collisions(isolated_env, nicegui_client):
    from autopve import elements as el

    storage = isolated_env["storage"]
    storage.answers["my ans"] = {"global": {"fqdn": "original.local"}}
    storage.answers["other"] = {"global": {"fqdn": "other.local"}}

    with nicegui_client:
        drawer = Drawer(None, lambda: None)
        drawer.build()

        async def open_dialog(name: str, cp: bool):
            with nicegui_client:
                await drawer._display_answer_dialog(name=name, cp=cp)

        # Copying "Default" or "my ans" must reject identical, padded, and spaceless names
        t_copy_default = asyncio.create_task(open_dialog("Default", cp=True))
        await asyncio.sleep(0.05)
        ans_input = [e for e in nicegui_client.elements.values() if isinstance(e, el.VInput)][-1]
        dialog = [e for e in nicegui_client.elements.values() if isinstance(e, ui.dialog)][-1]
        for candidate in ("Default", " Default "):
            ans_input.value = candidate
            assert all(v(ans_input.value) for v in ans_input.validation.values()) is False
        dialog.close()
        await t_copy_default

        t_copy = asyncio.create_task(open_dialog("my ans", cp=True))
        await asyncio.sleep(0.05)
        ans_input = [e for e in nicegui_client.elements.values() if isinstance(e, el.VInput)][-1]
        dialog = [e for e in nicegui_client.elements.values() if isinstance(e, ui.dialog)][-1]
        for candidate in ("my ans", " my ans ", "myans"):
            ans_input.value = candidate
            assert all(v(ans_input.value) for v in ans_input.validation.values()) is False
        ans_input.value = "my ans copy"
        assert all(v(ans_input.value) for v in ans_input.validation.values()) is True
        dialog.close()
        await t_copy

        # Renaming "other" to " my ans " or "myans" must fail validation, and save refuses overwrite
        t_rename = asyncio.create_task(open_dialog("other", cp=False))
        await asyncio.sleep(0.05)
        ans_input = [e for e in nicegui_client.elements.values() if isinstance(e, el.VInput)][-1]
        dialog = [e for e in nicegui_client.elements.values() if isinstance(e, ui.dialog)][-1]
        for candidate in ("my ans", " my ans ", "myans", " myans ", "\t", " \t "):
            ans_input.value = candidate
            assert all(v(ans_input.value) for v in ans_input.validation.values()) is False
        ans_input.value = " my ans "
        dialog.submit("save")
        await t_rename
        assert storage.answers["my ans"]["global"]["fqdn"] == "original.local"
        assert "other" in storage.answers

        # When both "my ans" and "myans" exist, renaming "my ans" still rejects "myans"
        storage.answers["myans"] = {"global": {"fqdn": "spaceless.local"}}
        t_rename_both = asyncio.create_task(open_dialog("my ans", cp=False))
        await asyncio.sleep(0.05)
        ans_input = [e for e in nicegui_client.elements.values() if isinstance(e, el.VInput)][-1]
        dialog = [e for e in nicegui_client.elements.values() if isinstance(e, ui.dialog)][-1]
        ans_input.value = "myans"
        assert all(v(ans_input.value) for v in ans_input.validation.values()) is False
        ans_input.value = "\t"
        dialog.submit("save")
        await t_rename_both
        assert "" not in storage.answers
        assert "my ans" in storage.answers


def test_filter_and_mapping_keys_stay_strings_in_settings_ui(isolated_env, nicegui_client):
    storage = isolated_env["storage"]
    storage.answers["FilterStrs"] = {}

    with nicegui_client:
        d = Disk(answer="FilterStrs")
        d.set_key("filter.ID_ATA_ROTATION_RATE_RPM", "0")
        d.set_key("filter.ID_VENDOR_ID", "8086")
        d.set_key("filter.FLAG", "true")
        d.set_key("filter.GLOB", "[01]")
        d.set_key("zfs.ashift", "12")

        n = Network(answer="FilterStrs")
        n.set_key("filter.ID_VENDOR_ID", "8086")
        n.set_key("vlan.filter.ID_MODEL_ID", "1533")
        n.set_key("bond.filter.RO", "false")
        n.set_key("vlan.vid", "10")
        n.set_key("bond.members", "[nic0,nic1]")

        nip = NetworkInterfacePinning(answer="FilterStrs")
        nip.set_key("aa:bb:cc:dd:ee:ff", "0")
        nip.set_key("11:22:33:44:55:66", "true")
        nip.set_key("22:33:44:55:66:77", "[nic0]")

    assert storage.answers["FilterStrs"]["disk-setup"] == {
        "filter.ID_ATA_ROTATION_RATE_RPM": "0",
        "filter.ID_VENDOR_ID": "8086",
        "filter.FLAG": "true",
        "filter.GLOB": "[01]",
        "zfs.ashift": 12,
    }
    assert storage.answers["FilterStrs"]["network"] == {
        "filter.ID_VENDOR_ID": "8086",
        "vlan.filter.ID_MODEL_ID": "1533",
        "bond.filter.RO": "false",
        "vlan.vid": 10,
        "bond.members": ["nic0", "nic1"],
    }
    assert storage.answers["FilterStrs"]["network.interface-name-pinning.mapping"] == {
        "aa:bb:cc:dd:ee:ff": "0",
        "11:22:33:44:55:66": "true",
        "22:33:44:55:66:77": "[nic0]",
    }


def test_settings_and_filter_remove_are_idempotent(isolated_env, nicegui_client):
    from autopve.tabs.system import MustContain

    storage = isolated_env["storage"]
    storage.answers["DoubleRemove"] = {
        "must_contain": ["node-1"],
        "post-installation-webhook": {"url": "http://example/hook"},
    }

    with nicegui_client:
        wh = PostInstallWebhook(answer="DoubleRemove")
        wh.remove_key("url")
        wh.remove_key("url")
        assert "post-installation-webhook" not in storage.answers["DoubleRemove"]

        mc = MustContain(answer="DoubleRemove")
        row = mc._elements["node-1"]["row"]
        rm_btn = [e for e in row.descendants() if isinstance(e, ui.button) and e._props.get("icon") == "remove"][0]
        click_listener = [l for l in rm_btn._event_listeners.values() if l.type == "click"][0]
        click_listener.handler(SimpleNamespace(sender=rm_btn, client=nicegui_client))
        click_listener.handler(SimpleNamespace(sender=rm_btn, client=nicegui_client))
        assert storage.answers["DoubleRemove"]["must_contain"] == []


async def test_drawer_dialogs_handle_none_input_value_safely(isolated_env, nicegui_client):
    from autopve import elements as el

    with nicegui_client:
        drawer = Drawer(None, lambda: None)
        drawer.build()

        async def open_answer():
            with nicegui_client:
                await drawer._display_answer_dialog()

        t_ans = asyncio.create_task(open_answer())
        await asyncio.sleep(0.05)
        ans_input = [e for e in nicegui_client.elements.values() if isinstance(e, el.VInput)][-1]
        dialog = [e for e in nicegui_client.elements.values() if isinstance(e, ui.dialog)][-1]
        ans_input.value = None
        dialog.submit("save")
        await t_ans

        async def open_playbook():
            with nicegui_client:
                await drawer._display_playbook_dialog()

        t_pb = asyncio.create_task(open_playbook())
        await asyncio.sleep(0.05)
        pb_input = [e for e in nicegui_client.elements.values() if isinstance(e, el.VInput)][-1]
        dialog = [e for e in nicegui_client.elements.values() if isinstance(e, ui.dialog)][-1]
        pb_input.value = None
        dialog.submit("save")
        await t_pb

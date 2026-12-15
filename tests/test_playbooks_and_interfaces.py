import asyncio
import json
import os
import shutil
import subprocess
import sys
import warnings

import pytest

from autopve.interfaces.cli import Cli
from autopve.interfaces.ssh import Ssh, get_hosts
from tests.conftest import REPO_ROOT, FakeRequest


async def test_cli_execute_env_overrides_os_environ(monkeypatch):
    monkeypatch.setenv("ANSIBLE_CONFIG", "/host/global/ansible.cfg")
    monkeypatch.setenv("AUTOPVE_INHERITED_VAR", "kept")
    caller_env = {"ANSIBLE_CONFIG": "data/playbooks/demo/ansible.cfg"}

    res = await Cli().execute(
        f'{sys.executable} -c "import os; print(os.environ[\'ANSIBLE_CONFIG\'], os.environ[\'AUTOPVE_INHERITED_VAR\'])"',
        env=caller_env,
    )
    assert res.return_code == 0, res.stderr
    assert res.stdout.strip() == "data/playbooks/demo/ansible.cfg kept"
    assert caller_env == {"ANSIBLE_CONFIG": "data/playbooks/demo/ansible.cfg"}


async def test_cli_execute_wait_false_tracks_and_cleans_up_background_tasks():
    c = Cli()
    proc = await c.execute(f'{sys.executable} -c "import time; time.sleep(0.1); print(\'done\')"', wait=False)
    assert len(c._background_tasks) == 3
    await proc.wait()
    for _ in range(30):
        if not c._background_tasks:
            break
        await asyncio.sleep(0.05)
    assert len(c._background_tasks) == 0
    assert "".join(c.stdout).strip() == "done"


def test_ssh_constructor_separator_and_config(tmp_path):
    s1 = Ssh(host="node1", hostname="10.0.0.10", username="root", path=str(tmp_path))
    assert s1.separator == b"\n"
    s2 = Ssh(host="node2", hostname="10.0.0.11", username="root", path=str(tmp_path), separator=b"\r\n")
    assert s2.separator == b"\r\n"
    assert set(get_hosts(str(tmp_path))) == {"node1", "node2"}
    # Removing the older instance must preserve hosts added later and be idempotent
    s1.remove()
    assert get_hosts(str(tmp_path)) == ["node2"]
    s1.remove()
    assert get_hosts(str(tmp_path)) == ["node2"]
    # Updating the remaining instance must not resurrect removed hosts
    s2.set_config()
    assert get_hosts(str(tmp_path)) == ["node2"]


def test_ssh_config_parsing_tolerates_formatting_and_malformed_lines(tmp_path):
    cfg = tmp_path / "config"
    cfg.write_text(
        "\n".join(
            [
                "# leading comment",
                "OrphanKey value-before-any-host",
                "single_malformed_token",
                "Host",
                '  host\t"nodeA"',
                "    hostname\t10.1.0.5",
                "    user   admin",
                "    BrokenOptionWithoutValue",
                "Host   nodeB",
                "    HostName 10.1.0.6",
                "",
            ]
        ),
        encoding="utf-8",
    )

    assert get_hosts(str(tmp_path)) == ["nodeA", "nodeB"]
    s = Ssh(host="nodeA", path=str(tmp_path))
    assert s.hostname == "10.1.0.5"
    assert s.username == "admin"
    assert set(get_hosts(str(tmp_path))) == {"nodeA", "nodeB"}


async def test_post_playbook_returns_404_when_missing(isolated_env):
    main = isolated_env["main"]
    resp = await main.post_playbook(FakeRequest({"product": {"version": "9.1"}}), "nonexistent")
    assert resp.status_code == 404
    assert "not found" in resp.body.decode().lower()


async def test_playbook_path_traversal_and_directory_filtering(isolated_env):
    main = isolated_env["main"]
    storage = isolated_env["storage"]
    tmp_path = isolated_env["tmp_path"]

    # safe_name rejects traversal, separators, dots, NUL, and non-strings
    for bad in ("", ".", "..", "../files", "a/b", "a\\b", "bad\x00name", None):
        assert storage.safe_name(bad) == ""

    # Stray regular file in data/playbooks is ignored by playbooks() and blocked by mk_playbook()
    stray = tmp_path / "data" / "playbooks" / ".DS_Store"
    stray.write_text("junk")
    assert ".DS_Store" not in storage.playbooks()
    assert storage.mk_playbook(".DS_Store") is False

    # Create a valid playbook and verify operations work normally
    assert storage.mk_playbook("demo") is True
    assert storage.playbooks() == ["demo"]
    assert storage.set_playbook("demo", "playbook.yaml", "---\n") is True
    assert storage.get_playbook("demo", "playbook.yaml") == "---\n"

    # Path traversal cannot create, read, write, copy, or delete outside data/playbooks
    (tmp_path / "data" / "files" / "precious.txt").write_text("keep")
    assert storage.mk_playbook("../escaped") is False
    assert not (tmp_path / "data" / "escaped").exists()
    assert storage.rm_playbook("../files") is False
    assert (tmp_path / "data" / "files" / "precious.txt").exists()
    assert storage.cp_playbook("demo", "../copied") is False
    assert not (tmp_path / "data" / "copied").exists()
    assert storage.get_playbook("demo", "../../files/precious.txt") is None
    assert storage.set_playbook("demo", "../../files/precious.txt", "overwrite") is False
    assert (tmp_path / "data" / "files" / "precious.txt").read_text() == "keep"

    # Valid copy succeeds; overwriting an existing playbook is refused by default
    assert storage.cp_playbook("demo", "demo2") is True
    assert set(storage.playbooks()) == {"demo", "demo2"}
    assert storage.set_playbook("demo2", "playbook.yaml", "---\n# keep\n") is True
    assert storage.cp_playbook("demo", "demo2") is False
    assert storage.get_playbook("demo2", "playbook.yaml") == "---\n# keep\n"
    assert storage.cp_playbook("demo", "demo2", overwrite=True) is True
    assert storage.get_playbook("demo2", "playbook.yaml") == "---\n"
    assert storage.rm_playbook("demo2") is True
    assert storage.playbooks() == ["demo"]

    # Broken symlink in data/playbooks does not crash mk_playbook or cp_playbook
    broken_link = tmp_path / "data" / "playbooks" / "broken"
    os.symlink(tmp_path / "does-not-exist", broken_link)
    assert storage.mk_playbook("broken") is False
    assert storage.cp_playbook("demo", "broken") is False
    assert storage.cp_playbook("demo", "broken", overwrite=True) is False
    broken_link.unlink()

    # POST /playbook/.. and stray file both return 404
    r_dotdot = await main.post_playbook(FakeRequest({}), "..")
    assert r_dotdot.status_code == 404
    r_stray = await main.post_playbook(FakeRequest({}), ".DS_Store")
    assert r_stray.status_code == 404

    # Missing data/playbooks directory returns empty list rather than crashing
    shutil.rmtree(tmp_path / "data" / "playbooks")
    assert storage.playbooks() == []


async def test_post_playbook_full_proxmox_webhook_json_and_spaces(isolated_env, monkeypatch):
    ansible_bin = shutil.which("ansible-playbook") or str(os.path.join(os.path.dirname(sys.executable), "ansible-playbook"))
    if not os.path.exists(ansible_bin):
        pytest.skip("ansible-playbook not installed in test environment")
    monkeypatch.setenv("PATH", os.path.dirname(ansible_bin) + os.pathsep + os.environ.get("PATH", ""))

    main = isolated_env["main"]
    storage = isolated_env["storage"]
    tmp_path = isolated_env["tmp_path"]

    pb_name = "my playbook"
    storage.mk_playbook(pb_name)
    marker = tmp_path / "ansible_out.json"
    storage.set_playbook(pb_name, "inventory.yaml", "localhost ansible_connection=local\n")
    storage.set_playbook(
        pb_name,
        "playbook.yaml",
        f"""---
- name: Verify full Proxmox webhook JSON
  hosts: localhost
  connection: local
  gather_facts: false
  tasks:
    - name: Parse Management IP
      ansible.builtin.set_fact:
        target_ip: >-
          {{{{
            (system_info['network-interfaces']
            | selectattr('is-management', 'defined')
            | selectattr('is-management', 'equalto', true)
            | map(attribute='address')
            | first).split('/')[0]
          }}}}
    - name: Write parsed values
      ansible.builtin.copy:
        content: >-
          {{{{
            {{
              'schema': system_info['$schema'].version,
              'version': system_info.product.version,
              'kernel': system_info['kernel-version'].version,
              'target_ip': target_ip,
              'dmi_name': system_info.dmi.system.name
            }} | to_json
          }}}}
        dest: "{marker}"
""",
    )
    key_file = tmp_path / "data" / "id_rsa"
    key_file.write_text("dummy\n")
    os.chmod(key_file, 0o600)

    webhook_payload = {
        "$schema": {"version": "1.3"},
        "product": {"fullname": "Proxmox VE", "short": "pve", "version": "9.1.0"},
        "kernel-version": {
            "release": "6.14.0-pve",
            "version": "#1 SMP PREEMPT_DYNAMIC PMX (2026-04-10T17:36Z)",
        },
        "dmi": {"system": {"name": "Owner's Standard PC (Q35 + ICH9, 2009)"}},
        "network-interfaces": [
            {"name": "lan", "mac": "00:10:20:30:40:50", "address": "10.0.0.2/24", "is-management": True}
        ],
    }

    resp = await main.post_playbook(FakeRequest(webhook_payload), pb_name)
    assert resp.status_code == 200
    assert resp.body.decode() == "done"

    for _ in range(60):
        if marker.exists():
            break
        await asyncio.sleep(0.2)
    assert marker.exists(), "Playbook execution did not produce marker file"
    result = json.loads(marker.read_text())
    assert result == {
        "schema": "1.3",
        "version": "9.1.0",
        "kernel": "#1 SMP PREEMPT_DYNAMIC PMX (2026-04-10T17:36Z)",
        "target_ip": "10.0.0.2",
        "dmi_name": "Owner's Standard PC (Q35 + ICH9, 2009)",
    }


def test_mylogging_is_docker_no_resource_warning(isolated_env, monkeypatch):
    import builtins
    import mylogging

    with warnings.catch_warnings():
        warnings.simplefilter("error", ResourceWarning)
        assert isinstance(mylogging.is_docker(), bool)

    monkeypatch.setattr(mylogging.os.path, "exists", lambda p: False)
    monkeypatch.setattr(mylogging.os.path, "isfile", lambda p: True)
    orig_open = builtins.open

    def deny_cgroup(file, *args, **kwargs):
        if file == "/proc/self/cgroup":
            raise PermissionError("restricted procfs")
        return orig_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", deny_cgroup)
    assert mylogging.is_docker() is False


def test_pve_install_playbook_syntax():
    import yaml

    plays = yaml.safe_load((REPO_ROOT / "pve-install.yml").read_text(encoding="utf-8"))
    inv = yaml.safe_load((REPO_ROOT / "inv.yml").read_text(encoding="utf-8"))
    assert inv["all"]["vars"]["proxmox_validate_certs"] is False

    proxmox_tasks = [t for t in plays[0]["tasks"] if "community.proxmox.proxmox" in t]
    assert len(proxmox_tasks) == 2
    for task in proxmox_tasks:
        val = task["community.proxmox.proxmox"].get("validate_certs")
        assert val is not None and "default(false)" in str(val)

    pip_tasks = [t for t in plays[0]["tasks"] if "ansible.builtin.pip" in t]
    assert len(pip_tasks) == 1
    assert "--ignore-installed" in pip_tasks[0]["ansible.builtin.pip"].get("extra_args", "")

    ansible_bin = shutil.which("ansible-playbook") or str(os.path.join(os.path.dirname(sys.executable), "ansible-playbook"))
    if not os.path.exists(ansible_bin):
        pytest.skip("ansible-playbook not installed in test environment")

    res = subprocess.run(
        [ansible_bin, "--syntax-check", "-i", str(REPO_ROOT / "inv.yml"), str(REPO_ROOT / "pve-install.yml")],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr + res.stdout


async def test_playbook_requirements_apply_quotes_spaces_and_validates_yaml(isolated_env, nicegui_client, monkeypatch):
    import shlex
    from types import SimpleNamespace
    from nicegui import core, ui
    from autopve.content import Content, parse_requirements
    from autopve.interfaces import cli as cli_mod

    # Invalid YAML, scalar YAML, and empty content all return errors cleanly
    assert parse_requirements(None)[0] is None
    assert parse_requirements("")[0] is None
    assert parse_requirements("123")[0] is None
    assert parse_requirements("roles:\n")[0] is None
    assert parse_requirements("roles: []\ncollections: []\n")[0] is None
    assert parse_requirements("roles: [unterminated")[1] == "Invalid YAML in requirements.yaml"
    assert parse_requirements("roles:\n  - name: demo\n")[1] is None

    storage = isolated_env["storage"]
    pb_name = "my playbook"
    storage.mk_playbook(pb_name)
    storage.set_playbook(
        pb_name,
        "requirements.yaml",
        "roles:\n  - name: geerlingguy.docker\ncollections:\n  - name: community.general\n",
    )

    executed_cmds = []
    timer_callbacks = []
    cli_instances = []

    orig_cli_init = cli_mod.Cli.__init__

    def tracked_cli_init(self, *args, **kwargs):
        orig_cli_init(self, *args, **kwargs)
        cli_instances.append(self)

    async def fake_execute(self, command, max_output_lines=0, wait=True, env=None):
        executed_cmds.append(command)
        return cli_mod.Result(command=command, return_code=0)

    def fake_timer(interval, callback, *, once=False, **kwargs):
        timer_callbacks.append(callback)
        return SimpleNamespace()

    # Pre-create a broken symlink at roles/ to verify Apply cleans it without crashing
    tmp_path = isolated_env["tmp_path"]
    os.symlink(tmp_path / "missing-target", tmp_path / "data" / "playbooks" / pb_name / "roles")

    monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
    monkeypatch.setattr(cli_mod.Cli, "__init__", tracked_cli_init)
    monkeypatch.setattr(cli_mod.Cli, "execute", fake_execute)
    monkeypatch.setattr(ui, "timer", fake_timer)

    with nicegui_client:
        content = Content()
        await content.selected("playbook", pb_name)
        apply_btn = [e for e in nicegui_client.elements.values() if isinstance(e, ui.button) and e.text == "Apply"][-1]
        click_listener = [l for l in apply_btn._event_listeners.values() if l.type == "click"][0]
        click_listener.handler(SimpleNamespace(sender=apply_btn, client=nicegui_client))

        for _ in range(30):
            if timer_callbacks:
                break
            await asyncio.sleep(0.02)
        assert len(timer_callbacks) == 1
        assert (tmp_path / "data" / "playbooks" / pb_name / "roles").is_dir()
        assert len(cli_instances[-1]._stdout_terminals) == 1
        await timer_callbacks[0]()

        dialogs = [e for e in nicegui_client.elements.values() if isinstance(e, ui.dialog)]
        dialogs[-1].submit("exit")
        await asyncio.sleep(0.05)
        assert len(cli_instances[-1]._stdout_terminals) == 0
        assert len(cli_instances[-1]._stderr_terminals) == 0

    assert len(executed_cmds) == 2
    assert shlex.split(executed_cmds[0], posix=True) == [
        "ansible-galaxy",
        "role",
        "install",
        "-r",
        f"data/playbooks/{pb_name}/requirements.yaml",
        "-p",
        f"data/playbooks/{pb_name}/roles",
    ]
    assert shlex.split(executed_cmds[1], posix=True) == [
        "ansible-galaxy",
        "collection",
        "install",
        "-r",
        f"data/playbooks/{pb_name}/requirements.yaml",
        "-p",
        f"data/playbooks/{pb_name}/collections",
    ]


async def test_ssh_get_public_key_handles_spaces_and_missing_pub(tmp_path):
    if not shutil.which("ssh-keygen"):
        pytest.skip("ssh-keygen not installed")
    from autopve.interfaces.ssh import get_public_key

    spaced_dir = tmp_path / "dir with spaces"
    spaced_dir.mkdir()
    pub1 = await get_public_key(str(spaced_dir))
    assert pub1.startswith("ssh-rsa ")

    # Removing id_rsa.pub while id_rsa still exists regenerates .pub without hanging
    (spaced_dir / "id_rsa.pub").unlink()
    pub2 = await get_public_key(str(spaced_dir))
    assert pub2.split()[:2] == pub1.split()[:2]


def test_rm_playbook_and_mk_file_handle_symlinks_safely(isolated_env):
    storage = isolated_env["storage"]
    tmp_path = isolated_env["tmp_path"]

    # mk_file refuses to write through symlinks in data/files
    outside_target = tmp_path / "outside.txt"
    os.symlink(outside_target, tmp_path / "data" / "files" / "sym.txt")
    assert storage.mk_file("sym.txt", b"blocked") is False
    assert not outside_target.exists()

    # rm_playbook unlinks a symlinked directory instead of silently failing
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    (outside_dir / "keep.txt").write_text("safe")
    pb_link = tmp_path / "data" / "playbooks" / "linked_pb"
    os.symlink(outside_dir, pb_link)
    assert storage.rm_playbook("linked_pb") is True
    assert not pb_link.exists() and not pb_link.is_symlink()
    assert (outside_dir / "keep.txt").read_text() == "safe"

    # set_playbook refuses non-string values
    storage.mk_playbook("valid_pb")
    assert storage.set_playbook("valid_pb", "playbook.yaml", None) is False


def test_systemd_service_and_main_include_venv_bin_on_path(isolated_env):
    service_text = (REPO_ROOT / "resources" / "autopve.service").read_text(encoding="utf-8")
    assert "/root/autopve/venv/bin" in service_text
    assert os.path.dirname(sys.executable) in os.environ.get("PATH", "").split(os.pathsep)


async def test_cli_controller_ignores_process_lookup_error_and_clears_busy():
    class AlreadyExitedProcess:
        def __init__(self):
            self.returncode = None

        def terminate(self):
            raise ProcessLookupError("already exited")

        def kill(self):
            raise ProcessLookupError("already exited")

        async def wait(self):
            self.returncode = 0
            return 0

    c = Cli()
    c._busy = True
    c.terminate()
    c.kill()
    await c._controller(AlreadyExitedProcess(), max_output_lines=0)
    assert c.is_busy is False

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


async def test_post_playbook_returns_404_when_missing(isolated_env):
    main = isolated_env["main"]
    resp = await main.post_playbook(FakeRequest({"product": {"version": "9.1"}}), "nonexistent")
    assert resp.status_code == 404
    assert "not found" in resp.body.decode().lower()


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


def test_mylogging_is_docker_no_resource_warning(isolated_env):
    import mylogging

    with warnings.catch_warnings():
        warnings.simplefilter("error", ResourceWarning)
        assert isinstance(mylogging.is_docker(), bool)


def test_pve_install_playbook_syntax():
    ansible_bin = shutil.which("ansible-playbook") or str(os.path.join(os.path.dirname(sys.executable), "ansible-playbook"))
    if not os.path.exists(ansible_bin):
        pytest.skip("ansible-playbook not installed in test environment")

    res = subprocess.run(
        [ansible_bin, "--syntax-check", "-i", str(REPO_ROOT / "inv.yml"), str(REPO_ROOT / "pve-install.yml")],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr + res.stdout

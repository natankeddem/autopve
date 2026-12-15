import tomllib
import httpx

from tests.conftest import FakeRequest


async def test_default_answer_is_valid_toml(isolated_env):
    main = isolated_env["main"]
    resp = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "default-node"}}}))
    assert resp.status_code == 200
    parsed = tomllib.loads(resp.body.decode())
    assert parsed["global"]["fqdn"] == "pveauto.testinstall"
    assert parsed["network"]["source"] == "from-dhcp"
    assert parsed["disk-setup"]["filesystem"] == "zfs"
    assert parsed["disk-setup"]["disk-list"] == ["sda", "sdb"]


async def test_must_contain_and_must_not_contain(isolated_env):
    main = isolated_env["main"]
    storage = isolated_env["storage"]
    storage.answers["Matched"] = {
        "must_contain": ["aa:bb:cc:dd:ee:ff"],
        "must_not_contain": ["BLOCKED"],
        "global": {"fqdn": "matched.local"},
    }

    resp_match = await main.post_answer(
        FakeRequest({"dmi": {"system": {"name": "node1"}}, "network-interfaces": [{"mac": "aa:bb:cc:dd:ee:ff"}]})
    )
    assert tomllib.loads(resp_match.body.decode())["global"]["fqdn"] == "matched.local"

    resp_blocked = await main.post_answer(
        FakeRequest({"dmi": {"system": {"name": "BLOCKED"}}, "network-interfaces": [{"mac": "aa:bb:cc:dd:ee:ff"}]})
    )
    assert tomllib.loads(resp_blocked.body.decode())["global"]["fqdn"] == "pveauto.testinstall"


async def test_non_string_filter_entries_are_ignored(isolated_env):
    main = isolated_env["main"]
    storage = isolated_env["storage"]
    storage.answers["NullFilters"] = {
        "must_contain": None,
        "must_not_contain": None,
        "global": {"fqdn": "null.local"},
    }
    storage.answers["MixedFilters"] = {
        "must_contain": [None, 123, {"k": "v"}, "match-me"],
        "must_not_contain": [None, 456, "skip-me"],
        "global": {"fqdn": "mixed.local"},
    }

    r1 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "match-me"}}}))
    assert tomllib.loads(r1.body.decode())["global"]["fqdn"] == "mixed.local"

    r2 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "match-me skip-me"}}}))
    assert tomllib.loads(r2.body.decode())["global"]["fqdn"] == "pveauto.testinstall"


async def test_fqdn_inheritance_default_fqdn_to_child_dhcp(isolated_env):
    main = isolated_env["main"]
    storage = isolated_env["storage"]
    storage.answers["ChildDHCP"] = {
        "must_contain": ["dhcp-node"],
        "global": {"fqdn.source": "from-dhcp", "fqdn.domain": "lab.local"},
    }

    resp = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "dhcp-node"}}}))
    parsed = tomllib.loads(resp.body.decode())
    assert parsed["global"]["fqdn"] == {"source": "from-dhcp", "domain": "lab.local"}


async def test_fqdn_inheritance_default_dhcp_to_child_static(isolated_env):
    main = isolated_env["main"]
    storage = isolated_env["storage"]
    storage.answers["Default"]["global"].pop("fqdn", None)
    storage.answers["Default"]["global"]["fqdn.source"] = "from-dhcp"
    storage.answers["Default"]["global"]["fqdn.domain"] = "default.local"
    storage.answers["ChildStatic"] = {
        "must_contain": ["static-node"],
        "global": {"fqdn": "pve1.static.local"},
    }

    resp = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "static-node"}}}))
    parsed = tomllib.loads(resp.body.decode())
    assert parsed["global"]["fqdn"] == "pve1.static.local"


async def test_disk_filter_and_filesystem_switch_inheritance(isolated_env):
    main = isolated_env["main"]
    storage = isolated_env["storage"]

    # Default(zfs, zfs.raid, disk-list) -> Child(ext4, filter.ID_SERIAL)
    storage.answers["ChildExt4"] = {
        "must_contain": ["ext4-node"],
        "disk-setup": {"filesystem": "ext4", "filter.ID_SERIAL": "NVME-01"},
    }
    r1 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "ext4-node"}}}))
    ds1 = tomllib.loads(r1.body.decode())["disk-setup"]
    assert ds1 == {"filesystem": "ext4", "filter": {"ID_SERIAL": "NVME-01"}}

    # Default(ext4, lvm.hdsize, filter) -> Child(btrfs, btrfs.raid, disk-list)
    storage.answers["Default"]["disk-setup"] = {"filesystem": "ext4", "lvm.hdsize": 100, "filter.ID_SERIAL": "DEF"}
    storage.answers["ChildBtrfs"] = {
        "must_contain": ["btrfs-node"],
        "disk-setup": {"filesystem": "btrfs", "btrfs.raid": "raid1", "disk-list": ["nvme0n1", "nvme1n1"]},
    }
    r2 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "btrfs-node"}}}))
    ds2 = tomllib.loads(r2.body.decode())["disk-setup"]
    assert ds2 == {"filesystem": "btrfs", "btrfs": {"raid": "raid1"}, "disk-list": ["nvme0n1", "nvme1n1"]}

    # Default(btrfs, btrfs.raid) -> Child(zfs, zfs.raid)
    storage.answers["Default"]["disk-setup"] = {"filesystem": "btrfs", "btrfs.raid": "raid0", "disk-list": ["sda"]}
    storage.answers["ChildZfs"] = {
        "must_contain": ["zfs-node"],
        "disk-setup": {"filesystem": "zfs", "zfs.raid": "raid1"},
    }
    r3 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "zfs-node"}}}))
    ds3 = tomllib.loads(r3.body.decode())["disk-setup"]
    assert ds3 == {"filesystem": "zfs", "zfs": {"raid": "raid1"}, "disk-list": ["sda"]}


async def test_empty_sections_stripped_from_answer(isolated_env):
    main = isolated_env["main"]
    storage = isolated_env["storage"]
    storage.answers["Default"]["post-installation-webhook"] = {}
    storage.answers["Default"]["first-boot"] = {}
    storage.answers["Default"]["network.interface-name-pinning"] = {}
    storage.answers["Default"]["network.interface-name-pinning.mapping"] = {}

    resp = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "clean-node"}}}))
    body = resp.body.decode()
    assert "[post-installation-webhook]" not in body
    assert "[first-boot]" not in body
    assert "[network.interface-name-pinning]" not in body
    assert "[network.interface-name-pinning.mapping]" not in body
    parsed = tomllib.loads(body)
    assert set(parsed.keys()) == {"global", "network", "disk-setup"}


async def test_answer_endpoint_over_asgi_http(isolated_env):
    from nicegui import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.post("/answer", json={"dmi": {"system": {"name": "asgi-node"}}})
        assert r.status_code == 200
        parsed = tomllib.loads(r.text)
        assert parsed["global"]["fqdn"] == "pveauto.testinstall"


async def test_static_and_files_routes_mounted_once_at_startup(isolated_env, nicegui_client):
    from nicegui import app

    main = isolated_env["main"]
    tmp_path = isolated_env["tmp_path"]
    (tmp_path / "data" / "files" / "first-boot.sh").write_text("#!/bin/bash\necho ready\n")

    files_routes_before = [r for r in app.routes if getattr(r, "path", None) == "/files/{path:path}"]
    static_routes_before = [r for r in app.routes if getattr(r, "path", None) == "/static/{path:path}"]
    assert len(files_routes_before) == 1
    assert len(static_routes_before) == 1

    # /files/* must be accessible before any user visits "/"
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.get("/files/first-boot.sh")
        assert r.status_code == 200
        assert "echo ready" in r.text

    # Rendering "/" repeatedly must not register duplicate static/files routes
    with nicegui_client:
        main.page()
        main.page()

    files_routes_after = [r for r in app.routes if getattr(r, "path", None) == "/files/{path:path}"]
    static_routes_after = [r for r in app.routes if getattr(r, "path", None) == "/static/{path:path}"]
    assert len(files_routes_after) == 1
    assert len(static_routes_after) == 1


async def test_root_password_and_hashed_mutual_exclusion(isolated_env):
    main = isolated_env["main"]
    storage = isolated_env["storage"]

    # Default(root-password) -> Child(root-password-hashed)
    storage.answers["HashedChild"] = {
        "must_contain": ["hashed-node"],
        "global": {"root-password-hashed": "$6$salt$hash"},
    }
    r1 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "hashed-node"}}}))
    g1 = tomllib.loads(r1.body.decode())["global"]
    assert g1["root-password-hashed"] == "$6$salt$hash"
    assert "root-password" not in g1

    # Empty child root-password-hashed preserves Default's root-password
    storage.answers["EmptyHashedChild"] = {
        "must_contain": ["empty-hashed"],
        "global": {"root-password-hashed": ""},
    }
    r2 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "empty-hashed"}}}))
    g2 = tomllib.loads(r2.body.decode())["global"]
    assert g2["root-password"] == "123456"
    assert "root-password-hashed" not in g2

    # Default(root-password-hashed) -> Child(root-password)
    storage.answers["Default"]["global"].pop("root-password")
    storage.answers["Default"]["global"]["root-password-hashed"] = "$6$default$hash"
    storage.answers["PlainChild"] = {
        "must_contain": ["plain-node"],
        "global": {"root-password": "new-plain-password"},
    }
    r3 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "plain-node"}}}))
    g3 = tomllib.loads(r3.body.decode())["global"]
    assert g3["root-password"] == "new-plain-password"
    assert "root-password-hashed" not in g3

    # Legacy single answer containing both keys resolves cleanly without mutating storage
    storage.answers["Default"]["global"]["root-password"] = "legacy-plain"
    r4 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "fallback-default"}}}))
    g4 = tomllib.loads(r4.body.decode())["global"]
    assert g4["root-password-hashed"] == "$6$default$hash"
    assert "root-password" not in g4


async def test_disk_filter_match_selector_precision(isolated_env):
    main = isolated_env["main"]
    storage = isolated_env["storage"]

    # 1. Default(disk-list) + Child(filter-match only) keeps disk-list and drops orphan filter-match
    storage.answers["FilterMatchOnly"] = {
        "must_contain": ["fm-only"],
        "disk-setup": {"filter-match": "all"},
    }
    r1 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "fm-only"}}}))
    ds1 = tomllib.loads(r1.body.decode())["disk-setup"]
    assert ds1["disk-list"] == ["sda", "sdb"]
    assert "filter-match" not in ds1

    # 2. Default(disk-list) + Child(filter.* + filter-match) drops disk-list and keeps both filter keys
    storage.answers["FilterWithMatch"] = {
        "must_contain": ["fm-with-filter"],
        "disk-setup": {"filter.ID_SERIAL": "NVME*", "filter-match": "all"},
    }
    r2 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "fm-with-filter"}}}))
    ds2 = tomllib.loads(r2.body.decode())["disk-setup"]
    assert "disk-list" not in ds2
    assert ds2["filter"] == {"ID_SERIAL": "NVME*"}
    assert ds2["filter-match"] == "all"

    # 3. Default(filter.* + filter-match="any") + Child(filter-match="all") preserves Default's filter.*
    storage.answers["Default"]["disk-setup"] = {"filesystem": "zfs", "zfs.raid": "raid1", "filter.ID_SERIAL": "DEF*", "filter-match": "any"}
    r3 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "fm-only"}}}))
    ds3 = tomllib.loads(r3.body.decode())["disk-setup"]
    assert ds3["filter"] == {"ID_SERIAL": "DEF*"}
    assert ds3["filter-match"] == "all"

    # 4. Default(filter.* + filter-match) + Child(disk-list) drops both filter.* and filter-match
    storage.answers["DiskListChild"] = {
        "must_contain": ["disk-list-child"],
        "disk-setup": {"disk-list": ["nvme0n1"]},
    }
    r4 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "disk-list-child"}}}))
    ds4 = tomllib.loads(r4.body.decode())["disk-setup"]
    assert ds4["disk-list"] == ["nvme0n1"]
    assert "filter" not in ds4
    assert "filter-match" not in ds4


async def test_network_from_dhcp_strips_static_keys_non_destructively(isolated_env):
    main = isolated_env["main"]
    storage = isolated_env["storage"]

    # Default has static network + VLAN + bond + pinning; child switches to from-dhcp
    storage.answers["Default"]["network"] = {
        "source": "from-answer",
        "cidr": "10.0.0.2/24",
        "dns": "1.1.1.1",
        "gateway": "10.0.0.1",
        "filter.ID_NET_NAME_MAC": "*abc",
        "vlan.vid": 10,
        "bond.mode": "active-backup",
        "bond.filter.ID_BUS": "pci",
    }
    storage.answers["Default"]["network.vlan"] = {"vid": 10}
    storage.answers["Default"]["network.interface-name-pinning"] = {"enabled": True}
    storage.answers["DhcpChild"] = {
        "must_contain": ["dhcp-net-node"],
        "network": {"source": "from-dhcp"},
    }

    r1 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "dhcp-net-node"}}}))
    net1 = tomllib.loads(r1.body.decode())["network"]
    assert net1 == {
        "source": "from-dhcp",
        "bond": {"mode": "active-backup", "filter": {"ID_BUS": "pci"}},
        "interface-name-pinning": {"enabled": True},
    }
    # Stored Default must remain untouched (non-destructive)
    assert storage.answers["Default"]["network"]["cidr"] == "10.0.0.2/24"
    assert storage.answers["Default"]["network.vlan"] == {"vid": 10}

    # Reverse: Default(from-dhcp) + Child(from-answer) keeps static keys and VLAN
    storage.answers["Default"]["network"] = {"source": "from-dhcp"}
    storage.answers["StaticChild"] = {
        "must_contain": ["static-net-node"],
        "network": {"source": "from-answer", "cidr": "10.0.0.3/24", "dns": "1.1.1.1", "gateway": "10.0.0.1"},
    }
    r2 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "static-net-node"}}}))
    net2 = tomllib.loads(r2.body.decode())["network"]
    assert net2["source"] == "from-answer"
    assert net2["cidr"] == "10.0.0.3/24"
    assert net2["vlan"] == {"vid": 10}


async def test_legacy_normalization_bool_coercion_and_internal_keys_stripped(isolated_env):
    main = isolated_env["main"]
    storage = isolated_env["storage"]

    # coerce_bool handles legacy string/int representations without touching non-booleans
    assert storage.coerce_bool("true") is True
    assert storage.coerce_bool("YES") is True
    assert storage.coerce_bool("on") is True
    assert storage.coerce_bool(1) is True
    assert storage.coerce_bool("false") is False
    assert storage.coerce_bool("No") is False
    assert storage.coerce_bool("off") is False
    assert storage.coerce_bool(0) is False
    assert storage.coerce_bool(2) == 2
    assert storage.coerce_bool("custom") == "custom"

    storage.answers["Default"] = {
        "must_contain": ["should-not-emit"],
        "must_not_contain": ["also-internal"],
        "global": {
            "keyboard": "en-us",
            "country": "us",
            "fqdn": "stale.local",
            "fqdn.domain": "lab.local",
            "mailto": "root@lab.local",
            "timezone": "UTC",
            "root-password": "plain",
            "root-password-hashed": "$6$hash",
            "reboot-on-error": "false",
        },
        "network": {
            "source": "from-dhcp",
            "cidr": "10.0.0.5/24",
        },
        "network.interface-name-pinning": {
            "enabled": "false",
        },
        "disk-setup": {
            "filesystem": "zfs",
            "disk_list": ["sda", "sdb"],
            "filter.ID_SERIAL": "STALE*",
            "filter-match": "all",
            "zfs.raid": "raid1",
            "zfs.compress": "on",
            "btrfs.raid": "raid0",
            "lvm": {"hdsize": 50},
        },
    }

    resp = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "legacy-node"}}}))
    body = resp.body.decode()
    parsed = tomllib.loads(body)

    # Internal matching keys stripped
    assert "must_contain" not in parsed
    assert "must_not_contain" not in parsed

    # Global conflicts & bool coercion resolved
    assert parsed["global"]["fqdn"] == {"source": "from-dhcp", "domain": "lab.local"}
    assert parsed["global"]["root-password-hashed"] == "$6$hash"
    assert "root-password" not in parsed["global"]
    assert parsed["global"]["reboot-on-error"] is False

    # Network static key stripped & pinning enabled coerced to False
    assert parsed["network"] == {
        "source": "from-dhcp",
        "interface-name-pinning": {"enabled": False},
    }

    # Disk legacy disk_list migrated, conflicting filters & stale fs keys stripped,
    # while zfs.compress stays string "on" (not coerced to True)
    assert parsed["disk-setup"] == {
        "filesystem": "zfs",
        "disk-list": ["sda", "sdb"],
        "zfs": {"raid": "raid1", "compress": "on"},
    }

    # Normalization ran on a copy; stored Default remains untouched
    assert storage.answers["Default"]["global"]["reboot-on-error"] == "false"
    assert storage.answers["Default"]["network"]["cidr"] == "10.0.0.5/24"
    assert "disk_list" in storage.answers["Default"]["disk-setup"]

    # Flat network.source = "from-dhcp" cleanup and normalize_answer idempotence
    flat_copy = {
        "network.source": "from-dhcp",
        "network.cidr": "10.0.0.9/24",
        "network.vlan.vid": 20,
        "network.bond.mode": "active-backup",
    }
    once = storage.normalize_answer(flat_copy)
    assert once == {"network.source": "from-dhcp", "network.bond.mode": "active-backup"}
    assert storage.normalize_answer(dict(once)) == once


async def test_nested_answer_deep_merge_pruning_mapping_and_generic_inheritance(isolated_env):
    main = isolated_env["main"]
    storage = isolated_env["storage"]

    # 1. Deep-merge overlapping dotted top-level and nested sections in either key order
    merged_a = storage.nested_answer(
        {
            "network.bond": {"members": ["nic0", "nic1"]},
            "network": {"source": "from-dhcp", "bond.mode": "active-backup", "vlan": {}},
            "empty-top": {"nested-empty": {}},
        }
    )
    assert merged_a == {
        "network": {
            "source": "from-dhcp",
            "bond": {"members": ["nic0", "nic1"], "mode": "active-backup"},
        }
    }

    merged_b = storage.nested_answer(
        {
            "network": {"source": "from-dhcp", "bond.mode": "active-backup"},
            "network.bond": {"members": ["nic0", "nic1"]},
        }
    )
    assert merged_b == merged_a

    # 2. Literal leaf keys inside network.interface-name-pinning.mapping are not split on '.'
    mapping_result = storage.nested_answer(
        {
            "network.interface-name-pinning": {"enabled": True},
            "network.interface-name-pinning.mapping": {
                "aa:bb:cc:dd:ee:ff": "nic0",
                "eth0.10": "nic1",
            },
        }
    )
    assert mapping_result["network"]["interface-name-pinning"] == {
        "enabled": True,
        "mapping": {"aa:bb:cc:dd:ee:ff": "nic0", "eth0.10": "nic1"},
    }

    # 3. Generic section inheritance + flat dotted keys emit valid TOML via /answer
    storage.answers["Default"]["network"] = {
        "source": "from-answer",
        "cidr": "10.0.0.10/24",
        "dns": "1.1.1.1",
        "gateway": "10.0.0.1",
    }
    storage.answers["Default"]["network.bond"] = {
        "mode": "802.3ad",
        "members": ["nic0", "nic1"],
    }
    storage.answers["Default"]["network.interface-name-pinning"] = {"enabled": True}
    storage.answers["Default"]["network.interface-name-pinning.mapping"] = {"aa:bb:cc:dd:ee:ff": "nic0"}

    storage.answers["BondVlanChild"] = {
        "must_contain": ["bond-vlan-node"],
        "network.bond": {"xmit-hash-policy": "layer3+4"},
        "network.vlan.vid": 42,
        "network.extra-empty": {"nested": {}},
    }

    resp = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "bond-vlan-node"}}}))
    parsed = tomllib.loads(resp.body.decode())
    assert parsed["network"] == {
        "source": "from-answer",
        "cidr": "10.0.0.10/24",
        "dns": "1.1.1.1",
        "gateway": "10.0.0.1",
        "bond": {
            "mode": "802.3ad",
            "members": ["nic0", "nic1"],
            "xmit-hash-policy": "layer3+4",
        },
        "vlan": {"vid": 42},
        "interface-name-pinning": {
            "enabled": True,
            "mapping": {"aa:bb:cc:dd:ee:ff": "nic0"},
        },
    }


async def test_empty_child_fqdn_mixed_representation_precedence_and_none_pruning(isolated_env):
    main = isolated_env["main"]
    storage = isolated_env["storage"]

    # 1. Empty child fqdn.source must not wipe Default's static fqdn
    storage.answers["EmptyChildDhcpFqdn"] = {
        "must_contain": ["empty-child-dhcp-fqdn"],
        "global": {"fqdn.source": ""},
    }
    r1 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "empty-child-dhcp-fqdn"}}}))
    assert tomllib.loads(r1.body.decode())["global"]["fqdn"] == "pveauto.testinstall"

    # 2. Empty child fqdn must not wipe Default's dynamic fqdn.source/domain
    storage.answers["Default"]["global"].pop("fqdn", None)
    storage.answers["Default"]["global"]["fqdn.source"] = "from-dhcp"
    storage.answers["Default"]["global"]["fqdn.domain"] = "default.local"
    storage.answers["EmptyChildStaticFqdn"] = {
        "must_contain": ["empty-child-static-fqdn"],
        "global": {"fqdn": ""},
    }
    r2 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "empty-child-static-fqdn"}}}))
    assert tomllib.loads(r2.body.decode())["global"]["fqdn"] == {"source": "from-dhcp", "domain": "default.local"}

    # 3. Child overrides Default even across mixed top-level dotted vs nested representations
    storage.answers["Default"]["network"] = {"source": "from-dhcp"}
    storage.answers["Default"]["network.bond"] = {"mode": "802.3ad", "members": ["nic0", "nic1"]}
    storage.answers["MixedOverrideChild"] = {
        "must_contain": ["mixed-override"],
        "network": {"bond.mode": "active-backup"},
        "network.source": "from-answer",
        "network.cidr": "10.0.0.50/24",
    }
    r3 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "mixed-override"}}}))
    net3 = tomllib.loads(r3.body.decode())["network"]
    assert net3 == {
        "source": "from-answer",
        "cidr": "10.0.0.50/24",
        "bond": {"mode": "active-backup", "members": ["nic0", "nic1"]},
    }

    # 4. None scalar values are pruned cleanly so tomlkit.dumps never raises ConvertError
    storage.answers["Default"]["global"]["mailto"] = None
    storage.answers["Default"]["extra-null-section"] = {"only-none": None}
    r4 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "fallback-none"}}}))
    parsed4 = tomllib.loads(r4.body.decode())
    assert "mailto" not in parsed4["global"]
    assert "extra-null-section" not in parsed4


async def test_answer_and_playbook_request_handle_null_dmi_safely(isolated_env):
    from autopve.interfaces.cli import Cli
    from autopve.tabs.history import PlaybookRequest

    main = isolated_env["main"]
    history = isolated_env["history"]

    for payload in ({"dmi": None}, {"dmi": {"system": None}}, {"dmi": {"system": {"name": None}}}):
        resp = await main.post_answer(FakeRequest(payload))
        assert resp.status_code == 200
        assert history.Answer._share.answer_history[-1]["name"] == ""
        assert PlaybookRequest(playbook="demo", cli=Cli(), system_info=payload).name == ""


async def test_nested_answer_and_normalize_edge_cases(isolated_env):
    import tomlkit

    storage = isolated_env["storage"]

    # 1. None or empty-dict dotted siblings must not clobber a valid scalar
    assert storage.nested_answer({"global": {"fqdn": "pve.local", "fqdn.source": None}}) == {"global": {"fqdn": "pve.local"}}
    assert storage.nested_answer({"global": {"fqdn": "pve.local", "fqdn.source": {}}}) == {"global": {"fqdn": "pve.local"}}
    assert storage.nested_answer({"global": {"fqdn": "pve.local", "fqdn.source": {"nested": None}}}) == {"global": {"fqdn": "pve.local"}}

    # 2. None items inside list values are stripped cleanly for TOML serialization
    cleaned = storage.nested_answer({"global": {"root-ssh-keys": ["ssh-ed25519 AAAA", None]}})
    assert cleaned == {"global": {"root-ssh-keys": ["ssh-ed25519 AAAA"]}}
    assert tomllib.loads(tomlkit.dumps(cleaned)) == cleaned

    # 3. normalize_answer preserves static fqdn when fqdn.* siblings are empty/None
    d1 = {"global": {"fqdn": "pve.local", "fqdn.source": ""}}
    storage.normalize_answer(d1)
    assert storage.nested_answer(d1) == {"global": {"fqdn": "pve.local"}}

    d2 = {"global": {"fqdn": "pve.local", "fqdn.domain": None}}
    storage.normalize_answer(d2)
    assert storage.nested_answer(d2) == {"global": {"fqdn": "pve.local"}}

    # 4. Empty fqdn.source alongside non-empty fqdn.domain defaults to from-dhcp (flat & nested)
    d3 = {"global": {"fqdn.source": "", "fqdn.domain": "lab.local"}}
    storage.normalize_answer(d3)
    assert storage.nested_answer(d3) == {"global": {"fqdn": {"source": "from-dhcp", "domain": "lab.local"}}}

    d4 = {"global": {"fqdn": {"source": "", "domain": "lab.local"}}}
    storage.normalize_answer(d4)
    assert storage.nested_answer(d4) == {"global": {"fqdn": {"source": "from-dhcp", "domain": "lab.local"}}}


async def test_inheritance_nested_empty_values_and_mixed_dotted_overrides(isolated_env):
    main = isolated_env["main"]
    storage = isolated_env["storage"]

    # 1. Nested empty fqdn dict in child preserves Default's static fqdn
    storage.answers["NestedEmptyFqdn"] = {
        "must_contain": ["nested-empty-fqdn"],
        "global": {"fqdn": {"source": ""}},
    }
    r1 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "nested-empty-fqdn"}}}))
    assert tomllib.loads(r1.body.decode())["global"]["fqdn"] == "pveauto.testinstall"

    # 2. Null or empty disk filter in child preserves Default's disk-list
    for tag, child_disk in (
        ("null-filter", {"filter.ID_SERIAL": None}),
        ("empty-filter-dict", {"filter": {}}),
        ("empty-filter-str", {"filter.ID_SERIAL": ""}),
    ):
        storage.answers[f"Child_{tag}"] = {"must_contain": [tag], "disk-setup": child_disk}
        resp = await main.post_answer(FakeRequest({"dmi": {"system": {"name": tag}}}))
        ds = tomllib.loads(resp.body.decode())["disk-setup"]
        assert ds["disk-list"] == ["sda", "sdb"]
        assert "filter" not in ds

    # 3. Top-level dotted child keys override Default conflicts just like nested sections
    storage.answers["DottedDiskFilter"] = {
        "must_contain": ["dotted-disk-filter"],
        "disk-setup.filter.ID_SERIAL": "NVME*",
    }
    r_ddf = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "dotted-disk-filter"}}}))
    ds_ddf = tomllib.loads(r_ddf.body.decode())["disk-setup"]
    assert ds_ddf["filter"] == {"ID_SERIAL": "NVME*"}
    assert "disk-list" not in ds_ddf

    storage.answers["DottedGlobalFqdn"] = {
        "must_contain": ["dotted-global-fqdn"],
        "global.fqdn.domain": "lab.local",
    }
    r_dgf = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "dotted-global-fqdn"}}}))
    assert tomllib.loads(r_dgf.body.decode())["global"]["fqdn"] == {"source": "from-dhcp", "domain": "lab.local"}

    storage.answers["Default"]["global"].pop("root-password", None)
    storage.answers["Default"]["global"]["root-password-hashed"] = "$6$default$hash"
    storage.answers["DottedPlainPass"] = {
        "must_contain": ["dotted-plain-pass"],
        "global.root-password": "override-plain",
    }
    r_dpp = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "dotted-plain-pass"}}}))
    g_dpp = tomllib.loads(r_dpp.body.decode())["global"]
    assert g_dpp["root-password"] == "override-plain"
    assert "root-password-hashed" not in g_dpp

    # 4. Null or empty disk-list in child preserves Default's filter and filter-match
    storage.answers["Default"]["disk-setup"] = {
        "filesystem": "zfs",
        "zfs.raid": "raid1",
        "filter.ID_SERIAL": "NVME*",
        "filter-match": "all",
    }
    for tag, child_disk in (
        ("null-disk-list", {"disk-list": None}),
        ("empty-disk-list", {"disk-list": []}),
        ("blank-disk-list", {"disk-list": ""}),
    ):
        storage.answers[f"Child_{tag}"] = {"must_contain": [tag], "disk-setup": child_disk}
        resp = await main.post_answer(FakeRequest({"dmi": {"system": {"name": tag}}}))
        ds = tomllib.loads(resp.body.decode())["disk-setup"]
        assert ds["filter"] == {"ID_SERIAL": "NVME*"}
        assert ds["filter-match"] == "all"
        assert "disk-list" not in ds


async def test_default_fallback_normalizes_dotted_keys_and_blank_overrides(isolated_env):
    main = isolated_env["main"]
    storage = isolated_env["storage"]

    # 1. Whitespace-only root-password-hashed does not erase valid root-password
    pw_data = {"global": {"root-password": "secret", "root-password-hashed": "   "}}
    storage.normalize_answer(pw_data)
    assert pw_data["global"] == {"root-password": "secret"}

    # 2. Empty dotted siblings do not clobber valid scalars in either key order
    assert storage.nested_answer({"global": {"fqdn": "pve.local"}, "global.fqdn.source": ""}) == {
        "global": {"fqdn": "pve.local"}
    }
    assert storage.nested_answer({"global.fqdn.source": "", "global": {"fqdn": "pve.local"}}) == {
        "global": {"fqdn": "pve.local"}
    }
    # False and 0 remain valid non-empty table values and are never dropped
    assert storage.nested_answer({"network": {"interface-name-pinning": {"enabled": False}}}) == {
        "network": {"interface-name-pinning": {"enabled": False}}
    }

    # 3. Default fallback path normalizes top-level dotted keys just like child inheritance
    storage.answers["Default"] = {
        "global": {"fqdn": "pve.local", "root-password": "plain"},
        "global.reboot-on-error": "false",
        "global.root-password-hashed": "$6$hash",
        "global.fqdn.source": "",
        "disk-setup.filesystem": "ext4",
        "disk-setup.zfs.raid": "raid1",
        "disk-setup.disk_list": ["sda"],
    }
    resp = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "fallback"}}}))
    parsed = tomllib.loads(resp.body.decode())
    assert parsed["global"]["fqdn"] == "pve.local"
    assert parsed["global"]["reboot-on-error"] is False
    assert parsed["global"]["root-password-hashed"] == "$6$hash"
    assert "root-password" not in parsed["global"]
    assert parsed["disk-setup"] == {"filesystem": "ext4", "disk-list": ["sda"]}

    # 4. Blank child filesystem or network.source preserves Default values
    storage.answers["Default"] = {
        "global": {"fqdn": "pve.local", "root-password": "secret"},
        "network": {"source": "from-dhcp"},
        "disk-setup": {"filesystem": "zfs", "zfs.raid": "raid1", "disk-list": ["sda"]},
    }
    storage.answers["BlankOverrides"] = {
        "must_contain": ["blank-overrides"],
        "network": {"source": ""},
        "disk-setup": {"filesystem": "   "},
    }
    r_blank = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "blank-overrides"}}}))
    parsed_blank = tomllib.loads(r_blank.body.decode())
    assert parsed_blank["network"]["source"] == "from-dhcp"
    assert parsed_blank["disk-setup"]["filesystem"] == "zfs"
    assert parsed_blank["disk-setup"]["zfs"] == {"raid": "raid1"}


async def test_numeric_and_bool_filter_and_mapping_values_preserved_as_strings(isolated_env):
    main = isolated_env["main"]
    storage = isolated_env["storage"]

    # has_value treats 0 and False as present while rejecting empty/null values
    assert storage.has_value(0) is True
    assert storage.has_value(False) is True
    assert storage.has_value(0.0) is True
    assert storage.has_value({"ID_ATA_ROTATION_RATE_RPM": 0}) is True
    assert storage.has_value(None) is False
    assert storage.has_value("") is False
    assert storage.has_value("   ") is False
    assert storage.has_value([]) is False
    assert storage.has_value({}) is False

    # Legacy child with numeric/bool filter values overrides Default's disk-list
    # and emits quoted TOML strings for Proxmox BTreeMap<String, String> tables
    storage.answers["SsdNode"] = {
        "must_contain": ["ssd-node"],
        "network": {
            "source": "from-answer",
            "cidr": "10.0.0.20/24",
            "dns": "1.1.1.1",
            "gateway": "10.0.0.1",
            "filter.ID_VENDOR_ID": 8086,
            "vlan.vid": 10,
            "vlan.filter.ID_MODEL_ID": 1533,
            "bond.mode": "active-backup",
            "bond.filter.RO": False,
        },
        "network.interface-name-pinning": {"enabled": True},
        "network.interface-name-pinning.mapping": {"aa:bb:cc:dd:ee:ff": 0},
        "disk-setup": {
            "filter.ID_ATA_ROTATION_RATE_RPM": 0,
            "filter.ID_VENDOR_ID": 8086,
            "filter.CUSTOM_FLAG": True,
        },
    }

    resp = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "ssd-node"}}}))
    body = resp.body.decode()
    parsed = tomllib.loads(body)

    assert "disk-list" not in parsed["disk-setup"]
    assert parsed["disk-setup"]["filter"] == {
        "ID_ATA_ROTATION_RATE_RPM": "0",
        "ID_VENDOR_ID": "8086",
        "CUSTOM_FLAG": "true",
    }
    assert parsed["network"]["filter"] == {"ID_VENDOR_ID": "8086"}
    assert parsed["network"]["vlan"] == {"vid": 10, "filter": {"ID_MODEL_ID": "1533"}}
    assert parsed["network"]["bond"] == {"mode": "active-backup", "filter": {"RO": "false"}}
    assert parsed["network"]["interface-name-pinning"] == {
        "enabled": True,
        "mapping": {"aa:bb:cc:dd:ee:ff": "0"},
    }
    assert 'ID_ATA_ROTATION_RATE_RPM = "0"' in body
    # Stored answer remains untouched (non-destructive)
    assert storage.answers["SsdNode"]["disk-setup"]["filter.ID_ATA_ROTATION_RATE_RPM"] == 0

    # Standalone answer with empty disk-list and filter = 0 keeps filter and drops disk-list
    standalone = {
        "disk-setup": {
            "filesystem": "zfs",
            "disk-list": [],
            "filter.ID_ATA_ROTATION_RATE_RPM": 0,
        }
    }
    storage.normalize_answer(standalone)
    assert "disk-list" not in standalone["disk-setup"]
    assert standalone["disk-setup"]["filter.ID_ATA_ROTATION_RATE_RPM"] == "0"


async def test_same_key_blank_child_overrides_preserve_default_while_false_and_zero_override(isolated_env):
    main = isolated_env["main"]
    storage = isolated_env["storage"]

    # 1. Same-key blanks (empty string, whitespace, empty list) preserve Default values
    storage.answers["Default"] = {
        "global": {
            "keyboard": "de",
            "country": "at",
            "fqdn.source": "from-dhcp",
            "fqdn.domain": "default.local",
            "mailto": "admin@default.local",
            "timezone": "Europe/Vienna",
            "root-password": "default-secret",
            "reboot-on-error": True,
        },
        "network": {
            "source": "from-answer",
            "cidr": "10.0.0.10/24",
            "dns": "1.1.1.1",
            "gateway": "10.0.0.1",
        },
        "network.interface-name-pinning": {"enabled": True},
        "disk-setup": {
            "filesystem": "zfs",
            "zfs.raid": "raid1",
            "zfs.copies": 2,
            "disk-list": ["sda", "sdb"],
        },
    }
    storage.answers["BlankSameKeys"] = {
        "must_contain": ["blank-same-keys"],
        "global": {
            "country": "",
            "timezone": "   ",
            "root-password": "",
            "fqdn.source": "from-dhcp",
            "fqdn.domain": "",
        },
        "network": {"cidr": "  "},
        "disk-setup": {
            "zfs.raid": "",
            "disk-list": [],
        },
    }
    r1 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "blank-same-keys"}}}))
    p1 = tomllib.loads(r1.body.decode())
    assert p1["global"]["country"] == "at"
    assert p1["global"]["timezone"] == "Europe/Vienna"
    assert p1["global"]["root-password"] == "default-secret"
    assert p1["global"]["fqdn"] == {"source": "from-dhcp", "domain": "default.local"}
    assert p1["network"]["cidr"] == "10.0.0.10/24"
    assert p1["disk-setup"]["zfs"]["raid"] == "raid1"
    assert p1["disk-setup"]["disk-list"] == ["sda", "sdb"]

    # Blank root-password-hashed on child also preserves Default's root-password-hashed
    storage.answers["Default"]["global"].pop("root-password")
    storage.answers["Default"]["global"]["root-password-hashed"] = "$6$default$hash"
    storage.answers["BlankHashed"] = {
        "must_contain": ["blank-hashed-same"],
        "global": {"root-password-hashed": "   "},
        "disk-setup": {"disk-list": ""},
    }
    r2 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "blank-hashed-same"}}}))
    p2 = tomllib.loads(r2.body.decode())
    assert p2["global"]["root-password-hashed"] == "$6$default$hash"
    assert p2["disk-setup"]["disk-list"] == ["sda", "sdb"]

    # 2. Intentional False and 0 overrides on child DO replace Default's True / non-zero values
    storage.answers["FalseAndZeroChild"] = {
        "must_contain": ["false-zero-child"],
        "global": {"reboot-on-error": False},
        "network.interface-name-pinning": {"enabled": False},
        "disk-setup": {"zfs.copies": 0},
    }
    r3 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "false-zero-child"}}}))
    p3 = tomllib.loads(r3.body.decode())
    assert p3["global"]["reboot-on-error"] is False
    assert p3["network"]["interface-name-pinning"]["enabled"] is False
    assert p3["disk-setup"]["zfs"]["copies"] == 0

    # 3. Switching Default static fqdn to dynamic with blank fqdn.domain omits domain cleanly
    storage.answers["Default"]["global"].pop("fqdn.source", None)
    storage.answers["Default"]["global"].pop("fqdn.domain", None)
    storage.answers["Default"]["global"]["fqdn"] = "static.default.local"
    storage.answers["DhcpBlankDomain"] = {
        "must_contain": ["dhcp-blank-domain"],
        "global": {"fqdn.source": "from-dhcp", "fqdn.domain": ""},
    }
    r4 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "dhcp-blank-domain"}}}))
    p4 = tomllib.loads(r4.body.decode())
    assert p4["global"]["fqdn"] == {"source": "from-dhcp"}


async def test_nic_pinning_strips_orphaned_mappings_non_destructively(isolated_env, nicegui_client):
    from nicegui import ui
    from autopve.tabs.settings import NetworkInterfacePinning

    main = isolated_env["main"]
    storage = isolated_env["storage"]

    # 1. Unchecking Enable in NIC Pinning keeps saved MAC mappings in storage
    # while omitting [network.interface-name-pinning] and mapping from /answer TOML
    storage.answers["PinToggle"] = {
        "must_contain": ["pin-toggle"],
        "network.interface-name-pinning": {"enabled": True},
        "network.interface-name-pinning.mapping": {"aa:bb:cc:dd:ee:ff": "nic0"},
    }
    with nicegui_client:
        NetworkInterfacePinning(answer="PinToggle")
        cb = [e for e in nicegui_client.elements.values() if isinstance(e, ui.checkbox)][-1]
        assert cb.value is True
        cb.value = False

    assert storage.answers["PinToggle"]["network.interface-name-pinning.mapping"] == {"aa:bb:cc:dd:ee:ff": "nic0"}
    r1 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "pin-toggle"}}}))
    body1 = r1.body.decode()
    assert "interface-name-pinning" not in body1
    assert "interface-name-pinning" not in tomllib.loads(body1)["network"]

    # 2. Explicit enabled=False keeps enabled=false and strips mappings (including child overriding Default)
    storage.answers["Default"]["network.interface-name-pinning"] = {"enabled": True}
    storage.answers["Default"]["network.interface-name-pinning.mapping"] = {"aa:bb:cc:dd:ee:ff": "nic0"}
    storage.answers["PinExplicitOff"] = {
        "must_contain": ["pin-explicit-off"],
        "network.interface-name-pinning": {"enabled": False},
    }
    r2 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "pin-explicit-off"}}}))
    net2 = tomllib.loads(r2.body.decode())["network"]
    assert net2["interface-name-pinning"] == {"enabled": False}
    assert storage.answers["Default"]["network.interface-name-pinning.mapping"] == {"aa:bb:cc:dd:ee:ff": "nic0"}

    # 3. Default(enabled=True) + Child(mapping only, checkbox unchecked) inherits enabled=true and emits both
    storage.answers["Default"].pop("network.interface-name-pinning.mapping", None)
    storage.answers["PinChildMapOnly"] = {
        "must_contain": ["pin-child-map"],
        "network.interface-name-pinning.mapping": {"11:22:33:44:55:66": "nic1"},
    }
    r3 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "pin-child-map"}}}))
    net3 = tomllib.loads(r3.body.decode())["network"]
    assert net3["interface-name-pinning"] == {
        "enabled": True,
        "mapping": {"11:22:33:44:55:66": "nic1"},
    }

    # 4. Disabled/unchecked Default pinning mappings must NOT leak into a child that enables pinning
    storage.answers["Default"].pop("network.interface-name-pinning", None)
    storage.answers["Default"]["network.interface-name-pinning.mapping"] = {"aa:bb:cc:dd:ee:ff": "nic0"}
    storage.answers["PinChildOwnEnable"] = {
        "must_contain": ["pin-child-own-enable"],
        "network.interface-name-pinning": {"enabled": True},
        "network.interface-name-pinning.mapping": {"11:22:33:44:55:66": "nic0"},
    }
    r4 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "pin-child-own-enable"}}}))
    net4 = tomllib.loads(r4.body.decode())["network"]
    assert net4["interface-name-pinning"] == {
        "enabled": True,
        "mapping": {"11:22:33:44:55:66": "nic0"},
    }
    # Stored Default mapping stays untouched (non-destructive)
    assert storage.answers["Default"]["network.interface-name-pinning.mapping"] == {"aa:bb:cc:dd:ee:ff": "nic0"}


async def test_blank_boolean_fields_are_omitted_non_destructively(isolated_env):
    main = isolated_env["main"]
    storage = isolated_env["storage"]

    storage.answers["Default"] = {
        "global": {
            "fqdn": "pve.local",
            "root-password": "secret",
            "reboot-on-error": "",
        },
        "network": {"source": "from-dhcp"},
        "network.interface-name-pinning": {"enabled": ""},
        "network.interface-name-pinning.mapping": {"aa:bb:cc:dd:ee:ff": "nic0"},
    }
    resp = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "blank-bool-node"}}}))
    parsed = tomllib.loads(resp.body.decode())
    assert "reboot-on-error" not in parsed["global"]
    assert "interface-name-pinning" not in parsed["network"]
    assert storage.answers["Default"]["global"]["reboot-on-error"] == ""
    assert storage.answers["Default"]["network.interface-name-pinning"]["enabled"] == ""


async def test_blank_dynamic_fqdn_without_source_or_domain_is_pruned(isolated_env):
    storage = isolated_env["storage"]

    blank_flat = {"global": {"fqdn.source": "", "fqdn.domain": "  "}}
    storage.normalize_answer(blank_flat)
    assert storage.nested_answer(blank_flat) == {}

    blank_nested = {"global": {"fqdn": {"source": "", "domain": "   "}}}
    storage.normalize_answer(blank_nested)
    assert storage.nested_answer(blank_nested) == {}


async def test_nested_answer_preserves_nonempty_values_over_empty_dotted_siblings(isolated_env):
    storage = isolated_env["storage"]

    assert storage.nested_answer({"global": {"fqdn": "pve.local"}, "global.fqdn": {"source": ""}}) == {
        "global": {"fqdn": "pve.local"}
    }
    assert storage.nested_answer({"global": {"fqdn": "pve.local"}, "global.fqdn": ""}) == {
        "global": {"fqdn": "pve.local"}
    }
    assert storage.nested_answer({"network": {"bond": {"mode": "802.3ad"}}, "network.bond": {"mode": ""}}) == {
        "network": {"bond": {"mode": "802.3ad"}}
    }


async def test_legacy_disk_list_preserved_when_disk_list_key_is_blank(isolated_env):
    main = isolated_env["main"]
    storage = isolated_env["storage"]

    storage.answers["Default"]["disk-setup"] = {
        "filesystem": "zfs",
        "zfs.raid": "raid1",
        "disk-list": "",
        "disk_list": ["sda", "sdb"],
    }
    resp = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "legacy-disk-node"}}}))
    parsed = tomllib.loads(resp.body.decode())
    assert parsed["disk-setup"]["disk-list"] == ["sda", "sdb"]
    assert "disk_list" not in parsed["disk-setup"]


async def test_whitespace_only_filter_entries_are_ignored(isolated_env):
    main = isolated_env["main"]
    storage = isolated_env["storage"]

    storage.answers["Default"] = {"global": {"fqdn": "default.local"}}
    storage.answers["SpaceMustContain"] = {
        "must_contain": [" ", "\t"],
        "global": {"fqdn": "space-match.local"},
    }
    storage.answers["SpaceMustNotContain"] = {
        "must_contain": ["target-node"],
        "must_not_contain": [" "],
        "global": {"fqdn": "target.local"},
    }
    r1 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "other-node"}}}))
    assert tomllib.loads(r1.body.decode())["global"]["fqdn"] == "default.local"
    r2 = await main.post_answer(FakeRequest({"dmi": {"system": {"name": "target-node"}}}))
    assert tomllib.loads(r2.body.decode())["global"]["fqdn"] == "target.local"

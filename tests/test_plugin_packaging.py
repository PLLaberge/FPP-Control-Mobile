"""
The FPP plugin packaging, checked statically.

None of this can be tested against real FPP without a Pi — see docs/DEPLOY.md.
What is worth catching here is the class of mistake that only surfaces once
someone tries to install it: a typo'd field FPP silently ignores, a script
with a syntax error, a systemd template missing a placeholder fpp_install.sh
fills in, a menu link to a route the service does not serve.

Ported from New-FPP-Voting's tests/test_plugin_packaging.py.
"""
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

REQUIRED_LIFECYCLE_SCRIPTS = [
    "fpp_install.sh", "fpp_uninstall.sh",
    "preStart.sh", "postStart.sh", "preStop.sh", "postStop.sh",
]
SERVICE = ROOT / "deploy" / "fppctl.service.template"
INSTALL = ROOT / "scripts" / "fpp_install.sh"


# ---------------------------------------------------------------- pluginInfo
def test_plugin_info_is_valid_json_with_the_fields_fpp_requires():
    info = json.loads((ROOT / "pluginInfo.json").read_text())
    for field in ("repoName", "name", "author", "description", "homeURL",
                  "srcURL", "bugURL", "versions"):
        assert field in info, f"pluginInfo.json is missing {field!r}"
    assert info["repoName"] == "FPP-Control-Mobile"
    assert info["srcURL"].endswith(".git") and info["srcURL"].startswith("https://")
    assert info["versions"]
    for v in info["versions"]:
        for field in ("minFPPVersion", "maxFPPVersion", "branch"):
            assert field in v


def test_plugin_info_version_bands_do_not_leave_a_gap():
    """maxFPPVersion "0" means unbounded WITHIN that entry's own major
    version, not "and everything after" — one {min:8.0, max:0} entry covers
    only v8.x. Covering 9+ needs a band per major. Assert no gap or overlap so
    a future edit can't reintroduce a version FPP silently refuses."""
    info = json.loads((ROOT / "pluginInfo.json").read_text())
    bands = sorted(info["versions"], key=lambda v: float(v["minFPPVersion"]))
    assert float(bands[0]["minFPPVersion"]) <= 8.0
    assert bands[-1]["maxFPPVersion"] == "0", \
        "the last band must be open-ended, or a future FPP major is silently unsupported"
    for prev, nxt in zip(bands, bands[1:]):
        assert int(float(prev["maxFPPVersion"])) + 1 == int(float(nxt["minFPPVersion"])), \
            f"gap or overlap between {prev} and {nxt}"


def test_plugin_info_does_not_declare_python_deps_installed_system_wide():
    """FPP 10+ installs dependencies.python with `pip install
    --break-system-packages` against the SYSTEM python — exactly what the
    ship-a-venv decision exists to avoid. fpp_install.sh does its own venv
    install; this field must stay empty."""
    info = json.loads((ROOT / "pluginInfo.json").read_text())
    assert "python" not in info.get("dependencies", {})


def test_plugin_info_declares_the_venv_module_as_a_system_dependency():
    """`python3 -m venv` fails outright on an image that never installed
    python3-venv. Declaring it here means FPP installs it before
    fpp_install.sh runs."""
    info = json.loads((ROOT / "pluginInfo.json").read_text())
    assert "python3-venv" in info.get("dependencies", {}).get("packages", [])


# ------------------------------------------------------------------ scripts
def test_every_lifecycle_script_exists_and_is_executable():
    for name in REQUIRED_LIFECYCLE_SCRIPTS:
        path = ROOT / "scripts" / name
        assert path.is_file(), f"missing scripts/{name}"
        assert path.stat().st_mode & 0o111, f"scripts/{name} is not executable"


def test_every_lifecycle_script_is_valid_bash():
    """bash, not sh: a real sister-plugin install failed with dash choking on
    FPP's own ${FPPDIR}/scripts/common, which is bash-only. `sh -n` would pass
    the broken shebang straight through."""
    for name in REQUIRED_LIFECYCLE_SCRIPTS:
        path = ROOT / "scripts" / name
        assert path.read_text().startswith("#!/bin/bash"), \
            f"scripts/{name} must be #!/bin/bash"
        result = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
        assert result.returncode == 0, f"scripts/{name}: {result.stderr}"


def test_the_state_dir_is_created_and_handed_to_the_service_user():
    """No database, no seed step — but the service (running as $FPPUSER)
    writes config.json and the session key into plugindata itself, so the
    directory must exist and be owned by $FPPUSER before the unit starts. A
    root-owned dir here means "cannot write session key" on the first page
    load, with nothing wrong visible before that (the sister plugin hit this
    class of bug with its database, 2026-08-21)."""
    install = INSTALL.read_text()
    mkdir_at = install.index('mkdir -p "$DATA_DIR"')
    chown_at = install.index('chown -R "${FPPUSER}')
    assert mkdir_at < chown_at
    assert "init_db" not in install, "this plugin has no database or seed step"


def test_install_references_files_that_actually_exist():
    install = INSTALL.read_text()
    assert (ROOT / "requirements.txt").is_file()
    assert "requirements.txt" in install
    assert SERVICE.is_file()
    assert "fppctl.service.template" in install
    assert "${FPPDIR}/scripts/common" in install, "must source FPP's common helpers"


def test_uninstall_leaves_the_state_dir_in_place():
    text = (ROOT / "scripts" / "fpp_uninstall.sh").read_text()
    assert "rm -f /etc/systemd/system/fppctl.service" in text
    assert "rm -rf" not in text.replace("rm -rf venv", ""), \
        "uninstall must not delete plugindata — settings and the session key live there"


def test_fpp_start_stop_hooks_do_not_couple_the_service_to_fppds_lifecycle():
    """Deliberate: this plugin controls a running show and must not restart
    every time fppd does. A `systemctl stop`/`start fppctl` creeping into
    these hooks would silently undo that — see scripts/preStart.sh."""
    for name in ("preStart.sh", "postStop.sh", "preStop.sh"):
        text = (ROOT / "scripts" / name).read_text()
        assert "systemctl stop fppctl" not in text
        assert "systemctl start fppctl" not in text
    # postStart.sh may only *start if not running*, never stop.
    post = (ROOT / "scripts" / "postStart.sh").read_text()
    assert "systemctl stop fppctl" not in post


# ------------------------------------------------------------------- systemd
def test_the_systemd_template_has_every_placeholder_fpp_install_fills_in():
    template = SERVICE.read_text()
    install = INSTALL.read_text()
    for placeholder in ("__PLUGIN_DIR__", "__DATA_DIR__", "__FPP_USER__",
                        "__FPP_GROUP__", "__PORT__"):
        assert placeholder in template, f"template never uses {placeholder}"
        assert placeholder in install, f"fpp_install.sh never substitutes {placeholder}"


def test_the_systemd_unit_runs_the_right_app_and_restarts_on_failure():
    template = SERVICE.read_text()
    assert "Restart=on-failure" in template
    assert "uvicorn fppctl.service:app" in template
    assert "__PLUGIN_DIR__/venv/bin/uvicorn" in template, "must use the plugin's own venv"
    assert "FPPCTL_STATE_DIR=__DATA_DIR__" in template
    assert "FPPCTL_VOTING_URL=" in template, "wire the sister plugin in by default"


# ---------------------------------------------------------------------- menu
def test_menu_points_at_the_control_page_the_service_serves():
    menu = (ROOT / "menu.inc").read_text()
    assert '"$base/"' in menu, "the status entry must link to the control page root"
    assert "/admin" not in menu, "this plugin has no /admin — the control page is the UI"
    assert "getenv('FPPCTL_PORT')" in menu


def test_menu_has_at_most_one_entry_per_type():
    """PLUGIN_GUIDELINES.md #9.1 — a second entry of the same type silently
    overwrites the first."""
    menu = (ROOT / "menu.inc").read_text()
    body = menu[menu.index("$menuEntries = Array("):menu.index("foreach")]
    active = "\n".join(l for l in body.splitlines() if not l.strip().startswith("#"))
    dupes = [t for t in ("status", "content", "output", "help")
             if active.count(f"'type' => '{t}'") > 1]
    assert not dupes, f"more than one menu entry for type(s): {dupes}"

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_systemd_installer_uses_canonical_venv_python() -> None:
    installer = (ROOT / "deploy/systemd/install.sh").read_text()
    bootstrap = (ROOT / "scripts/server/bootstrap_and_verify_production.sh").read_text()
    canonical = "/opt/businesaios/.venv/bin/python"
    assert 'PYTHON_BIN="${PYTHON_BIN:-${APP_DIR}/.venv/bin/python}"' in installer
    assert 'PYTHON_BIN="${PYTHON_BIN:-python3}"' not in installer
    assert 'runuser -u "$RUNTIME_USER" -- test -x "$PYTHON_BIN"' in installer
    for name in ("businesaios-api.service", "businesaios-worker.service"):
        assert canonical in (ROOT / "deploy/systemd" / name).read_text()
    assert 'PYTHON_BIN="$BUSINESAIOS_DEPLOY_ROOT/.venv/bin/python"' in bootstrap


def test_uiii_native_install_and_all_service_startup_guards():
    installer = (ROOT / 'deploy/systemd/install.sh').read_text()
    assert 'cargo test --manifest-path' in installer
    assert 'cargo build --manifest-path' in installer
    assert '--locked --offline --target-dir' in installer
    assert installer.index('  build_uiii_native\n') < installer.index('run_root systemctl restart')
    for name in ('api', 'worker', 'connector-telegram'):
        unit = (ROOT / f'deploy/systemd/businesaios-{name}.service').read_text()
        assert 'BAIOS_UIII_ANALYTICS_LIBRARY=/opt/businesaios/lib/libuiii_core.so' in unit
        assert 'diagnostics()["status"] == "native_verified"' in unit

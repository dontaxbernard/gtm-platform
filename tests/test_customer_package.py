"""The package a customer gets: what is in it, that it runs, and that installing or updating is all or nothing."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PYTHON_STUB = """#!/bin/bash
# python3: real for code, fake for making the package folder (no internet in tests)
if [[ "$1 $2" == "-m venv" ]]; then
  [[ -z "${FAKE_VENV_FAIL:-}" ]] || exit 1
  mkdir -p "$3/bin"; cp "$0" "$3/bin/python3"; exit 0
fi
if [[ "$1 $2" == "-m pip" ]]; then echo "$@" >> "$FAKE_LOG"; exit "${FAKE_PIP_RC:-0}"; fi
if [[ -n "${FAKE_OLD_PYTHON:-}" && "$2" == *version_info* ]]; then exit 1; fi
exec "%s" "$@"
"""
CLAUDE_STUB = """#!/bin/bash
[[ "$1" != --version ]] || { echo "${FAKE_CLAUDE-2.1.332} (Claude Code)"; exit 0; }
echo "claude $*" >> "$FAKE_LOG"; exit "${FAKE_PLUGIN_RC:-0}"
"""


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The package exactly as CI's "Package plugin" step makes it, from the last commit."""
    folder = tmp_path_factory.mktemp("package")
    subprocess.run(["git", "archive", "--format=tar.gz", "--prefix=pkg/", "-o", str(folder / "p.tar.gz"), "HEAD"],
                   cwd=ROOT, check=True)
    with tarfile.open(folder / "p.tar.gz") as archive:
        archive.extractall(folder, filter="data")
    return folder / "pkg"


@pytest.fixture
def package(built: Path, tmp_path: Path) -> Path:
    return Path(shutil.copytree(built, tmp_path / "gtm-platform-new"))


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    for name, text in (("python3.13", PYTHON_STUB % sys.executable), ("claude", CLAUDE_STUB),
                       ("secret-tool", "#!/bin/bash\n")):
        (stubs / name).write_text(text)
        (stubs / name).chmod(0o755)
    for name in ("python3.12", "python3.11", "python3.14", "python3.15", "python3"):
        shutil.copy(stubs / "python3.13", stubs / name)
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / ".gitconfig").write_text("[user]\n\tname = Jane\n\temail = jane@example.com\n")
    return {"HOME": str(tmp_path / "home"), "PATH": f"{stubs}:/usr/bin:/bin", "FAKE_LOG": str(tmp_path / "log")}


def install(package: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(package / "cli" / "install-customer.sh"), *args], env=env, capture_output=True,
                          text=True, timeout=120, check=False)


def dest(env: dict[str, str]) -> Path:
    return Path(env["HOME"]) / "gtm" / "gtm-platform"


def test_the_package_holds_the_engine_and_none_of_its_build_records(built: Path) -> None:
    for name in ("cli/gtm", "cli/install-customer.sh", "hooks/hooks.json", "docs/CUSTOMER_GUIDE.md", "LICENSE",
                 "requirements-runtime.txt", ".claude-plugin/marketplace.json", "templates/client-repo/.gitignore"):
        assert (built / name).is_file(), name
    for name in ("tests", ".github", ".claude", ".git", "docs/reviews", "docs/BUILD_REPORT.md", "quality",
                 "gtm/quality", "CODEOWNERS", "requirements.txt"):
        assert not (built / name).exists(), name


def test_every_link_in_the_packaged_documents_works(built: Path) -> None:
    broken = []
    for doc in [*built.glob("docs/**/*.md"), *built.glob("skills/**/*.md")]:
        for link in re.findall(r"\]\(([^)#\s]+)(?:#[^)]*)?\)", doc.read_text(encoding="utf-8")):
            if "://" not in link and not (doc.parent / link).exists():
                broken.append(f"{doc.relative_to(built)}: {link}")
    assert not broken


def test_every_command_in_the_package_starts(built: Path) -> None:
    """Nothing left out of the package is needed by what is in it."""
    e = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    modules = [".".join(p.relative_to(built).with_suffix("").parts) for p in (built / "gtm").rglob("*.py")]
    code = "import importlib\nfor m in " + repr(modules) + ": importlib.import_module(m)"
    subprocess.run([sys.executable, "-c", code], cwd=built, env=e, check=True)
    for script in sorted((built / "scripts").glob("*.py")):
        proc = subprocess.run([sys.executable, str(script), "--help"], cwd=built, env=e, capture_output=True, text=True,
                              check=False)
        assert proc.returncode == 0 and "Traceback" not in proc.stderr, (script.name, proc.stderr)


def test_install_then_update_keeps_data_and_the_old_version(package: Path, env: dict[str, str], tmp_path: Path) -> None:
    proc = install(package, env)
    assert proc.returncode == 0, proc.stderr
    assert "done: gtm " in proc.stdout and (dest(env) / "cli" / "gtm").is_file()
    assert not (dest(env).parent / "gtm-platform.previous").exists()
    log = (tmp_path / "log").read_text()
    assert "--require-hashes --no-deps" in log and f"claude plugin marketplace add {dest(env)}" in log
    assert "claude plugin install gtm@gtm-platform" in log
    link = Path(env["HOME"]) / ".local" / "bin" / "gtm"
    assert link.resolve() == dest(env) / "cli" / "gtm"
    shutil.rmtree(package)  # the unpacked folder isn't needed any more
    assert subprocess.run([str(link), "version"], env=env, capture_output=True, text=True, check=True).stdout.startswith("gtm ")

    data = dest(env).parent / "gtm-review" / "registry"
    data.mkdir(parents=True)
    (data / "clients.json").write_text("mine")
    (dest(env) / "old-file").write_text("only in the old version")
    newer = Path(shutil.copytree(dest(env), tmp_path / "newer", ignore=shutil.ignore_patterns(".venv", "old-file")))
    previous = dest(env).parent / "gtm-platform.previous"
    manifest = Path(".claude-plugin") / "plugin.json"
    for version in ("9.0.0", "9.1.0"):  # the second is an update over an existing .previous
        before = (dest(env) / manifest).read_text()
        (newer / manifest).write_text(re.sub(r'"version": "[^"]+"', f'"version": "{version}"', before))
        assert install(newer, {**env, "FAKE_PLUGIN_RC": "1"}).returncode != 0
        assert install(newer, env).returncode == 0  # "run this again" must not lose the version to go back to
        assert (previous / manifest).read_text() == before
        assert f"gtm {version}" in subprocess.run([str(link), "version"], env=env, capture_output=True, text=True).stdout
    assert not (dest(env) / "old-file").exists() and (data / "clients.json").read_text() == "mine"
    assert not [p.name for p in dest(env).parent.glob(".gtm-platform.*")]


@pytest.mark.parametrize("newer", ["python3.13", "python3.14", "python3.15"])
def test_an_old_python3_beside_a_newer_one_does_not_stop_the_install(package: Path, env: dict[str, str],
                                                                     tmp_path: Path, newer: str) -> None:
    """A Mac as it was found on 22 Dec 2026: Apple's python3 3.9.6 first, and only python3.15 from python.org."""
    for name in ("python3.11", "python3.12", "python3.13", "python3.14", "python3.15", "python3"):
        if name != newer:
            old = tmp_path / "stubs" / name
            old.write_text('#!/bin/bash\n[[ "$1" == -V ]] && echo "Python 3.9.6"\nexit 1\n')
    proc = install(package, env)
    assert proc.returncode == 0, proc.stderr
    assert (Path(env["HOME"]) / ".local" / "bin" / "gtm").is_symlink() and "done: gtm " in proc.stdout


@pytest.mark.parametrize(
    ("extra", "why"),
    [
        ({"FAKE_PIP_RC": "1"}, "could not install the engine's packages; nothing was changed"),
        ({"FAKE_VENV_FAIL": "1"}, "could not create the engine's Python folder"),
        ({"FAKE_OLD_PYTHON": "1"}, "Python 3.11 or later is missing"),
        ({"FAKE_CLAUDE": "2.1.99"}, "Claude Code 2.1.332 or later is needed (found: 2.1.99)"),
        ({"FAKE_CLAUDE": "garbled"}, "(found: unknown)"),
    ],
)
def test_a_failed_update_leaves_the_working_version(package: Path, env: dict[str, str], extra: dict[str, str],
                                                    why: str) -> None:
    dest(env).mkdir(parents=True)
    (dest(env) / "marker").write_text("working version")
    proc = install(package, {**env, **extra})
    assert proc.returncode != 0 and why in proc.stderr and "Traceback" not in proc.stderr
    assert [p.name for p in dest(env).parent.iterdir()] == ["gtm-platform"]  # no half-made folder left
    assert (dest(env) / "marker").read_text() == "working version"


def test_what_the_installer_refuses(package: Path, env: dict[str, str], tmp_path: Path) -> None:
    assert "takes none" in install(package, env, "--force").stderr
    helped = install(package, env, "--help")
    assert helped.returncode == 0 and "Install or update the GTM engine" in helped.stdout
    (tmp_path / "stubs" / "claude").rename(tmp_path / "claude")
    assert "Claude Code is missing" in install(package, env).stderr
    (tmp_path / "claude").rename(tmp_path / "stubs" / "claude")
    fake = tmp_path / "stubs" / "git"
    fake.write_text("#!/bin/bash\nexit 1\n")
    fake.chmod(0o755)
    assert "git is missing" in install(package, env).stderr
    fake.unlink()
    config = Path(env["HOME"]) / ".gitconfig"
    config.rename(tmp_path / "gitconfig")
    refused = install(package, env).stderr
    assert "git does not know who you are" in refused and "git config --global user.email" in refused
    (tmp_path / "gitconfig").rename(config)
    fake = tmp_path / "stubs" / "uname"
    fake.write_text("#!/bin/bash\necho Linux\n")
    fake.chmod(0o755)
    (tmp_path / "stubs" / "secret-tool").rename(tmp_path / "secret-tool")
    if not shutil.which("secret-tool", path="/usr/bin:/bin"):
        assert "secret-tool, which keeps your API key safe, is missing" in install(package, env).stderr
    (tmp_path / "secret-tool").rename(tmp_path / "stubs" / "secret-tool")
    assert not dest(env).exists()
    fake.write_text("#!/bin/bash\necho MINGW64_NT\n")
    fake.chmod(0o755)
    assert "macOS and Linux only" in install(package, env).stderr
    fake.unlink()
    (package / ".git").mkdir()
    assert "developer's copy, not a customer package" in install(package, env).stderr
    (package / ".git").rmdir()
    (dest(env) / ".git").mkdir(parents=True)
    assert "is a developer's copy; move it aside" in install(package, env).stderr
    shutil.rmtree(dest(env))
    assert install(package, env).returncode == 0
    assert "this is the installed copy" in install(dest(env), env).stderr


def test_a_run_stopped_after_the_swap_is_finished_by_the_next_one(package: Path, env: dict[str, str]) -> None:
    """The plugin step fails after the new copy is in place, then a crash mid-swap leaves only the old copy."""
    proc = install(package, {**env, "FAKE_PLUGIN_RC": "1"})
    assert proc.returncode != 0 and "Claude Code did not accept its plugin" in proc.stderr
    assert install(package, env).returncode == 0
    previous = dest(env).parent / "gtm-platform.previous"
    assert not previous.exists()  # the same version again is not a version to go back to
    dest(env).rename(previous)
    (previous / "marker").write_text("the last working version")
    assert install(package, env).returncode == 0
    assert (dest(env) / "cli" / "gtm").is_file() and (previous / "marker").is_file()


def test_the_license_reserves_all_rights_to_its_owner() -> None:
    text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert text.startswith("Copyright (c) 2026 Wade Compliance Solutions LLC. All rights reserved.")
    assert '"license": "UNLICENSED"' in (ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8")

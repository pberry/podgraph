import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from podgraph import cli
from podgraph.extract import DEFAULT_EFFORT, DEFAULT_MODEL, Extractor

ROOT = Path(__file__).parent.parent
SETTINGS = ["PODGRAPH_DB", "PODGRAPH_MODEL", "PODGRAPH_EFFORT", "ANTHROPIC_API_KEY"]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    # monkeypatch puts these back as they were, even after load_dotenv sets them.
    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)


def test_env_file_is_loaded(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text(f"PODGRAPH_DB={tmp_path / 'from_file.db'}\nANTHROPIC_API_KEY=sk-test\n")
    cli.main(["shows"], env_file=env)
    assert (tmp_path / "from_file.db").exists()
    assert os.environ["ANTHROPIC_API_KEY"] == "sk-test"


def test_shell_wins_over_env_file(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text(f"PODGRAPH_DB={tmp_path / 'from_file.db'}\n")
    monkeypatch.setenv("PODGRAPH_DB", str(tmp_path / "from_shell.db"))
    cli.main(["shows"], env_file=env)
    assert (tmp_path / "from_shell.db").exists()
    assert not (tmp_path / "from_file.db").exists()


def test_missing_env_file_is_fine(tmp_path):
    cli.main(["--db", str(tmp_path / "t.db"), "shows"], env_file=tmp_path / "nope.env")


def test_extractor_reads_settings_when_created(monkeypatch):
    fake = SimpleNamespace()
    monkeypatch.setenv("PODGRAPH_MODEL", "claude-test-model")
    assert Extractor(client=fake).model == "claude-test-model"
    assert Extractor(client=fake, model="claude-flag").model == "claude-flag"  # --model wins
    monkeypatch.setenv("PODGRAPH_MODEL", "")  # a blank line copied from .env.example
    monkeypatch.setenv("PODGRAPH_EFFORT", "")
    e = Extractor(client=fake)
    assert (e.model, e.effort) == (DEFAULT_MODEL, DEFAULT_EFFORT)


def test_env_is_ignored_and_example_is_not():
    def ignored(path):
        return subprocess.run(["git", "check-ignore", "-q", path], cwd=ROOT).returncode == 0

    if subprocess.run(["git", "rev-parse"], cwd=ROOT, capture_output=True).returncode != 0:
        pytest.skip("not a git checkout")
    assert ignored(".env")
    assert not ignored(".env.example")
    assert ".env" in (ROOT / ".dockerignore").read_text().split()

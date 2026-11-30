from pathlib import Path

import pytest

from beacon_agent import config
from beacon_agent.__main__ import main
from beacon_agent.config import ConfigError


def write(tmp_path: Path, **values: object) -> Path:
    path = tmp_path / "config.toml"
    base: dict[str, object] = {
        "beacon_url": "https://beacon.example",
        "token_file": str(tmp_path / "token"),
    }
    base.update(values)
    path.write_text(config.render(base))
    return path


def test_render_and_load_round_trip(tmp_path: Path) -> None:
    root = tmp_path / "src"
    root.mkdir()
    path = write(
        tmp_path,
        allowed_roots=[str(root)],
        max_concurrent=3,
        claude_path=str(tmp_path / "claude"),
        tls_allow_legacy_ca=True,
    )
    loaded = config.load(path, env={})
    assert loaded.allowed_roots == (root,)
    assert loaded.max_concurrent == 3
    assert loaded.tls_allow_legacy_ca
    assert loaded.home == tmp_path
    assert loaded.ws_url == "wss://beacon.example/api/agent/ws"


def test_quotes_and_backslashes_survive(tmp_path: Path) -> None:
    odd = 'C:\\Users\\a "b"'
    root = str(tmp_path / "x")  # absolute on every OS ("/x" is not on Windows)
    path = write(tmp_path, tmux_socket="", allowed_roots=[root], ca_file=None, extra_key=odd)
    assert config.load(path, env={}).extra == {"extra_key": odd}


def test_env_overrides(tmp_path: Path) -> None:
    path = write(tmp_path)
    ca = tmp_path / "ca.pem"
    loaded = config.load(path, env={"BEACON_CA_FILE": str(ca), "BEACON_TLS_ALLOW_LEGACY_CA": "1"})
    assert loaded.ca_file == ca
    assert loaded.tls_allow_legacy_ca


def test_http_url_maps_to_ws(tmp_path: Path) -> None:
    loaded = config.load(write(tmp_path, beacon_url="http://localhost:8000/beacon/"), env={})
    assert loaded.ws_url == "ws://localhost:8000/beacon/api/agent/ws"


@pytest.mark.parametrize(
    "values",
    [
        {"beacon_url": "ftp://x"},
        {"allowed_roots": ["relative/path"]},
        {"allowed_roots": "/not/a/list"},
        {"max_concurrent": -1},
        {"max_concurrent": True},
        {"claude_path": "claude"},
        {"tmux_socket": "a b"},
        {"allow_insecure_http": "yes"},
        {"allowed_tools": "Read"},
        {"allowed_tools": [""]},
    ],
)
def test_invalid_settings(tmp_path: Path, values: dict[str, object]) -> None:
    with pytest.raises(ConfigError):
        config.load(write(tmp_path, **values), env={})


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="does not exist"):
        config.load(tmp_path / "nope.toml", env={})


def test_token_must_be_a_machine_token(tmp_path: Path) -> None:
    loaded = config.load(write(tmp_path), env={})
    (tmp_path / "token").write_text("be_enrollment\n")
    with pytest.raises(ConfigError, match="machine token"):
        loaded.read_token()
    (tmp_path / "token").write_text("bm_abc\n")
    assert loaded.read_token() == "bm_abc"


def test_check_prints_what_it_would_do(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "token").write_text("bm_abc\n")
    path = write(tmp_path)
    assert main(["--config", str(path), "check"]) == 0
    out = capsys.readouterr().out
    assert "every start_session is refused" in out
    assert "bm_abc" not in out  # never print the credential


def test_check_fails_without_a_token(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--config", str(write(tmp_path)), "check"]) == 1
    assert "cannot read the machine token" in capsys.readouterr().err


@pytest.mark.parametrize(
    "url",
    ["http://beacon.example", "http://192.0.2.10:8000", "http://localhost.example"],
)
def test_plain_http_to_another_host_is_refused(tmp_path: Path, url: str) -> None:
    with pytest.raises(ConfigError, match="https://"):
        config.load(write(tmp_path, beacon_url=url), env={})


@pytest.mark.parametrize("url", ["http://localhost:8000", "http://127.0.0.1:8000", "http://[::1]"])
def test_plain_http_to_this_machine_is_accepted(tmp_path: Path, url: str) -> None:
    assert config.load(write(tmp_path, beacon_url=url), env={}).ws_url.startswith("ws://")


def test_plain_http_elsewhere_needs_the_operators_choice(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "token").write_text("bm_abc\n")
    path = write(tmp_path, beacon_url="http://beacon.example", allow_insecure_http=True)

    assert config.load(path, env={}).allow_insecure_http
    assert main(["--config", str(path), "check"]) == 0
    assert "not encrypted" in capsys.readouterr().out


def test_check_lists_the_tools_a_session_may_be_given(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "token").write_text("bm_abc\n")
    assert main(["--config", str(write(tmp_path)), "check"]) == 0
    assert "every start that asks for a tool rule is refused" in capsys.readouterr().out
    path = write(tmp_path, allowed_tools=["Read", "Bash(npm test *)"])
    assert main(["--config", str(path), "check"]) == 0
    assert "Allowed tools:   Read, Bash(npm test *)" in capsys.readouterr().out

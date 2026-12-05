"""TEST_: CLI без API та запису в реальну теку data."""

import pytest

from stations.cli import main


def test_help_lists_commands(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["stations", "--help"])
    with pytest.raises(SystemExit) as result:
        main()
    assert result.value.code == 0
    assert "{collect,run,scout,registry,clean,serve}" in capsys.readouterr().out


def test_collect_without_key_refuses(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr("stations.cli.storage.CSV_PATH", tmp_path / "TEST_data" / "stations.csv")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.setattr("stations.cli.load_dotenv", lambda *args: None)
    monkeypatch.setattr("sys.argv", ["stations", "collect"])
    with pytest.raises(SystemExit) as result:
        main()
    assert result.value.code == 2
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err
    assert not (tmp_path / "TEST_data").exists()


def test_serve_starts_server_on_requested_port(monkeypatch):
    ports = []
    monkeypatch.setattr("stations.serve.serve", lambda port, **kw: ports.append(port))
    monkeypatch.setattr("sys.argv", ["stations", "serve", "--port", "8123"])
    main()
    assert ports == [8123]


def test_gateway_token_counts_as_credentials(monkeypatch):
    from stations.cli import has_claude_credentials
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "TEST_token")
    assert has_claude_credentials()


def test_stations_model_overrides_default(monkeypatch, tmp_path):
    from stations import cli, config
    monkeypatch.setattr("stations.cli.storage.CSV_PATH", tmp_path / "TEST_data" / "stations.csv")
    monkeypatch.setattr(config, "MODEL", "claude-sonnet-5-5")
    monkeypatch.setenv("STATIONS_MODEL", "TEST_gateway-model")
    cli.load_env()
    assert config.MODEL == "TEST_gateway-model"

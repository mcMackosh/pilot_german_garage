"""TEST_: CLI без API та запису в реальну теку data."""

import pytest

from stations.cli import main


def test_help_lists_exactly_three_commands(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["stations", "--help"])
    with pytest.raises(SystemExit) as result:
        main()
    assert result.value.code == 0
    assert "{collect,clean,serve}" in capsys.readouterr().out


def test_collect_without_key_refuses(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr("stations.cli.storage.CSV_PATH", tmp_path / "TEST_data" / "stations.csv")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr("stations.cli.load_dotenv", lambda *args: None)
    monkeypatch.setattr("sys.argv", ["stations", "collect"])
    with pytest.raises(SystemExit) as result:
        main()
    assert result.value.code == 2
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err
    assert not (tmp_path / "TEST_data").exists()


def test_serve_unimplemented(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["stations", "serve"])
    with pytest.raises(SystemExit) as result:
        main()
    assert result.value.code == 2
    assert "ще не реалізована" in capsys.readouterr().err

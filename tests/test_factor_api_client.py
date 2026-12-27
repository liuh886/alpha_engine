from unittest.mock import patch

import pytest

from scripts import factor_api_client
from src.factor_api.client import FactorApiClient


def test_client_identifies_itself_and_does_not_forward_credentials():
    with patch("urllib.request.urlopen") as opened:
        response = opened.return_value.__enter__.return_value
        response.status = 200
        response.read.return_value = b'{"factors":[]}'
        assert FactorApiClient("https://example.test", "fixture-token").list_factors() == {
            "factors": []
        }
    opened.assert_called_once()
    request = opened.call_args.args[0]
    assert request.get_header("User-agent").startswith("AlphaEngine")
    assert request.get_header("Authorization") == "Bearer fixture-token"
    assert "Authorization" not in request.headers


@pytest.mark.parametrize(
    "url",
    ["http://host.test", "ftp://host.test", "https://user@host.test", "https://host.test?x=1"],
)
def test_refuses_unsafe_origins(url):
    with pytest.raises(ValueError):
        FactorApiClient(url, "fixture-token")


def test_cli_private_token_file(tmp_path, monkeypatch, capsys):
    token = tmp_path / "private.txt"
    token.write_text("fixture-token\n", encoding="utf-8-sig")
    monkeypatch.setattr("sys.argv", ["factor-api", "--token-file", str(token), "list"])
    with patch.object(factor_api_client, "FactorApiClient") as client:
        client.return_value.list_factors.return_value = {"factors": []}
        assert factor_api_client.main() == 0
        client.assert_called_once_with("http://127.0.0.1:8765", "fixture-token")
        token.write_text("fixture-token\nsecond", encoding="utf-8")
        with pytest.raises(SystemExit):
            factor_api_client.main()
    output = capsys.readouterr()
    assert "fixture-token" not in output.out + output.err

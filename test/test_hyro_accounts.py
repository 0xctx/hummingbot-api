"""Every HyroTrader account has its own key and limits."""
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from hummingbot.client.config.config_crypt import ETHKeyFileSecretManger
from hummingbot.client.config.config_helpers import ConfigValidationError

import hyro_account
from services.unified_connector_service import UnifiedConnectorService
from utils.file_system import fs_util
from utils.security import BackendAPISecurity

KEYS = {"hyro_perpetual_api_key": "k", "hyro_perpetual_secret_key": "s"}


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setattr(fs_util, "base_path", str(tmp_path / "bots"))
    monkeypatch.setattr(hyro_account, "ROOT", tmp_path)
    secrets = ETHKeyFileSecretManger("password")
    BackendAPISecurity.store_password_verification(secrets)
    service = UnifiedConnectorService(secrets_manager=secrets)
    monkeypatch.setattr(service, "stop_trading_connector", AsyncMock())
    monkeypatch.setattr(service, "get_trading_connector", AsyncMock())
    for account in ("small", "large"):
        (tmp_path / "bots" / "credentials" / account / "connectors").mkdir(parents=True)
    return service


async def test_limits_are_saved_per_account_and_reach_the_connector(service):
    await service.update_connector_keys(
        "large", "hyro_perpetual", {**KEYS, "starting_balance": "10000", "daily_loss_pct": "4", "coins": "SOL"})
    # Whatever is left out has to get the default, not the value of the account saved before.
    await service.update_connector_keys("small", "hyro_perpetual", {**KEYS, "starting_balance": "2500"})

    small = service._create_trading_connector("small", "hyro_perpetual")
    large = service._create_trading_connector("large", "hyro_perpetual")
    assert (small.guard_settings.starting_balance, small.guard_settings.daily_loss_pct) == (2500, 3)
    assert small.guard_settings.coins == "BTC,ETH"
    assert (large.guard_settings.starting_balance, large.guard_settings.daily_loss_pct) == (10000, 4)
    assert large.guard_settings.allowance(Decimal("4")) == 240

    limits = hyro_account.saved_limits()
    assert Decimal(limits["small"]["starting_balance"]) == 2500 and limits["large"]["coins"] == "SOL"
    assert hyro_account.clashes("new", "btc") == ["small"]
    assert hyro_account.clashes("small", "BTC") == []
    assert hyro_account.clashes("new", "ALL") == ["large", "small"]


async def test_a_wrong_limit_is_refused(service):
    with pytest.raises(ConfigValidationError, match="daily_loss_pct"):
        await service.update_connector_keys("small", "hyro_perpetual", {**KEYS, "daily_loss_pct": "abc"})


async def test_public_data_needs_no_limits(service):
    assert service._create_data_connector("hyro_perpetual").guard_settings.starting_balance == 0


def run_add(monkeypatch, answers):
    sent = []
    fields = UnifiedConnectorService.get_connector_config_map("hyro_perpetual")

    def request(path, body=None):
        if body is not None:
            sent.append((path, body))
        return fields if path.endswith("config-map") else ["master_account"]

    monkeypatch.setattr(hyro_account, "request", request)
    monkeypatch.setattr(hyro_account.getpass, "getpass", lambda text: "secret")
    names = iter([name for name, field in fields.items() if field["type"] != "SecretStr"])
    monkeypatch.setattr("builtins.input", lambda text: answers.get(next(names), ""))
    hyro_account.add("hyro_2500")
    return sent


def test_the_script_adds_an_account(service, monkeypatch):
    assert run_add(monkeypatch, {"starting_balance": "2500", "coins": "SOL"}) == [
        ("/accounts/add-account?account_name=hyro_2500", {}),
        ("/accounts/add-credential/hyro_2500/hyro_perpetual", {
            "hyro_perpetual_api_key": "secret", "hyro_perpetual_secret_key": "secret",
            "starting_balance": "2500", "coins": "SOL"})]


async def test_the_script_refuses_shared_coins_and_a_missing_balance(service, monkeypatch):
    await service.update_connector_keys("small", "hyro_perpetual", {**KEYS, "starting_balance": "2500"})
    with pytest.raises(SystemExit, match="small may trade the same coins"):
        run_add(monkeypatch, {"starting_balance": "10000"})
    with pytest.raises(SystemExit, match="starting_balance is required"):
        run_add(monkeypatch, {"coins": "SOL"})

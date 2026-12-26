"""The watchdog that closes a HyroTrader account's positions when a loss limit is reached."""
import asyncio
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from hummingbot.connector.derivative.hyro_perpetual.hyro_perpetual_guard import GuardSettings
from hummingbot.strategy_v2.models.base import RunnableStatus

from models import V2ControllerDeployment
from services.docker_service import DockerService
from services.executor_service import ExecutorService
from services.hyro_guard_service import HyroGuardService


@pytest.fixture
def world(tmp_path, monkeypatch):
    """One Hyro account, one executor on it, and three bots of which one does not trade on Hyro."""
    monkeypatch.chdir(tmp_path)
    for bot, connector in (("hyro-bot", "hyro_perpetual"), ("binance-bot", "binance_perpetual")):
        controllers = tmp_path / "bots" / "instances" / bot / "conf" / "controllers"
        controllers.mkdir(parents=True)
        (controllers / "one.yml").write_text(f"connector_name: {connector}\n")
        (tmp_path / "bots" / "instances" / bot / "account").write_text("master_account")

    calls = []
    connector = SimpleNamespace(
        guard_settings=GuardSettings(starting_balance=Decimal("5000")),
        loss_breach=AsyncMock(return_value=None),
        close_everything=AsyncMock(side_effect=lambda: calls.append("close") or 1))
    executors = MagicMock()
    executors.active_executor_ids.return_value = ["ex1"]
    executors.stop_executor = AsyncMock(side_effect=lambda *args, **kwargs: calls.append("executor"))
    bots = SimpleNamespace(
        active_bots={"hyro-bot": {}, "binance-bot": {}, "unknown-bot": {}},
        stop_bot=AsyncMock(side_effect=lambda name: calls.append(name) or {"success": True}))
    guard = HyroGuardService(MagicMock(), executors, bots)
    return SimpleNamespace(guard=guard, connector=connector, executors=executors, bots=bots, calls=calls)


async def test_nothing_happens_within_the_limits(world):
    await world.guard.check("master_account", world.connector)
    world.connector.loss_breach.assert_awaited_once_with(max_age=0)
    assert world.calls == []


async def test_a_breach_stops_whatever_trades_on_hyro_and_closes_everything(world):
    world.connector.loss_breach.return_value = "limit"
    await world.guard.check("master_account", world.connector)
    assert world.calls == ["executor", "hyro-bot", "unknown-bot", "close"]
    world.executors.active_executor_ids.assert_called_once_with("master_account", "hyro_perpetual")
    world.executors.stop_executor.assert_awaited_once_with("ex1", keep_position=False)

    # As long as it lasts, positions are closed again but bots are told only once.
    world.calls.clear()
    await world.guard.check("master_account", world.connector)
    assert world.calls == ["executor", "close"]


async def test_a_bot_that_did_not_get_the_message_is_told_again(world):
    world.connector.loss_breach.return_value = "limit"
    world.bots.stop_bot.side_effect = None
    world.bots.stop_bot.return_value = {"success": False}
    await world.guard.check("master_account", world.connector)
    await world.guard.check("master_account", world.connector)
    assert world.bots.stop_bot.await_count == 4


async def test_positions_are_closed_even_if_stopping_the_rest_fails(world):
    world.connector.loss_breach.return_value = "limit"
    world.executors.stop_executor.side_effect = RuntimeError
    world.bots.stop_bot.side_effect = RuntimeError
    await world.guard.check("master_account", world.connector)
    assert world.calls == ["close"]


async def test_an_account_without_a_starting_balance_is_left_alone(world):
    world.connector.guard_settings = GuardSettings()
    await world.guard.check("master_account", world.connector)
    world.connector.loss_breach.assert_not_awaited()
    assert world.calls == []


async def test_a_failed_check_does_not_end_the_watchdog(world):
    guard = world.guard
    guard._interval = 0
    guard._connector_service.get_all_trading_connectors.return_value = {
        "other": {}, "master_account": {"hyro_perpetual": world.connector}}
    done = AsyncMock(side_effect=[IOError, None, None])
    world.connector.loss_breach = done
    guard.start()
    for _ in range(1000):
        if done.await_count >= 3:
            break
        await asyncio.sleep(0)
    await guard.stop()
    assert done.await_count >= 3


def test_only_running_executors_of_the_account_are_selected():
    service = ExecutorService.__new__(ExecutorService)
    rows = {"a": ("master_account", "hyro_perpetual", RunnableStatus.RUNNING),
            "b": ("master_account", "hyro_perpetual", RunnableStatus.SHUTTING_DOWN),
            "c": ("master_account", "binance_perpetual", RunnableStatus.RUNNING),
            "d": ("other", "hyro_perpetual", RunnableStatus.RUNNING)}
    service._active_executors = {k: SimpleNamespace(status=v[2]) for k, v in rows.items()}
    service._executor_metadata = {k: {"account_name": v[0], "connector_name": v[1]} for k, v in rows.items()}
    assert service.active_executor_ids("master_account", "hyro_perpetual") == ["a"]


async def test_a_breach_leaves_the_bots_of_other_accounts_alone(world):
    world.connector.loss_breach.return_value = "limit"
    await world.guard.check("other_account", world.connector)
    assert world.calls == ["executor", "unknown-bot", "close"]
    world.executors.active_executor_ids.assert_called_once_with("other_account", "hyro_perpetual")

    # A healthy account does not make the watchdog forget what it stopped on another one.
    healthy = SimpleNamespace(guard_settings=world.connector.guard_settings, loss_breach=AsyncMock(return_value=None))
    await world.guard.check("master_account", healthy)
    world.calls.clear()
    await world.guard.check("other_account", world.connector)
    assert world.calls == ["executor", "close"]


@pytest.mark.parametrize("coins, warns", [("SOL", False), ("sol, btc", True), ("ALL", True)])
def test_accounts_sharing_coins_are_reported_once(world, caplog, coins, warns):
    accounts = {"a": SimpleNamespace(guard_settings=GuardSettings()),
                "b": SimpleNamespace(guard_settings=GuardSettings(coins=coins))}
    world.guard._warn_about_shared_coins(accounts)
    world.guard._warn_about_shared_coins(accounts)
    assert len([r for r in caplog.records if "same coins" in r.message]) == warns


def test_a_bot_knows_its_account(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BOTS_PATH", str(tmp_path))
    credentials = tmp_path / "bots" / "credentials" / "hyro_2500"
    credentials.mkdir(parents=True)
    (credentials / "conf_client.yml").write_text("instance_id: x\n")
    service = DockerService.__new__(DockerService)
    service.SOURCE_PATH = str(tmp_path)
    service.client = MagicMock()
    result = service.create_hummingbot_instance(
        V2ControllerDeployment(instance_name="bot", credentials_profile="hyro_2500", controllers_config=[]))
    assert result["success"], result
    assert (tmp_path / "bots" / "instances" / "bot" / "account").read_text() == "hyro_2500"

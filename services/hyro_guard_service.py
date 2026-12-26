import asyncio
import logging
import os
from collections import defaultdict
from itertools import combinations
from pathlib import Path
from typing import Dict, Optional, Set

from hummingbot.connector.derivative.hyro_perpetual.hyro_perpetual_guard import ALL_COINS

logger = logging.getLogger(__name__)

CONNECTOR_NAME = "hyro_perpetual"


class HyroGuardService:
    """
    Closes everything on a HyroTrader account once one of its loss limits is reached. Other accounts are not affected.

    The hyro_perpetual connector does the measuring and refuses new positions by itself, here and in every bot. This
    service is what acts on positions that are already open. Reading the losses also makes the connector put a stop on
    Hyro for every open position, including those opened outside of this API.
    """

    def __init__(self, connector_service, executor_service, bots_orchestrator, interval: float = 5.0):
        self._connector_service = connector_service
        self._executor_service = executor_service
        self._bots_orchestrator = bots_orchestrator
        self._interval = interval
        self._stopped_bots: Dict[str, Set[str]] = defaultdict(set)
        self._warnings: Set[str] = set()
        self._task: Optional[asyncio.Task] = None

    def start(self):
        if self._task is None:
            self._task = asyncio.create_task(self._run())

    async def stop(self):
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _run(self):
        while True:
            accounts = {
                account_name: connectors[CONNECTOR_NAME]
                for account_name, connectors in self._connector_service.get_all_trading_connectors().items()
                if CONNECTOR_NAME in connectors}
            self._warn_about_shared_coins(accounts)
            # At the same time, so that a slow answer for one account does not delay the others.
            results = await asyncio.gather(
                *(self.check(account_name, connector) for account_name, connector in accounts.items()),
                return_exceptions=True)
            for account_name, result in zip(accounts, results):
                if isinstance(result, Exception):
                    logger.error(f"Hyro guard: checking account {account_name} failed, trying again", exc_info=result)
            await asyncio.sleep(self._interval)

    def _warn_once(self, message: str):
        if message not in self._warnings:
            self._warnings.add(message)
            logger.warning(message)

    def _warn_about_shared_coins(self, accounts: Dict):
        for (one, first), (other, second) in combinations(sorted(accounts.items()), 2):
            coins, other_coins = set(first.guard_settings.coin_list), set(second.guard_settings.coin_list)
            if coins & other_coins or ALL_COINS in coins | other_coins:
                self._warn_once(
                    f"Hyro guard: accounts {one} and {other} may trade the same coins. HyroTrader forbids the same or "
                    "opposite trades on two accounts, so give them different coins")

    async def check(self, account_name: str, connector):
        if not connector.guard_settings.starting_balance:
            self._warn_once(f"Hyro guard: account {account_name} has no starting_balance, so it cannot open positions. "
                            "Add its key again with the starting balance")
            return

        breach = await connector.loss_breach(max_age=0)
        if breach is None:
            self._stopped_bots.pop(account_name, None)
            return

        # Whatever could trade again goes first, but no failure there may keep the positions open.
        for step in (self._stop_executors(account_name), self._stop_bots(account_name)):
            try:
                await step
            except Exception:
                logger.exception("Hyro guard: stopping bots and executors failed, closing positions anyway")
        closed = await connector.close_everything()
        if closed:
            logger.error(f"Hyro guard: closing {closed} position(s) on account {account_name}, {breach}")

    async def _stop_executors(self, account_name: str):
        for executor_id in self._executor_service.active_executor_ids(account_name, CONNECTOR_NAME):
            logger.error(f"Hyro guard: stopping executor {executor_id}")
            await self._executor_service.stop_executor(executor_id, keep_position=False)

    async def _stop_bots(self, account_name: str):
        for bot_name in list(self._bots_orchestrator.active_bots):
            if bot_name in self._stopped_bots[account_name] or not self._trades_on_hyro(bot_name, account_name):
                continue
            logger.error(f"Hyro guard: stopping bot {bot_name}")
            if (await self._bots_orchestrator.stop_bot(bot_name)).get("success"):
                self._stopped_bots[account_name].add(bot_name)

    @staticmethod
    def _trades_on_hyro(bot_name: str, account_name: str) -> bool:
        instance = Path("bots", "instances", os.path.basename(bot_name))
        account = instance / "account"
        if account.is_file() and account.read_text() != account_name:
            return False
        files = [*instance.glob("conf/controllers/*.yml"), *instance.glob("conf/scripts/*.yml")]
        # A bot this API has no files for is stopped as well: there is no way to tell what it trades.
        return not files or any(CONNECTOR_NAME in file.read_text() for file in files)

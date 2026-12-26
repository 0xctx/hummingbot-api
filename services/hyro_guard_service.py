import asyncio
import logging
import os
from pathlib import Path
from typing import Optional, Set

logger = logging.getLogger(__name__)

CONNECTOR_NAME = "hyro_perpetual"


class HyroGuardService:
    """
    Closes everything on a HyroTrader account once a loss limit is reached.

    The hyro_perpetual connector does the measuring and refuses new positions by itself, here and in every bot. This
    service is what acts on positions that are already open. Reading the losses also makes the connector put a stop on
    Hyro for every open position, including those opened outside of this API.
    """

    def __init__(self, connector_service, executor_service, bots_orchestrator, interval: float = 5.0):
        self._connector_service = connector_service
        self._executor_service = executor_service
        self._bots_orchestrator = bots_orchestrator
        self._interval = interval
        self._stopped_bots: Set[str] = set()
        self._warned = False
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
            for account_name, connectors in list(self._connector_service.get_all_trading_connectors().items()):
                connector = connectors.get(CONNECTOR_NAME)
                if connector is None:
                    continue
                try:
                    await self.check(account_name, connector)
                except Exception:
                    logger.exception(f"Hyro guard: checking account {account_name} failed, trying again")
            await asyncio.sleep(self._interval)

    async def check(self, account_name: str, connector):
        if not connector.guard_settings.starting_balance:
            if not self._warned:
                logger.warning("Hyro guard: HYRO_STARTING_BALANCE is not set, so no position can be opened on Hyro")
                self._warned = True
            return

        breach = await connector.loss_breach(max_age=0)
        if breach is None:
            self._stopped_bots.clear()
            return

        # Whatever could trade again goes first, but no failure there may keep the positions open.
        for step in (self._stop_executors(account_name), self._stop_bots()):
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

    async def _stop_bots(self):
        for bot_name in list(self._bots_orchestrator.active_bots):
            if bot_name in self._stopped_bots or not self._trades_on_hyro(bot_name):
                continue
            logger.error(f"Hyro guard: stopping bot {bot_name}")
            if (await self._bots_orchestrator.stop_bot(bot_name)).get("success"):
                self._stopped_bots.add(bot_name)

    @staticmethod
    def _trades_on_hyro(bot_name: str) -> bool:
        conf = Path("bots", "instances", os.path.basename(bot_name), "conf")
        files = [*conf.glob("controllers/*.yml"), *conf.glob("scripts/*.yml")]
        # A bot this API has no files for is stopped as well: there is no way to tell what it trades.
        return not files or any(CONNECTOR_NAME in file.read_text() for file in files)

"""What this fork adds: the hyro_perpetual connector, in the API and in the bots it deploys."""
import re

import pytest
from hummingbot.client.settings import AllConnectorSettings
from hummingbot.data_feed.candles_feed.candles_factory import CandlesFactory

from config import settings
from models import V2ControllerDeployment
from models.bot_orchestration import V2ScriptDeployment
from services.bots_orchestrator import BotsOrchestrator

DEPLOYMENTS = [
    (V2ScriptDeployment, {}),
    (V2ControllerDeployment, {"controllers_config": ["conf.yml"]}),
]


def test_the_installed_hummingbot_has_hyro():
    assert "hyro_perpetual" in AllConnectorSettings.get_connector_settings()
    assert "hyro_perpetual" in CandlesFactory._candles_map


@pytest.mark.parametrize("model, extra", DEPLOYMENTS)
def test_the_stock_image_is_replaced_and_a_chosen_one_is_kept(model, extra):
    def image(**kwargs):
        return model(instance_name="bot", credentials_profile="master_account", **extra, **kwargs).image

    assert image() == settings.bot.image
    # Condor sends the stock image explicitly.
    assert image(image="hummingbot/hummingbot:latest") == settings.bot.image
    assert image(image="hummingbot/hummingbot:development") == "hummingbot/hummingbot:development"


def test_bots_running_the_default_image_are_listed():
    class Container:
        class image:
            tags = [settings.bot.image]

    assert BotsOrchestrator.hummingbot_containers_fiter(Container)
    assert re.fullmatch(r"[a-z0-9./-]+:[a-z0-9.-]+", settings.bot.image)

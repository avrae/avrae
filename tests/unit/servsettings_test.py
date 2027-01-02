from unittest.mock import AsyncMock, Mock

import pytest

from ui.servsettings import _RollStatsSettingsUI
from utils.settings.guild import ServerSettings


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "straight, names, count, expected_straight",
    [
        (False, None, 7, False),
        (True, None, 6, True),
        (True, None, 7, False),
        (True, ["Body", "Mind"], 2, True),
        (True, ["Body", "Mind"], 3, False),
    ],
)
async def test_set_number_of_stats(straight, names, count, expected_straight):
    menu = _RollStatsSettingsUI(owner=Mock())
    menu.settings = ServerSettings(guild_id=1, randchar_straight=straight, randchar_stat_names=names)
    menu.bot = Mock(mdb=AsyncMock())
    menu.prompt_message = AsyncMock(return_value=str(count))
    menu.refresh_content = AsyncMock()

    await menu.select_stats.callback(AsyncMock())

    update = menu.bot.mdb.guild_settings.update_one
    update.assert_awaited_once()
    saved = update.await_args.args[1]["$set"]
    assert saved["randchar_num"] == count
    assert saved["randchar_straight"] is expected_straight

"""Config flow."""
import re

from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType

from custom_components.wundergroundpws.const import DOMAIN


async def test_single_station_flow_creates_entry(hass, aioclient_mock):
    """Regression: the single-station step read api_key from a form that has no such field."""
    aioclient_mock.get(
        re.compile(r"/v2/pws/observations/current\?stationId=ST1&"),
        json={"observations": [{"stationID": "ST1", "lat": 47.2, "lon": 18.6}]},
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"api_key": "test-key", "integration_type": "single"}
    )
    assert result["step_id"] == "single_station"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"pws_id": "ST1"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "ST1"
    assert result["data"]["api_key"] == "test-key"
    assert result["options"]["latitude"] == 47.2

"""Multi-station coordinator: fallback, exclusion and recovery."""
import re
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers.update_coordinator import UpdateFailed
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.wundergroundpws.const import DOMAIN
from custom_components.wundergroundpws.multi_station_coordinator import (
    EXCLUSION_RETRY_INTERVAL,
    MultiStationCoordinatorConfig,
    MultiStationUpdateCoordinator,
    StationConfig,
)

FORECAST_URL = re.compile(r"/v3/wx/forecast/daily/5day")
RETRY = EXCLUSION_RETRY_INTERVAL.total_seconds()


def current_url(pws_id: str) -> re.Pattern:
    return re.compile(rf"/v2/pws/observations/current\?stationId={pws_id}&")


def observation(pws_id: str, temp: float = 5.0) -> dict:
    return {
        "observations": [
            {
                "stationID": pws_id,
                "lat": 47.2,
                "lon": 18.6,
                "humidity": 80,
                "winddir": 90,
                "metric": {"temp": temp},
            }
        ]
    }


FORECAST = {"validTimeUtc": [1], "daypart": [{"iconCode": [26]}]}


def mock_api(aioclient_mock, statuses: dict[str, int], forecast_status: int = 200):
    """Register responses: 200 -> observation, anything else -> that status, empty body."""
    aioclient_mock.clear_requests()
    for pws_id, status in statuses.items():
        if status == 200:
            aioclient_mock.get(current_url(pws_id), json=observation(pws_id))
        else:
            aioclient_mock.get(current_url(pws_id), status=status)
    if forecast_status == 200:
        aioclient_mock.get(FORECAST_URL, json=FORECAST)
    else:
        aioclient_mock.get(FORECAST_URL, status=forecast_status)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def clock():
    c = Clock()
    with patch.object(MultiStationUpdateCoordinator, "_now", staticmethod(c)):
        yield c


def make_coordinator(hass) -> MultiStationUpdateCoordinator:
    return MultiStationUpdateCoordinator(
        hass,
        MultiStationCoordinatorConfig(
            api_key="test-key",
            stations=[StationConfig("ST1", 1, "One"), StationConfig("ST2", 2, "Two")],
            group_name="test",
            numeric_precision="none",
            unit_system_api="m",
            unit_system="metric",
            lang="en-US",
            calendarday=False,
            latitude=None,
            longitude=None,
            forecast_enable=False,
            tranfile={},
        ),
    )


async def test_falls_back_to_next_station(hass, aioclient_mock, clock):
    coordinator = make_coordinator(hass)
    mock_api(aioclient_mock, {"ST1": 204, "ST2": 200})

    data = await coordinator.get_weather()

    assert data["observations"][0]["stationID"] == "ST2"
    assert coordinator.active_station.pws_id == "ST2"


async def test_excluded_station_is_retried_and_recovers(hass, aioclient_mock, clock):
    """Regression: an excluded station used to stay excluded until HA restart."""
    coordinator = make_coordinator(hass)
    mock_api(aioclient_mock, {"ST1": 204, "ST2": 204})

    for _ in range(5):
        with pytest.raises(UpdateFailed):
            await coordinator.get_weather()
    assert coordinator.station_status["ST1"]["excluded"]
    assert coordinator.station_status["ST2"]["excluded"]

    # ST2 comes back, but the retry interval has not passed yet: not polled
    mock_api(aioclient_mock, {"ST1": 204, "ST2": 200})
    clock.t += RETRY - 1
    with pytest.raises(UpdateFailed):
        await coordinator.get_weather()
    assert aioclient_mock.call_count == 0

    # After the interval both are probed, ST2 is used and its exclusion lifted
    clock.t += 2
    data = await coordinator.get_weather()
    assert data["observations"][0]["stationID"] == "ST2"
    assert not coordinator.station_status["ST2"]["excluded"]
    assert coordinator.station_status["ST2"]["consecutive_failures"] == 0
    # ST1 still answers 204: excluded again for another interval
    assert coordinator.station_status["ST1"]["excluded"]


async def test_higher_priority_station_taken_back(hass, aioclient_mock, clock):
    coordinator = make_coordinator(hass)
    mock_api(aioclient_mock, {"ST1": 204, "ST2": 200})
    for _ in range(5):
        await coordinator.get_weather()
    assert coordinator.station_status["ST1"]["excluded"]

    mock_api(aioclient_mock, {"ST1": 200, "ST2": 200})
    clock.t += RETRY + 1
    await coordinator.get_weather()

    assert coordinator.active_station.pws_id == "ST1"
    assert not coordinator.station_status["ST1"]["excluded"]


async def test_all_stations_down_raises_update_failed(hass, aioclient_mock, clock):
    coordinator = make_coordinator(hass)
    mock_api(aioclient_mock, {"ST1": 204, "ST2": 500})

    with pytest.raises(UpdateFailed):
        await coordinator.get_weather()


async def test_forecast_failure_keeps_current_data(hass, aioclient_mock, clock):
    coordinator = make_coordinator(hass)
    mock_api(aioclient_mock, {"ST1": 200, "ST2": 200})
    first = await coordinator.get_weather()
    assert first["daypart"] == FORECAST["daypart"]

    mock_api(aioclient_mock, {"ST1": 200, "ST2": 200}, forecast_status=500)
    second = await coordinator.get_weather()

    assert coordinator.active_station.pws_id == "ST1"
    assert second["observations"][0]["stationID"] == "ST1"
    assert second["daypart"] == FORECAST["daypart"]


def multi_entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="Multi-Station test",
        unique_id="multi_station_test",
        data={
            "api_key": "test-key",
            "group_name": "test",
            "integration_type": "multi",
            "stations": [
                {"pws_id": "ST1", "station_name": "One", "station_priority": 1},
                {"pws_id": "ST2", "station_name": "Two", "station_priority": 2},
            ],
        },
        options={
            "latitude": None,
            "longitude": None,
            "lang": "en-US",
            "numeric_precision": "none",
            "calendarday_temp": False,
            "forecast_sensors": False,
        },
    )


async def test_setup_retries_when_all_stations_down(hass, aioclient_mock):
    mock_api(aioclient_mock, {"ST1": 204, "ST2": 204})
    entry = multi_entry()
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_unload_and_service(hass, aioclient_mock):
    mock_api(aioclient_mock, {"ST1": 204, "ST2": 200})
    entry = multi_entry()
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert hass.services.has_service(DOMAIN, "reset_excluded_stations")
    await hass.services.async_call(DOMAIN, "reset_excluded_stations", {}, blocking=True)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert not hass.services.has_service(DOMAIN, "reset_excluded_stations")

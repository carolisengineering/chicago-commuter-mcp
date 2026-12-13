import pytest

from commuter_mcp.adapters.upstream_ids import direction_from_id, train_number_from_trip_id


@pytest.mark.parametrize(
    "trip_id, number",
    [
        ("RED_RD100_V1_A", "100"),
        ("MD-N_MN2152_V3_A", "2152"),
        ("X_ABC_V1_A", "ABC"),
        ("plain", "plain"),
    ],
)
def test_train_number_from_trip_id(trip_id, number):
    assert train_number_from_trip_id(trip_id) == number


def test_direction():
    assert direction_from_id("1") == "inbound"
    assert direction_from_id("0") == "outbound"

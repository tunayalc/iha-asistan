from iha_pilot_asistani.models import Telemetry
from iha_pilot_asistani.defaults import DEFAULT_HOME_X, DEFAULT_HOME_Y
from iha_pilot_asistani.simulator import DroneSimulator


def test_takeoff_land_and_return_home() -> None:
    simulator = DroneSimulator()

    after_takeoff = simulator.takeoff(10)
    assert after_takeoff.in_air is True
    assert after_takeoff.altitude == 10
    assert after_takeoff.mode == "HOVER"
    assert after_takeoff.battery < 100

    after_go_to = simulator.go_to(20, 30, 15)
    assert after_go_to.x == 20
    assert after_go_to.y == 30
    assert after_go_to.mode == "CRUISE"
    assert after_go_to.home_distance_m > 0
    assert after_go_to.battery < after_takeoff.battery

    after_return = simulator.return_to_home()
    assert after_return.x == DEFAULT_HOME_X
    assert after_return.y == DEFAULT_HOME_Y
    assert after_return.home_distance_m == 0
    assert after_return.battery < after_go_to.battery

    after_land = simulator.land()
    assert after_land.in_air is False
    assert after_land.altitude == 0
    assert after_land.mode == "LANDED"
    assert after_land.battery < after_return.battery


def test_initial_state_can_be_loaded() -> None:
    simulator = DroneSimulator(Telemetry(x=5, y=6, altitude=7, in_air=True, mode="HOVER"))
    telemetry = simulator.get_telemetry()

    assert telemetry.x == 5
    assert telemetry.y == 6
    assert telemetry.altitude == 7
    assert telemetry.home_distance_m > 0

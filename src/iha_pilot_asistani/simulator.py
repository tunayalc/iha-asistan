from __future__ import annotations

import math

from .models import Telemetry


class DroneSimulator:
    def __init__(self, initial: Telemetry | None = None) -> None:
        self._telemetry = initial or Telemetry()
        self._refresh_home_distance()

    def get_telemetry(self) -> Telemetry:
        self._refresh_home_distance()
        return self._telemetry.model_copy(deep=True)

    def reset(self) -> Telemetry:
        self._telemetry = Telemetry()
        return self.get_telemetry()

    def takeoff(self, target_altitude: float) -> Telemetry:
        self._telemetry.altitude = round(target_altitude, 2)
        self._telemetry.in_air = True
        self._telemetry.mode = "HOVER"
        self._drain_battery(1.5 + target_altitude * 0.02)
        return self.get_telemetry()

    def land(self) -> Telemetry:
        self._telemetry.altitude = 0.0
        self._telemetry.in_air = False
        self._telemetry.mode = "LANDED"
        self._telemetry.target_x = None
        self._telemetry.target_y = None
        self._drain_battery(1.0)
        return self.get_telemetry()

    def return_to_home(self) -> Telemetry:
        distance = self._distance_to(self._telemetry.home_x, self._telemetry.home_y)
        self._telemetry.x = self._telemetry.home_x
        self._telemetry.y = self._telemetry.home_y
        self._telemetry.target_x = self._telemetry.home_x
        self._telemetry.target_y = self._telemetry.home_y
        self._telemetry.mode = "RTH" if self._telemetry.in_air else "LANDED"
        self._drain_battery(1.0 + distance * 0.01)
        return self.get_telemetry()

    def go_to(self, x: float, y: float, altitude: float) -> Telemetry:
        distance = self._distance_to(x, y)
        self._telemetry.x = round(x, 2)
        self._telemetry.y = round(y, 2)
        self._telemetry.altitude = round(altitude, 2)
        self._telemetry.in_air = altitude > 0
        self._telemetry.mode = "CRUISE" if self._telemetry.in_air else "LANDED"
        self._telemetry.target_x = round(x, 2)
        self._telemetry.target_y = round(y, 2)
        self._drain_battery(1.0 + distance * 0.015 + altitude * 0.01)
        return self.get_telemetry()

    def _distance_to(self, x: float, y: float) -> float:
        return math.hypot(x - self._telemetry.x, y - self._telemetry.y)

    def _refresh_home_distance(self) -> None:
        self._telemetry.home_distance_m = round(
            math.hypot(
                self._telemetry.x - self._telemetry.home_x,
                self._telemetry.y - self._telemetry.home_y,
            ),
            2,
        )

    def _drain_battery(self, amount: float) -> None:
        self._telemetry.battery = round(max(0.0, self._telemetry.battery - amount), 2)

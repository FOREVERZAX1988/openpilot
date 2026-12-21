from openpilot.sunnypilot.carrot.server.features.carrot_navi.bridge import CarrotNaviWebBridge
import unittest


class FakeParams:
  def __init__(self) -> None:
    self.writes: list[tuple[str, bool]] = []

  def put_bool_nonblocking(self, key: str, value: bool) -> None:
    self.writes.append((key, value))


class TestCarrotNaviHudProfile(unittest.TestCase):
  def test_hud_map_profile_is_reference_counted(self) -> None:
    bridge = CarrotNaviWebBridge(messaging_module=object())
    params = FakeParams()
    bridge._params = params

    bridge.set_hud_map_profile(True)
    bridge.set_hud_map_profile(True)
    bridge.set_hud_map_profile(False)
    bridge.set_hud_map_profile(False)

    assert params.writes == [
      ("CarrotNaviHudMapProfile", True),
      ("CarrotNaviHudMapProfile", True),
      ("CarrotNaviHudMapProfile", True),
      ("CarrotNaviHudMapProfile", False),
    ]

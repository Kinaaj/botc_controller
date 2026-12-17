import asyncio
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

# Make `src` importable
SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def _install_stub_modules():
    """Install lightweight stubs for optional RPi/runtime libs (yaml, pygame, yeelight) when absent."""
    if "yaml" not in sys.modules:
        yaml_mod = types.ModuleType("yaml")
        yaml_mod.safe_load = lambda *_a, **_kw: {}
        sys.modules["yaml"] = yaml_mod

    if "yeelight" not in sys.modules:
        yeelight_mod = types.ModuleType("yeelight")

        class _Dummy:
            def __init__(self, *args, **kwargs):
                self.args = args
                self.kwargs = kwargs

        class _Flow(_Dummy):
            class actions:
                recover = "recover"
                stay = "stay"
                off = "off"

        yeelight_mod.Bulb = _Dummy
        yeelight_mod.Flow = _Flow
        yeelight_mod.TemperatureTransition = _Dummy
        yeelight_mod.SleepTransition = _Dummy
        yeelight_mod.RGBTransition = _Dummy

        yeelight_main = types.ModuleType("yeelight.main")
        yeelight_main.BulbException = Exception

        sys.modules["yeelight"] = yeelight_mod
        sys.modules["yeelight.main"] = yeelight_main

    if "pygame" not in sys.modules:
        pygame_mod = types.ModuleType("pygame")
        pygame_mod.USEREVENT = 24
        pygame_mod.error = RuntimeError
        pygame_mod.display = types.SimpleNamespace(get_init=lambda: True, init=lambda: None)
        pygame_mod.event = types.SimpleNamespace(get=lambda: [])
        pygame_mod.mixer = types.SimpleNamespace(
            get_init=lambda: True,
            set_num_channels=lambda n: None,
            Channel=lambda i: FakeChannel(f"ch{i}"),
            music=types.SimpleNamespace(set_volume=lambda v: None, set_endevent=lambda e: None, fadeout=lambda ms: None),
            stop=lambda: None,
        )
        sys.modules["pygame"] = pygame_mod


class FakeChannel:
    def __init__(self, name="ch"):
        self.name = name
        self.busy = True
        self.volume = 1.0
        self.faded_out_ms = None
        self.stopped = False

    def get_busy(self):
        return self.busy

    def set_volume(self, v):
        self.volume = v

    def fadeout(self, ms):
        self.faded_out_ms = ms
        self.busy = False

    def stop(self):
        self.stopped = True
        self.busy = False


class FakeAudioManager:
    def __init__(self, missing_files=None):
        self.audio_folder = Path(".")
        self.missing_files = set(missing_files or [])
        self.play_calls = []
        self.fade_out_calls = []
        self.channels = []
        self.stopped_all = False

    def play_channel_sound(self, file_ref, *, volume=1.0, loops=0, fade_in_ms=0, extra_search_dirs=None):
        self.play_calls.append(
            {"file": file_ref, "volume": volume, "loops": loops, "fade_in_ms": fade_in_ms}
        )
        if file_ref in self.missing_files:
            return None
        ch = FakeChannel(file_ref)
        ch.volume = volume
        self.channels.append(ch)
        return ch

    def fade_out_channel(self, channel, fade_out_ms=2000):
        self.fade_out_calls.append({"channel": channel, "fade_out_ms": fade_out_ms})
        if channel is not None and channel.get_busy():
            if fade_out_ms > 0:
                channel.fadeout(fade_out_ms)
            else:
                channel.stop()

    def set_volume(self, v):
        pass

    def stop_all(self):
        self.stopped_all = True
        for ch in self.channels:
            ch.stop()


class FakeBulb:
    def __init__(self, name):
        self.name = name
        self.calls = []

    async def turn_on(self, duration=500):
        self.calls.append(("turn_on", duration))

    async def turn_off(self, duration=500):
        self.calls.append(("turn_off", duration))

    async def start_flow(self, flow):
        self.calls.append(("start_flow", flow))

    async def stop_flow(self):
        self.calls.append(("stop_flow", None))


class FakeBulbGroup:
    def __init__(self, names):
        self.bulbs = [FakeBulb(n) for n in names]

    async def run_on_bulbs(self, bulbs, method_name, *args, **kwargs):
        for b in bulbs:
            await getattr(b, method_name)(*args, **kwargs)

    def get_bulbs(self, selector="all"):
        from core.BulbGroup import BulbGroup
        return BulbGroup.get_bulbs(self, selector)


_install_stub_modules()

from core.LightEffectRegistry import LightEffectRegistry
from core.ScenarioModels import parse_scenario_dict
from core.ScenarioPlayer import ScenarioPlayer
from core.SceneRunner import SceneContext, SceneRunner
from core.InputManager import InputManager


class ScenarioFrameworkTests(unittest.IsolatedAsyncioTestCase):
    def test_parse_defaults_volume_and_fade_in(self):
        raw = {
            "id": "test_sc",
            "name": "Test Scenario",
            "steps": [
                {
                    "name": "Krok 1",
                    "audio": [
                        {"id": "wagon", "file": "wagon.wav", "loop": True},
                        {"file": "oneshot.wav"},
                    ],
                },
                {
                    "name": "Krok 2",
                    "audio": [
                        {"id": "wagon", "action": "keep_playing"},
                    ],
                },
            ],
        }
        sc = parse_scenario_dict(raw)
        self.assertEqual(sc.default_fade_out, 2.0)
        self.assertEqual(sc.on_end, "stop")

        wagon = sc.steps[0].audio[0]
        self.assertEqual(wagon.action, "play")
        self.assertEqual(wagon.volume, 1.0)
        self.assertEqual(wagon.fade_in, 0.0)
        self.assertEqual(wagon.pygame_loops, -1)

        oneshot = sc.steps[0].audio[1]
        self.assertEqual(oneshot.volume, 1.0)
        self.assertEqual(oneshot.fade_in, 0.0)
        self.assertEqual(oneshot.pygame_loops, 0)

        kept = sc.steps[1].audio[0]
        self.assertEqual(kept.action, "keep_playing")
        self.assertIsNone(kept.volume)

    async def test_keep_playing_and_auto_fade_out(self):
        raw = {
            "id": "hra1",
            "default_fade_out": 1.8,
            "steps": [
                {
                    "name": "Step 1",
                    "audio": [
                        {"id": "wagon", "file": "wagon.wav", "loop": True},
                        {"id": "wind", "file": "wind.wav", "loop": True, "volume": 0.5, "fade_in": 1.0},
                    ],
                },
                {
                    "name": "Step 2",
                    "audio": [
                        {"id": "wagon", "action": "keep_playing"},
                        {"id": "bells", "file": "bells.wav"},
                    ],
                },
                {
                    "name": "Step 3",
                    "audio": [
                        {"id": "city", "file": "city.wav", "loop": True},
                    ],
                },
            ],
        }
        scenario = parse_scenario_dict(raw)
        audio = FakeAudioManager()
        lights = FakeBulbGroup(["Žárovka 1", "Žárovka 2", "Žárovka 3", "Žárovka 4"])
        master_vol = [0.8]
        player = ScenarioPlayer(audio, lights, get_master_volume=lambda: master_vol[0])
        runner = SceneRunner()

        # Press 1 -> Step 1
        session = player.create_session(scenario)
        runner.run(player.run_session(session, SceneContext()))
        await asyncio.sleep(0.02)

        self.assertEqual(len(audio.play_calls), 2)
        self.assertAlmostEqual(audio.play_calls[0]["volume"], 0.8)  # 1.0 * 0.8
        self.assertEqual(audio.play_calls[0]["fade_in_ms"], 0)
        self.assertEqual(audio.play_calls[0]["loops"], -1)
        self.assertAlmostEqual(audio.play_calls[1]["volume"], 0.4)  # 0.5 * 0.8
        self.assertEqual(audio.play_calls[1]["fade_in_ms"], 1000)

        wagon_ch = session.active_tracks["wagon"].channel
        wind_ch = session.active_tracks["wind"].channel

        # Press 2 -> Step 2: wagon kept, wind auto-fades out at 1.8s, bells plays
        player.advance_current()
        await asyncio.sleep(0.02)

        self.assertTrue(wagon_ch.get_busy())
        self.assertIsNone(wagon_ch.faded_out_ms)
        self.assertFalse(wind_ch.get_busy())
        self.assertEqual(wind_ch.faded_out_ms, 1800)
        self.assertIn("wagon", session.active_tracks)
        self.assertIn("bells", session.active_tracks)
        self.assertNotIn("wind", session.active_tracks)

        # Master volume change updates active tracks live
        master_vol[0] = 0.5
        player.update_master_volume(0.5)
        self.assertAlmostEqual(wagon_ch.volume, 0.5)

        # Press 3 -> Step 3: wagon and bells auto-fade out, city plays
        player.advance_current()
        await asyncio.sleep(0.02)

        self.assertFalse(wagon_ch.get_busy())
        self.assertEqual(wagon_ch.faded_out_ms, 1800)
        self.assertIn("city", session.active_tracks)

        # Press 4 -> past end with on_end: stop -> finishes & resets!
        city_ch = session.active_tracks["city"].channel
        player.advance_current()
        await asyncio.sleep(0.02)

        self.assertFalse(city_ch.get_busy())
        self.assertEqual(city_ch.faded_out_ms, 1800)
        self.assertIsNone(player.active_session)

    async def test_interrupt_by_other_scene_resets_scenario(self):
        raw = {
            "id": "hra1",
            "steps": [
                {"name": "S1", "audio": [{"id": "a", "file": "a.wav", "loop": True}]},
                {"name": "S2", "audio": [{"id": "b", "file": "b.wav", "loop": True}]},
            ],
        }
        scenario = parse_scenario_dict(raw)
        audio = FakeAudioManager()
        lights = FakeBulbGroup(["Žárovka 1"])
        player = ScenarioPlayer(audio, lights, get_master_volume=lambda: 1.0)
        runner = SceneRunner()

        session = player.create_session(scenario)
        runner.run(player.run_session(session, SceneContext()))
        await asyncio.sleep(0.02)
        ch_a = session.active_tracks["a"].channel
        self.assertTrue(player.is_active("hra1"))

        # Another scene starts -> cancels scenario task and cleans up
        other_ran = False

        async def _other_scene():
            nonlocal other_ran
            other_ran = True

        player.detach_active()
        runner.run(_other_scene())
        await asyncio.sleep(0.05)

        self.assertTrue(other_ran)
        self.assertFalse(player.is_active("hra1"))
        self.assertFalse(ch_a.get_busy())
        self.assertEqual(ch_a.faded_out_ms, 2000)

    async def test_missing_audio_file_does_not_crash(self):
        raw = {
            "id": "missing_test",
            "steps": [
                {"name": "S1", "audio": [{"id": "ghost", "file": "does_not_exist.wav", "loop": True}]},
                {"name": "S2", "audio": [{"id": "ghost", "action": "keep_playing"}]},
            ],
        }
        scenario = parse_scenario_dict(raw)
        audio = FakeAudioManager(missing_files={"does_not_exist.wav"})
        lights = FakeBulbGroup(["Žárovka 1"])
        player = ScenarioPlayer(audio, lights, get_master_volume=lambda: 1.0)
        runner = SceneRunner()

        session = player.create_session(scenario)
        runner.run(player.run_session(session, SceneContext()))
        await asyncio.sleep(0.02)

        self.assertEqual(session.step_index, 0)
        self.assertNotIn("ghost", session.active_tracks)

        player.advance_current()
        await asyncio.sleep(0.02)
        self.assertEqual(session.step_index, 1)

        runner.cancel()
        await asyncio.sleep(0.02)

    async def test_delayed_audio_cancelled_on_fast_advance(self):
        raw = {
            "id": "delay_test",
            "steps": [
                {"name": "S1", "audio": [{"id": "late", "file": "late.wav", "delay": 5.0}]},
                {"name": "S2", "audio": [{"id": "now", "file": "now.wav"}]},
            ],
        }
        scenario = parse_scenario_dict(raw)
        audio = FakeAudioManager()
        lights = FakeBulbGroup(["Žárovka 1"])
        player = ScenarioPlayer(audio, lights, get_master_volume=lambda: 1.0)
        runner = SceneRunner()

        session = player.create_session(scenario)
        runner.run(player.run_session(session, SceneContext()))
        await asyncio.sleep(0.02)
        self.assertEqual(len(audio.play_calls), 0)

        player.advance_current()
        await asyncio.sleep(0.05)
        self.assertEqual([c["file"] for c in audio.play_calls], ["now.wav"])

        runner.cancel()
        await asyncio.sleep(0.02)

    async def test_light_effect_registry_custom_and_unknown(self):
        lights = FakeBulbGroup(["Žárovka 1", "Žárovka 2", "Žárovka 3", "Žárovka 4"])
        registry = LightEffectRegistry()
        called_with = []

        @registry.register("custom_fog")
        async def _custom_fog(group, bulbs, params):
            called_with.append(([b.name for b in bulbs], params))

        await registry.execute("custom_fog", lights, [0, 2], {"intensity": 0.4})
        self.assertEqual(called_with, [(["Žárovka 1", "Žárovka 3"], {"intensity": 0.4})])

        # Unknown effect should not raise
        await registry.execute("not_implemented_yet", lights, "all", {})

    async def test_input_manager_dispatches_trigger_scenario(self):
        triggered = []

        class StubSceneManager:
            scenarios = {"hra1_intro": object()}

            def trigger_scenario(self, scenario_id):
                triggered.append(scenario_id)

            def trigger_stop(self):
                pass

        im = InputManager.__new__(InputManager)
        im.scene_manager = StubSceneManager()
        im.running = True
        im.SCENE_KEYS = {"kp1": ["Scénář Hra 1", "trigger_scenario:hra1_intro"]}
        im.MODIFIER_KEYS = {}
        im._validate_bindings()

        await im._dispatch_key("kp1")
        await im._dispatch_key("kp1")
        self.assertEqual(triggered, ["hra1_intro", "hra1_intro"])

    async def test_scene_manager_trigger_scenario_advance_and_reset(self):
        from core.SceneManager import SceneManager
        from core.GameState import GameState

        raw = {
            "id": "hra1",
            "steps": [
                {"name": "K1", "audio": [{"id": "w", "file": "w.wav", "loop": True}]},
                {"name": "K2", "audio": [{"id": "w", "action": "keep_playing", "volume": 0.4}]},
            ],
        }
        audio = FakeAudioManager()
        gs = GameState(
            state_path=str(Path(__file__).parent / "_tmp_state_nonexistent.json"),
            evil_colors=[(255, 0, 0)],
            normal_temperature=3200,
            default_volume=1.0,
        )
        sm = SceneManager([], audio, gs)
        sm.scenarios = {"hra1": parse_scenario_dict(raw)}

        # Press 1 -> Step 0
        sm.trigger_scenario("hra1")
        await asyncio.sleep(0.02)
        self.assertTrue(sm.scenario_player.is_active("hra1"))
        self.assertEqual(sm.scenario_player.active_session.step_index, 0)
        ch = sm.scenario_player.active_session.active_tracks["w"].channel
        self.assertAlmostEqual(ch.volume, 1.0)

        # Press 2 -> Step 1 (keep_playing with immediate volume change to 0.4)
        sm.trigger_scenario("hra1")
        await asyncio.sleep(0.02)
        self.assertEqual(sm.scenario_player.active_session.step_index, 1)
        self.assertTrue(ch.get_busy())
        self.assertAlmostEqual(ch.volume, 0.4)

        # Press STOP zvuku -> resets scenario and stops audio
        sm.trigger_stop_audio()
        await asyncio.sleep(0.02)
        self.assertIsNone(sm.scenario_player.active_session)
        self.assertTrue(audio.stopped_all)

        # Press scenario key again -> starts fresh from Step 0!
        sm.trigger_scenario("hra1")
        await asyncio.sleep(0.02)
        self.assertTrue(sm.scenario_player.is_active("hra1"))
        self.assertEqual(sm.scenario_player.active_session.step_index, 0)

        # Press another scene -> resets scenario
        sm.trigger_scene_evening()
        await asyncio.sleep(0.05)
        self.assertIsNone(sm.scenario_player.active_session)

    async def test_explicit_stop_custom_fade_out_and_on_end_loop(self):
        raw = {
            "id": "loop_test",
            "default_fade_out": 2.0,
            "on_end": "loop",
            "steps": [
                {"name": "S1", "audio": [{"id": "bgm", "file": "bgm.mp3", "loop": True}]},
                {
                    "name": "S2",
                    "audio": [{"id": "bgm", "action": "stop", "fade_out": 0.5}],
                },
            ],
        }
        scenario = parse_scenario_dict(raw)
        audio = FakeAudioManager()
        lights = FakeBulbGroup(["Žárovka 1"])
        player = ScenarioPlayer(audio, lights, get_master_volume=lambda: 1.0)
        runner = SceneRunner()

        session = player.create_session(scenario)
        runner.run(player.run_session(session, SceneContext()))
        await asyncio.sleep(0.02)
        ch1 = session.active_tracks["bgm"].channel

        # Advance to S2 -> explicit stop with 0.5s fade_out
        player.advance_current()
        await asyncio.sleep(0.02)
        self.assertFalse(ch1.get_busy())
        self.assertEqual(ch1.faded_out_ms, 500)

        # Advance past S2 -> loops back to S1!
        player.advance_current()
        await asyncio.sleep(0.02)
        self.assertEqual(session.step_index, 0)
        self.assertIn("bgm", session.active_tracks)

        runner.cancel()
        await asyncio.sleep(0.02)

    async def test_step_scene_handoff_to_night(self):
        from core.SceneManager import SceneManager
        from core.GameState import GameState

        raw = {
            "id": "hra1_night",
            "default_fade_out": 2.0,
            "steps": [
                {"name": "Město", "audio": [{"id": "city", "file": "city.wav", "loop": True}]},
                {"name": "Přechod do noci", "scene": "night", "fade_out": 1.5},
            ],
        }
        audio = FakeAudioManager()
        gs = GameState(
            state_path=str(Path(__file__).parent / "_tmp_state_nonexistent.json"),
            evil_colors=[(255, 0, 0)],
            normal_temperature=3200,
            default_volume=1.0,
        )
        sm = SceneManager([], audio, gs)
        sm.scenarios = {"hra1_night": parse_scenario_dict(raw)}

        night_triggered = []
        sm.trigger_scene_night = lambda: night_triggered.append("night")

        # Press 1 -> Město
        sm.trigger_scenario("hra1_night")
        await asyncio.sleep(0.02)
        city_ch = sm.scenario_player.active_session.active_tracks["city"].channel
        self.assertTrue(city_ch.get_busy())

        # Press 2 -> Přechod do noci
        sm.trigger_scenario("hra1_night")
        await asyncio.sleep(0.05)

        self.assertEqual(night_triggered, ["night"])
        self.assertIsNone(sm.scenario_player.active_session)
        self.assertFalse(city_ch.get_busy())
        self.assertEqual(city_ch.faded_out_ms, 1500)

    async def test_on_end_scene_handoff(self):
        raw = {
            "id": "hra1_on_end",
            "on_end": "scene:noc",
            "steps": [
                {"name": "Krok 1", "audio": [{"id": "a", "file": "a.wav", "loop": True}]},
            ],
        }
        scenario = parse_scenario_dict(raw)
        self.assertEqual(scenario.on_end, "scene")
        self.assertEqual(scenario.on_end_scene, "trigger_scene_night")

        audio = FakeAudioManager()
        lights = FakeBulbGroup(["Žárovka 1"])
        handed_off = []
        player = ScenarioPlayer(
            audio,
            lights,
            get_master_volume=lambda: 1.0,
            on_handoff_scene=lambda m: handed_off.append(m),
        )
        runner = SceneRunner()

        session = player.create_session(scenario)
        runner.run(player.run_session(session, SceneContext()))
        await asyncio.sleep(0.02)
        ch_a = session.active_tracks["a"].channel

        # Advance past last step -> triggers handoff to trigger_scene_night
        player.advance_current()
        await asyncio.sleep(0.05)

        self.assertEqual(handed_off, ["trigger_scene_night"])
        self.assertIsNone(player.active_session)
        self.assertFalse(ch_a.get_busy())
        self.assertEqual(ch_a.faded_out_ms, 2000)

    def test_story_bundle_discovery_and_local_audio_resolution(self):
        import tempfile
        from core.ScenarioModels import ScenarioLoader
        from core.AudioManager import AudioManager

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stories_dir = root / "stories"
            bundle = stories_dir / "rubinova_hraze"
            (bundle / "audio").mkdir(parents=True)
            local_wav = bundle / "audio" / "kone_vuz.wav"
            local_wav.write_bytes(b"RIFF")

            # Also a global fallback audio file
            global_audio = root / "global_audio"
            (global_audio / "sfx").mkdir(parents=True)
            global_wav = global_audio / "sfx" / "bells.wav"
            global_wav.write_bytes(b"RIFF")

            # Write dummy scenario.yaml + sounds.yaml (sounds.yaml must be ignored by loader)
            (bundle / "scenario.yaml").write_text("id: rubinova_hraze\n", encoding="utf-8")
            (bundle / "sounds.yaml").write_text("sounds: []\n", encoding="utf-8")

            loader = ScenarioLoader(stories_dir, audio_folder=global_audio)
            discovered = loader._discover_scenario_files()
            self.assertEqual(len(discovered), 1)
            self.assertEqual(discovered[0][0], bundle / "scenario.yaml")
            self.assertEqual(discovered[0][1], "rubinova_hraze")

            # Test AudioManager.resolve_audio_path prioritizes bundle/audio/ over global
            am = AudioManager.__new__(AudioManager)
            am.audio_folder = global_audio
            resolved_local = am.resolve_audio_path("kone_vuz.wav", extra_search_dirs=[bundle / "audio", bundle])
            resolved_global = am.resolve_audio_path("sfx/bells.wav", extra_search_dirs=[bundle / "audio", bundle])
            self.assertEqual(Path(resolved_local), local_wav)
            self.assertEqual(Path(resolved_global), global_wav)

    async def test_builtin_yeelight_effects_respect_hardware_limits(self):
        lights = FakeBulbGroup(["Žárovka 1", "Žárovka 2", "Žárovka 3", "Žárovka 4"])
        registry = LightEffectRegistry()

        # Infinite hardware flow effects (count=0, <= 8 transitions per flow)
        for effect_name in ["fog_flicker", "candle", "pulse", "heartbeat", "flicker_broken"]:
            for b in lights.bulbs:
                b.calls.clear()
            await registry.execute(effect_name, lights, "all", {"stagger": 0})
            for b in lights.bulbs:
                flow_calls = [c[1] for c in b.calls if c[0] == "start_flow"]
                self.assertEqual(len(flow_calls), 1, f"{effect_name} should send 1 start_flow per bulb")
                flow = flow_calls[0]
                self.assertEqual(flow.kwargs["count"], 0, f"{effect_name} should use count=0 infinite flow")
                transitions = flow.kwargs["transitions"]
                self.assertGreaterEqual(len(transitions), 2)
                self.assertLessEqual(len(transitions), 8, f"{effect_name} exceeds 8 transitions")

        # One-shot cinematic & preset effects
        for effect_name, params in [
            ("evening", {"stagger": 0}),
            ("sunrise", {"seconds": 6.0}),
            ("sunset", {"seconds": 6.0, "turn_off": True}),
            ("flash_color", {"r": 255, "g": 0, "b": 0, "flashes": 2}),
            ("storm", {"once": True}),
            ("circle_wave", {"kelvin": 3200, "stagger": 0.01}),
        ]:
            for b in lights.bulbs:
                b.calls.clear()
            await registry.execute(effect_name, lights, "all", params)
            for b in lights.bulbs:
                flow_calls = [c[1] for c in b.calls if c[0] == "start_flow"]
                self.assertEqual(len(flow_calls), 1, f"{effect_name} should send 1 start_flow")
                self.assertEqual(flow_calls[0].kwargs["count"], 1)

        # stop_effect sends stop_flow
        for b in lights.bulbs:
            b.calls.clear()
        await registry.execute("stop_effect", lights, [0, 2], {})
        self.assertEqual([c[0] for c in lights.bulbs[0].calls], ["stop_flow"])
        self.assertEqual(lights.bulbs[1].calls, [])
        self.assertEqual([c[0] for c in lights.bulbs[2].calls], ["stop_flow"])


if __name__ == "__main__":
    unittest.main()

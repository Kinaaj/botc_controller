import asyncio
from dataclasses import dataclass, field
from typing import Any, Callable

from .AudioManager import AudioManager
from .BulbGroup import BulbGroup
from .LightEffectRegistry import LightEffectRegistry
from .ScenarioModels import AudioCue, LightCue, Scenario, ScenarioStep
from .SceneRunner import SceneContext


@dataclass
class ActiveTrack:
    """Tracks a single playing audio channel owned by a scenario session."""

    id: str
    channel: Any
    relative_volume: float = 1.0
    default_fade_out: float | None = None


class ScenarioSession:
    """Isolated runtime state for one execution of a Scenario."""

    def __init__(self, scenario: Scenario):
        self.scenario = scenario
        self.step_index: int = -1
        self.active_tracks: dict[str, ActiveTrack] = {}
        self.pending_audio_tasks: list[asyncio.Task] = []
        self.active_light_tasks: dict[str, asyncio.Task] = {}
        self._pending_advances: int = 0
        self._advance_event = asyncio.Event()

    def request_advance(self) -> None:
        self._pending_advances += 1
        self._advance_event.set()

    async def wait_for_advance(self) -> None:
        while self._pending_advances <= 0:
            await self._advance_event.wait()
        self._pending_advances -= 1
        if self._pending_advances <= 0:
            self._advance_event.clear()


class ScenarioPlayer:
    """
    Executes YAML scenarios step-by-step via button presses.

    - Each press of the active scenario's key advances to the next step.
    - Audio cues marked with `action: keep_playing` continue seamlessly across steps.
    - Any active audio NOT kept in the next step automatically fades out (default 2.0s).
    - Interrupting with another scene cancels the task and resets the scenario cleanly.
    """

    def __init__(
        self,
        audio_manager: AudioManager,
        lights: BulbGroup,
        get_master_volume: Callable[[], float],
        light_registry: LightEffectRegistry | None = None,
        on_handoff_scene: Callable[[str], None] | None = None,
    ):
        self.audio = audio_manager
        self.lights = lights
        self._get_master_volume = get_master_volume
        self.light_registry = light_registry or LightEffectRegistry()
        self._on_handoff_scene = on_handoff_scene
        self._current_session: ScenarioSession | None = None

    @property
    def active_session(self) -> ScenarioSession | None:
        return self._current_session

    def is_active(self, scenario_id: str) -> bool:
        return (
            self._current_session is not None
            and self._current_session.scenario.id == scenario_id
        )

    def create_session(self, scenario: Scenario) -> ScenarioSession:
        session = ScenarioSession(scenario)
        self._current_session = session
        return session

    def advance_current(self) -> bool:
        if self._current_session is None:
            return False
        self._current_session.request_advance()
        return True

    def detach_active(self) -> None:
        """Marks no scenario as active synchronously (running task cleanup still fades out audio)."""
        self._current_session = None

    def update_master_volume(self, master_volume: float) -> None:
        """Updates channel volume on all currently active scenario sounds."""
        session = self._current_session
        if session is None:
            return
        for track in list(session.active_tracks.values()):
            try:
                if track.channel is not None and track.channel.get_busy():
                    eff = max(0.0, min(1.0, track.relative_volume * master_volume))
                    track.channel.set_volume(eff)
            except Exception:
                pass

    async def run_session(self, session: ScenarioSession, ctx: SceneContext) -> None:
        scenario = session.scenario
        total = len(scenario.steps)
        print(f"[Scenario] Spouštím scénář '{scenario.name}' ({scenario.id}, {total} kroků).")

        handoff_scene: str | None = None
        handoff_fade_out: float | None = None

        try:
            next_index = 0
            while True:
                session.step_index = next_index
                step = scenario.steps[next_index]
                print(
                    f"[Scenario] [{scenario.id}] Krok {next_index + 1}/{total}: {step.name}"
                )

                if step.scene is not None:
                    print(
                        f"[Scenario] [{scenario.id}] Předávám řízení scéně '{step.scene}' a resetuji scénář."
                    )
                    handoff_scene = step.scene
                    handoff_fade_out = step.fade_out
                    break

                self._apply_step(session, step)

                await session.wait_for_advance()

                if next_index + 1 < total:
                    next_index += 1
                else:
                    if scenario.on_end == "loop":
                        print(f"[Scenario] [{scenario.id}] Konec scénáře -> vracím se na krok 1.")
                        next_index = 0
                    elif scenario.on_end == "hold":
                        print(
                            f"[Scenario] [{scenario.id}] Scénář je na posledním kroku (on_end: hold). "
                            f"Pro ukončení přepni scénu nebo stiskni STOP."
                        )
                        # Wait until interrupted by another scene or stop
                        while True:
                            await session.wait_for_advance()
                    elif scenario.on_end == "scene" and scenario.on_end_scene:
                        print(
                            f"[Scenario] [{scenario.id}] Scénář dokončen -> předávám řízení scéně '{scenario.on_end_scene}'."
                        )
                        handoff_scene = scenario.on_end_scene
                        break
                    else:
                        print(
                            f"[Scenario] [{scenario.id}] Scénář dokončen -> ukončuji a resetuji."
                        )
                        break
        finally:
            await self._cleanup_session(session, override_fade_out=handoff_fade_out)

        if handoff_scene is not None and self._on_handoff_scene is not None:
            self._on_handoff_scene(handoff_scene)

    def _apply_step(self, session: ScenarioSession, step: ScenarioStep) -> None:
        self._cancel_tasks(session.pending_audio_tasks)
        session.pending_audio_tasks.clear()

        self._apply_audio_step(session, step)
        self._apply_lights_step(session, step)

    def _apply_audio_step(self, session: ScenarioSession, step: ScenarioStep) -> None:
        scenario = session.scenario

        # 1. Remove tracks whose one-shot playback already finished naturally
        for track_id, track in list(session.active_tracks.items()):
            try:
                if track.channel is None or not track.channel.get_busy():
                    del session.active_tracks[track_id]
            except Exception:
                del session.active_tracks[track_id]

        # 2. Classify directives in the incoming step
        has_keep_all = any(c.action == "keep_all" for c in step.audio)
        keep_cues = {c.id: c for c in step.audio if c.action == "keep_playing"}
        stop_cues = {c.id: c for c in step.audio if c.action == "stop"}
        play_cues = [c for c in step.audio if c.action == "play"]
        play_ids = {c.id for c in play_cues}

        # 3. Diff currently playing tracks against the new step
        for track_id, track in list(session.active_tracks.items()):
            if track_id in stop_cues:
                stop_cue = stop_cues[track_id]
                fade_s = self._resolve_fade_out(stop_cue.fade_out, track.default_fade_out, scenario.default_fade_out)
                print(f"[Scenario] Zastavuji zvuk '{track_id}' (fade_out={fade_s}s)")
                self.audio.fade_out_channel(track.channel, int(fade_s * 1000))
                del session.active_tracks[track_id]
            elif track_id in play_ids:
                # Same ID replaced by a new play cue -> fade out old instance
                fade_s = self._resolve_fade_out(None, track.default_fade_out, scenario.default_fade_out)
                self.audio.fade_out_channel(track.channel, int(fade_s * 1000))
                del session.active_tracks[track_id]
            elif track_id in keep_cues or has_keep_all:
                # Keep playing seamlessly!
                keep_cue = keep_cues.get(track_id)
                if keep_cue is not None:
                    if keep_cue.fade_out is not None:
                        track.default_fade_out = keep_cue.fade_out
                    if keep_cue.volume is not None and keep_cue.volume != track.relative_volume:
                        self._update_track_volume(session, track, keep_cue.volume, keep_cue.fade_in)
            else:
                # Not listed in the new step -> automatic fade-out!
                fade_s = self._resolve_fade_out(None, track.default_fade_out, scenario.default_fade_out)
                print(f"[Scenario] Zvuk '{track_id}' není v dalším kroku -> fade_out {fade_s}s")
                self.audio.fade_out_channel(track.channel, int(fade_s * 1000))
                del session.active_tracks[track_id]

        # 4. Start new audio cues
        for cue in play_cues:
            if cue.delay > 0:
                task = asyncio.create_task(self._delayed_play(session, cue))
                session.pending_audio_tasks.append(task)
            else:
                self._start_audio_cue(session, cue)

    def _start_audio_cue(self, session: ScenarioSession, cue: AudioCue) -> None:
        if not cue.file:
            return
        rel_vol = 1.0 if cue.volume is None else cue.volume
        master_vol = self._get_master_volume()
        effective_vol = max(0.0, min(1.0, rel_vol * master_vol))

        search_dirs = session.scenario.audio_search_dirs
        play_kwargs = {
            "volume": effective_vol,
            "loops": cue.pygame_loops,
            "fade_in_ms": int(cue.fade_in * 1000),
        }
        if search_dirs:
            play_kwargs["extra_search_dirs"] = search_dirs

        channel = self.audio.play_channel_sound(cue.file, **play_kwargs)
        if channel is not None:
            session.active_tracks[cue.id] = ActiveTrack(
                id=cue.id,
                channel=channel,
                relative_volume=rel_vol,
                default_fade_out=cue.fade_out,
            )

    async def _delayed_play(self, session: ScenarioSession, cue: AudioCue) -> None:
        try:
            await asyncio.sleep(cue.delay)
            self._start_audio_cue(session, cue)
        except asyncio.CancelledError:
            raise

    def _update_track_volume(
        self,
        session: ScenarioSession,
        track: ActiveTrack,
        target_relative_volume: float,
        duration_s: float,
    ) -> None:
        start_rel = track.relative_volume
        if duration_s <= 0:
            track.relative_volume = target_relative_volume
            try:
                if track.channel is not None and track.channel.get_busy():
                    eff = max(0.0, min(1.0, target_relative_volume * self._get_master_volume()))
                    track.channel.set_volume(eff)
            except Exception:
                pass
            return

        async def _ramp():
            steps = max(1, int(duration_s / 0.05))
            step_sleep = duration_s / steps
            for i in range(1, steps + 1):
                await asyncio.sleep(step_sleep)
                if track.channel is None or not track.channel.get_busy():
                    return
                current_rel = start_rel + (target_relative_volume - start_rel) * (i / steps)
                track.relative_volume = current_rel
                eff = max(0.0, min(1.0, current_rel * self._get_master_volume()))
                track.channel.set_volume(eff)

        task = asyncio.create_task(_ramp())
        session.pending_audio_tasks.append(task)

    def _apply_lights_step(self, session: ScenarioSession, step: ScenarioStep) -> None:
        keep_ids = {c.id for c in step.lights if c.action == "keep" and c.id}
        stop_ids = {c.id for c in step.lights if c.action == "stop" and c.id}

        # Clean up completed tasks
        for key, task in list(session.active_light_tasks.items()):
            if task.done():
                del session.active_light_tasks[key]

        # Cancel explicitly stopped light effects
        for stop_id in stop_ids:
            task = session.active_light_tasks.pop(stop_id, None)
            if task and not task.done():
                task.cancel()

        # Unless keep_lights=True, cancel previous continuous light tasks not marked 'keep'
        if not step.keep_lights:
            for key, task in list(session.active_light_tasks.items()):
                if key not in keep_ids:
                    if not task.done():
                        task.cancel()
                    del session.active_light_tasks[key]

        # Start new light cues asynchronously so they never block button presses
        for idx, cue in enumerate(step.lights):
            if cue.action != "run":
                continue
            task_key = cue.id or f"__step{session.step_index}_light{idx}"
            existing = session.active_light_tasks.pop(task_key, None)
            if existing and not existing.done():
                existing.cancel()

            task = asyncio.create_task(self._run_light_cue(cue))
            session.active_light_tasks[task_key] = task

    async def _run_light_cue(self, cue: LightCue) -> None:
        try:
            if cue.delay > 0:
                await asyncio.sleep(cue.delay)
            await self.light_registry.execute(
                cue.effect,
                self.lights,
                cue.bulbs,
                cue.params,
            )
        except asyncio.CancelledError:
            raise

    async def _cleanup_session(
        self,
        session: ScenarioSession,
        override_fade_out: float | None = None,
    ) -> None:
        self._cancel_tasks(session.pending_audio_tasks)
        session.pending_audio_tasks.clear()

        light_tasks = list(session.active_light_tasks.values())
        self._cancel_tasks(light_tasks)
        session.active_light_tasks.clear()

        for track_id, track in list(session.active_tracks.items()):
            fade_s = self._resolve_fade_out(
                override_fade_out, track.default_fade_out, session.scenario.default_fade_out
            )
            self.audio.fade_out_channel(track.channel, int(fade_s * 1000))
        session.active_tracks.clear()

        if self._current_session is session:
            self._current_session = None

        if light_tasks:
            await asyncio.gather(*light_tasks, return_exceptions=True)

    @staticmethod
    def _cancel_tasks(tasks: list[asyncio.Task]) -> None:
        for t in tasks:
            if not t.done():
                t.cancel()

    @staticmethod
    def _resolve_fade_out(
        override: float | None,
        track_default: float | None,
        scenario_default: float,
    ) -> float:
        if override is not None:
            return override
        if track_default is not None:
            return track_default
        return scenario_default

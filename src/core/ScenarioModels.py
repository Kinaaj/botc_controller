from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
import yaml


DEFAULT_FADE_OUT_SECONDS = 2.0
VALID_ON_END = {"stop", "hold", "loop"}
KEEP_PLAYING_ACTIONS = {"keep_playing", "keep", "keep_sound"}
KEEP_ALL_ACTIONS = {"keep_all", "keep_all_playing"}

SCENE_ALIASES = {
    "night": "trigger_scene_night",
    "noc": "trigger_scene_night",
    "day": "trigger_scene_day",
    "den": "trigger_scene_day",
    "evening": "trigger_scene_evening",
    "vecer": "trigger_scene_evening",
    "večer": "trigger_scene_evening",
    "drawing": "trigger_scene_drawing",
    "losovani": "trigger_scene_drawing",
    "losování": "trigger_scene_drawing",
    "good_won": "trigger_scene_good_won",
    "evil_won": "trigger_scene_evil_won",
    "stop": "trigger_stop",
}


def resolve_scene_method(raw_scene: str) -> str:
    """Resolves a short scene name (e.g. 'night', 'noc') or 'trigger_*' to a SceneManager method name."""
    cleaned = str(raw_scene).strip()
    if cleaned.lower().startswith("scene:"):
        cleaned = cleaned.split(":", 1)[1].strip()
    lowered = cleaned.lower()
    if lowered in SCENE_ALIASES:
        return SCENE_ALIASES[lowered]
    if cleaned.startswith("trigger_"):
        return cleaned
    raise ValueError(
        f"Neznámá cílová scéna '{raw_scene}'. Použij např. {sorted(SCENE_ALIASES.keys())} "
        f"nebo přesný název metody 'trigger_scene_*'."
    )


@dataclass
class AudioCue:
    """Single audio directive inside a scenario step."""

    id: str
    action: str = "play"  # "play" | "keep_playing" | "keep_all" | "stop"
    file: str | None = None
    loop: bool | int = False
    volume: float | None = None  # None on play -> 1.0; None on keep_playing -> keep current
    fade_in: float = 0.0
    fade_out: float | None = None  # None -> falls back to scenario.default_fade_out
    delay: float = 0.0

    @property
    def pygame_loops(self) -> int:
        if isinstance(self.loop, bool):
            return -1 if self.loop else 0
        return int(self.loop)


@dataclass
class LightCue:
    """Single light directive inside a scenario step (processed by LightEffectRegistry)."""

    effect: str
    bulbs: Any = "all"  # "all", int index, bulb name, or list of indices/names
    params: dict[str, Any] = field(default_factory=dict)
    delay: float = 0.0
    id: str | None = None
    action: str = "run"  # "run" | "keep" | "stop"


@dataclass
class ScenarioStep:
    """One pressable cue/step in a scenario."""

    name: str
    audio: list[AudioCue] = field(default_factory=list)
    lights: list[LightCue] = field(default_factory=list)
    keep_lights: bool = False  # If True, ongoing light tasks from previous step are not cancelled
    scene: str | None = None  # Optional built-in SceneManager method name to hand off to (e.g. "trigger_scene_night")
    fade_out: float | None = None  # Optional fade-out override when handing off to a scene


@dataclass
class Scenario:
    """Complete storytelling scenario loaded from a YAML file."""

    id: str
    name: str
    steps: list[ScenarioStep]
    default_fade_out: float = DEFAULT_FADE_OUT_SECONDS
    on_end: str = "stop"  # "stop" | "hold" | "loop" | "scene"
    on_end_scene: str | None = None  # Set when on_end hands off to a built-in scene
    source_path: Path | None = None
    base_dir: Path | None = None  # Story bundle directory (e.g. stories/rubinova_hraze/)

    @property
    def audio_search_dirs(self) -> list[Path]:
        if self.base_dir is None:
            return []
        return [self.base_dir / "audio", self.base_dir]


def _clamp_volume(value: Any, *, allow_none: bool = False) -> float | None:
    if value is None:
        return None if allow_none else 1.0
    vol = float(value)
    return max(0.0, min(1.0, vol))


def _parse_non_negative_float(value: Any, default: float = 0.0) -> float:
    if value is None:
        return default
    return max(0.0, float(value))


def _parse_audio_cue(raw: Any, step_index: int, cue_index: int) -> AudioCue:
    if not isinstance(raw, dict):
        raise ValueError(
            f"Krok {step_index + 1}, audio #{cue_index + 1}: musí být slovník (mapping)."
        )

    raw_action = raw.get("action")
    if raw_action is None:
        action = "play"
    else:
        normalized = str(raw_action).strip().lower()
        if normalized in KEEP_PLAYING_ACTIONS:
            action = "keep_playing"
        elif normalized in KEEP_ALL_ACTIONS:
            action = "keep_all"
        elif normalized in {"play", "stop"}:
            action = normalized
        else:
            raise ValueError(
                f"Krok {step_index + 1}, audio #{cue_index + 1}: neznámá akce '{raw_action}'."
            )

    cue_id = raw.get("id")
    if action in {"keep_playing", "stop"} and not cue_id:
        raise ValueError(
            f"Krok {step_index + 1}, audio #{cue_index + 1}: akce '{action}' vyžaduje pole 'id'."
        )
    if action == "keep_all":
        cue_id = str(cue_id) if cue_id else "*"
    elif not cue_id:
        cue_id = f"__step{step_index}_audio{cue_index}"
    else:
        cue_id = str(cue_id)

    file_ref = raw.get("file")
    if action == "play" and not file_ref:
        raise ValueError(
            f"Krok {step_index + 1}, audio '{cue_id}': akce 'play' vyžaduje pole 'file'."
        )

    raw_loop = raw.get("loop", False)
    if isinstance(raw_loop, bool):
        loop: bool | int = raw_loop
    else:
        loop = int(raw_loop)

    allow_none_vol = action in {"keep_playing", "keep_all", "stop"}
    volume = _clamp_volume(raw.get("volume"), allow_none=allow_none_vol)
    fade_in = _parse_non_negative_float(raw.get("fade_in"), default=0.0)

    raw_fade_out = raw.get("fade_out")
    fade_out = _parse_non_negative_float(raw_fade_out) if raw_fade_out is not None else None
    delay = _parse_non_negative_float(raw.get("delay"), default=0.0)

    return AudioCue(
        id=cue_id,
        action=action,
        file=str(file_ref) if file_ref is not None else None,
        loop=loop,
        volume=volume,
        fade_in=fade_in,
        fade_out=fade_out,
        delay=delay,
    )


def _parse_light_cue(raw: Any, step_index: int, cue_index: int) -> LightCue:
    if not isinstance(raw, dict):
        raise ValueError(
            f"Krok {step_index + 1}, lights #{cue_index + 1}: musí být slovník (mapping)."
        )

    raw_action = str(raw.get("action", "run")).strip().lower()
    if raw_action in KEEP_PLAYING_ACTIONS:
        action = "keep"
    elif raw_action in {"run", "keep", "stop"}:
        action = raw_action
    else:
        raise ValueError(
            f"Krok {step_index + 1}, lights #{cue_index + 1}: neznámá akce '{raw_action}'."
        )

    effect = str(raw.get("effect", "")).strip()
    if action == "run" and not effect:
        raise ValueError(
            f"Krok {step_index + 1}, lights #{cue_index + 1}: vyžaduje pole 'effect'."
        )

    reserved_keys = {"effect", "bulbs", "delay", "id", "action", "params"}
    explicit_params = raw.get("params")
    params: dict[str, Any] = dict(explicit_params) if isinstance(explicit_params, dict) else {}
    # Allow passing effect parameters inline at top level for concise YAML
    for k, v in raw.items():
        if k not in reserved_keys and k not in params:
            params[k] = v

    cue_id = str(raw["id"]) if raw.get("id") is not None else None
    bulbs = raw.get("bulbs", "all")
    delay = _parse_non_negative_float(raw.get("delay"), default=0.0)

    return LightCue(
        effect=effect,
        bulbs=bulbs,
        params=params,
        delay=delay,
        id=cue_id,
        action=action,
    )


def parse_scenario_dict(
    data: dict[str, Any],
    *,
    default_id: str = "scenario",
    default_fade_out: float = DEFAULT_FADE_OUT_SECONDS,
    source_path: Path | None = None,
) -> Scenario:
    if not isinstance(data, dict):
        raise ValueError("Kořenový prvek YAML scénáře musí být slovník (mapping).")

    scenario_id = str(data.get("id") or default_id).strip()
    scenario_name = str(data.get("name") or scenario_id).strip()
    fade_out = _parse_non_negative_float(data.get("default_fade_out"), default=default_fade_out)

    raw_on_end = str(data.get("on_end", "stop")).strip()
    on_end_lower = raw_on_end.lower()
    on_end_scene: str | None = None
    if on_end_lower in VALID_ON_END:
        on_end = on_end_lower
    elif on_end_lower.startswith("scene:") or raw_on_end.startswith("trigger_"):
        on_end = "scene"
        on_end_scene = resolve_scene_method(raw_on_end)
    else:
        raise ValueError(
            f"Scénář '{scenario_id}': neplatná hodnota on_end='{raw_on_end}' "
            f"(povoleno: {sorted(VALID_ON_END)} nebo 'scene:<nazev>', např. 'scene:night')."
        )

    raw_steps = data.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise ValueError(f"Scénář '{scenario_id}' musí obsahovat neprázdný seznam 'steps'.")

    steps: list[ScenarioStep] = []
    for idx, raw_step in enumerate(raw_steps):
        if not isinstance(raw_step, dict):
            raise ValueError(f"Scénář '{scenario_id}', krok {idx + 1}: musí být slovník.")

        step_name = str(raw_step.get("name") or f"Krok {idx + 1}")
        raw_scene = raw_step.get("scene")
        target_scene = resolve_scene_method(raw_scene) if raw_scene is not None else None
        raw_step_fade_out = raw_step.get("fade_out")
        step_fade_out = (
            _parse_non_negative_float(raw_step_fade_out)
            if raw_step_fade_out is not None
            else None
        )

        raw_audio = raw_step.get("audio") or []
        raw_lights = raw_step.get("lights") or []
        if not isinstance(raw_audio, list):
            raise ValueError(f"Scénář '{scenario_id}', krok '{step_name}': 'audio' musí být seznam.")
        if not isinstance(raw_lights, list):
            raise ValueError(f"Scénář '{scenario_id}', krok '{step_name}': 'lights' musí být seznam.")

        audio_cues = [_parse_audio_cue(a, idx, j) for j, a in enumerate(raw_audio)]
        light_cues = [_parse_light_cue(l, idx, j) for j, l in enumerate(raw_lights)]
        keep_lights = bool(raw_step.get("keep_lights", False))

        steps.append(
            ScenarioStep(
                name=step_name,
                audio=audio_cues,
                lights=light_cues,
                keep_lights=keep_lights,
                scene=target_scene,
                fade_out=step_fade_out,
            )
        )

    return Scenario(
        id=scenario_id,
        name=scenario_name,
        steps=steps,
        default_fade_out=fade_out,
        on_end=on_end,
        on_end_scene=on_end_scene,
        source_path=source_path,
        base_dir=source_path.parent if source_path is not None else None,
    )


class ScenarioLoader:
    """
    Discovers and loads YAML storytelling scenarios from a directory.

    Supports both:
      1. Self-contained story bundle folders: `<dir>/<story_id>/scenario.yaml` (or `.yml`)
         with local sounds in `<dir>/<story_id>/audio/`.
      2. Standalone YAML files directly inside `<dir>/*.yaml` (or `.yml`).
    """

    BUNDLE_FILENAMES = ("scenario.yaml", "scenario.yml")

    def __init__(
        self,
        scenarios_dir: str | Path,
        audio_folder: str | Path | None = None,
        default_fade_out: float = DEFAULT_FADE_OUT_SECONDS,
    ):
        self.scenarios_dir = Path(scenarios_dir)
        self.audio_folder = Path(audio_folder) if audio_folder is not None else None
        self.default_fade_out = default_fade_out

    def load_file(self, path: str | Path, *, default_id: str | None = None) -> Scenario:
        file_path = Path(path)
        with open(file_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
        return parse_scenario_dict(
            data,
            default_id=default_id or file_path.stem,
            default_fade_out=self.default_fade_out,
            source_path=file_path,
        )

    def _discover_scenario_files(self) -> list[tuple[Path, str]]:
        """Returns list of (yaml_path, default_id) discovered in scenarios_dir."""
        found: list[tuple[Path, str]] = []
        if not self.scenarios_dir.exists():
            return found

        for entry in sorted(self.scenarios_dir.iterdir()):
            if entry.is_dir():
                for bundle_name in self.BUNDLE_FILENAMES:
                    candidate = entry / bundle_name
                    if candidate.is_file():
                        found.append((candidate, entry.name))
                        break
            elif entry.is_file() and entry.suffix.lower() in {".yaml", ".yml"}:
                if entry.stem.endswith("_sounds") or entry.name.lower() in {"sounds.yaml", "sounds.yml"}:
                    continue
                found.append((entry, entry.stem))

        return found

    def load_all(self) -> dict[str, Scenario]:
        scenarios: dict[str, Scenario] = {}
        if not self.scenarios_dir.exists():
            print(f"[Scenario] Složka scénářů neexistuje: {self.scenarios_dir} (žádné scénáře nenačteny).")
            return scenarios

        for file_path, default_id in self._discover_scenario_files():
            try:
                scenario = self.load_file(file_path, default_id=default_id)
            except Exception as e:
                print(f"[Scenario] CHYBA při načítání '{file_path}': {e}")
                continue

            if scenario.id in scenarios:
                print(
                    f"[Scenario] VAROVÁNÍ: Duplicitní ID scénáře '{scenario.id}' "
                    f"v '{file_path}', přepisuji předchozí."
                )
            scenarios[scenario.id] = scenario
            self._warn_missing_audio(scenario)

        print(f"[Scenario] Načteno {len(scenarios)} scénářů: {list(scenarios.keys())}")
        return scenarios

    def _warn_missing_audio(self, scenario: Scenario) -> None:
        search_dirs: list[Path] = list(scenario.audio_search_dirs)
        if self.audio_folder is not None:
            search_dirs.append(self.audio_folder)
        if not search_dirs:
            return

        missing: list[str] = []
        for step in scenario.steps:
            for cue in step.audio:
                if cue.action != "play" or not cue.file:
                    continue
                candidate = Path(cue.file)
                if candidate.is_absolute():
                    exists = candidate.exists()
                else:
                    exists = any((base / cue.file).exists() for base in search_dirs)
                if not exists:
                    missing.append(cue.file)
        if missing:
            unique_missing = list(dict.fromkeys(missing))
            print(
                f"[Scenario] '{scenario.id}': {len(unique_missing)} zvukových souborů zatím "
                f"neexistuje (při spuštění budou bezpečně přeskočeny): {unique_missing}"
            )

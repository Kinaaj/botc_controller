import asyncio
import random
from typing import Any, Awaitable, Callable

from yeelight import Flow, RGBTransition, SleepTransition, TemperatureTransition

from .Bulb import Bulb
from .BulbGroup import BulbGroup


LightEffectHandler = Callable[[BulbGroup, list[Bulb], dict[str, Any]], Awaitable[None]]

# Yeelight hardware limits (Yeelight WiFi Light Inter-Operation Specification)
MIN_DURATION_MS = 50
MIN_KELVIN = 1700
MAX_KELVIN = 6500
MIN_BRIGHTNESS = 1
MAX_BRIGHTNESS = 100


def _clamp_int(value: Any, low: int, high: int, default: int) -> int:
    try:
        v = int(round(float(value)))
    except (TypeError, ValueError):
        v = default
    return max(low, min(high, v))


def _clamp_duration_ms(seconds: Any, default_seconds: float = 1.0) -> int:
    try:
        s = float(seconds)
    except (TypeError, ValueError):
        s = default_seconds
    return max(MIN_DURATION_MS, int(round(s * 1000)))


def _clamp_rgb(params: dict[str, Any], default: tuple[int, int, int] = (255, 255, 255)) -> tuple[int, int, int]:
    return (
        _clamp_int(params.get("r", default[0]), 0, 255, default[0]),
        _clamp_int(params.get("g", default[1]), 0, 255, default[1]),
        _clamp_int(params.get("b", default[2]), 0, 255, default[2]),
    )


async def _run_staggered(
    bulbs: list[Bulb],
    coro_factory: Callable[[Bulb, int], Awaitable[None]],
    stagger_seconds: float = 0.0,
) -> None:
    """Runs an async bulb action in parallel, optionally staggered around the circle."""
    stagger = max(0.0, float(stagger_seconds))
    if stagger <= 0.0 or len(bulbs) <= 1:
        await asyncio.gather(*(coro_factory(bulb, idx) for idx, bulb in enumerate(bulbs)))
        return

    async def _delayed(bulb: Bulb, idx: int):
        if idx > 0:
            await asyncio.sleep(stagger * idx)
        await coro_factory(bulb, idx)

    await asyncio.gather(*(_delayed(bulb, idx) for idx, bulb in enumerate(bulbs)))


async def _ensure_on_and_flow(bulb: Bulb, flow: Flow, *, turn_on_ms: int = 300) -> None:
    """Yeelight start_cf requires the bulb to be ON first (spec section 4.1)."""
    await bulb.turn_on(duration=max(MIN_DURATION_MS, int(turn_on_ms)))
    await bulb.start_flow(flow)


class LightEffectRegistry:
    """
    Extensible registry for named Yeelight light effects used in scenario steps.

    All looping effects (fog_flicker, candle, pulse, heartbeat, flicker_broken)
    run natively on the Yeelight bulb firmware via `start_cf` (`Flow(count=0)`),
    staying strictly within the 60 commands/min Yeelight LAN quota and giving
    each bulb an organic, asynchronous rhythm.
    """

    def __init__(self):
        self._effects: dict[str, LightEffectHandler] = {}
        self._register_builtin_effects()

    def register(self, name: str, handler: LightEffectHandler | None = None):
        """Registers an effect handler by name (can also be used as a decorator)."""
        key = name.strip().lower()

        def _decorator(fn: LightEffectHandler) -> LightEffectHandler:
            self._effects[key] = fn
            return fn

        if handler is not None:
            return _decorator(handler)
        return _decorator

    def register_aliases(self, names: list[str], handler: LightEffectHandler) -> None:
        for name in names:
            self.register(name, handler)

    def has(self, name: str) -> bool:
        return name.strip().lower() in self._effects

    def list_effects(self) -> list[str]:
        return sorted(self._effects.keys())

    async def execute(
        self,
        effect_name: str,
        lights: BulbGroup,
        bulb_selector: Any = "all",
        params: dict[str, Any] | None = None,
    ) -> None:
        key = effect_name.strip().lower()
        handler = self._effects.get(key)
        if handler is None:
            print(
                f"[Lights] VAROVÁNÍ: Světelný efekt '{effect_name}' zatím není registrován "
                f"(přeskakuji). Dostupné efekty: {self.list_effects()}"
            )
            return

        bulbs = lights.get_bulbs(bulb_selector)
        if not bulbs:
            print(f"[Lights] VAROVÁNÍ: Pro efekt '{effect_name}' nebyly vybrány žádné žárovky.")
            return

        try:
            await handler(lights, bulbs, params or {})
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print(f"[Lights] CHYBA při provádění efektu '{effect_name}': {e}")

    def _register_builtin_effects(self) -> None:
        # ------------------------------------------------------------------
        # 1. ZÁKLADNÍ PŘECHODY (všechny podporují volitelný `stagger` po kruhu)
        # ------------------------------------------------------------------

        @self.register("turn_on")
        async def _turn_on(lights: BulbGroup, bulbs: list[Bulb], params: dict[str, Any]):
            duration_ms = _clamp_duration_ms(params.get("seconds", 0.5), 0.5)
            stagger = float(params.get("stagger", 0.0))
            await _run_staggered(bulbs, lambda b, _: b.turn_on(duration=duration_ms), stagger)

        @self.register("turn_off")
        async def _turn_off(lights: BulbGroup, bulbs: list[Bulb], params: dict[str, Any]):
            duration_ms = _clamp_duration_ms(params.get("seconds", 0.5), 0.5)
            stagger = float(params.get("stagger", 0.0))
            await _run_staggered(bulbs, lambda b, _: b.turn_off(duration=duration_ms), stagger)

        @self.register("fade_off")
        async def _fade_off(lights: BulbGroup, bulbs: list[Bulb], params: dict[str, Any]):
            duration_ms = _clamp_duration_ms(params.get("seconds", 2.0), 2.0)
            stagger = float(params.get("stagger", 0.0))
            await _run_staggered(bulbs, lambda b, _: b.turn_off(duration=duration_ms), stagger)

        @self.register("stop_effect")
        async def _stop_effect(lights: BulbGroup, bulbs: list[Bulb], params: dict[str, Any]):
            """Zastaví běžící hardware Color Flow a nechá žárovku v aktuálním stavu."""
            await lights.run_on_bulbs(bulbs, "stop_flow")

        @self.register("rgb")
        async def _rgb(lights: BulbGroup, bulbs: list[Bulb], params: dict[str, Any]):
            r, g, b = _clamp_rgb(params, (255, 255, 255))
            duration_ms = _clamp_duration_ms(params.get("seconds", 1.5), 1.5)
            brightness = _clamp_int(params.get("brightness", 100), MIN_BRIGHTNESS, MAX_BRIGHTNESS, 100)
            stagger = float(params.get("stagger", 0.0))

            async def _apply(bulb: Bulb, _idx: int):
                flow = Flow(
                    count=1,
                    action=Flow.actions.stay,
                    transitions=[RGBTransition(r, g, b, duration=duration_ms, brightness=brightness)],
                )
                await _ensure_on_and_flow(bulb, flow, turn_on_ms=duration_ms)

            await _run_staggered(bulbs, _apply, stagger)

        @self.register("temperature")
        async def _temperature(lights: BulbGroup, bulbs: list[Bulb], params: dict[str, Any]):
            kelvin = _clamp_int(params.get("kelvin", 3200), MIN_KELVIN, MAX_KELVIN, 3200)
            duration_ms = _clamp_duration_ms(params.get("seconds", 2.0), 2.0)
            brightness = _clamp_int(params.get("brightness", 100), MIN_BRIGHTNESS, MAX_BRIGHTNESS, 100)
            stagger = float(params.get("stagger", 0.0))

            async def _apply(bulb: Bulb, _idx: int):
                flow = Flow(
                    count=1,
                    action=Flow.actions.stay,
                    transitions=[
                        TemperatureTransition(kelvin, duration=duration_ms, brightness=brightness)
                    ],
                )
                await _ensure_on_and_flow(bulb, flow, turn_on_ms=duration_ms)

            await _run_staggered(bulbs, _apply, stagger)

        @self.register("evening")
        async def _evening(lights: BulbGroup, bulbs: list[Bulb], params: dict[str, Any]):
            """Preset teplého večerního světla (teplá žlutá 2700K, volitelně postupně dokola)."""
            merged = {
                "kelvin": 2700,
                "brightness": 100,
                "seconds": 3.0,
                "stagger": 0.0,
                **params,
            }
            await _temperature(lights, bulbs, merged)

        # ------------------------------------------------------------------
        # 2. ATMOSFÉRICKÉ SMYČKOVÉ EFEKTY (100% hardware Flow count=0!)
        # ------------------------------------------------------------------

        async def _fog_flicker(lights: BulbGroup, bulbs: list[Bulb], params: dict[str, Any]):
            """
            Studené mlhavé mihotání — každá lucerna má vlastní pomalý asynchronní rytmus
            (5800K–6500K, tlumený jas 10–35 %), běží nativně v žárovce (count=0).
            """
            kelvin_min = _clamp_int(params.get("kelvin_min", 5800), MIN_KELVIN, MAX_KELVIN, 5800)
            kelvin_max = _clamp_int(params.get("kelvin_max", 6500), kelvin_min, MAX_KELVIN, 6500)
            min_b = _clamp_int(params.get("min_brightness", 10), MIN_BRIGHTNESS, MAX_BRIGHTNESS, 10)
            max_b = _clamp_int(params.get("max_brightness", 35), min_b, MAX_BRIGHTNESS, 35)
            speed = max(0.3, float(params.get("speed", 1.0)))

            async def _apply(bulb: Bulb, _idx: int):
                # 8 kroků (bezpečně v limitu Yeelight firmware), pro každou žárovku unikátní
                transitions = []
                for step in range(8):
                    ct = random.randint(kelvin_min, kelvin_max)
                    # Střídání pohasnutí a jemného zesílení pro organický efekt mlhy
                    if step % 2 == 0:
                        br = random.randint(min_b, max(min_b, (min_b + max_b) // 2))
                    else:
                        br = random.randint(max(min_b, (min_b + max_b) // 2), max_b)
                    dur = max(MIN_DURATION_MS, int(random.randint(900, 2400) / speed))
                    transitions.append(TemperatureTransition(ct, duration=dur, brightness=br))

                flow = Flow(count=0, action=Flow.actions.stay, transitions=transitions)
                await _ensure_on_and_flow(bulb, flow, turn_on_ms=600)

            await _run_staggered(bulbs, _apply, float(params.get("stagger", 0.25)))

        self.register_aliases(["fog_flicker", "fog", "mist"], _fog_flicker)

        async def _candle(lights: BulbGroup, bulbs: list[Bulb], params: dict[str, Any]):
            """
            Svíčka / krb / louče v krčmě — teplé nepravidelné mihotání plamene
            (1750K–2300K, jas 35–85 %), každá lucerna má vlastní organický vzor.
            """
            min_b = _clamp_int(params.get("min_brightness", 35), MIN_BRIGHTNESS, MAX_BRIGHTNESS, 35)
            max_b = _clamp_int(params.get("max_brightness", 85), min_b, MAX_BRIGHTNESS, 85)
            speed = max(0.3, float(params.get("speed", 1.0)))
            use_rgb = bool(params.get("fire_rgb", False))

            async def _apply(bulb: Bulb, _idx: int):
                transitions = []
                for step in range(8):
                    if step % 2 == 0:
                        br = random.randint(min_b, max(min_b, min_b + (max_b - min_b) // 2))
                    else:
                        br = random.randint(min_b + (max_b - min_b) // 3, max_b)
                    dur = max(MIN_DURATION_MS, int(random.randint(220, 750) / speed))
                    if use_rgb:
                        # Teplé plameny: oranžová až jantarová
                        r = 255
                        g = random.randint(90, 155)
                        b = random.randint(10, 35)
                        transitions.append(RGBTransition(r, g, b, duration=dur, brightness=br))
                    else:
                        ct = random.randint(1750, 2300)
                        transitions.append(TemperatureTransition(ct, duration=dur, brightness=br))

                flow = Flow(count=0, action=Flow.actions.stay, transitions=transitions)
                await _ensure_on_and_flow(bulb, flow, turn_on_ms=500)

            await _run_staggered(bulbs, _apply, float(params.get("stagger", 0.15)))

        self.register_aliases(["candle", "torch", "tavern_fire", "fire"], _candle)

        async def _pulse(lights: BulbGroup, bulbs: list[Bulb], params: dict[str, Any]):
            """
            Pomalé dýchání / pulzování barvy nebo teploty (skvělé pro napětí, magii, rubín).
            Pokud zadáš `kelvin`, pulzuje v bílé teplotě; jinak v RGB (`r`, `g`, `b`).
            """
            min_b = _clamp_int(params.get("min_brightness", 15), MIN_BRIGHTNESS, MAX_BRIGHTNESS, 15)
            max_b = _clamp_int(params.get("max_brightness", 95), min_b, MAX_BRIGHTNESS, 95)
            period_s = max(0.4, float(params.get("seconds", 3.0)))
            half_ms = max(MIN_DURATION_MS, int((period_s / 2.0) * 1000))
            count = max(0, int(params.get("loops", 0)))  # 0 = nekonečná smyčka
            stagger = float(params.get("stagger", 0.0))

            if "kelvin" in params:
                kelvin = _clamp_int(params["kelvin"], MIN_KELVIN, MAX_KELVIN, 3200)
                transitions = [
                    TemperatureTransition(kelvin, duration=half_ms, brightness=max_b),
                    TemperatureTransition(kelvin, duration=half_ms, brightness=min_b),
                ]
            else:
                r, g, b = _clamp_rgb(params, (255, 0, 0))
                transitions = [
                    RGBTransition(r, g, b, duration=half_ms, brightness=max_b),
                    RGBTransition(r, g, b, duration=half_ms, brightness=min_b),
                ]

            async def _apply(bulb: Bulb, _idx: int):
                flow = Flow(count=count, action=Flow.actions.stay, transitions=transitions)
                await _ensure_on_and_flow(bulb, flow, turn_on_ms=400)

            await _run_staggered(bulbs, _apply, stagger)

        self.register_aliases(["pulse", "breathe"], _pulse)

        @self.register("heartbeat")
        async def _heartbeat(lights: BulbGroup, bulbs: list[Bulb], params: dict[str, Any]):
            """
            Dramatický tlukot srdce (dvoj-úder lub-dub + pauza), výchozí krvavě červená.
            """
            r, g, b = _clamp_rgb(params, (255, 0, 0))
            low_b = _clamp_int(params.get("min_brightness", 8), MIN_BRIGHTNESS, MAX_BRIGHTNESS, 8)
            peak_b = _clamp_int(params.get("max_brightness", 100), low_b, MAX_BRIGHTNESS, 100)
            mid_b = max(low_b, int(peak_b * 0.7))
            bpm = max(30.0, min(140.0, float(params.get("bpm", 62.0))))
            beat_ms = int(60000.0 / bpm)
            pause_ms = max(150, beat_ms - 620)
            count = max(0, int(params.get("loops", 0)))

            transitions = [
                RGBTransition(r, g, b, duration=120, brightness=peak_b),
                RGBTransition(r, g, b, duration=140, brightness=low_b),
                RGBTransition(r, g, b, duration=120, brightness=mid_b),
                RGBTransition(r, g, b, duration=240, brightness=low_b),
                SleepTransition(duration=pause_ms),
            ]

            async def _apply(bulb: Bulb, _idx: int):
                flow = Flow(count=count, action=Flow.actions.stay, transitions=transitions)
                await _ensure_on_and_flow(bulb, flow, turn_on_ms=300)

            await _run_staggered(bulbs, _apply, float(params.get("stagger", 0.0)))

        async def _flicker_broken(lights: BulbGroup, bulbs: list[Bulb], params: dict[str, Any]):
            """
            Strašidelná / zlobící lampa — nervózní nepravidelné problikávání a krátké výpadky.
            """
            kelvin = _clamp_int(params.get("kelvin", 5000), MIN_KELVIN, MAX_KELVIN, 5000)
            max_b = _clamp_int(params.get("brightness", 75), 10, MAX_BRIGHTNESS, 75)

            async def _apply(bulb: Bulb, _idx: int):
                transitions = [
                    TemperatureTransition(kelvin, duration=70, brightness=max_b),
                    SleepTransition(duration=random.randint(600, 1800)),
                    TemperatureTransition(kelvin, duration=50, brightness=1),
                    TemperatureTransition(kelvin, duration=60, brightness=max_b),
                    TemperatureTransition(kelvin, duration=50, brightness=5),
                    TemperatureTransition(kelvin, duration=80, brightness=int(max_b * 0.6)),
                    SleepTransition(duration=random.randint(300, 1200)),
                    TemperatureTransition(kelvin, duration=60, brightness=max_b),
                ]
                flow = Flow(count=0, action=Flow.actions.stay, transitions=transitions)
                await _ensure_on_and_flow(bulb, flow, turn_on_ms=200)

            await _run_staggered(bulbs, _apply, float(params.get("stagger", 0.0)))

        self.register_aliases(["flicker_broken", "haunted"], _flicker_broken)

        # ------------------------------------------------------------------
        # 3. FILMOVÉ PŘECHODY A JEDNORÁZOVÉ ZÁBLESKY
        # ------------------------------------------------------------------

        @self.register("sunrise")
        async def _sunrise(lights: BulbGroup, bulbs: list[Bulb], params: dict[str, Any]):
            """Filmové svítání: temně rudá -> zlatooranžová -> teplá bílá -> ranní světlo."""
            total_s = max(2.0, float(params.get("seconds", 10.0)))
            end_kelvin = _clamp_int(params.get("kelvin", 4200), MIN_KELVIN, MAX_KELVIN, 4200)
            end_b = _clamp_int(params.get("brightness", 100), MIN_BRIGHTNESS, MAX_BRIGHTNESS, 100)
            stagger = float(params.get("stagger", 0.0))

            t1 = max(MIN_DURATION_MS, int(total_s * 0.25 * 1000))
            t2 = max(MIN_DURATION_MS, int(total_s * 0.35 * 1000))
            t3 = max(MIN_DURATION_MS, int(total_s * 0.40 * 1000))

            transitions = [
                RGBTransition(255, 60, 10, duration=t1, brightness=max(5, int(end_b * 0.15))),
                RGBTransition(255, 145, 45, duration=t2, brightness=max(20, int(end_b * 0.55))),
                TemperatureTransition(end_kelvin, duration=t3, brightness=end_b),
            ]

            async def _apply(bulb: Bulb, _idx: int):
                flow = Flow(count=1, action=Flow.actions.stay, transitions=transitions)
                await _ensure_on_and_flow(bulb, flow, turn_on_ms=500)

            await _run_staggered(bulbs, _apply, stagger)

        @self.register("sunset")
        async def _sunset(lights: BulbGroup, bulbs: list[Bulb], params: dict[str, Any]):
            """Filmové stmívání: teplá bílá -> oranžový západ -> temně rudá -> zhasnutí (volitelně)."""
            total_s = max(2.0, float(params.get("seconds", 10.0)))
            turn_off_after = bool(params.get("turn_off", True))
            stagger = float(params.get("stagger", 0.0))

            t1 = max(MIN_DURATION_MS, int(total_s * 0.30 * 1000))
            t2 = max(MIN_DURATION_MS, int(total_s * 0.35 * 1000))
            t3 = max(MIN_DURATION_MS, int(total_s * 0.35 * 1000))

            transitions = [
                TemperatureTransition(2400, duration=t1, brightness=65),
                RGBTransition(255, 100, 20, duration=t2, brightness=25),
                RGBTransition(180, 25, 5, duration=t3, brightness=2),
            ]
            action = Flow.actions.off if turn_off_after else Flow.actions.stay

            async def _apply(bulb: Bulb, _idx: int):
                flow = Flow(count=1, action=action, transitions=transitions)
                await _ensure_on_and_flow(bulb, flow, turn_on_ms=300)

            await _run_staggered(bulbs, _apply, stagger)

        @self.register("flash_color")
        async def _flash_color(lights: BulbGroup, bulbs: list[Bulb], params: dict[str, Any]):
            """Krátký barevný záblesk (např. krev, magie) s automatickým návratem do původního stavu."""
            r, g, b = _clamp_rgb(params, (255, 0, 0))
            flashes = max(1, min(4, int(params.get("flashes", 2))))
            brightness = _clamp_int(params.get("brightness", 100), MIN_BRIGHTNESS, MAX_BRIGHTNESS, 100)
            recover = bool(params.get("recover", True))

            transitions = []
            for _ in range(flashes):
                transitions.append(RGBTransition(r, g, b, duration=60, brightness=brightness))
                transitions.append(SleepTransition(duration=180))
                transitions.append(RGBTransition(r, g, b, duration=80, brightness=10))

            action = Flow.actions.recover if recover else Flow.actions.stay

            async def _apply(bulb: Bulb, _idx: int):
                flow = Flow(count=1, action=action, transitions=transitions)
                await _ensure_on_and_flow(bulb, flow, turn_on_ms=50)

            await _run_staggered(bulbs, _apply, float(params.get("stagger", 0.0)))

        async def _storm(lights: BulbGroup, bulbs: list[Bulb], params: dict[str, Any]):
            """
            Blesk / bouřka:
              - once: true (výchozí) -> jeden realistický záblesk s návratem do předchozího stavu.
              - once: false -> opakované náhodné blesky každých `min_interval` až `max_interval` s
                (zruší se automaticky při přechodu na další krok).
            """
            once = bool(params.get("once", True))
            min_interval = max(3.0, float(params.get("min_interval", 6.0)))
            max_interval = max(min_interval, float(params.get("max_interval", 15.0)))

            async def _strike():
                flashes = random.randint(1, 2)
                transitions = []
                for _ in range(flashes):
                    transitions.extend(
                        [
                            TemperatureTransition(6500, duration=50, brightness=100),
                            SleepTransition(duration=90),
                            TemperatureTransition(6500, duration=50, brightness=100),
                            TemperatureTransition(6500, duration=60, brightness=5),
                        ]
                    )
                flow = Flow(count=1, action=Flow.actions.recover, transitions=transitions)
                await lights.run_on_bulbs(bulbs, "start_flow", flow)

            if once:
                await _strike()
                return

            while True:
                await _strike()
                await asyncio.sleep(random.uniform(min_interval, max_interval))

        self.register_aliases(["storm", "lightning"], _storm)

        @self.register("circle_wave")
        async def _circle_wave(lights: BulbGroup, bulbs: list[Bulb], params: dict[str, Any]):
            """
            Vlna rozsvěcování po kruhu — postupně přejde přes vybrané lucerny.
            Podporuje buď `kelvin`, nebo `r`/`g`/`b`, plus `stagger` (výchozí 0.5 s).
            """
            stagger = max(0.1, float(params.get("stagger", 0.5)))
            duration_ms = _clamp_duration_ms(params.get("seconds", 1.5), 1.5)
            brightness = _clamp_int(params.get("brightness", 100), MIN_BRIGHTNESS, MAX_BRIGHTNESS, 100)
            reverse = bool(params.get("reverse", False))

            ordered = list(reversed(bulbs)) if reverse else list(bulbs)
            if "r" in params or "g" in params or "b" in params:
                r, g, b = _clamp_rgb(params, (255, 180, 80))
                transition = RGBTransition(r, g, b, duration=duration_ms, brightness=brightness)
            else:
                kelvin = _clamp_int(params.get("kelvin", 3200), MIN_KELVIN, MAX_KELVIN, 3200)
                transition = TemperatureTransition(kelvin, duration=duration_ms, brightness=brightness)

            async def _apply(bulb: Bulb, _idx: int):
                flow = Flow(count=1, action=Flow.actions.stay, transitions=[transition])
                await _ensure_on_and_flow(bulb, flow, turn_on_ms=duration_ms)

            await _run_staggered(ordered, _apply, stagger)

# Příběhové scénáře – Návod a workflow

Tento dokument popisuje celý postup od napsání nového příběhu přes stažení zvuků a vygenerování tiskového PDF až po namapování na klávesnici a spuštění ve hře.

---

## 1. Struktura jednoho příběhu

Každý příběh má vlastní samostatnou složku uvnitř `stories/`:

```text
stories/
└── rubinova_hraze/           # název složky = výchozí ID scénáře
    ├── story.md              # text příběhu + značky kláves [[>]] + skryté poznámky
    ├── story.html            # vygenerované A4 HTML pro tisk do PDF
    ├── scenario.yaml         # konfigurace kroků (zvuky, světla, přechody)
    ├── sounds.yaml           # seznam YouTube odkazů ke stažení
    └── audio/                # stažené a upravené zvukové soubory (.wav / .mp3 / .ogg)
        ├── kone_vuz.wav
        ├── tekouci_voda.wav
        └── ...
```

---

## 2. Celé workflow krok za krokem

### Krok 1: Napiš příběh (`story.md`)

1. Založ novou složku, např. `stories/hra2/`, a v ní soubor `story.md`.
2. Piš normální text v Markdownu (`# Nadpis`, `**tučně**`, `*kurzíva*`).
3. Na každé místo, kde budeš během vyprávění mačkat tlačítko scénáře, vlož obecnou značku klávesy:
   - `[[>]]` (funguje i `[[]]` nebo `<kbd></kbd>`) → vytiskne se jako výrazná ikona klávesy **▶**.
   - Pro speciální jednorázovou klávesu můžeš vložit vlastní znak, např. `[[⚡]]` nebo `<kbd>9</kbd>`.
4. Hned za značku klávesy si piš **skryté poznámky** do HTML komentáře `<!-- ... -->` — co se má v tu chvíli pustit za zvuky a světla:

```markdown
# Název příběhu

[[>]]<!-- Zvuk větru (loop); všechny lampy studeně bíle -->
Venku zuří bouře a z mlhy se vynořuje silueta hradu.
[[>]]<!-- vítr pokračuje, +hrom (1x); bliknutí -->
Naráz se ozve ohlušující rána...
```

> Poznámky v `<!-- ... -->` se **při tisku do PDF nikdy nezobrazí**, ale slouží jako přesné zadání pro vytvoření `scenario.yaml` a `sounds.yaml`.

---

### Krok 2: Připrav konfiguraci kroků (`scenario.yaml`)

Podle `story.md` vytvoř (nebo si nech vygenerovat) soubor `stories/<nazev>/scenario.yaml`.
**Počet položek v `steps:` musí odpovídat počtu značek `[[>]]` ve `story.md`.**

#### Ukázka a přehled všech parametrů `scenario.yaml`

```yaml
id: rubinova_hraze            # unikátní ID (pro mapování na klávesu)
name: "Rubínová Hráz - Úvod"  # čitelný název (vypisuje se v logu)
default_fade_out: 2.0         # výchozí délka ztlumení (v sekundách) pro zvuky, které nejsou v dalším kroku
on_end: stop                  # co udělá další stisk po posledním kroku:
                              #   "stop"        = ztlumí zvuky a resetuje scénář (světla zůstanou svítit)
                              #   "hold"        = drží poslední krok, dokud nepřepneš jinou scénu / STOP
                              #   "loop"        = vrátí se zpět na krok 1
                              #   "scene:night" = rovnou spustí klasickou Noc (viz níže)

steps:
  - name: "1. Vůz v mlze"
    audio:
      - id: wagon             # libovolné ID stopy (nutné, pokud ji chceš v dalším kroku držet)
        file: "kone_vuz.wav"  # hledá nejprve v audio/ tohoto příběhu, pak v src/audio/
        loop: true            # true = nekonečná smyčka, false (výchozí) = přehrát 1×
        # volume: 1.0         # volitelné 0.0–1.0 (výchozí 1.0, násobí se master hlasitostí)
        # fade_in: 0.0        # volitelné v sekundách (výchozí 0 = start okamžitě)
        # fade_out: 2.0       # volitelný vlastní fade-out při pozdějším vypnutí této stopy
        # delay: 0.0          # volitelné zpoždění startu v sekundách
    lights:
      - effect: "fog_flicker" # název efektu z LightEffectRegistry (neznámý efekt se bezpečně přeskočí)
        bulbs: "all"          # "all", jedno číslo (0), seznam ([0, 1]) nebo jména (["Žárovka 1"])

  - name: "2. Přidání řeky a ztlumení vozu"
    keep_lights: true         # nezruší běžící světelnou animaci z předchozího kroku
    audio:
      - id: wagon
        action: keep_playing  # zvuk běží plynule dál bez přerušení!
        volume: 0.5           # volitelná změna hlasitosti běžícího zvuku
        fade_in: 1.5          # délka plynulé změny hlasitosti (0 = skokově)
      - id: water
        file: "tekouci_voda.wav"
        loop: true
        fade_in: 2.0
        volume: 0.7

  - name: "3. Pomalé ukončení stopy"
    audio:
      # `water` tu není -> automaticky se vypne s default_fade_out (2.0 s)
      - id: wagon
        action: stop          # volitelné explicitní zastavení s vlastní délkou fade-outu
        fade_out: 4.5
      - id: coins
        file: "mince.wav"

  - name: "4. Přechod do klasické Noci"
    scene: night              # předá řízení do vestavěné scény a scénář zresetuje
    fade_out: 2.0             # délka ztlumení zvuků ze scénáře při přechodu
```

**Dostupné hodnoty pro `scene:` (nebo `on_end: "scene:..."`):**
- `night` (`noc`) → `trigger_scene_night`
- `day` (`den`) → `trigger_scene_day`
- `evening` (`vecer`) → `trigger_scene_evening`
- `drawing` (`losovani`) → `trigger_scene_drawing`
- `good_won`, `evil_won`, `stop` nebo libovolný přesný název metody `trigger_scene_*`.

**Pravidla, na která se můžeš spolehnout:**
- Neexistující zvukový soubor ani neregistrovaný světelný efekt **aplikaci neshodí** — jen vypíšou varování do konzole.
- Zvuk bez `volume` má automaticky `1.0`, bez `fade_in` má `0` (start hned).
- Každý běžící zvuk, který v dalším kroku nemá `action: keep_playing` (nebo `action: keep_all`), se automaticky vypne plynulým `fade_out` (výchozí 2,0 s).

#### Přehled vestavěných světelných efektů (`lights:`)

Všechny smyčkové efekty běží nativně v žárovce přes Yeelight hardware Color Flow (`start_cf`, `count=0`), takže nespamují Wi-Fi ani nenaráží na limit 60 příkazů/min. U všech efektů lze určit `bulbs:` (`"all"`, `0`, `[0, 1]`, `["Žárovka 1"]`) a u většiny také `stagger:` (zpoždění v sekundách mezi jednotlivými lucernami dokola).

| Efekt (aliasy) | Popis | Hlavní parametry (všechny jsou volitelné) |
|---|---|---|
| `temperature` | Plynulý přechod na teplotu bílé | `kelvin` (1700–6500, výchozí 3200), `brightness` (1–100), `seconds` (2.0), `stagger` (0) |
| `rgb` | Plynulý přechod na RGB barvu | `r`, `g`, `b` (0–255), `brightness` (100), `seconds` (1.5), `stagger` (0) |
| `evening` | Preset „večerní světlo“ (teplá žlutá) | `kelvin` (2700), `brightness` (100), `seconds` (3.0), `stagger` (0) |
| `turn_on` / `turn_off` / `fade_off` | Zapnutí / zhasnutí | `seconds` (0.5 / 2.0), `stagger` (0) |
| `fog_flicker` (`fog`, `mist`) | Pomalé studené mihotání v mlze (každá lucerna vlastní rytmus) | `kelvin_min` (5800), `kelvin_max` (6500), `min_brightness` (10), `max_brightness` (35), `speed` (1.0), `stagger` (0.25) |
| `candle` (`torch`, `tavern_fire`, `fire`) | Svíčka / krb / louče (teplé organické mihotání) | `min_brightness` (35), `max_brightness` (85), `speed` (1.0), `fire_rgb` (`false`/`true`), `stagger` (0.15) |
| `pulse` (`breathe`) | Pomalé dýchání / pulzování barvy nebo bílé | `r`, `g`, `b` (výchozí červená) nebo `kelvin`, `min_brightness` (15), `max_brightness` (95), `seconds` (3.0), `loops` (0 = nekonečně) |
| `heartbeat` | Tlukot srdce (dvoj-úder + pauza) | `r`, `g`, `b` (výchozí červená), `bpm` (62), `min_brightness` (8), `max_brightness` (100), `loops` (0) |
| `flicker_broken` (`haunted`) | Nervózní blikající / strašidelná lampa | `kelvin` (5000), `brightness` (75) |
| `sunrise` | Filmové svítání (rudá → oranžová → ranní bílá) | `seconds` (10.0), `kelvin` (4200), `brightness` (100), `stagger` (0) |
| `sunset` | Filmové stmívání (teplá → oranžová → rudá → zhasnutí) | `seconds` (10.0), `turn_off` (`true`), `stagger` (0) |
| `flash_color` | Krátký barevný záblesk s návratem zpět | `r`, `g`, `b` (255,0,0), `flashes` (2), `brightness` (100), `recover` (`true`) |
| `storm` (`lightning`) | Blesk (jednorázový nebo opakovaná bouřka) | `once` (`true` = 1×, `false` = bouřka), `min_interval` (6.0), `max_interval` (15.0) |
| `circle_wave` | Postupná vlna rozsvícení po kruhu luceren | `kelvin` nebo `r`/`g`/`b`, `stagger` (0.5), `seconds` (1.5), `brightness` (100), `reverse` (`false`) |
| `stop_effect` | Zastaví běžící animaci v žárovce (`stop_cf`) | *(bez parametrů)* |

---

### Krok 3: Stáhni zvuky z YouTube (`sounds.yaml`)

1. Pokud ještě nemáš `sounds.yaml`, můžeš si ho ze `scenario.yaml` vygenerovat automaticky:
   ```powershell
   python download_scenario_sounds.py --init stories/hra2
   ```
2. Otevři `stories/<nazev>/sounds.yaml` a doplň YouTube odkazy do polí `url: ""`.
   - U hodinových ambient videí doporučuju odkomentovat `start:` a `end:` (např. `"00:00:00"` až `"00:02:00"`), aby se nestahoval zbytečně obří soubor.
   - Pokud chceš jen zkopírovat existující lokální zvuk (např. zvony z `src/audio/`), použij místo `url:` pole `copy_from: "src/audio/sfx/night/bells/bells.wav"`.
3. Spusť stažení:
   ```powershell
   python download_scenario_sounds.py stories/rubinova_hraze
   ```
   - Skript stáhne jen vyplněné URL, převede je přes `ffmpeg` rovnou na `.wav`/`.mp3`/`.ogg` podle přípony v `file:`, uloží je do `stories/<nazev>/audio/` a už existující soubory přeskočí.
   - Chceš-li nejdřív jen zkontrolovat, co se stáhne: přidej `--dry-run`.
   - Chceš-li přepsat už stažené soubory: přidej `--force`.
4. Stažené soubory ve složce `stories/<nazev>/audio/` si pak podle chuti zkrať / uprav / znormalizuj v **Audacity** a ulož zpět pod stejným názvem.

*(Poznámka: Pro stahování je potřeba mít nainstalovaný `yt-dlp` a `ffmpeg`, stejně jako pro `fetch_yt_playlist.py`.)*

---

### Krok 4: Vyexportuj příběh do tiskového PDF (`export_story.py`)

Spusť:
```powershell
python export_story.py stories/rubinova_hraze
```
*(Nebo bez argumentu `python export_story.py` pro přegenerování všech příběhů ve složce `stories/`.)*

Skript vygeneruje `stories/rubinova_hraze/story.html` a otevře ho v prohlížeči:
1. V horní liště uvidíš **počet nalezených kláves** (např. `[▶] × 10`) — rychle si ověříš, že sedí s počtem kroků v `scenario.yaml`.
2. Pomocí **`A−` / `A+`** můžeš před tiskem doladit velikost písma, aby se text přesně vešel na 1 (nebo 2) A4.
3. Tlačítkem **Tmavé / světlé klávesy** si přepneš vzhled kláves (tmavé jsou skvěle čitelné i v přítmí u luceren).
4. Tlačítkem **Zobrazit / skrýt poznámky** si můžeš na monitoru zkontrolovat své `<!-- ... -->` poznámky (do tisku se nikdy nedostanou).
5. Klikni na **Uložit jako PDF / Tisk (`Ctrl+P`)** → vyber *Uložit jako PDF* (nebo rovnou tiskárnu).

---

### Krok 5: Namapuj scénář na klávesu (`src/keymap.json`)

V [src/keymap.json](file:///c:/Users/janik/Documents/botc_controller/src/keymap.json) přiřaď libovolné tlačítko na `"trigger_scenario:<id_scenare>"`, např.:

```json
"kp1": [
    "Scénář: Rubínová Hráz",
    "trigger_scenario:rubinova_hraze"
]
```

*(Případně můžeš na Raspberry Pi spustit `python src/key_binder.py`, který na konci sám nabídne namapování nalezených scénářů ze složky `stories/`.)*

---

### Krok 6: Použití během hry

- **1. stisk tlačítka scénáře** → spustí Krok 1.
- **Každý další stisk stejného tlačítka** → okamžitě přejde na další krok (udrží `keep_playing` zvuky, ostatní plynule ztlumí, spustí nové).
- **Hlasitost (`+` / `-`)** → upravuje hlasitost běžících zvuků živě, scénář **neresetuje**.
- **Jednorázové efekty (Blesk, Výkřik, Démon…)** → přehrají se přes běžící scénář, scénář **neresetují**.
- **Jakákoliv jiná scéna (Den, Noc, Večer, Losování, Poprava, jiný scénář…) nebo `STOP zvuku`** → plynule ukončí zvuky scénáře a **resetuje scénář zpět na krok 1**.
- **Krok se `scene: night`** → plynule ztlumí zvuky příběhu, zresetuje scénář a přepne přímo do klasické Noci.

---

## 3. Rychlý tahák příkazů

| Úkol | Příkaz |
|---|---|
| Export jednoho příběhu do HTML/PDF | `python export_story.py stories/rubinova_hraze` |
| Export všech příběhů v `stories/` | `python export_story.py` |
| Vygenerovat prázdný `sounds.yaml` ze `scenario.yaml` | `python download_scenario_sounds.py --init stories/novy_pribeh` |
| Stáhnout zvuky pro příběh z YouTube | `python download_scenario_sounds.py stories/rubinova_hraze` |
| Zkontrolovat co se stáhne (nanečisto) | `python download_scenario_sounds.py stories/rubinova_hraze --dry-run` |
| Stáhnout znovu i existující soubory | `python download_scenario_sounds.py stories/rubinova_hraze --force` |
| Spustit unit testy frameworku | `python -m unittest discover -s tests -v` |

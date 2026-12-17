#!/usr/bin/env python3
"""
Stahovač zvuků pro příběhové scénáře z YouTube (přes yt-dlp + ffmpeg).

Použití:
    # 1. Stažení všech vyplněných odkazů pro daný příběh (lze zadat složku i přímo sounds.yaml):
    python download_scenario_sounds.py stories/rubinova_hraze
    python download_scenario_sounds.py stories/rubinova_hraze/sounds.yaml

    # 2. Přepsat i soubory, které už ve složce audio/ existují:
    python download_scenario_sounds.py stories/rubinova_hraze --force

    # 3. Vygenerovat prázdný sounds.yaml automaticky ze scenario.yaml:
    python download_scenario_sounds.py --init stories/rubinova_hraze

Poznámka:
    - Cílový formát (.wav, .mp3, .ogg) se určí automaticky podle přípony v poli `file`.
    - U dlouhých YouTube ambientů (např. 1-hodinových videí) můžeš volitelně doplnit
      `start: "00:00:05"` a `end: "00:02:00"`, aby se nestahoval obří soubor.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


def _ensure_winget_links_in_path() -> None:
    """Na Windows přidá WinGet složky (Links i Packages s yt-dlp/ffmpeg/deno) do PATH."""
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        return
    winget_root = Path(local_app_data) / "Microsoft" / "WinGet"
    extra_dirs: list[str] = []

    links_dir = winget_root / "Links"
    if links_dir.is_dir():
        extra_dirs.append(str(links_dir))

    packages_dir = winget_root / "Packages"
    if packages_dir.is_dir():
        for exe_name in ("yt-dlp.exe", "ffmpeg.exe", "deno.exe"):
            for match in packages_dir.rglob(exe_name):
                parent_str = str(match.parent)
                if parent_str not in extra_dirs:
                    extra_dirs.append(parent_str)

    if extra_dirs:
        current_path = os.environ.get("PATH", "")
        current_lower = current_path.lower()
        to_prepend = [d for d in extra_dirs if d.lower() not in current_lower]
        if to_prepend:
            os.environ["PATH"] = os.pathsep.join(to_prepend) + os.pathsep + current_path


SUPPORTED_CODECS = {
    ".wav": "wav",
    ".mp3": "mp3",
    ".ogg": "vorbis",
    ".flac": "flac",
    ".m4a": "m4a",
}


def _load_yaml(path: Path) -> dict:
    """Načte YAML přes PyYAML, nebo jednoduchým vestavěným parserem pro seznam zvuků."""
    try:
        import yaml  # type: ignore

        with open(path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except ImportError:
        return _parse_simple_sound_list(path.read_text(encoding="utf-8"))


def _strip_quotes(val: str) -> str:
    val = val.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
        return val[1:-1]
    return val


def _parse_simple_sound_list(text: str) -> dict:
    """Minimalistický fallback parser pro *_sounds.yaml bez PyYAML."""
    result: dict = {"output_dir": "", "sounds": []}
    current_item: dict | None = None

    for raw_line in text.splitlines():
        line = re.sub(r"(^|\s)#.*$", "", raw_line).rstrip()
        if not line.strip():
            continue

        stripped = line.strip()
        if stripped.startswith("output_dir:"):
            result["output_dir"] = _strip_quotes(stripped.split(":", 1)[1])
            continue
        if stripped == "sounds:":
            continue

        if stripped.startswith("- "):
            current_item = {}
            result["sounds"].append(current_item)
            rest = stripped[2:].strip()
            if ":" in rest:
                k, v = rest.split(":", 1)
                current_item[k.strip()] = _strip_quotes(v)
        elif current_item is not None and ":" in stripped:
            k, v = stripped.split(":", 1)
            current_item[k.strip()] = _strip_quotes(v)

    return result


def _parse_time_to_seconds(value: str | int | float) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return float(text)
    parts = [float(p) for p in text.split(":")]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    raise ValueError(f"Neplatný formát času: '{value}' (použij např. '00:01:30' nebo sekundy).")


def _download_with_yt_dlp_python(
    url: str,
    target_path: Path,
    codec: str,
    start: str | int | float | None = None,
    end: str | int | float | None = None,
) -> None:
    import yt_dlp  # type: ignore

    # yt-dlp si k outtmpl bez přípony po FFmpegExtractAudio přidá cílovou příponu
    outtmpl = str(target_path.with_suffix("")) + ".%(ext)s"

    postprocessor: dict = {
        "key": "FFmpegExtractAudio",
        "preferredcodec": codec,
    }
    if codec == "mp3":
        postprocessor["preferredquality"] = "0"

    ydl_opts: dict = {
        "format": "bestaudio/best",
        "outtmpl": outtmpl,
        "noplaylist": True,
        "overwrites": True,
        "quiet": False,
        "postprocessors": [postprocessor],
    }

    if start is not None or end is not None:
        start_s = _parse_time_to_seconds(start) if start not in (None, "") else 0.0
        end_s = _parse_time_to_seconds(end) if end not in (None, "") else float("inf")
        ydl_opts["download_ranges"] = yt_dlp.utils.download_range_func(None, [(start_s, end_s)])
        ydl_opts["force_keyframes_at_cuts"] = True

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        ydl.download([url])


def _download_with_yt_dlp_cli(
    url: str,
    target_path: Path,
    codec: str,
    start: str | int | float | None = None,
    end: str | int | float | None = None,
) -> None:
    outtmpl = str(target_path.with_suffix("")) + ".%(ext)s"
    cmd = [
        "yt-dlp",
        "-f",
        "bestaudio/best",
        "--no-playlist",
        "--force-overwrites",
        "-x",
        "--audio-format",
        codec,
        "-o",
        outtmpl,
    ]
    if codec == "mp3":
        cmd.extend(["--audio-quality", "0"])
    if start not in (None, "") or end not in (None, ""):
        s_str = str(start) if start not in (None, "") else "0"
        e_str = str(end) if end not in (None, "") else "inf"
        cmd.extend(["--download-sections", f"*{s_str}-{e_str}", "--force-keyframes-at-cuts"])
    cmd.append(url)
    subprocess.run(cmd, check=True)


def download_sound(
    url: str,
    target_path: Path,
    *,
    start: str | int | float | None = None,
    end: str | int | float | None = None,
) -> None:
    ext = target_path.suffix.lower()
    codec = SUPPORTED_CODECS.get(ext)
    if codec is None:
        raise ValueError(
            f"Nepodporovaná přípona souboru '{target_path.name}'. "
            f"Podporované: {sorted(SUPPORTED_CODECS.keys())}"
        )

    target_path.parent.mkdir(parents=True, exist_ok=True)
    _ensure_winget_links_in_path()

    # Prefer Python module yt_dlp, fall back to yt-dlp CLI
    has_python_yt_dlp = False
    try:
        import yt_dlp  # type: ignore  # noqa: F401

        has_python_yt_dlp = True
    except ImportError:
        pass

    if has_python_yt_dlp:
        _download_with_yt_dlp_python(url, target_path, codec, start=start, end=end)
    elif shutil.which("yt-dlp"):
        _download_with_yt_dlp_cli(url, target_path, codec, start=start, end=end)
    else:
        raise RuntimeError(
            "Nebyl nalezen 'yt-dlp' (ani jako Python balíček `yt_dlp`, ani v PATH). "
            "Nainstaluj ho příkazem: pip install yt-dlp"
        )

    # Pokud vorbis vytvoří .ogg / .oga, zajistíme přesný cílový název
    if not target_path.exists() and codec == "vorbis":
        alt = target_path.with_suffix(".ogg")
        if alt.exists():
            alt.rename(target_path)


def init_sound_list_from_scenario(scenario_path: Path, output_path: Path) -> None:
    """Vygeneruje šablonu sounds.yaml automaticky ze zadaného scenario.yaml."""
    if scenario_path.is_dir():
        for name in ("scenario.yaml", "scenario.yml"):
            cand = scenario_path / name
            if cand.is_file():
                scenario_path = cand
                break

    try:
        import yaml  # type: ignore
    except ImportError as e:
        raise RuntimeError("Pro --init je potřeba PyYAML (pip install pyyaml).") from e

    with open(scenario_path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}

    scenario_id = str(data.get("id") or scenario_path.parent.name)
    scenario_name = str(data.get("name") or scenario_id)

    seen_files: dict[str, str] = {}
    for step in data.get("steps") or []:
        step_name = str(step.get("name") or "")
        for audio in step.get("audio") or []:
            file_ref = audio.get("file")
            if not file_ref:
                continue
            file_str = str(file_ref)
            if file_str not in seen_files:
                loop_tag = "loop" if audio.get("loop") else "1x"
                seen_files[file_str] = f"{step_name} ({loop_tag})"

    lines = [
        f"# Seznam zvuků ke stažení pro scénář: {scenario_name}",
        "# Do pole `url:` vlož odkaz na YouTube (prázdné položky se přeskočí).",
        f"# Spuštění: python download_scenario_sounds.py {output_path.parent.as_posix()}",
        "",
        'output_dir: "audio"',
        "",
        "sounds:",
    ]
    for file_ref, desc in seen_files.items():
        lines.extend(
            [
                f'  - file: "{file_ref}"',
                f'    description: "{desc}"',
                '    url: ""',
                "",
            ]
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"[Init] Vygenerován seznam {len(seen_files)} zvuků -> {output_path}")


def _resolve_manifest_path(raw: str) -> Path:
    p = Path(raw)
    if p.is_dir():
        for name in ("sounds.yaml", "sounds.yml"):
            cand = p / name
            if cand.is_file():
                return cand
    return p


def process_sound_list(manifest_path: Path, *, force: bool = False, dry_run: bool = False) -> int:
    repo_root = Path(__file__).resolve().parent
    manifest_path = manifest_path.resolve()
    data = _load_yaml(manifest_path)

    raw_output_dir = str(data.get("output_dir") or "audio").strip()
    output_dir = Path(raw_output_dir)
    if not output_dir.is_absolute():
        # Relativní cesta typu "audio" se ukládá přímo do složky daného příběhu;
        # cesty začínající na "src/" zůstávají relativní ke kořenu repozitáře.
        if raw_output_dir.startswith(("src/", "src\\")):
            output_dir = repo_root / output_dir
        else:
            output_dir = manifest_path.parent / output_dir

    sounds = data.get("sounds") or []
    if not sounds:
        print(f"[Download] V souboru '{manifest_path}' nejsou žádné položky pod 'sounds:'.")
        return 0

    print(f"[Download] Načteno {len(sounds)} položek z '{manifest_path}'")
    print(f"[Download] Cílová složka: {output_dir}\n")

    downloaded = 0
    copied = 0
    skipped_empty = 0
    skipped_exists = 0
    failed = 0

    for idx, entry in enumerate(sounds, start=1):
        filename = str(entry.get("file") or "").strip()
        desc = str(entry.get("description") or "").strip()
        url = str(entry.get("url") or "").strip()
        copy_from = str(entry.get("copy_from") or "").strip()
        start = entry.get("start")
        end = entry.get("end")

        if not filename:
            print(f"  [{idx}/{len(sounds)}] VAROVÁNÍ: Položka nemá 'file', přeskakuji.")
            continue

        target_path = output_dir / filename

        if target_path.exists() and not force:
            print(f"  [{idx}/{len(sounds)}] OK (už existuje): {filename}")
            skipped_exists += 1
            continue

        if copy_from and not url:
            src_path = Path(copy_from)
            if not src_path.is_absolute():
                src_path = repo_root / src_path
            if not src_path.is_file():
                print(f"  [{idx}/{len(sounds)}] CHYBA: Zdroj pro kopii neexistuje: {src_path}")
                failed += 1
                continue
            print(f"  [{idx}/{len(sounds)}] Kopíruji lokální soubor -> {filename}")
            if not dry_run:
                target_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_path, target_path)
            copied += 1
            continue

        if not url:
            print(f"  [{idx}/{len(sounds)}] Přeskakuji (chybí URL): {filename}  [{desc}]")
            skipped_empty += 1
            continue

        trim_info = ""
        if start not in (None, "") or end not in (None, ""):
            trim_info = f" (ořez {start or '0'} -> {end or 'konec'})"
        print(f"  [{idx}/{len(sounds)}] Stahuji: {filename}{trim_info}")
        if desc:
            print(f"           Popis: {desc}")

        if dry_run:
            downloaded += 1
            continue

        try:
            download_sound(url, target_path, start=start, end=end)
            print(f"           Uloženo -> {target_path}")
            downloaded += 1
        except Exception as e:
            print(f"           CHYBA při stahování '{filename}': {e}")
            failed += 1

    print("\n--- SOUHRN ---")
    print(
        f"Staženo: {downloaded} | Zkopírováno: {copied} | "
        f"Už existovalo: {skipped_exists} | Bez URL: {skipped_empty} | Chyby: {failed}"
    )
    return 1 if failed else 0


def main():
    parser = argparse.ArgumentParser(
        description="Stáhne zvuky pro scénář z YouTube podle YAML seznamu a uloží je pod správným názvem."
    )
    parser.add_argument(
        "manifest",
        nargs="?",
        help="Cesta k *_sounds.yaml souboru (např. stories/rubinova_hraze_sounds.yaml).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Přepíše i zvuky, které už v cílové složce existují.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Jen vypíše, co by se stáhlo, bez skutečného stahování.",
    )
    parser.add_argument(
        "--init",
        metavar="SCENARIO_YAML",
        help="Vygeneruje prázdný seznam zvuků ze scénáře (např. src/scenarios/rubinova_hraze.yaml).",
    )
    parser.add_argument(
        "-o",
        "--output",
        help="Cílová cesta pro --init (výchozí: stories/<id>_sounds.yaml).",
    )
    args = parser.parse_args()

    if args.init:
        scenario_path = Path(args.init)
        if args.output:
            out_path = Path(args.output)
        elif scenario_path.is_dir():
            out_path = scenario_path / "sounds.yaml"
        else:
            out_path = scenario_path.parent / "sounds.yaml"
        init_sound_list_from_scenario(scenario_path, out_path)
        return

    if not args.manifest:
        parser.print_help()
        sys.exit(1)

    manifest_path = _resolve_manifest_path(args.manifest)
    if not manifest_path.is_file():
        print(f"[Download] CHYBA: Soubor neexistuje: {manifest_path}")
        sys.exit(1)

    sys.exit(process_sound_list(manifest_path, force=args.force, dry_run=args.dry_run))


if __name__ == "__main__":
    main()

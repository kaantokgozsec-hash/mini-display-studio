# Mini Display Studio (3.5" 320×480 USB-Serial IPS)

Windows desktop controller + System Tray engine for Turing Smart Screen (Rev A / B / C) and XuanFang 3.5-inch (320×480) USB-serial IPS displays. Plays a playlist of GIFs / videos / live templates, and automatically takes over the screen for **War Thunder** (radar / tactical map MFD) and **Antigravity** (live agent activity HUD).

## Highlights
- **Zero WMI hangs:** Auto-detects the display via Windows SetupAPI (`pyserial`'s `list_ports`) by USB VID/PID & serial descriptor (`1A86:5722` / `USB35INCHIPSV2`), avoiding the `Win32_SerialPort` Bluetooth hang completely.
- **Resilient reconnect:** Recovers from USB unplug/replug and from a stalled panel MCU (fast-fail init writes, aborted TX buffer, exponential retry backoff 1 → 8 s).
- **Dirty-rectangle renderer:** Diffs each frame against a shadow framebuffer and sends only changed regions, merging rectangles by a cost model (each bitmap command has a fixed cost, so nearby changes merge and distant ones don't). Hardware `CMD 0x88` solid fills (kept in sync with the shadow) power 25–30 FPS vector effects, clear the panel on scene changes, and pre-clear changed solid regions so only text pixels travel.
- **Pre-baked media:** GIFs / WebP / MP4 / images are decoded once into per-frame RGB565 dirty patches (or adaptive 40×40 "Smart Turbo" tiles for large zones) inside an LRU RAM cache.
- **Takeover priority:** War Thunder (in match / preview) > agent HUD (Antigravity or Claude Code, WORKING / DONE) > Playlist Queue.
- **Claude Code monitor (zero tokens):** shows only the chats that are really working, need you, or just finished, taken from the exact busy / idle status Claude Code keeps in `~/.claude/sessions/`, never from file times. Each card shows the chat's name, what it is doing in plain words with a running clock, its plan step, and the real command, code change or output typed out in a small terminal, with a pixel mascot acting out the activity (running, typing, reading, searching, thinking...). One chat fills the screen, up to six share it; with nothing running the mascot sleeps. Keys, passwords and home folder names are masked. Everything is read from local files on a background thread (`core/claude_watcher.py`, `scenes/claude_live.py`): no hooks, no API calls, no tokens.
- **War Thunder (anti-cheat safe):** only Gaijin's official `http://127.0.0.1:8111` API plus passive desktop capture (`mss`). Never reads game memory, injects, or overlays the game.
- **System Tray & hotkeys:** `Ctrl+Alt+S` next playlist item, `Ctrl+Alt+M` toggle War Thunder Radar ↔ Map, plus the planner keys below. Hotkeys use the Win32 `RegisterHotKey` API, so Windows itself checks the modifiers: a bare letter can never trigger one (the old pynput listener could get stuck thinking Ctrl+Alt were held after Windows dropped their key-ups, so plain `p`/`d`/`x`/`m`/`s` fired actions). Orientation is changed from the UI / tray only.
- **Single instance:** a second launch focuses the running window instead of fighting over the COM port.

## Daily Planner (Memento)
A full-day, consistency-first planner on the 3.5" screen, edited in the Studio **Planner** tab.
- **Generated day** (`core/routine.py`): sunrise-aware wake (06:30, earlier when Fajr needs it), fixed bedtime, morning & night chains (bed, wudu, adhkar, Quran, mobility, read, sleep prep), deep-work blocks rotating through your subjects, training, meals, breaks, Jumu'ah on Fridays, and your university classes with **upper/lower alternating weeks** and a configurable commute.
- **Prayer times** (`core/prayer_times.py`): Diyanet's official times for your city (namazvakitleri.diyanet.gov.tr; Istanbul until you set another, see *Private settings*), cached in `data/prayer_times.json`, refreshed automatically, with a calibrated astronomical fallback. When you're away, Dhuhr+Asr / Maghrib+Isha are combined before leaving, on return, or in a break at uni — whichever keeps both inside their valid window.
- **Checklist**: every item can be done / skipped; the screen shows `DONE? …` for the last unchecked item. Hotkeys: `Ctrl+Alt+D` done · `Ctrl+Alt+X` skip · `Ctrl+Alt+P` play/stop a story. Windows notifications (with Done / Skip buttons) for prayers, leaving for uni, "did you do it?" after important blocks, and your daily story break.
- **On-screen checklist (arrow keys)** (`core/checklist.py`, `scenes/checklist_screen.py`, `core/hotkeys.py`): press **↑ and ↓ together** to open the mode wheel, then **↓ → →** (CHECKLIST) for a scrollable checklist on the display. `↑ ↓` move · `→ →` done · `← ←` skip (or undo a ticked item) · `PgUp/PgDn` page · `Home` jump to now · `Esc` or `↑+↓` close. Every action needs a second press within 2.5 s (a countdown bar shows it armed); holding a key never confirms. While the list is open the arrows are captured so the focused app doesn't also move; it closes itself after 30 s without a key. It shows yesterday's unanswered items (if you were tracking yesterday), all of today with a "did you?" mark on finished items, and tomorrow read-only. The detail card shows times, notes, how long ago an item ended and how many times in a row you've done it. Answering a waiting item jumps to the next one. A playing story pauses underneath; War Thunder matches block it. Options in the Planner tab (arrow keys on/off, double press, include breaks & commute, auto-close time).
- **Mode wheel / screen lock** (`core/mode_menu.py`, `scenes/mode_wheel.py`): **↑ and ↓ together** opens a round selector with seven logos. `↑ ↓` turn it · `→ →` choose · `← ←` leave · `Esc` closes; after 7 s without a key it disappears and the current mode stays. Modes: **Auto** (everything takes turns, as before), **Calendar** (only the daily tracker), **Claude** (only Claude Code, up to 6 live chats), **Claude $ / AGY $ / GPT $** (only that app's token tracker), **WAR $** (Token Wars: the week's burn for all three, see below), **Playlist** (only your GIFs/templates). **Checklist** and **Story** run once. A locked mode ignores agent, War Thunder and planner-alert takeovers. The mode is saved in `data/planner.json` (`screen_mode`) and also in the tray (Screen Mode).
- **Daily token tracker** (`core/token_usage.py`, `scenes/token_screen.py`): adds up today's Claude Code tokens from `~/.claude/projects/**/*.jsonl` (each reply once, sub-agents included) and prices them at Anthropic's first-party API list rates (input, output, 5-minute/1-hour cache writes, cache reads; fast mode ×2). The screen shows the API-equal dollar value, a token mix bar, an hourly chart, the next badge, week/best/streak and a rotating cheer. The same screen exists for **Antigravity** (`~/.gemini/antigravity/brain/*/.system_generated/logs/transcript.jsonl`, Gemini 4 Neon/Hydrogen prices) and **ChatGPT Codex** (`~/.codex/sessions/**/rollout-*.jsonl`, GPT-6.x prices, plus the plan's 5-hour and weekly usage). As a script: `python -m core.token_usage --app claude|antigravity|codex --days 8`.
- **Token Wars** (`scenes/token_war.py`): this week's API-equal burn for Claude, Gemini (Antigravity) and GPT (Codex). Arena: pixel fighters (Claude mascot, Gemini star, a Codex-style >_ terminal for GPT) brawl at 3 frames a second (dashes, punches, POW bursts, damage numbers, HP bars, K.O., three-way MAYHEM), then a weekly podium by spend (winner cheers with confetti, 2nd waves, 3rd sulks). Below: a jackpot-style total that counts up, shakes and cycles colour with chasing marquee lights; one bar per app with a crown on the leader; a chart that switches every 5 s between the last 7 days and the top models; and a hype line that changes every 2 s, including a 'top secret' water estimate (~30 ml per 1,000 output tokens, input and cache reads weighted down; very rough). About 70 KB/s on the link while animating.
- **Screen**: minutes left today, 24 hour blocks (no flashing), calm pixel vignettes, NOW/THEN, memento mori (weeks of your life) and quotes rotating every ~5 s (Stoics, fighters, Qur'an & Sunnah, your own). Six themes or a daily rotation.
- **Mini movies** (`scenes/stories.py`, `scenes/cinema.py`): 16 short illustrated true stories (Epictetus, Marcus Aurelius, Stockdale, Khabib, al-Khwarizmi, Ibn al-Haytham, al-Biruni, Ramanujan, Stoll, Faraday, Euler, Newton, Wilma Rudolph, Turing, …) played on your story break or on demand.
- Data: `data/planner.json` (classes, routine settings, checklist history).

## Quickstart

```powershell
# 1. Close stock TURMO.exe (or any other app) so the COM port is free
# 2. Install dependencies
pip install -r requirements.txt

# 3. Optional: hardware probe & full-screen vs dirty-rect FPS benchmark
python test_connection.py

# 4. Launch the Studio window + tray engine
python app.py
```

`app.py` flags:

| Flag | Effect |
|---|---|
| `--minimized` | Start hidden in the System Tray (used by "Launch with Windows") |
| `--headless` | Run the engine + tray without the Studio window |
| `--debug` | Verbose logging |

Start it with `pythonw app.py` to avoid a console window. Logs go to `data/studio.log`.

## Configuration
- **The Studio app stores everything in `data/state.json`** (settings, media library index, templates, playlist). Edit settings in the UI (*Memory & Settings* / *War Thunder MFD* tabs); imported media is copied into `data/library/`.
- `config.yaml` is used **only by `test_connection.py`** (port / protocol / VID-PID overrides for the benchmark). `app.py` ignores it.

### Private settings
`data/` is git-ignored: your media, planner, logs and settings never leave your PC. Personal defaults go in the optional `data/personal.json` (all keys optional, format in `core/personal.py`):

```json
{
  "motto": ["Small steps, every day.", "me"],
  "subjects": {"chem": {"title": "Deep work · Chemistry", "note": "reactions", "label": "Chemistry"}},
  "study_plan": {"mon": ["chem"], "wed": ["chem"]},
  "location": {"name": "Ankara", "lat": 39.93, "lng": 32.86, "tz": 3, "diyanet_id": 9206, "diyanet_slug": "ankara"}
}
```

`subjects` and `study_plan` replace the built-in ones, so list everything you want to see. `diyanet_id` and `diyanet_slug` are in the address of your city's page on namazvakitleri.diyanet.gov.tr.

## Tests

```powershell
pip install pytest
python -m pytest
```

They use temporary folders and a simulated panel: no display, COM port, keyboard hook or personal data is touched.

## Project Layout
- `app.py` — entry point (logging, single-instance guard, Windows AppUserModelID).
- `driver/` — USB auto-detection & reconnect (`connection.py`), Turing Rev A/B/C & XuanFang wire protocols (`protocols.py`), vectorized RGB565 + rotation helpers (`rgb565.py`).
- `renderer/` — shadow-buffered dirty-rect engine (`dirty_rect.py`, incl. `renderer.hw` shadow-synced fills) and a legacy pre-baked GIF player (`animation.py`).
- `core/` — persistent storage (`storage.py`), media decoding + LRU cache (`media_cache.py`), main render loop / tray (`playlist_engine.py`), Windows hotkeys + arrow-key hook (`hotkeys.py`), planner / routine / checklist model (`planner.py`, `routine.py`, `checklist.py`), War Thunder 8111 + map + RWR clients (`warthunder_client.py`), Antigravity transcript watcher (`antigravity_watcher.py`), Windows autostart (`autostart.py`), single-instance mutex (`single_instance.py`).
- `scenes/` — template renderers (`templates.py`: HUD, clock, hardware visualizer), `antigravity_hud.py`, `warthunder_mfd.py` (radar MFD, tactical map, EW strobes, kill splash), `telemetry.py` (psutil + NVML).
- `tests/` — unit and engine tests (simulated panel).
- `ui/studio_window.py` — CustomTkinter Studio (Playlist Queue, Media Library, Templates, War Thunder MFD, Memory & Settings).

### Legacy scene plugins
`scenes/base.py` (`BaseScene` / `SceneManager`), `lid_mode.py`, and `hud_mode.py` are the original plugin system. The current Studio engine does **not** use them; new screens should be added as template types in `scenes/templates.py` and wired in `PlaylistEngine._tick_template_locked`.

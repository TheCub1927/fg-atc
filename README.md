# FlightGear AI ATC (`fg-ai-atc`)

Real-time voice AI Air Traffic Control, dynamic ATIS, and live AI traffic for **FlightGear** (`2020.3+`).

## Features

- **Live Dynamic ATIS:** Automatically generates hourly/SPECI weather & runway broadcasts with realistic mid-stream joining and carrier pauses when COM1 is tuned to an airport's ATIS frequency. ATIS letter advances on the hour or on weather shifts.
- **Voice VFR/IFR ATC:** Hold Push-to-Talk (`Right Ctrl` by default) to speak to Ground, Tower, or Approach. Whisper STT transcribes your voice, a Groq LLM replies with ATC phraseology, and edge-TTS speaks it back. Correct readbacks get radio silence; wrong readbacks get a correction.
- **OSM Taxiway Routing & Runway Selection:** Queries FlightGear groundnet data (via Overpass API) to assign active runways by wind and compute realistic taxi routes to/from the active runway.
- **Live AI Traffic:** Spawns AI arrivals and departures at the user's airport (max 4 by default). AI aircraft taxi, line up, take off, fly approaches, land, vacate, and park — all coordinated over the same frequencies as the user, with go-arounds on incursion and wake-turbulence separation.
- **User Sequencing:** Tower sequences the user behind AI arrivals on downwind ("number two, traffic is a jet on two mile final... call your base").
- **Native FlightGear Add-on Integration:** Includes an in-sim **AI ATC -> Settings & Status** dialog to monitor connection status and toggle on-screen ATC subtitles.
- **Offline Debug Harness:** `python debug_sim.py` exercises the ATC brain end-to-end with text input (no FlightGear or microphone needed). `python check_setup.py <ICAO>` verifies groundnet/runway data for an airport.

---

## Prerequisites

- **FlightGear** `2020.3` or newer
- **Python** `3.11+`
- **FFmpeg / FFprobe** installed and on your system `PATH` (required for ATIS mid-stream seeking and TTS audio playback)
- A free or paid **[Groq API Key](https://groq.com)** (for Whisper STT and LLM ATC responses)

---

## Installation

1. **Clone this repository:**
   ```bash
   git clone https://github.com/TheCub1927/fg-atc.git
   cd fg-ai-atc
   ```

2. **Install Python dependencies:**
   ```bash
   python -m venv .venv
   source .venv/bin/activate  # On Windows: .venv\Scripts\activate
   pip install -r requirements.txt
   ```

3. **Configure your Groq API Key:**
   Create a `.env` file in the project root:
   ```env
   GROQ_API_KEY=your_groq_api_key_here
   ```

4. **Review `config.toml`:**
   Edit `config.toml` to customize your default callsign, aircraft, Push-to-Talk key (`ptt_key = "ctrl_r"`), microphone (`input_device`), TTS voice, LLM models, traffic limits, UDP ports, and scenery paths. See the **Configuration** section below.

---

## Configuration (`config.toml`)

| Section | Key | Purpose |
|---------|-----|---------|
| `[pilot]` | `callsign`, `aircraft` | Your aircraft callsign and type |
| `[flightgear]` | `http_url`, `host`, `telnet_port`, `udp_in`, `udp_out`, `timeout`, `freq_tolerance`, `default_dep_freq`, `scenery_paths` | FlightGear connection and scenery lookup |
| `[audio]` | `ptt_key`, `sample_rate`, `voice`, `rate`, `min_rms`, `min_duration`, `input_device`, `atis_pause` | PTT key, mic sensitivity, TTS voice/rate, ATIS pause |
| `[models]` | `stt`, `stt_cleanup`, `llm` (list), `temperature` | Groq models for Whisper, transcript cleanup, and ATC LLM |
| `[network]` | `overpass_mirrors` | Overpass API mirrors for OSM taxiway/groundnet data |
| `[traffic]` | `enabled`, `max_aircraft`, `spawn_interval_sec`, `callsigns`, `ai_voices`, `ai_models`, plus physics params | AI traffic spawning and behavior |
| `[debug]` | `bypass_radio` | Bypass COM1/powered checks (testing) |

---

## Running with FlightGear

### Option A: FlightGear Launcher (Recommended)

1. Open the **FlightGear Launcher**.
2. Go to **Add-ons** -> **Add-on Module folders** -> click **+** and select your `fg-ai-atc` folder.
3. Go to **Settings** -> **Additional Settings** and paste the following lines (replace `/path/to/fg-ai-atc` with the actual path to this folder):
   ```text
   --data=/path/to/fg-ai-atc
   --generic=socket,out,10,127.0.0.1,5501,udp,ai-atc
   --generic=socket,in,10,127.0.0.1,5502,udp,ai-atc
   ```
4. Start the Python ATC engine in a terminal:
   ```bash
   python main.py
   ```
5. Click **Fly!** in FlightGear. Verify the link anytime via **AI ATC -> Settings & Status** in FlightGear's top menu bar.

### Option B: Command Line

Start `python main.py`, then launch FlightGear:
```bash
fgfs --addon=/path/to/fg-ai-atc \
     --data=/path/to/fg-ai-atc \
     --generic=socket,out,10,127.0.0.1,5501,udp,ai-atc \
     --generic=socket,in,10,127.0.0.1,5502,udp,ai-atc
```

Press `Right Ctrl` (default PTT) in FlightGear to transmit. Press `Ctrl+C` once in the Python terminal for a graceful exit; twice to force quit.

---

## Offline Debugging

Test the ATC brain without FlightGear or a microphone:
```bash
python debug_sim.py
```
Commands include `/apt <ICAO>` (switch airport), `/role <ROLE>` (switch facility), `/air`, `/gnd`, `/wind`, `/preset` (full automated circuit test), and `/state`.

Verify groundnet/runway data for an airport (AI traffic needs a `groundnet.xml`):
```bash
python check_setup.py <ICAO>
```

Run the test suite:
```bash
pytest
```

---

## Troubleshooting

- **Status shows `DISCONNECTED`:** Ensure `python main.py` is running and that `--data=/path/to/fg-ai-atc` plus both `--generic=` flags are included in your FlightGear settings.
- **Microphone not picking up voice:** Adjust `min_rms` or specify your headset name/index via `input_device` under `[audio]` in `config.toml`.
- **Linux Wayland Users:** Global hotkeys via `pynput` require the FlightGear XWayland window to be focused while pressing Push-to-Talk.
- **No AI traffic spawning:** AI traffic needs the airport's `groundnet.xml`. Run `python check_setup.py <ICAO>` — if it reports `NOT FOUND`, traffic will not spawn at that airport.
- **ATIS not playing:** Confirm `ffmpeg` and `ffprobe` are installed and on your `PATH`.

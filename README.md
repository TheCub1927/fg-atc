# FlightGear AI ATC (`fg-ai-atc`)

Real-time voice AI Air Traffic Control and dynamic ATIS for **FlightGear** (`2020.3+`).

## Features
- **Live Dynamic ATIS:** Automatically generates hourly/SPECI weather & runway broadcasts with realistic mid-stream joining and carrier pauses when COM1 is tuned to an airport's ATIS frequency.
- **Voice VFR/IFR ATC:** Hold Push-to-Talk (`Right Ctrl` by default) to speak to Ground, Tower, Approach, or Departure with readback verification and realistic radio silence when readbacks are correct.
- **OSM Taxiway Routing & Runway Selection:** Automatically queries airport layouts and winds to assign active runways and taxi routes.
- **Native FlightGear Add-on Integration:** Includes an in-sim **AI ATC -> Settings & Status** dialog to monitor connection status and toggle on-screen ATC subtitles.

---

## Prerequisites
- **FlightGear** `2020.3` or newer
- **Python** `3.11+`
- **FFmpeg / FFprobe (`ffplay` & `ffprobe`)** installed and available on your system `PATH` (required for ATIS mid-stream seeking and TTS audio playback)
- A free or paid **[Groq API Key](https://groq.com)** (for Whisper STT and LLM ATC responses)

---

## Installation

1. **Clone this repository:**
   ```bash
   git clone https://github.com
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

4. **Review `config.toml` (Optional):**
   Edit `config.toml` to customize your default callsign, Push-to-Talk key (`ptt_key = "ctrl_r"`), microphone (`input_device`), TTS voice, or UDP ports.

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
5. Click **Fly!** in FlightGear. You can verify the link anytime via **AI ATC -> Settings & Status** in FlightGear's top menu bar.

### Option B: Command Line
Start `python main.py`, then launch FlightGear:
```bash
fgfs --addon=/path/to/fg-ai-atc \
     --data=/path/to/fg-ai-atc \
     --generic=socket,out,10,127.0.0.1,5501,udp,ai-atc \
     --generic=socket,in,10,127.0.0.1,5502,udp,ai-atc
```

---

## Troubleshooting
- **Status shows `DISCONNECTED`:** Ensure `python main.py` is running and that `--data=/path/to/fg-ai-atc` plus both `--generic=` flags are included in your FlightGear settings.
- **Microphone not picking up voice:** Adjust `min_rms` or specify your headset name/index via `input_device` under `[audio]` in `config.toml`.
- **Linux Wayland Users:** Global hotkeys via `pynput` require the FlightGear XWayland window to be focused while pressing Push-to-Talk.

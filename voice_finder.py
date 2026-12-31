import asyncio
from pathlib import Path
import edge_tts

OUTPUT_FILE = Path("voices.toml")

async def generate_voices_toml() -> None:
    # Fetch all available voices from edge_tts
    all_voices = await edge_tts.list_voices()
    
    # Filter for English voices (change or remove this filter if you want all languages)
    selected_voices: list[str] = sorted(
        voice["ShortName"]
        for voice in all_voices
        if voice["Locale"].startswith("en-")
    )

    # Format as a valid TOML array under [voices.ai]
    formatted_items = ",\n".join(f'    "{name}"' for name in selected_voices)
    toml_content = f"[voices.ai]\npool = [\n{formatted_items},\n]\n"

    OUTPUT_FILE.write_text(toml_content, encoding="utf-8")
    print(f"Wrote {len(selected_voices)} voices to {OUTPUT_FILE.resolve()}")

if __name__ == "__main__":
    asyncio.run(generate_voices_toml())

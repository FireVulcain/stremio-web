"""Build a synthetic video with speech and no text subtitle track (audio fallback tests).

Speech comes from the Windows voices (System.Speech): each cue of
track_eng.srt (from make_test_media.py) is spoken at its time. Two audio tracks:
  0  rus, default: the same speech 1.5 s late (like a voice-over)
  1  kor: the speech on time (the original)
The candidates of make_test_media.py (offset.srt, framerate.srt, ...) are
synced on the audio track the player plays: track 1 must give the expected
offsets, track 0 must be off by about 1.5 s.

python tests/make_audio_media.py [MEDIA_DIR]   (Windows only)
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from autosync.config import load_settings  # noqa: E402
from autosync.subs import load_srt  # noqa: E402

RATE = 16000
VOICE_OVER_DELAY_MS = 1500

POWERSHELL = r"""
Add-Type -AssemblyName System.Speech
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
$voice = $synth.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -like 'en-*' } | Select-Object -First 1
if ($voice) { $synth.SelectVoice($voice.VoiceInfo.Name) }
$format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
foreach ($word in $args[1].Split(',')) {
    $synth.SetOutputToWaveFile((Join-Path $args[0] "$word.wav"), $format)
    $synth.Speak($word)
}
$synth.SetOutputToNull()
"""


def synthesize(words: list[str], folder: Path) -> dict[str, bytes]:
    script = folder / "speak.ps1"
    script.write_text(POWERSHELL, encoding="utf-8")
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
                    str(folder), ",".join(words)], check=True)
    out = {}
    for word in words:
        with wave.open(str(folder / f"{word}.wav"), "rb") as source:
            data = source.readframes(source.getnframes())
        # Trim the silence the synthesizer adds around each word.
        samples = memoryview(data).cast("h")
        loud = [i for i in range(len(samples)) if abs(samples[i]) > 500]
        out[word] = bytes(data[loud[0] * 2:(loud[-1] + 1) * 2]) if loud else data
    return out


def speech_track(cues, words: dict[str, bytes], duration_ms: int, delay_ms: int) -> bytes:
    track = bytearray(duration_ms * RATE // 1000 * 2)
    gap = bytes(int(RATE * 0.08) * 2)
    for cue in cues:
        start = (cue.start + delay_ms) * RATE // 1000 * 2
        length = (cue.end - cue.start) * RATE // 1000 * 2
        speech = bytearray()
        while len(speech) < length:
            for word in cue.text.split():
                speech += words.get(word, b"") + gap
            if not cue.text.split():
                break
        speech = speech[:length]
        if start + len(speech) <= len(track):
            track[start:start + len(speech)] = speech
    return bytes(track)


def main() -> None:
    media = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "data" / "test-media"
    cues = load_srt(media / "track_eng.srt")
    duration_ms = 40 * 60_000
    words = sorted({word for cue in cues for word in cue.text.split()})
    settings = load_settings()
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        spoken = synthesize(words, folder)
        for name, delay in (("rus", VOICE_OVER_DELAY_MS), ("kor", 0)):
            with wave.open(str(folder / f"{name}.wav"), "wb") as target:
                target.setnchannels(1)
                target.setsampwidth(2)
                target.setframerate(RATE)
                target.writeframes(speech_track(cues, spoken, duration_ms, delay))
        video = media / "test_audio.mkv"
        seconds = duration_ms / 1000
        subprocess.run([
            settings.ffmpeg, "-hide_banner", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"testsrc=size=160x90:rate=24000/1001:duration={seconds}",
            "-i", str(folder / "rus.wav"), "-i", str(folder / "kor.wav"),
            "-map", "0:v", "-map", "1:a", "-map", "2:a",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "45", "-g", "48",
            "-c:a", "aac", "-b:a", "32k",
            "-metadata:s:a:0", "language=rus", "-metadata:s:a:0", "title=Voice-over",
            "-disposition:a:0", "default",
            "-metadata:s:a:1", "language=kor", "-metadata:s:a:1", "title=Original",
            "-disposition:a:1", "0",
            str(video),
        ], check=True)
    print(f"{len(cues)} cues spoken, {len(words)} words, video {video} ({video.stat().st_size // 1024} KiB)")


if __name__ == "__main__":
    main()

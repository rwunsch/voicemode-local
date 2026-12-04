#!/usr/bin/env python3
"""Mark streaming playback at the first audio write, after patch_voice_pill.

The control socket stays in the generation phase until that write. This gives
the barge-in detector time to start the microphone before playback begins.
"""
import sys
from pathlib import Path

MARKER = "# voicemode-local live stream playback"
START_HOOK = (
    "def _voice_pill_stream_started(control_state=None) -> None:\n"
    '    """Mark playback on the first write, not while the server generates audio."""\n'
    "    state = get_control_state() if control_state is None else control_state\n"
    "    if not state.is_speaking:\n"
    "        state.set_speaking(True)\n"
    "\n\n"
)


def _wrapper(name, hook=""):
    signature = (f"async def {name}(*args, **kwargs) -> Tuple[bool, StreamMetrics]:\n"
                 "    control_state = get_control_state()\n")
    before = ("# voicemode-local voice pill: report live playback for the length of the call.\n"
              + signature + "    control_state.set_speaking(True)\n")
    after = (hook + "# voicemode-local voice pill: clear speaking even when the provider or device fails.\n"
             + signature)
    return name, before, after


def _write(name, indent, samples, state=""):
    pad = " " * indent
    write = f"\n{pad}stream.write({samples})\n"
    return name, write, f"\n{pad}_voice_pill_stream_started({state})" + write


EDITS = [
    _wrapper("stream_pcm_audio", START_HOOK),
    _wrapper("stream_cartesia_pcm"),
    _wrapper("stream_with_buffering"),
    _write("PCM playback", 20, "audio_array"),
    _write("Cartesia playback", 16, "audio_array"),
    _write("buffered playback", 28, "samples"),
    _write("final buffered chunk", 20, "samples"),
    _write("resume buffered remainder", 8, "np.frombuffer(chunk, dtype=np.int16)", "control_state"),
]


def apply(target: Path) -> int:
    raw = target.read_bytes().decode("utf-8")
    source = raw.replace("\r\n", "\n")
    if MARKER in source:
        return 0
    for name, before, after in EDITS:
        if source.count(before) != 1:
            print(f"ANCHOR DRIFT: {name} in {target}", file=sys.stderr)
            return 1
        source = source.replace(before, after, 1)
    source += f"{MARKER}\n"
    compile(source, str(target), "exec")
    if "\r\n" in raw:
        source = source.replace("\n", "\r\n")
    target.write_bytes(source.encode("utf-8"))
    print(f"  patched (live stream playback): {target}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2 or Path(sys.argv[1]).name != "streaming.py":
        sys.exit("usage: patch_streaming_live_playback.py <streaming.py>")
    sys.exit(apply(Path(sys.argv[1])))

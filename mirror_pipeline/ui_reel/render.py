"""Run with python3 on macOS with Swift and FFmpeg. Replaces the same reel and index."""
import json
from pathlib import Path
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
FPS = 60
# Pick a frame that shows the signature movement, even when two designs settle
# on similar layouts. Times are relative to the beginning of each chapter.
POSTERS = [
    5.55, 4.27, 2.3, 5.48, 4.98, 1.13, 5.41, 5.35, 5.40, 5.75,
    5.22, 3.78, 5.38, 4.86, 3.72, 2.86, 1.75, 4.18, 5.45, 4.47,
]


def render(work):
    binary = work / "draw"
    video = work / "Mosaic UI.mp4"
    index = work / "Mosaic UI Index.png"
    metadata = work / "chapters.ffmeta"
    subprocess.run(["xcrun", "swiftc", "-O", "Reel.swift", "main.swift", "-o", binary],
                   check=True, cwd=HERE)
    metadata.write_bytes(subprocess.check_output([binary, "metadata"]))
    print("Encoding", video.name, flush=True)
    with subprocess.Popen([binary], stdout=subprocess.PIPE) as draw:
        try:
            subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-xerror",
                "-f", "rawvideo", "-pix_fmt", "bgra", "-s", "1024x1366",
                "-framerate", str(FPS), "-i", "-", "-f", "ffmetadata", "-i", metadata,
                "-map", "0:v", "-map_metadata", "1", "-map_chapters", "1",
                "-vf", "scale=out_color_matrix=bt709,format=yuv420p,setsar=1",
                "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                "-c:v", "libx264", "-preset", "fast", "-crf", "15",
                "-g", str(FPS), "-sc_threshold", "0", "-movflags", "+faststart", video,
            ], stdin=draw.stdout, check=True)
        finally:
            draw.stdout.close()
        if draw.wait():
            raise RuntimeError("The frame renderer stopped early")

    make_index(video, index)
    index.replace(ROOT / index.name)
    video.replace(ROOT / video.name)
    print(ROOT / video.name)


def make_index(video, index):
    """Validate the container and pull representative frames from the encoded movie."""
    probe = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-of", "json", "-show_streams", "-show_chapters", video,
    ]))
    track = probe["streams"][0]
    chapters = probe["chapters"]
    duration = float(chapters[-1]["end_time"])
    if len(chapters) != len(POSTERS) or int(track["nb_frames"]) != round(duration * FPS):
        raise RuntimeError("Check the number of chapters, poster times and rendered frames")
    frames = []
    for chapter, offset in zip(chapters, POSTERS):
        start = float(chapter["start_time"])
        if not 0 <= offset < float(chapter["end_time"]) - start:
            raise ValueError("Poster outside chapter")
        frames.append(round((start + offset) * FPS))
    select = "+".join(f"eq(n,{i})" for i in frames)
    print(f"Checking {len(chapters)} chapters and building the index", flush=True)
    subprocess.run([
        "ffmpeg", "-v", "error", "-xerror", "-i", video,
        "-vf", f"select='{select}',scale=512:683:flags=lanczos,format=rgb24,"
               "tile=5x4:padding=6:margin=6:color=0x313131",
        "-frames:v", "1", "-update", "1", index,
    ], check=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=HERE) as directory:
        render(Path(directory))

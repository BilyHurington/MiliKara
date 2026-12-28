"""Audio + background picture / background video → karaoke video."""

import os
import shutil
import subprocess
import time

import numpy as np
import pytest
import soundfile as sf
from PIL import Image

from kara_align import pipeline as P
from kara_align import service as S
from kara_align import settings as AS
from kara_align.align.backends.fake import ScriptedBackend
from kara_align.audio.io import ffmpeg_path
from kara_align.audio.video import probe_media
from kara_align.karaoke.background import frame_for, validate_background, BackgroundError

pytestmark = pytest.mark.skipif(shutil.which(ffmpeg_path()) is None, reason="needs ffmpeg")

SCRIPT = [("ki", 1000, 1200), ("mi", 1200, 1400), ("to", 1400, 1700), ("so", 3000, 3200), ("ra", 3200, 3500)]


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("KARA_ALIGN_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(ScriptedBackend, "default_script", SCRIPT)


def _wav(path, seconds=5.0, sr=22050):
    rng = np.random.default_rng(0)
    sf.write(path, (rng.standard_normal(int(seconds * sr)) * 0.05).astype(np.float32), sr)
    return path


def _png(path, size=(800, 600), color=(200, 40, 40)):
    Image.new("RGB", size, color).save(path)
    return path


def _clip(path, seconds=1.2, size="320x180"):
    subprocess.run([ffmpeg_path(), "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size={size}:rate=25:duration={seconds}",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


def _tone(path, onset_s, seconds=5.0, sr=22050):
    t = np.arange(int(seconds * sr), dtype=np.float32) / sr
    tone = np.where(t >= onset_s, 0.2 * np.sin(2 * np.pi * 440 * t), 0).astype(np.float32)
    sf.write(path, tone, sr)
    return path


def _tune(seed: int = 7, seconds: int = 40, speed: float = 1.04, lead_s: float = 1.0):
    """A song-like signal with a unique envelope, plus the same take played ``speed`` times
    faster and starting ``lead_s`` later (what a live recording looks like)."""
    from kara_align.audio import timesync

    rng = np.random.default_rng(seed)
    sr = timesync.ANALYSIS_SR
    n = seconds * sr
    song = np.zeros(n)
    step = sr // 4
    for i in range(0, n, step):
        if rng.random() < 0.7:
            freq = float(rng.choice([220, 262, 294, 330, 392, 440, 523, 587]))
            seg = np.arange(min(step, n - i)) / sr
            song[i:i + seg.size] = float(rng.uniform(0.1, 1.0)) * np.sin(2 * np.pi * freq * seg)
    song = song.astype(np.float32)
    live = np.interp(np.arange(int(n / speed)) * speed, np.arange(n), song).astype(np.float32)
    live = np.concatenate([np.zeros(int(lead_s * sr), dtype=np.float32), live])
    return song, live, speed, lead_s


def _aligned(tmp_path):
    h = S.create_dir(tmp_path / "proj", "song", "plain")
    S.update_settings(h, config={"backend": "scripted"})
    pv = S.parse_lyrics(h, "きみと\nそら\n", origin="paste")
    S.apply_lyrics(h, pv["preview_id"])
    S.add_media(h, _wav(tmp_path / "song.wav"), "original")
    S.run_align(h)
    return h


def test_frame_and_upload_checks(tmp_path):
    assert frame_for(800, 600) == (1920, 1440) and frame_for(1080, 1920) == (1080, 1920)
    assert frame_for(1280, 720) == (1920, 1080)
    with pytest.raises(BackgroundError):
        validate_background("a.png", b"not a png at all", 10)
    with pytest.raises(BackgroundError):
        validate_background("a.txt", b"x", 1)
    assert validate_background("a.png", b"\x89PNG\r\n\x1a\n" + b"\0" * 8, 100) == "image"


def test_picture_background_is_burned_under_the_subtitles(tmp_path):
    h = _aligned(tmp_path)
    assert S.picture(h)["source"] == "black"
    bg = S.set_background(h, _png(tmp_path / "cover.png"), filename="cover.png")
    assert (bg.kind, bg.width, bg.height) == ("image", 800, 600)
    assert S.picture(h) == {"source": "background", "kind": "image", "filename": "cover.png", "width": 1920, "height": 1440}
    png = S.karaoke_preview(h, 1300)
    frame = Image.open(__import__("io").BytesIO(png)).convert("RGB")
    assert frame.size == (1920, 1440) and frame.getpixel((10, 10))[0] > 150  # the red picture, not black
    out = S.karaoke_burn(h)
    info = probe_media(h.dir / "exports" / out["filename"])
    assert (info["width"], info["height"]) == (1920, 1440) and info["has_audio"]
    assert abs(info["duration_ms"] - 5000) < 300  # the song's length, not the picture's
    # "black" still gives black; removing the background goes back to it
    assert Image.open(__import__("io").BytesIO(S.karaoke_preview(h, 1300, background="black"))).size == (1920, 1440)
    S.clear_background(h)
    assert S.picture(h)["source"] == "black" and S.picture(h)["width"] == 1920 and S.picture(h)["height"] == 1080


def test_background_video_is_padded_with_black_around_its_content(tmp_path):
    h = _aligned(tmp_path)
    clip = _clip(tmp_path / "loop.mp4")
    bg = S.set_background(h, clip)
    assert bg.kind == "video" and bg.duration_ms and bg.duration_ms < 2000
    preview = S.karaoke_preview(h, 4200)
    assert Image.open(__import__("io").BytesIO(preview)).convert("RGB").getpixel((10, 10)) == (0, 0, 0)
    lead_in = S.karaoke_preview(h, 250, background_offset_s=-0.5)
    assert np.asarray(Image.open(__import__("io").BytesIO(lead_in)).convert("RGB")).mean() < 1
    content = S.karaoke_preview(h, 800, background_offset_s=-0.5)
    assert np.asarray(Image.open(__import__("io").BytesIO(content)).convert("RGB")).mean() > 10
    out = S.karaoke_burn(h, audio="original", background_offset_s=-0.5)
    output = h.dir / "exports" / out["filename"]
    info = probe_media(output)
    assert (info["width"], info["height"]) == (1920, 1080) and info["has_audio"]
    assert abs(info["duration_ms"] - 5000) < 300
    for timestamp, black in ((0.2, True), (0.8, False), (4.2, True)):
        frame = subprocess.run([ffmpeg_path(), "-v", "error", "-ss", str(timestamp), "-i", str(output),
                                "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
                               capture_output=True, check=True).stdout
        brightness = np.asarray(Image.open(__import__("io").BytesIO(frame)).convert("RGB")).mean()
        assert bool(brightness < 1) is black


@pytest.mark.parametrize("offset,stretch,probe_s,black", [
    (-0.5, 2.0, 0.7, True),  # 0.5 source seconds become 1.0 song second
    (-5.2, 0.5, 2.8, False),  # starts at 2.6 s, not beyond the 5 s song
])
def test_negative_offset_and_stretch_use_song_time_for_black_padding(tmp_path, offset, stretch, probe_s, black):
    import io

    h = _aligned(tmp_path)
    S.set_background(h, _clip(tmp_path / "live.mp4"))
    opts = dict(background_offset_s=offset, background_stretch=stretch)
    preview = S.karaoke_preview(h, round(probe_s * 1000), **opts)
    out = S.karaoke_burn(h, audio="original", **opts)
    path = h.dir / "exports" / out["filename"]
    burned = subprocess.run([ffmpeg_path(), "-v", "error", "-ss", str(probe_s), "-i", str(path),
                             "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
                            capture_output=True, check=True).stdout
    for frame in (preview, burned):
        # Sample away from the subtitles.
        with Image.open(io.BytesIO(frame)) as im:
            brightness = np.asarray(im.convert("RGB"))[:100].mean()
        assert bool(brightness < 1) is black


def test_static_preview_uses_last_picture_until_video_end(tmp_path):
    import io

    h = _aligned(tmp_path)
    bg = tmp_path / "last.mp4"
    subprocess.run([ffmpeg_path(), "-v", "error", "-f", "lavfi", "-i", "color=black:s=160x90:r=25:d=2",
                    "-vf", "drawbox=color=white:t=fill:enable='eq(n,49)'", "-c:v", "libx264", str(bg)], check=True)
    S.set_background(h, bg)
    for t, white in [(1980, True), (1999, True), (2000, False)]:
        frame = Image.open(io.BytesIO(S.karaoke_preview(h, t))).convert("RGB")
        assert (frame.getpixel((10, 10))[0] > 200) == white


def test_seeking_delayed_picture_uses_first_frame_as_origin(tmp_path):
    import io

    h = _aligned(tmp_path)
    bg = tmp_path / "delayed.mkv"
    subprocess.run([ffmpeg_path(), "-v", "error", "-itsoffset", "1", "-f", "lavfi", "-i",
                    "color=black:s=160x90:r=25:d=3", "-i", str(tmp_path / "song.wav"),
                    "-vf", "drawbox=color=white:t=fill:enable='between(n,25,34)'", "-c:v", "libx264",
                    "-c:a", "flac", "-fps_mode", "passthrough", "-t", "4", str(bg)], check=True)
    S.set_background(h, bg)
    assert probe_media(bg)["video_start_s"] == 1
    preview = S.karaoke_preview(h, 1100)
    burn = S.karaoke_burn(h, audio="none", background_offset_s=1)
    burned = subprocess.run([ffmpeg_path(), "-v", "error", "-ss", "0.1", "-i", str(h.dir / "exports" / burn["filename"]),
                             "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True,
                            check=True).stdout
    for frame in [preview, burned]:
        assert Image.open(io.BytesIO(frame)).convert("RGB").getpixel((10, 10))[0] > 200


def test_background_video_offset_reaches_preview_and_burn(tmp_path, monkeypatch):
    from kara_align.karaoke import render
    from kara_align.karaoke.background import input_args

    assert S.resolve_background_offset(-0.5) == -0.5
    assert S.resolve_background_offset(trim_background_start=True) == 0.5
    with pytest.raises(S.ServiceError):
        S.resolve_background_offset(float("nan"))

    h = _aligned(tmp_path)
    clip = _clip(tmp_path / "offset.mp4")
    S.set_background(h, clip)

    assert input_args(clip, "video", offset_s=0.5) == [
        "-ss", "0.500", "-i", str(clip),
    ]
    assert input_args(clip, "video", at_s=0.4, duration_ms=1200, offset_s=0.5) == [
        "-ss", "0.900", "-i", str(clip),
    ]
    assert input_args(clip, "video", offset_s=-0.5) == ["-i", str(clip)]

    preview_calls = []
    monkeypatch.setattr(render, "preview_png", lambda *args, **kwargs: preview_calls.append(kwargs) or b"png")
    assert S.karaoke_preview(h, 0, trim_background_start=True) == b"png"
    assert preview_calls[-1]["background_offset_s"] == 0.5
    assert S.karaoke_preview(h, 0) == b"png"
    assert preview_calls[-1]["background_offset_s"] == 0
    assert S.karaoke_preview(h, 0, background_offset_s=-0.25) == b"png"
    assert preview_calls[-1]["background_offset_s"] == -0.25

    burn_calls = []
    monkeypatch.setattr(render, "burn", lambda *args, **kwargs: burn_calls.append(kwargs) or args[1])
    S.karaoke_burn(h, audio="none", trim_background_start=True)
    assert burn_calls[-1]["background_offset_s"] == 0.5
    S.karaoke_burn(h, audio="none")
    assert burn_calls[-1]["background_offset_s"] == 0
    S.karaoke_burn(h, audio="none", background_offset_s=-0.25)
    assert burn_calls[-1]["background_offset_s"] == -0.25


def test_auto_background_offset_aligns_first_audible_onsets(tmp_path, monkeypatch):
    from kara_align.audio.analysis import first_audible_ms
    from fastapi.testclient import TestClient

    silent = np.zeros(22050, dtype=np.float32)
    assert first_audible_ms(silent, 22050) is None
    onset_path = _tone(tmp_path / "onset.wav", 0.4)
    onset_audio, _ = sf.read(onset_path, dtype="float32")
    assert 390 <= first_audible_ms(onset_audio, 22050) <= 410

    monkeypatch.setattr(P.TaskQueue, "_worker", lambda self: None)
    from kara_align.web.server import create_app

    app = create_app(tmp_path / "workspace")
    h = app.state.workspace.create("song", "plain")
    song = _tone(tmp_path / "song.wav", 0.4)
    S.add_media(h, song, "original")

    bg_audio = _tone(tmp_path / "background.wav", 0.7)
    background = tmp_path / "background.mp4"
    subprocess.run([
        ffmpeg_path(), "-v", "error", "-y", "-f", "lavfi", "-i",
        "testsrc=size=320x180:rate=25:duration=5", "-itsoffset", "0.2", "-i", str(bg_audio),
        "-map", "0:v:0", "-map", "1:a:0", "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-t", "5", str(background),
    ], check=True)
    S.set_background(h, background)

    with TestClient(app) as client:
        response = client.post(f"/api/projects/{h.project.id}/karaoke/background-offset/suggest")
        S.set_background(h, _clip(tmp_path / "silent-background.mp4"))
        no_audio_response = client.post(f"/api/projects/{h.project.id}/karaoke/background-offset/suggest")
    assert response.status_code == 200, response.text
    suggestion = response.json()
    assert abs(suggestion["offset_s"] - 0.5) <= 0.03, suggestion
    assert abs(suggestion["background_onset_ms"] - 900) <= 30, suggestion
    assert abs(suggestion["audio_onset_ms"] - 400) <= 10, suggestion
    assert no_audio_response.status_code == 400
    assert "没有音轨" in no_audio_response.json()["detail"]


def test_background_stretch_follows_a_faster_live_take(tmp_path):
    from kara_align.audio import timesync

    song, live, speed, lead_s = _tune(speed=1.04, lead_s=1.0)
    fit = timesync.fit_speed(timesync.band_envelope(song, timesync.ANALYSIS_SR),
                             timesync.band_envelope(live, timesync.ANALYSIS_SR))
    assert fit["confident"], fit
    assert abs(fit["ratio"] - 1 / speed) < 0.01, fit
    assert abs(fit["offset_ms"] - lead_s * 1000) < 250, fit
    assert fit["inliers"] >= timesync.MIN_INLIERS


@pytest.mark.parametrize("delay,speed,origin", [(2, 1, 0), (2, 1.04, 1), (-2, 1.04, 1)])
def test_sync_respects_both_stream_starts_and_song_origin(tmp_path, delay, speed, origin):
    from kara_align.audio import timesync

    song, live, _, _ = _tune(speed=speed, lead_s=0)
    sr = timesync.ANALYSIS_SR
    sf.write(tmp_path / "song.wav", song, sr)
    sf.write(tmp_path / "live.wav", live, sr)
    bg = tmp_path / "live.mkv"
    subprocess.run([ffmpeg_path(), "-v", "error", "-itsoffset", str(max(0, -delay)),
                    "-f", "lavfi", "-i", "color=c=red:s=160x90:d=42", "-itsoffset", str(max(0, delay)),
                    "-i", str(tmp_path / "live.wav"), "-c:a", "flac", "-c:v", "libx264", "-fps_mode", "passthrough",
                    str(bg)], check=True)
    h = S.create_dir(tmp_path / "project", "song", "plain")
    S.add_media(h, tmp_path / "song.wav", "original")
    h.project.asset("original").origin_offset_samples = origin * sr
    S.set_background(h, bg)
    fit = S.karaoke_suggest_background_sync(h)
    assert fit["confident"] and abs(fit["ratio"] - 1 / speed) < 0.01, fit
    assert fit["offset_s"] == pytest.approx(delay - origin / speed, abs=0.08 if speed != 1 else 0.001)
    assert S.karaoke_suggest_background_offset(h)["offset_s"] == pytest.approx(delay - origin, abs=0.04)


def test_background_sync_endpoint_reports_the_stretch(tmp_path, monkeypatch):
    """A background whose audio runs 4 % fast: the endpoint says so, and the UI gets a stretch."""
    from fastapi.testclient import TestClient

    from kara_align.audio import timesync

    monkeypatch.setattr(P.TaskQueue, "_worker", lambda self: None)
    from kara_align.web.server import create_app

    song_audio, _, _, _ = _tune(speed=1.0, lead_s=0.0)
    song = tmp_path / "song.wav"
    sf.write(song, song_audio, timesync.ANALYSIS_SR)

    fast_speed = 1.04
    fast = tmp_path / "fast.wav"
    subprocess.run([ffmpeg_path(), "-v", "error", "-y", "-i", str(song), "-filter:a", f"atempo={fast_speed}", str(fast)],
                   check=True)
    background = tmp_path / "live.mp4"
    subprocess.run([ffmpeg_path(), "-v", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc=size=320x180:rate=25:duration=40", "-i", str(fast), "-map", "0:v:0", "-map", "1:a:0",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-t", "40", str(background)], check=True)

    app = create_app(tmp_path / "workspace")
    h = app.state.workspace.create("song", "plain")
    S.add_media(h, song, "original")
    S.set_background(h, background)

    with TestClient(app) as client:
        response = client.post(f"/api/projects/{h.project.id}/karaoke/background-sync/suggest")
    assert response.status_code == 200, response.text
    fit = response.json()
    assert abs(fit["stretch"] - fast_speed) < 0.02, fit
    assert abs(fit["ratio"] - 1 / fast_speed) < 0.02, fit


def test_background_stretch_reaches_preview_and_burn(tmp_path, monkeypatch):
    from kara_align.karaoke import render
    from kara_align.karaoke.background import input_args

    assert S.resolve_background_stretch(None) == 1.0
    assert S.resolve_background_stretch(1.042) == 1.042
    for bad in (0.1, 3, float("nan"), True, "1.04"):
        with pytest.raises(S.ServiceError):
            S.resolve_background_stretch(bad)

    clip = _clip(tmp_path / "stretch.mp4")
    # a frame of song time t is taken from t / stretch in the video
    assert input_args(clip, "video", at_s=2.0, stretch=2.0) == ["-ss", "1.000", "-i", str(clip)]
    assert input_args(clip, "video", at_s=2.0, offset_s=0.5, stretch=2.0) == ["-ss", "1.500", "-i", str(clip)]
    assert input_args(clip, "video", at_s=2.0) == ["-ss", "2.000", "-i", str(clip)]

    h = _aligned(tmp_path)
    S.set_background(h, clip)

    preview_calls = []
    monkeypatch.setattr(render, "preview_png", lambda *args, **kwargs: preview_calls.append(kwargs) or b"png")
    assert S.karaoke_preview(h, 0) == b"png"
    assert preview_calls[-1]["background_stretch"] == 1.0
    assert S.karaoke_preview(h, 0, background_stretch=1.042) == b"png"
    assert preview_calls[-1]["background_stretch"] == 1.042
    with pytest.raises(S.ServiceError):
        S.karaoke_preview(h, 0, background_stretch=0)

    burn_calls = []
    monkeypatch.setattr(render, "burn", lambda *args, **kwargs: burn_calls.append(kwargs) or args[1])
    S.karaoke_burn(h, audio="none")
    assert burn_calls[-1]["background_stretch"] == 1.0
    S.karaoke_burn(h, audio="none", background_stretch=1.042)
    assert burn_calls[-1]["background_stretch"] == 1.042


def test_background_stretch_retimes_the_burned_picture(tmp_path):
    """A white flash 1 s into the background video must appear at 2 s when stretched 2x."""
    h = _aligned(tmp_path)
    flash = tmp_path / "flash.mp4"
    subprocess.run([ffmpeg_path(), "-v", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=black:s=320x180:r=25:d=8", "-vf",
                    "drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:enable='between(t,1,1.2)'",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(flash)], check=True)
    S.set_background(h, flash)

    out = S.karaoke_burn(h, audio="original", background_stretch=2.0)
    path = h.dir / "exports" / out["filename"]
    info = probe_media(path)
    assert abs(info["duration_ms"] - 5000) < 300  # still the song's length

    def brightness(t: float) -> float:
        frame = subprocess.run([ffmpeg_path(), "-v", "error", "-ss", str(t), "-i", str(path),
                                "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
                               capture_output=True, check=True).stdout
        return float(np.asarray(Image.open(__import__("io").BytesIO(frame)).convert("RGB")).mean())

    assert brightness(0.5) < 1      # before the flash: black
    assert brightness(2.1) > 200    # the flash, at twice its own time
    assert brightness(3.0) < 1      # after it


def test_task_with_audio_and_background(tmp_path, monkeypatch):
    orig = P.STAGE_FUNCS["import"]

    def wrapped(q, task, cfg, cancel, progress):
        out = orig(q, task, cfg, cancel, progress)
        S.update_settings(q.ws.get(task.project_id), config={"backend": "scripted"})
        return out

    monkeypatch.setitem(P.STAGE_FUNCS, "import", wrapped)
    AS.update({"simple": {"separate": False, "auto_export": True}})
    q = P.TaskQueue(S.Workspace(tmp_path / "projects"))
    (tmp_path / "bad.png").write_bytes(b"not a picture")
    with pytest.raises(S.ServiceError):  # a broken background is refused before the task is added
        q.add(media=_wav(tmp_path / "a.wav"), filename="a.wav", lyrics="きみと\nそら\n", mode="plain",
              background=tmp_path / "bad.png", background_filename="bad.png")
    assert not q.tasks
    t = q.add(media=_wav(tmp_path / "a.wav"), filename="a.wav", lyrics="きみと\nそら\n", mode="plain", name="A",
              background=_png(tmp_path / "bg.png", (1080, 1920)), background_filename="bg.png")
    assert t.background_filename == "bg.png"
    t0 = time.time()
    while q.get(t.id).status not in ("succeeded", "failed") and time.time() - t0 < 120:
        time.sleep(0.2)
    t = q.get(t.id)
    assert t.status == "succeeded", (t.error, t.detail)
    h = q.ws.get(t.project_id)
    assert h.project.background is not None and h.project.background.filename == "bg.png"
    info = probe_media(h.dir / "exports" / t.outputs["video"]["filename"])
    assert (info["width"], info["height"]) == (1080, 1920)  # the portrait picture's frame
    q.shutdown()


def test_tasks_http_api_takes_a_background(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from kara_align.web.server import create_app

    monkeypatch.setattr(P.TaskQueue, "_worker", lambda self: None)  # nothing runs
    monkeypatch.setattr(P.TaskQueue, "_prepare", lambda self, t: None)
    app = create_app(tmp_path / "projects")
    c = TestClient(app)
    files = {"file": ("a.wav", _wav(tmp_path / "a.wav").read_bytes(), "audio/wav"),
             "background": ("bg.png", _png(tmp_path / "bg.png").read_bytes(), "image/png")}
    r = c.post("/api/tasks", data={"lyrics": "きみと", "mode": "plain"}, files=files)
    assert r.status_code == 200, r.text
    assert r.json()["background_filename"] == "bg.png"
    files["background"] = ("bg.png", b"not an image", "image/png")
    r = c.post("/api/tasks", data={"lyrics": "きみと", "mode": "plain"}, files=files)
    assert r.status_code == 400 and "图片" in r.json()["detail"]
    # without a background: as before
    del files["background"]
    assert c.post("/api/tasks", data={"lyrics": "きみと", "mode": "plain"}, files=files).status_code == 200


def test_separation_models_are_kept_with_the_app_and_passed_explicitly(tmp_path, monkeypatch):
    from kara_align.audio import separation as SEP

    old = tmp_path / "old-tmp"
    old.mkdir()
    (old / "model_mel_band_roformer_ep_3005_sdr_11.4360.ckpt").write_bytes(b"weights")
    (old / "download_checks.json").write_text("{}")
    earlier = tmp_path / "home" / "models" / "separation"  # (KARA_ALIGN_HOME from the fixture)
    earlier.mkdir(parents=True)
    (earlier / "UVR-MDX-NET-Inst_HQ_3.onnx").write_bytes(b"mdx")
    monkeypatch.setattr(SEP, "_OLD_MODEL_DIRS", [old])
    monkeypatch.setenv("KARA_ALIGN_MODELS", str(tmp_path / "app-models"))
    d = SEP.models_dir()
    assert d == tmp_path / "app-models" / "separation"
    assert (d / "model_mel_band_roformer_ep_3005_sdr_11.4360.ckpt").read_bytes() == b"weights"
    assert (d / "UVR-MDX-NET-Inst_HQ_3.onnx").read_bytes() == b"mdx"
    assert not any(old.iterdir()) and not any(earlier.iterdir())  # moved, not downloaded again


def test_alignment_model_is_loaded_from_the_app_models_folder(tmp_path, monkeypatch):
    from kara_align.align.backends import wav2vec2_ctc as W

    hub = tmp_path / "hf" / "hub" / "models--org--m"
    (hub / "blobs").mkdir(parents=True)
    (hub / "blobs" / "abc").write_bytes(b"w")
    (hub / "snapshots" / "rev").mkdir(parents=True)
    (hub / "snapshots" / "rev" / "model.safetensors").symlink_to(os.path.join("..", "..", "blobs", "abc"))
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hf" / "hub"))
    monkeypatch.setenv("KARA_ALIGN_MODELS", str(tmp_path / "app-models"))
    d = W.model_cache_dir("org/m")
    assert d == str(tmp_path / "app-models" / "alignment")
    copied = tmp_path / "app-models" / "alignment" / "models--org--m" / "snapshots" / "rev" / "model.safetensors"
    assert copied.read_bytes() == b"w" and (hub / "blobs" / "abc").exists()  # copied, the original stays
    assert W.model_cache_dir(str(tmp_path)) is None  # a local folder is used as it is

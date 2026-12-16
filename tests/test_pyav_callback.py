from fractions import Fraction
from types import SimpleNamespace

import av
import numpy as np
import pytest

from etho.services.callbacks import callbacks
from etho.services.callbacks._image import ImageWriterPyAV


def test_pyav_callback_writes_h264_mp4(tmp_path):
    writer = ImageWriterPyAV(None, file_name=str(tmp_path / "video"), frame_rate=30)
    writer._loop((np.zeros((4, 6, 3), dtype=np.uint8), 1.0))
    writer._cleanup()

    with av.open(str(tmp_path / "video.mp4")) as video:
        stream = video.streams.video[0]
        assert stream.codec_context.name == "h264"
        assert (stream.width, stream.height) == (6, 4)


def test_av_camera_frames_and_timing(tmp_path):
    writer = callbacks["save_av"](None, file_name=tmp_path / "camera", frame_rate=30000 / 1001, frame_width=32, frame_height=48)
    assert writer.options == {"crf": "23", "preset": "superfast"}
    image = np.zeros((32, 48, 3), dtype=np.uint8)
    image[..., 2] = 255  # Red in camera BGR order.
    for i in range(5):
        writer._loop((image, (100 + i, 10 + i)))
    writer._cleanup()
    writer._cleanup()

    with av.open(str(tmp_path / "camera.mp4")) as video:
        stream = video.streams.video[0]
        assert stream.average_rate == Fraction(30000, 1001)
        assert stream.pix_fmt == "yuv420p"
        frames = list(video.decode(stream))
        assert [f.pts * f.time_base for f in frames] == [Fraction(i * 1001, 30000) for i in range(5)]
        rgb = frames[-1].to_ndarray(format="rgb24")
        assert rgb.shape == image.shape
        np.testing.assert_allclose(rgb, image[..., ::-1], atol=4)


def test_av_rgb_and_codec_options(tmp_path):
    writer = callbacks["save_av"](None, file_name=tmp_path / "color", frame_rate=30, fps=29.97, input_format="rgb24", pix_fmt="yuv444p", crf=0, preset="ultrafast")
    assert writer.options == {"crf": "0", "preset": "ultrafast"}
    image = np.zeros((17, 25, 3), dtype=np.uint8)
    image[..., 0] = 255
    writer._loop((image, 0))
    writer._cleanup()

    with av.open(str(tmp_path / "color.mp4")) as video:
        stream = video.streams.video[0]
        assert stream.average_rate == Fraction(2997, 100)
        assert stream.pix_fmt == "yuv444p"
        np.testing.assert_allclose(next(video.decode(stream)).to_ndarray(format="rgb24"), image, atol=2)


def test_av_shared_grayscale_lossless(tmp_path):
    writer = callbacks["save_av"](SimpleNamespace(WHOAMI="array"), file_name=tmp_path / "gray", codec="ffv1", pix_fmt="gray", suffix=".mkv")
    image = np.arange(16 * 24).astype(np.uint8).reshape(16, 24)
    writer._loop(image)
    writer._loop(image[..., None])
    writer._cleanup()

    with av.open(str(tmp_path / "gray.mkv")) as video:
        assert video.streams.video[0].codec_context.name == "ffv1"
        frames = [f.to_ndarray(format="gray") for f in video.decode(video=0)]
        np.testing.assert_array_equal(frames, [image, image])


def test_av_rejects_bad_frames_and_preserves_previous_frames(tmp_path):
    writer = callbacks["save_av"](None, file_name=tmp_path / "video", frame_rate=30)
    with pytest.raises(ValueError, match="Unsupported frame shape"):
        writer._loop((np.zeros((16, 24, 4), dtype=np.uint8), 0))
    writer._loop((np.zeros((16, 24), dtype=np.uint8), 0))
    with pytest.raises(ValueError, match="differs"):
        writer._loop((np.zeros((24, 16), dtype=np.uint8), 1))
    writer._cleanup()

    with av.open(str(tmp_path / "video.mp4")) as video:
        assert len(list(video.decode(video=0))) == 1


def test_av_encoder_setup_failure_is_safe_to_clean_up(tmp_path):
    writer = callbacks["save_av"](None, file_name=tmp_path / "odd", frame_rate=30)
    with pytest.raises(ValueError, match="even dimensions"):
        writer._loop((np.zeros((17, 23), dtype=np.uint8), 0))
    writer._cleanup()
    assert writer.CLEAN


def test_av_empty_recording(tmp_path):
    writer = callbacks["save_av"](None, file_name=tmp_path / "empty", frame_rate=30)
    writer._cleanup()
    assert not (tmp_path / "empty.mp4").exists()


@pytest.mark.parametrize("fps", [0, -1, float("nan"), float("inf")])
def test_av_rejects_invalid_fps(tmp_path, fps):
    with pytest.raises(ValueError, match="positive"):
        callbacks["save_av"](None, file_name=tmp_path / "invalid", frame_rate=fps)


def test_av_close_drains_short_recording(tmp_path):
    task = callbacks["save_av"].make_concurrent(task_kwargs={"file_name": str(tmp_path / "short"), "frame_rate": 60})
    task.start()
    try:
        for i in range(12):
            task.send((np.full((32, 48, 3), i * 20, dtype=np.uint8), (i, i / 60)))
    finally:
        # ResumableGCM can request shutdown before the encoder has even started.
        task.close(sleep_time=0.05)

    with av.open(str(tmp_path / "short.mp4")) as video:
        frames = [frame.to_ndarray(format="gray").mean() for frame in video.decode(video=0)]
        np.testing.assert_allclose(frames, np.arange(12) * 20, atol=3)

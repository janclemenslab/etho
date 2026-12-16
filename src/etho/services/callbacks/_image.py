"""Callbacks for processing images."""

import logging
from fractions import Fraction
from xml.dom import NotFoundErr
import numpy as np
from . import register_callback
from ._base import BaseCallback
from ..utils.concurrent_task import ConcurrentTask
from ..utils.log_exceptions import for_all_methods, log_exceptions
from typing import Optional, Dict, Any
import tables


# Import video libraries inside their callbacks to avoid mixing FFmpeg builds on macOS.
try:
    from qtpy import QtWidgets
    import pyqtgraph as pg
    from pyqtgraph.widgets.RawImageWidget import RawImageWidget

    pyqtgraph_import_error = None
except Exception as pyqtgraph_import_error:  # catch generic Exception to cover missing Qt error from pyqtgraph
    pass

try:
    import zarr
    from numcodecs import Blosc

    zarr_import_error = None
except Exception as zarr_import_error:  # catch generic Exception to cover missing Qt error from pyqtgraph
    pass


logger = logging.getLogger(__name__)


@for_all_methods(log_exceptions(logger))
class ImageCallback(BaseCallback):
    def __init__(
        self,
        data_source,
        poll_timeout: float = None,
        rate: float = 0,
        file_name: str = None,
        frame_rate: float = None,
        frame_width: float = None,
        frame_height: float = None,
        **kwargs,
    ):
        super().__init__(data_source=data_source, poll_timeout=poll_timeout, rate=rate, **kwargs)

        self.frame_rate = frame_rate
        self.frame_width = frame_width
        self.frame_height = frame_height
        self.file_name = file_name


@for_all_methods(log_exceptions(logger))
@register_callback
class ImageDisplayCV2(ImageCallback):
    FRIENDLY_NAME = "disp"
    TIMESTAMPS_ONLY = False

    def __init__(self, data_source, poll_timeout=0.01, **kwargs):
        super().__init__(data_source=data_source, poll_timeout=poll_timeout, **kwargs)

        import cv2

        self.cv2 = cv2

        logger.info("setting up disp")
        self.cv2.namedWindow("display")
        self.cv2.resizeWindow("display", self.frame_width, self.frame_height)

    @classmethod
    def make_concurrent(cls, comms="pipe", **kwargs):
        return ConcurrentTask(task=cls.make_run, comms=comms, **kwargs)

    def _loop(self, data):
        if self.data_source.WHOAMI == "array":
            image = data
        else:
            image, timestamp = data

        self.cv2.imshow("display", image)
        self.cv2.waitKey(1)

    def _cleanup(self):
        logger.info("closing display")
        self.cv2.destroyWindow("display")
        super()._cleanup()


@for_all_methods(log_exceptions(logger))
@register_callback
class ImageDisplayPQG(ImageCallback):
    FRIENDLY_NAME = "disp_fast"
    TIMESTAMPS_ONLY = False

    def __init__(self, data_source, *, poll_timeout=0.01, row_major_bgr=False, **kwargs):
        super().__init__(data_source=data_source, poll_timeout=poll_timeout, **kwargs)
        self.row_major_bgr = row_major_bgr

        if pyqtgraph_import_error is not None:
            logger.exception("Could not import pyqtgraph. Aborting!", exc_info=pyqtgraph_import_error)
            raise pyqtgraph_import_error

        logger.info("setting up ImageDisplayPQG")

        pg.setConfigOption("background", "w")
        pg.setConfigOption("leftButtonPan", False)

        # set up window and subplots
        self.app = QtWidgets.QApplication([])
        self.win = RawImageWidget(scaled=True)
        if self.row_major_bgr:
            self.win.resize(self.frame_height, self.frame_width)
        else:
            self.win.resize(self.frame_width, self.frame_height)
        self.win.show()
        self.app.processEvents()

    @classmethod
    def make_concurrent(cls, comms="pipe", **kwargs):
        return ConcurrentTask(task=cls.make_run, comms=comms, **kwargs)

    def _loop(self, data):
        if self.data_source.WHOAMI == "array":
            image = data
        else:
            image, timestamp = data

        if self.row_major_bgr:
            if pg.getConfigOption("imageAxisOrder") == "col-major":
                image = image.swapaxes(0, 1)
            image = np.ascontiguousarray(image[..., ::-1])
        self.win.setImage(image)
        self.app.processEvents()

    def _cleanup(self):
        logger.info("closing display")
        # close app and windows here
        self.app.closeAllWindows()
        super()._cleanup()


@for_all_methods(log_exceptions(logger))
@register_callback
class ImageWriterCV2(ImageCallback):
    """Save images to video using opencv's VideoWriter.

    Fast but little control over video compression quality.

    Requirements:
        - ffmpeg (?): `mamba install ffmpeg -c conda-forge
        - openh264 (?) form the cisco github page
        - opencv: `mamba install opencv -c conda-forge`


    Args:
        ImageCallback (_type_): _description_
    """

    SUFFIX: str = ".avi"
    FRIENDLY_NAME = "save_avi"
    TIMESTAMPS_ONLY = False

    def __init__(self, data_source, *, poll_timeout=0.01, **kwargs):
        super().__init__(data_source=data_source, poll_timeout=poll_timeout, **kwargs)

        import cv2

        self.vw = cv2.VideoWriter()
        self.vw.open(
            self.file_name + self.SUFFIX,
            cv2.VideoWriter_fourcc(*"x264"),
            self.frame_rate,
            (self.frame_height, self.frame_width),
            True,
        )

    def _loop(self, data):
        if hasattr(self.data_source, "WHOAMI") and self.data_source.WHOAMI == "array":
            image = data
        else:
            image, timestamp = data

        self.vw.write(image)

    def _cleanup(self):
        self.vw.release()
        del self.vw
        super()._cleanup()


@for_all_methods(log_exceptions(logger))
@register_callback
class ImageWriterAV(ImageCallback):
    """Write camera frames with PyAV, using daio.video.VideoWriter's encoder options."""

    SUFFIX = ".mp4"
    FRIENDLY_NAME = "save_av"
    TIMESTAMPS_ONLY = False

    def __init__(
        self,
        data_source,
        *,
        file_name,
        frame_rate=25,
        frame_width=None,
        frame_height=None,
        poll_timeout=0.01,
        rate=0,
        codec="libx264",
        fps=None,
        frame_shape=None,
        pix_fmt="yuv420p",
        input_format="bgr24",
        suffix=SUFFIX,
        **options,
    ):
        super().__init__(
            data_source, poll_timeout=poll_timeout, rate=rate, file_name=file_name,
            frame_rate=frame_rate, frame_width=frame_width, frame_height=frame_height,
        )
        self.container = None

        import av

        self.av = av
        self.filename = f"{file_name}{suffix}"
        self.codec = codec
        self.pix_fmt = pix_fmt
        if input_format not in ("bgr24", "rgb24"):
            raise ValueError("input_format must be 'bgr24' or 'rgb24' for color frames.")
        self.input_format = input_format
        self.frame_shape = tuple(frame_shape[:2]) if frame_shape is not None else None
        self.next_pts = 0

        fps = frame_rate if fps is None else fps
        if not np.isfinite(float(fps)) or float(fps) <= 0:
            raise ValueError(f"fps must be a positive number, got {fps}.")
        # Recover common rates such as 30000/1001, retaining precision for unusual rates.
        self.fps = Fraction(str(fps))
        if isinstance(fps, (float, np.floating)):
            rounded = self.fps.limit_denominator(1001)
            self.fps = rounded if abs(rounded - fps) <= 1e-6 * fps else self.fps.limit_denominator(1_000_000)

        if codec == "libx264":
            options = {"crf": 23, "preset": "superfast", **options}
        self.bit_rate = options.pop("bit_rate", 1_000_000 if codec == "h264" else None)
        self.options = {key: str(value) for key, value in options.items() if value is not None}

    def _open(self, height, width):
        container = self.av.open(self.filename, "w")
        try:
            stream = container.add_stream(self.codec, rate=self.fps, height=height, width=width, pix_fmt=self.pix_fmt, options=self.options)
            if self.bit_rate is not None:
                stream.bit_rate = int(self.bit_rate)
            stream.codec_context.open()
        except Exception as exc:
            container.close()
            if isinstance(exc, self.av.FFmpegError) and self.pix_fmt == "yuv420p" and (height % 2 or width % 2):
                raise ValueError(f"{self.codec} with yuv420p requires even dimensions, got {height}x{width}. Try pix_fmt='yuv444p'.") from exc
            raise
        self.container = container
        self.stream = stream
        self.frame_shape = (height, width)

    def _loop(self, data):
        if self.CLEAN:
            raise ValueError("Cannot write to a closed video.")
        image = data if getattr(self.data_source, "WHOAMI", None) == "array" else data[0]
        if image.ndim == 3 and image.shape[2] == 1:
            image = image[..., 0]
        if image.ndim == 2:
            frame_format = "gray"
        elif image.ndim == 3 and image.shape[2] == 3:
            frame_format = self.input_format
        else:
            raise ValueError(f"Unsupported frame shape: {image.shape}")
        if self.frame_shape is not None and image.shape[:2] != self.frame_shape:
            raise ValueError(f"Frame shape {image.shape[:2]} differs from the video frame shape {self.frame_shape}.")

        frame = self.av.VideoFrame.from_ndarray(image, format=frame_format)
        if self.container is None:
            self._open(*image.shape[:2])
        frame.pts = self.next_pts
        self.container.mux(self.stream.encode(frame))
        self.next_pts += 1

    def _cleanup(self):
        try:
            if self.container is not None:
                with self.container as container:
                    container.mux(self.stream.encode())
        finally:
            self.container = None
            super()._cleanup()


@register_callback
class ImageWriterPyAV(ImageWriterAV):
    """Keep existing save_pyav protocols and imports working."""

    FRIENDLY_NAME = "save_pyav"


@for_all_methods(log_exceptions(logger))
@register_callback
class ImageWriterFCV(ImageCallback):
    """Save images to video using ffmpegcv.

    Supports hardware accelerated encoding
    Requirements:
        - ffmpeg>=6 (?): `mamba install ffmpeg>=6 -c conda-forge
        - ffmpegcv: `pip install ffmpegcv`


    Args:
        ImageCallback (_type_): _description_
    """

    SUFFIX: str = ".mp4"
    FRIENDLY_NAME = "save_ffmpegcv"
    TIMESTAMPS_ONLY = False

    def __init__(self, data_source, *, poll_timeout=0.01, **kwargs):
        super().__init__(data_source=data_source, poll_timeout=poll_timeout, **kwargs)

        import ffmpegcv

        # self.vw = ffmpegcv.VideoWriter()
        self.vw = ffmpegcv.VideoWriter(
            self.file_name + self.SUFFIX,
            # 'hevc',
            # self.frame_rate,
            # (self.frame_height, self.frame_width),
        )

    def _loop(self, data):
        if hasattr(self.data_source, "WHOAMI") and self.data_source.WHOAMI == "array":
            image = data
        else:
            image, timestamp = data

        self.vw.write(image)

    def _cleanup(self):
        self.vw.release()
        del self.vw
        super()._cleanup()


@for_all_methods(log_exceptions(logger))
@register_callback
class ImageWriterCVR(ImageCallback):
    """Round robin videowriter - see ImageWriterVidGear for details.

    Will switch after a specified to a new file.
    Naming patter `f"{file_name}_{video_count:06d}.avi"`, for instance "testvideo_000012.avi"

    Special protocol parameters:
    ```yaml
    callbacks:
        save_vidgear:
            ffmpeg_params:  # dict with parameters to pass to ffmpeg
                -crf: 16
            max_frames_per_video: 100_000  # number of frames after which to switch to new video file
    ```

    """

    SUFFIX: str = ".avi"
    FRIENDLY_NAME = "save_vidgear_round"
    TIMESTAMPS_ONLY = False

    def __init__(
        self,
        data_source,
        *,
        poll_timeout=0.01,
        max_frames_per_video=100_000,
        ffmpeg_params: Optional[Dict[str, Any]] = None,
        **kwargs,
    ):
        super().__init__(data_source=data_source, poll_timeout=poll_timeout, **kwargs)

        from vidgear.gears import WriteGear

        self.WriteGear = WriteGear

        self.video_count = 0
        self.frame_count = 0
        self.max_frames_per_video = max_frames_per_video

        self.output_params = {"-input_framerate": self.frame_rate, "-r": self.frame_rate}
        if ffmpeg_params is not None:
            self.output_params.update(ffmpeg_params)
        try:
            self.vw = self.WriteGear(output_filename=self.file_name + f"_{self.video_count:06d}" + self.SUFFIX, **self.output_params)
        except:
            self.vw = self.WriteGear(output=self.file_name + f"_{self.video_count:06d}" + self.SUFFIX, **self.output_params)

    def _loop(self, data):
        if hasattr(self.data_source, "WHOAMI") and self.data_source.WHOAMI == "array":
            image = data
        else:
            image, timestamp = data

        self.vw.write(image)
        self.frame_count += 1
        if self.frame_count > self.max_frames_per_video:
            self.vw.close()
            del self.vw
            self.frame_count = 0
            self.video_count += 1
            try:
                self.vw = self.WriteGear(output_filename=self.file_name + f"_{self.video_count:06d}" + self.SUFFIX, **self.output_params)
            except:
                self.vw = self.WriteGear(output=self.file_name + f"_{self.video_count:06d}" + self.SUFFIX, **self.output_params)

    def _cleanup(self):
        try:
            self.vw.close()
            del self.vw
        except:
            pass
        super()._cleanup()


@for_all_methods(log_exceptions(logger))
@register_callback
class ImageWriterVidGear(ImageCallback):
    """Write video files using vidgear [](https://abhitronix.github.io/vidgear/latest/).
    Directly calls ffmpeg for video encoding, works with 100+ fps.
    Gives more control over compression quality, via args to ffmpeg.

    Requirements:
        - ffmpeg: `mamba install ffmpeg -c conda-forge
        - vidgear: `python -m pip install vidgear[core]`

    Special protocol parameters:
        - ffmpeg_params: dict with parameters to pass to ffmpeg

    ```yaml
    callbacks:
        save_vidgear:
            ffmpeg_params:  # dict with parameters to pass to ffmpeg
                -crf: 16
    ```

    """

    SUFFIX: str = ".avi"
    FRIENDLY_NAME = "save_vidgear"
    TIMESTAMPS_ONLY = False

    def __init__(self, data_source, *, poll_timeout=0.01, ffmpeg_params: Optional[Dict[str, Any]] = None, **kwargs):
        super().__init__(data_source=data_source, poll_timeout=poll_timeout, **kwargs)

        from vidgear.gears import WriteGear

        self.output_params = {"-input_framerate": self.frame_rate, "-r": self.frame_rate}
        if ffmpeg_params is not None:
            self.output_params.update(ffmpeg_params)
        try:
            self.vw = WriteGear(output_filename=self.file_name + self.SUFFIX, **self.output_params)
        except:
            self.vw = WriteGear(output=self.file_name + self.SUFFIX, **self.output_params)

    def _loop(self, data):
        if hasattr(self.data_source, "WHOAMI") and self.data_source.WHOAMI == "array":
            image = data
        else:
            image, timestamp = data

        self.vw.write(image)

    def _cleanup(self):
        try:
            self.vw.close()
            del self.vw
        except:
            pass
        super()._cleanup()


@for_all_methods(log_exceptions(logger))
@register_callback
class ImageWriterVPF(ImageCallback):
    """CUDA-accelerated video encoding using Nvidia's VideoProcessingFramework.
    Very fast (1000fps) and high quality but produce large videos.

    Requirements:
        - VideoProcessingFramework: https://github.com/NVIDIA/VideoProcessingFramework
    """

    SUFFIX: str = ".avi"
    FRIENDLY_NAME = "save_avi_fast"
    TIMESTAMPS_ONLY = False

    def __init__(self, data_source, *, poll_timeout=0.01, VPF_bin_path=None, **kwargs):
        super().__init__(data_source=data_source, poll_timeout=poll_timeout, **kwargs)

        try:
            import sys

            sys.path.append(VPF_bin_path)
            import PyNvCodec as nvc
        except Exception as e:
            logging.exception("Could not import PyNvCodec. Quitting.", exc_info=e)
            self._cleanup()

        import cv2

        self.cv2 = cv2
        gpuID = 0
        self.encFile = open(self.file_name + self.SUFFIX, "wb")
        # self.nvEnc = nvc.PyNvEncoder({'rc':'vbr_hq','profile': 'high', 'cq': '10', 'codec': 'h264', 'bf':'3',
        #                               'fps': str(self.frame_rate), 'temporalaq': '', 'lookahead':'20',
        #                               's': f'{self.frame_width}x{self.frame_height}'}, gpuID)
        self.nvEnc = nvc.PyNvEncoder(
            {
                "rc": "vbr_hq",
                "profile": "high",
                "cq": "10",
                "codec": "h264",
                "bf": "3",
                "fps": str(self.frame_rate),
                "temporalaq": "",
                "lookahead": "20",
                "s": f"{self.frame_height}x{self.frame_width}",
            },
            gpuID,
        )
        self.nvUpl = nvc.PyFrameUploader(self.nvEnc.Width(), self.nvEnc.Height(), nvc.PixelFormat.YUV420, gpuID)
        self.nvCvt = nvc.PySurfaceConverter(self.nvEnc.Width(), self.nvEnc.Height(), nvc.PixelFormat.YUV420, nvc.PixelFormat.NV12, gpuID)

    def _loop(self, data):
        image, timestamp = data
        rawFrameYUV420 = self.cv2.cvtColor(image, self.cv2.COLOR_RGB2YUV_I420)  # convert to YUV420 - nvenc can't handle RGB inputs
        rawSurfaceYUV420 = self.nvUpl.UploadSingleFrame(rawFrameYUV420)  # upload YUV420 frame to GPU
        if rawSurfaceYUV420.Empty():
            return  # break
        rawSurfaceNV12 = self.nvCvt.Execute(rawSurfaceYUV420)  # convert YUV420 to NV12
        if rawSurfaceNV12.Empty():
            return  # break
        encFrame = self.nvEnc.EncodeSingleSurface(rawSurfaceNV12)  # compres NV12 and download
        self._write_frame(encFrame)

    def _write_frame(self, encFrame):
        # save compressd byte stream to file
        if encFrame.size:
            encByteArray = bytearray(encFrame)  # save compressd byte stream to file
            self.encFile.write(encByteArray)

    def _cleanup(self):
        # Encoder is asyncronous, so we need to flush it
        encFrames = self.nvEnc.Flush()
        for encFrame in encFrames:
            self._write_frame(encFrame)
        self.encFile.close()
        super()._cleanup()


@for_all_methods(log_exceptions(logging.getLogger(__name__)))
@register_callback
class ImageWriterH5(BaseCallback):
    FRIENDLY_NAME = "saveimg_h5"
    SUFFIX = "_images.h5"

    def __init__(self, data_source, *, file_name, attrs=None, poll_timeout=0.01, **kwargs):
        super().__init__(data_source=data_source, poll_timeout=poll_timeout, **kwargs)
        self.file_name = file_name
        self.f = tables.open_file(self.file_name + self.SUFFIX, mode="w")
        self.vanilla: bool = True
        self.arrays = dict()
        self.attrs = attrs

    @classmethod
    def make_concurrent(cls, task_kwargs, comms="queue"):
        return ConcurrentTask(task=cls.make_run, task_kwargs=task_kwargs, comms=comms)

    def _init_data(self, data, timestamp):
        filters = tables.Filters(complevel=4, complib="zlib", fletcher32=True)

        self.arrays["images"] = self.f.create_earray(
            self.f.root,
            "images",
            tables.Atom.from_dtype(data.dtype),
            shape=[0, *data.shape[1:]],
            chunkshape=[10, *data.shape[1:]],
            filters=filters,
        )
        if self.attrs is not None:
            for key, val in self.attrs.items():
                self.arrays["images"].attrs[key] = val

        self.arrays["timestamp"] = self.f.create_earray(
            self.f.root,
            "timestamp",
            tables.Atom.from_dtype(np.array(timestamp).dtype),
            shape=[0, *timestamp.shape[1:]],
            chunkshape=[10, *timestamp.shape[1:]],
            filters=filters,
        )

    def _append_data(self, data, timestamp):
        self.arrays["images"].append(data)
        self.arrays["timestamp"].append(timestamp)

    def _loop(self, data):
        data_to_save, timestamp = data  # unpack
        data_to_save = data_to_save[np.newaxis, ...]
        timestamp = np.array([timestamp])[:, np.newaxis]
        if self.vanilla:
            self._init_data(data_to_save, timestamp)
            self.vanilla = False
        self._append_data(data_to_save, timestamp)

    def _cleanup(self):
        if self.f.isopen:
            self.f.flush()
            self.f.close()
        else:
            logging.debug(f"{self.file_name} already closed.")
        super()._cleanup()


@for_all_methods(log_exceptions(logging.getLogger(__name__)))
@register_callback
class ImageWriterZarr(BaseCallback):
    FRIENDLY_NAME = "saveimg_zarr"
    SUFFIX = "_images.zarr"

    def __init__(self, data_source, *, file_name, attrs=None, poll_timeout=0.01, **kwargs):
        super().__init__(data_source=data_source, poll_timeout=poll_timeout, **kwargs)

        if zarr_import_error is not None:
            logger.exception("Could not import zarr. Aborting!", exc_info=zarr_import_error)
            raise zarr_import_error

        self.file_name = file_name
        # Backward compatibility for Zarr 2; remove when Python 3.10 support ends.
        if hasattr(zarr, "DirectoryStore"):
            self.f = zarr.DirectoryStore(self.file_name + self.SUFFIX)
            self.arrays = zarr.group(self.f, overwrite=True)
            self._create_array = self.arrays.create_dataset
        else:
            self.f = zarr.storage.LocalStore(self.file_name + self.SUFFIX)
            self.arrays = zarr.group(self.f, overwrite=True, zarr_format=2)
            self._create_array = self.arrays.create_array
        self.vanilla: bool = True
        self.attrs = attrs

    @classmethod
    def make_concurrent(cls, task_kwargs, comms="queue"):
        return ConcurrentTask(task=cls.make_run, task_kwargs=task_kwargs, comms=comms)

    def _init_data(self, data, timestamp):
        compressor = Blosc(cname="zstd", clevel=3, shuffle=Blosc.BITSHUFFLE)

        self._create_array("images", shape=(0, *data.shape[1:]), chunks=(30, *data.shape[1:]), dtype=data.dtype, compressor=compressor)

        if self.attrs is not None:
            for key, val in self.attrs.items():
                self.arrays["images"].attrs[key] = val

        self._create_array("timestamp", shape=(0, *timestamp.shape[1:]), chunks=(100, *timestamp.shape[1:]), dtype=timestamp.dtype, compressor=None)

    def _append_data(self, data, timestamp):
        self.arrays["images"].append(data, axis=0)
        self.arrays["timestamp"].append(timestamp, axis=0)

    def _loop(self, data):
        data_to_save, timestamp = data  # unpack
        data_to_save = data_to_save[np.newaxis, ...]
        timestamp = np.array([timestamp])[:, np.newaxis]
        if self.vanilla:
            self._init_data(data_to_save, timestamp)
            self.vanilla = False
        self._append_data(data_to_save, timestamp)

    def _cleanup(self):
        logger.warning("cleaning")
        try:
            self.f.close()
        except:
            logger.debug(f"{self.file_name} already closed.")
        super()._cleanup()


@for_all_methods(log_exceptions(logger))
@register_callback
class TimestampWriterHDF(ImageCallback):
    """[summary]

    required params to set in prot:
        increment: int = 1000, data_dim=2,

    Args:
        BaseCallback ([type]): [description]
    """

    SUFFIX: str = "_timestamps.h5"
    FRIENDLY_NAME: str = "save_timestamps"
    TIMESTAMPS_ONLY = True

    def __init__(self, data_source, *, poll_timeout=0.01, increment: int = 1000, data_dim=2, **kwargs):
        super().__init__(data_source=data_source, poll_timeout=poll_timeout, **kwargs)

        import h5py

        self.increment = increment
        self.f = h5py.File(self.file_name + self.SUFFIX, "w")
        self.ts = self.f.create_dataset(name="timeStamps", shape=[self.increment, data_dim], maxshape=[None, data_dim], dtype=np.float64, compression="gzip")
        self.frame_count = 0

    def _loop(self, data):
        image, timestamp = data

        if self.frame_count % self.increment == self.increment - 1:
            self.f.flush()
            self.ts.resize(self.ts.shape[0] + self.increment, axis=0)

        self.ts[self.frame_count] = timestamp
        self.frame_count += 1

    def _cleanup(self):
        self.ts.resize(self.frame_count, axis=0)  # self.ts[:self.frame_count]
        self.f.flush()
        self.f.close()
        super()._cleanup()


@for_all_methods(log_exceptions(logger))
@register_callback
class ImageDisplayCenterBackCV2(ImageCallback):
    FRIENDLY_NAME = "disp_back"
    TIMESTAMPS_ONLY = False

    def __init__(self, data_source, poll_timeout=0.01, center_x=0, center_y=0, **kwargs):
        super().__init__(data_source=data_source, poll_timeout=poll_timeout, **kwargs)

        import cv2

        self.cv2 = cv2

        logger.info("setting up disp")
        self.cv2.namedWindow("display")
        self.cv2.resizeWindow("display", self.frame_width, self.frame_height)

        if center_x != 0:
            self.center_x = center_x
        else:
            self.center_x = self.frame_height // 2
        if center_y != 0:
            self.center_y = center_y
        else:
            self.center_y = self.frame_width // 2
        self.color = [0, 0, 250]
        self.thickness = 1

    @classmethod
    def make_concurrent(cls, comms="pipe", **kwargs):
        return ConcurrentTask(task=cls.make_run, comms=comms, **kwargs)

    def _loop(self, data):
        if self.data_source.WHOAMI == "array":
            image = data
        else:
            image, timestamp = data

        image = self.cv2.rectangle(
            image,
            (self.frame_height - 95, self.frame_width),
            (95, self.frame_width - 45),
            color=self.color,
            thickness=self.thickness,
        )  # ball region
        image = self.cv2.line(image, (60, self.center_y), (self.frame_height - 60, self.center_y), self.color, self.thickness)  # y-axis cross
        image = self.cv2.line(image, (self.center_x, 60), (self.center_x, self.frame_width - 60), self.color, self.thickness)  # x-axis cross
        # image = cv2.rectangle(image, (self.center_x-40,self.center_y-35), (self.center_x+20,self.center_y+35), color=self.color, thickness=self.thickness) # fly
        self.cv2.imshow("display", image)
        self.cv2.waitKey(1)

    def _cleanup(self):
        logger.info("closing display")
        self.cv2.destroyWindow("display")
        super()._cleanup()


@for_all_methods(log_exceptions(logger))
@register_callback
class ImageDisplayCenterTopCV2(ImageCallback):
    FRIENDLY_NAME = "disp_top"
    TIMESTAMPS_ONLY = False

    def __init__(self, data_source, poll_timeout=0.01, circ_center_x=0, circ_center_y=0, circ_r=0, **kwargs):
        super().__init__(data_source=data_source, poll_timeout=poll_timeout, **kwargs)

        import cv2

        self.cv2 = cv2

        logger.info("setting up disp")
        self.cv2.namedWindow("display")
        self.cv2.resizeWindow("display", self.frame_width, self.frame_height)

        # properties of drawn circle
        if circ_center_x != 0:
            self.circ_center_x = circ_center_x
        else:
            self.circ_center_x = self.frame_height // 2
        if circ_center_y != 0:
            self.circ_center_y = circ_center_y
        else:
            self.circ_center_y = self.frame_width // 2
        if circ_r != 0:
            self.circ_r = circ_r
        else:
            self.circ_r = 10
        self.circ_color = [0, 0, 250]
        self.needle_color = [250, 0, 0]
        self.circ_thickness = 2

        self.flyhead_topleft, self.flyhead_bottomright = (
            (self.circ_center_x - 45, self.circ_center_y - 50),
            (
                self.circ_center_x + 5,
                self.circ_center_y + 50,
            ),
        )
        self.flybody_topleft, self.flybody_bottomright = (
            (self.circ_center_x, self.circ_center_y - 45),
            (
                self.circ_center_x + 200,
                self.circ_center_y + 45,
            ),
        )
        self.needle_topleft, self.needle_bottomright = (
            (self.circ_center_x + 195, self.circ_center_y - 40),
            (
                self.frame_width,
                self.circ_center_y + 40,
            ),
        )

    @classmethod
    def make_concurrent(cls, comms="pipe", **kwargs):
        return ConcurrentTask(task=cls.make_run, comms=comms, **kwargs)

    def _loop(self, data):
        if self.data_source.WHOAMI == "array":
            image = data
        else:
            image, timestamp = data

        image = self.cv2.circle(image, (self.circ_center_x, self.circ_center_y), self.circ_r, self.circ_color, self.circ_thickness)
        image = self.cv2.line(image, (self.circ_center_x, 0), (self.circ_center_x, self.frame_width), self.circ_color, self.circ_thickness)
        image = self.cv2.line(image, (0, self.circ_center_y), (self.frame_height, self.circ_center_y), self.circ_color, self.circ_thickness)
        image = self.cv2.rectangle(image, self.flyhead_topleft, self.flyhead_bottomright, color=self.circ_color, thickness=self.circ_thickness)
        image = self.cv2.rectangle(image, self.flybody_topleft, self.flybody_bottomright, color=self.circ_color, thickness=self.circ_thickness)
        image = self.cv2.rectangle(image, self.needle_topleft, self.needle_bottomright, color=self.needle_color, thickness=self.circ_thickness)
        self.cv2.imshow("display", image)
        self.cv2.waitKey(1)

    def _cleanup(self):
        logger.info("closing display")
        self.cv2.destroyWindow("display")
        super()._cleanup()


if __name__ == "__main__":
    import time
    import ctypes

    ct = ImageDisplayPQG.make_concurrent(
        task_kwargs={"frame_width": 1000, "frame_height": 1000, "rate": 0.1},
        comms="array",
        comms_kwargs={"shape": (1000, 1000, 3), "ctype": ctypes.c_uint8},
    )
    ct.start()
    for _ in range(100000000):
        if ct._sender.WHOAMI == "array":
            ct.send((np.random.randint(0, 255, (1000, 1000, 3)).astype(np.uint8), 1))
        else:
            ct.send(((np.zeros((1000, 1000)) + np.random.randint(0, 255)).astype(np.uint8), 1))
        time.sleep(0.001)
    ct.finish()
    ct.close()

# Callbacks

Callbacks process data produced by services. Camera callbacks receive frames and
timestamps. DAQ callbacks receive analog input chunks and metadata. Use
callbacks to save data, display live previews, or stream derived information.

## Protocol Syntax

Callbacks are configured under a service block:

```yaml
GCM:
  callbacks:
    save_avi:
    save_timestamps:
    disp_fast:
      framerate: 10

DAQ:
  callbacks:
    save_h5:
    plot_fast:
      channels_to_plot: [0, 1]
```

Use an empty value when a callback has no parameters. Use a nested mapping when
the callback accepts options.

## Camera Callbacks

| Name | Purpose |
|------|---------|
| `disp` | Display frames with OpenCV. |
| `disp_fast` | Display frames with pyqtgraph. |
| `save_avi` | Save frames with OpenCV `VideoWriter`. |
| `save_av`, `save_pyav` | Save video with PyAV (H.264 MP4 by default). |
| `save_ffmpegcv` | Save frames with an ffmpegcv backend. |
| `save_vidgear` | Save frames through VidGear. |
| `save_avi_fast` | Save video with NVIDIA Video Processing Framework. |
| `saveimg_h5` | Save image frames to HDF5. |
| `saveimg_zarr` | Save image frames to Zarr. |
| `save_timestamps` | Save system and camera timestamps. |

Some video writers require optional packages or GPU-specific binaries. Confirm
support on the rig with `etho version --debug` and a short test run.

### Saving video with PyAV

Use `save_av:` with an empty value for an H.264 MP4 at the camera frame rate.
The default settings match `daio.video.VideoWriter`. To change quality or
encoding speed, put encoder options directly under the callback name.

```yaml
GCM:
  callbacks:
    save_av:
      codec: libx264
      pix_fmt: yuv420p
      crf: 23
      preset: superfast
    save_timestamps:
```

Frames must be 8-bit grayscale or color. Color defaults to etho's BGR order.
Set `input_format: rgb24` for RGB sources. The first frame determines the
height and width. Both must be even for libx264 with `yuv420p`. Use
`pix_fmt: yuv444p` to keep odd dimensions.

Each frame advances the video by one frame interval. Set `fps` to override
the playback rate and use `save_timestamps` for the actual capture times.
For lossless grayscale recordings, use `codec: ffv1`, `pix_fmt: gray`, and
`suffix: .mkv` together.

## DAQ And DLP Callbacks

| Name | Purpose |
|------|---------|
| `save_h5` | Save analog input chunks and metadata to HDF5. |
| `save_zarr` | Save analog input chunks and metadata to Zarr. |
| `plot_fast` | Display traces with pyqtgraph. |
| `plot` | Display traces with matplotlib. |
| `savedlp_h5` | Save DLP frame or stimulus metadata. |

`plot_fast` and `plot` can limit displayed channels:

```yaml
callbacks:
  plot_fast:
    channels_to_plot: [0, 1, 2]
```

## Writing A Callback

See [Extensions](extensions.md).

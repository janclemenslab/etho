import logging
from queue import Queue
from types import SimpleNamespace

import h5py
import numpy as np
import pytest
import zarr

from etho import client
from etho.services.callbacks import callbacks
from etho.services.DLPZeroService import DLP


def test_short_camera_recording(tmp_path):
    prefix = str(tmp_path / "camera")
    tasks = [callbacks[name].make_concurrent(task_kwargs={"file_name": prefix}) for name in ("saveimg_h5", "saveimg_zarr", "save_timestamps")]
    images = np.arange(6 * 32 * 48).reshape(6, 32, 48).astype(np.uint8)
    timestamps = np.column_stack((np.arange(6) + 10.0, np.arange(6) / 30))
    for task in tasks:
        task.start()
    try:
        for image, timestamp in zip(images, timestamps):
            for task in tasks:
                task.send((image, tuple(timestamp)))
    finally:
        for task in tasks:
            task.close(sleep_time=0.05)

    with h5py.File(prefix + "_images.h5") as h5, h5py.File(prefix + "_timestamps.h5") as stamps:
        group = zarr.open_group(prefix + "_images.zarr", mode="r")
        np.testing.assert_array_equal(stamps["timeStamps"][:], timestamps)
        for store in (h5, group):
            np.testing.assert_array_equal(store["images"][:], images)
            np.testing.assert_array_equal(store["timestamp"][:, 0, :], timestamps)


def test_short_daq_and_dlp_recording(tmp_path):
    prefix = str(tmp_path / "signals")
    tasks = [callbacks[name].make_concurrent(task_kwargs={"file_name": prefix}) for name in ("save_h5", "save_zarr", "savedlp_h5")]
    samples = np.arange(4096, dtype=float).reshape(-1, 2)
    for task in tasks:
        task.start()
    try:
        for i, chunk in enumerate(np.split(samples, 4)):
            tasks[0].send((chunk, float(i)))
            tasks[1].send((chunk, float(i)))
            tasks[2].send(({"stimulus": {"frame": i}}, float(i)))
    finally:
        for task in tasks:
            task.close(sleep_time=0.05)

    with h5py.File(prefix + "_daq.h5") as h5, h5py.File(prefix + "_dlp.h5") as dlp:
        group = zarr.open_group(prefix + "_daq.zarr", mode="r")
        for store in (h5, group):
            np.testing.assert_array_equal(store["samples"][:], samples)
            np.testing.assert_array_equal(store["systemtime"][:, 0], np.arange(4))
        np.testing.assert_array_equal(dlp["stimulus/frame"][:], np.arange(4))


def test_callback_error_closes_file(tmp_path):
    data = Queue()
    data.put((np.zeros((16, 24), dtype=np.uint8), 0))
    data.put((np.zeros((24, 16), dtype=np.uint8), 1))
    writer = callbacks["save_av"](data, file_name=tmp_path / "broken", frame_rate=30)
    with pytest.raises(ValueError, match="differs"):
        writer.start()
    assert writer.CLEAN
    assert writer.container is None


def test_dlp_finishes_worker_before_stopping_service():
    order = []
    worker = SimpleNamespace(is_alive=lambda: not order, join=lambda timeout: order.append("joined"))
    service = SimpleNamespace(
        log=logging.getLogger(__name__),
        _worker_thread=worker,
        _thread_start_run=SimpleNamespace(set=lambda: None),
        service_stop=lambda: order.append("stopped"),
    )
    DLP.finish(service, stop_service=True)
    assert order == ["joined", "stopped"]


def test_wait_for_recorders_only(monkeypatch):
    children = [SimpleNamespace(pid=i) for i in range(5)]
    monkeypatch.setattr(client.psutil, "Process", lambda: SimpleNamespace(children=lambda recursive: children))
    waited = []
    monkeypatch.setattr(client.psutil, "wait_procs", lambda procs, timeout: (waited.extend(procs), []))
    services = {name: SimpleNamespace(pid=[i]) for i, name in enumerate(("GCM2", "DAQ", "DLP", "GOV"))}
    client._wait_for_recorders(services)
    assert waited == children[:3]


def test_daq_stops_input_before_draining_writers():
    from etho.services.DAQZeroService import DAQ

    order = []
    service = SimpleNamespace(
        log=logging.getLogger(__name__),
        taskAI=SimpleNamespace(StopTask=lambda: order.append("stop"), ClearTask=lambda: order.append("clear")),
        callbacks=[SimpleNamespace(finish=lambda: order.append("drain"), close=lambda: order.append("close"))],
        analog_chans_out=[],
        digital_chans_out=[],
    )
    DAQ.finish(service)
    assert order == ["stop", "drain", "close", "clear"]


def test_keyboard_interrupt_finishes_services_before_cleanup(monkeypatch):
    order = []

    def interrupted():
        raise KeyboardInterrupt

    service = SimpleNamespace(progress=interrupted, finish=lambda: order.append("finish"))
    monkeypatch.setattr(client, "kill_child_processes", lambda: order.append("cleanup"))
    with pytest.raises(KeyboardInterrupt):
        client.cli_progress({"GCM": service}, "test", show_progress=False)
    assert order == ["finish", "cleanup"]

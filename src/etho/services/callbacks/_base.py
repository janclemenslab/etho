import queue
import time
from ..utils.concurrent_task import ConcurrentTask
from . import register_callback
from typing import Optional


class BaseCallback:
    def __init__(self, data_source, poll_timeout: Optional[float] = None, rate: float = 0, **kwargs):
        """_summary_

        Args:
            data_source (_type_): Queue, pipe or ...
            poll_timeout (Optional[float], optional): Timeout for polling data source. Defaults to None.
            rate (float, optional): Rate (interval between calls in seconds) at which callback is called. Defaults to 0 (no rate limiting).
        """
        self.data_source = data_source
        self.poll_timeout = poll_timeout
        self.RUN: bool = True
        self.CLEAN: bool = False
        self.rate = rate

    @classmethod
    def make_run(cls, *class_args, **class_kwargs):
        obj = cls(*class_args, **class_kwargs)
        obj.RUN = True
        obj._run()
        return obj

    @classmethod
    def make_concurrent(cls, comms="queue", **kwargs):
        # will run `cls.make_run(data_source="eval(comms)", **kwargs)
        return ConcurrentTask(task=cls.make_run, comms=comms, **kwargs)

    def start(self):
        self.RUN = True
        self._run()

    def stop(self):
        self.RUN = False

    def _run(self):
        try:
            self._run_loop()
        finally:
            self._cleanup()

    def _run_loop(self):
        t1 = 0
        while self.RUN:
            t0 = time.time()
            try:
                data = self.data_source.get(timeout=self.poll_timeout)
            except AttributeError:
                if self.data_source.poll(timeout=self.poll_timeout):
                    data = self.data_source.recv()
                else:
                    continue
            except queue.Empty:
                continue

            if data is not None:
                if (t0 - t1) >= self.rate:
                    self._loop(data)
                    t1 = t0
            else:
                self.stop()

    def _loop(self, data):
        """Override this and do sth with `data`

        Args:
            data (_type_): _description_
        """
        pass

    def _cleanup(self):
        """Clean up before killing callback.

        Override this and:
        - flush all data_sources (e.g. process all items from the queue)
        - close all files or hardware
        - call `super()._cleanup()` at the end
        """
        self.CLEAN = True

    def __del__(self):
        self.stop()
        if not self.CLEAN:
            self._cleanup()


@register_callback
class BroadcastCallback:
    """Broadcast data w/o acting on it."""
    pass

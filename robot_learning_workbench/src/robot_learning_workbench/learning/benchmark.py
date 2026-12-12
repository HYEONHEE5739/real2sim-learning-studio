"""Sidecar-only latency measurements for policy evaluation."""
from contextlib import contextmanager
from threading import Lock
import time

import numpy as np


class InferenceBenchmark:
    """Collect complete or partial control cycles from all evaluation environments."""

    _stages = ('preprocessing', 'model_forward', 'queued_action',
               'action_selection_unknown', 'postprocessing', 'command_delivery')

    def __init__(self, *, window=None):
        from collections import deque
        self.policy_devices = None
        self._samples = deque(maxlen=window)
        self._cuda_devices = set()
        self._command_gaps_ms = deque(maxlen=window)
        self._last_command_ns = None
        self._lock = Lock()

    def frame(self, started_ns=None):
        return _Frame(self, time.perf_counter_ns() if started_ns is None else started_ns)

    def command_dispatched(self):
        now = time.perf_counter_ns()
        with self._lock:
            if self._last_command_ns is not None:
                self._command_gaps_ms.append((now - self._last_command_ns) / 1e6)
            self._last_command_ns = now

    def watch_cuda(self, device):
        if device is None or not str(device).startswith('cuda'):
            return None
        import torch

        if not torch.cuda.is_initialized():
            return None
        device = torch.device(device)
        index = device.index if device.index is not None else torch.cuda.current_device()
        with self._lock:
            self._cuda_devices.add(index)
        return index

    def summary(self):
        with self._lock:
            samples = list(self._samples)
            devices = sorted(self._cuda_devices)
            gaps = list(self._command_gaps_ms)
        cycle_ms = [sample['control_cycle'] for sample in samples if 'control_cycle' in sample]
        deadline_ms = 1000 / 30
        peak = {}
        if devices:
            import torch

            peak = {str(index): torch.cuda.max_memory_allocated(index) / 1e6 for index in devices}
        stages = self._stages
        if any('policy_input_to_action' in sample for sample in samples):
            stages = (*stages, 'policy_input_to_action')
        return dict(schema_version=1, policy_devices=self.policy_devices, sample_window=self._samples.maxlen, control_hz=30, control_deadline_ms=deadline_ms,
                    control_cycles=len(cycle_ms), control_deadline_misses=sum(v > deadline_ms for v in cycle_ms),
                    command_period_ms=_summary(gaps), command_period_misses=sum(v > deadline_ms for v in gaps),
                    cycle_scope='active camera/observation through command or inference return',
                    latency_ms={name: _summary([sample[name] for sample in samples if name in sample])
                                for name in (*stages, 'control_cycle')},
                    peak_vram_mb=max(peak.values(), default=None), peak_vram_mb_by_cuda_device=peak,
                    vram_scope='process PyTorch allocations; excludes external graphics and PhysX allocations')


def _summary(values):
    if not values:
        return dict(samples=0, p50=None, p95=None, max=None)
    p50, p95 = np.percentile(values, (50, 95))
    return dict(samples=len(values), p50=float(p50), p95=float(p95), max=max(values))


class _Frame:
    def __init__(self, benchmark, started_ns):
        self.benchmark = benchmark
        self.started_ns = started_ns
        self.times = {}
        self.finished = False

    @contextmanager
    def measure(self, stage, *, synchronize=None):
        before = time.perf_counter_ns()
        try:
            yield
            if synchronize is not None:
                synchronize()
        finally:
            self.record_ms(stage, (time.perf_counter_ns() - before) / 1e6)

    def record_ms(self, stage, elapsed_ms):
        with self.benchmark._lock:
            self.times[stage] = self.times.get(stage, 0.) + elapsed_ms

    def finish(self, *, active_cycle=True):
        with self.benchmark._lock:
            if self.finished:
                return
            self.finished = True
            if self.times:
                if active_cycle:
                    self.times['control_cycle'] = (time.perf_counter_ns() - self.started_ns) / 1e6
                self.benchmark._samples.append(dict(self.times))

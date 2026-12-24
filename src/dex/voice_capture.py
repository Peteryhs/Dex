"""Microphone capture with bounded latency and 16 kHz output."""

from __future__ import annotations

import logging
import queue
import time
from collections.abc import Callable, Iterator
from contextlib import closing
from typing import Any, Protocol

from dex.offline_voice import RATE

log = logging.getLogger("dex.handsfree")
FRAME_MS = 30
FRAME_BYTES = RATE * FRAME_MS // 1000 * 2
BLOCK = 4
MAX_AUDIO_AGE = 3.0


class MicrophoneLost(RuntimeError):
    """The input would not open, disconnected or stopped producing callbacks."""


class StopSignal(Protocol):
    def is_set(self) -> bool: ...


def _input_candidates(sd: Any) -> list[int | None]:
    out: list[int | None] = [None]
    try:
        devices = list(sd.query_devices())
        host_apis = list(sd.query_hostapis())
    except Exception:
        return out
    inputs: list[int] = [
        i
        for i, d in enumerate(devices)
        if d.get("max_input_channels", 0) > 0
        and "wdm-ks" not in str(host_apis[d.get("hostapi", 0)]["name"]).lower()
    ]
    hostapi = None
    try:
        default = sd.default.device[0]
        if default is not None and int(default) >= 0:
            hostapi = devices[int(default)].get("hostapi")
    except (AttributeError, IndexError, TypeError, ValueError):
        pass

    def rank(i: int) -> tuple[int, int, int]:
        device = devices[i]
        name = str(device.get("name", "")).lower()
        return (
            device.get("hostapi") != hostapi,
            not any(word in name for word in ("microphone", "internal", "array")),
            i,
        )

    inputs.sort(key=rank)
    out.extend(inputs)
    return out


def _device_label(sd: Any, device: int | None) -> str:
    try:
        index = sd.default.device[0] if device is None else device
        info = sd.query_devices(index)
        api = sd.query_hostapis(info["hostapi"])["name"]
        return f"{info['name']} [{api}]"
    except Exception:
        return "the default input" if device is None else f"device {device}"


def _open_input(sd: Any, callback: Callable[..., None]) -> Any:
    errors: list[str] = []
    for device in _input_candidates(sd):
        rates = [RATE]
        # Probe alternate formats before moving to another microphone.
        if hasattr(sd, "check_input_settings"):
            for rate in (48000, 44100):
                try:
                    sd.check_input_settings(
                        device=device, channels=1, dtype="int16", samplerate=rate
                    )
                except Exception:
                    continue
                rates.append(rate)
        for rate in rates:
            for attempt in range(3 if device is None and rate == RATE else 1):
                try:
                    stream = sd.RawInputStream(
                        samplerate=rate,
                        channels=1,
                        dtype="int16",
                        blocksize=rate * FRAME_MS * BLOCK // 1000,
                        callback=callback,
                        device=device,
                    )
                except Exception as exc:
                    if attempt == 0:
                        errors.append(f"{_device_label(sd, device)} ({rate} Hz): {exc}")
                    if device is None and rate == RATE and attempt < 2:
                        time.sleep(0.4)
                else:
                    log.info("microphone: %s at %s Hz", _device_label(sd, device), rate)
                    return stream
    raise MicrophoneLost(
        "Unable to open microphone: " + ("; ".join(errors) if errors else "no input device")
    )


class _Resampler:
    def __init__(self, rate: int) -> None:
        import numpy as np

        self.np = np
        self.rate = rate
        self.data = np.empty(0, dtype=np.float32)
        if rate != RATE:
            # Remove frequencies above speech bandwidth before decimation. Filter
            # across callbacks so block boundaries don't introduce clicks.
            taps = np.arange(-31, 32)
            kernel = np.sinc(14000 / rate * taps) * np.hamming(len(taps))
            self.kernel = (kernel / kernel.sum()).astype(np.float32)
            self.history = np.zeros(len(taps) - 1, dtype=np.float32)
        self.offset = 0
        self.next_sample = 0
        self.output = bytearray()

    def feed(self, chunk: bytes) -> bytes:
        if self.rate == RATE:
            self.output.extend(chunk)
            size = len(self.output) // FRAME_BYTES * FRAME_BYTES
            result = bytes(self.output[:size])
            del self.output[:size]
            return result
        np = self.np
        if not chunk:
            return b""
        samples = np.concatenate((self.history, np.frombuffer(chunk, dtype="<i2")))
        self.history = samples[1 - len(self.kernel) :].copy()
        filtered = np.convolve(samples, self.kernel, mode="valid")
        self.data = np.concatenate((self.data, filtered))
        end = self.offset + len(self.data)
        # Keep one sample for interpolation across callback boundaries.
        count = max(0, ((end - 1) * RATE - 1 - self.next_sample) // self.rate + 1)
        if count:
            positions = self.next_sample + np.arange(count, dtype=np.int64) * self.rate
            indices = positions // RATE - self.offset
            fraction = (positions % RATE) / RATE
            values = (
                self.data[indices].astype(np.float64) * (1 - fraction)
                + self.data[indices + 1] * fraction
            )
            self.output.extend(np.rint(values).clip(-32768, 32767).astype("<i2").tobytes())
            self.next_sample += count * self.rate
        keep = max(0, min(len(self.data) - 1, self.next_sample // RATE - self.offset))
        self.data = self.data[keep:]
        self.offset += keep
        size = len(self.output) // FRAME_BYTES * FRAME_BYTES
        result = bytes(self.output[:size])
        del self.output[:size]
        return result


def microphone(stop: StopSignal) -> Iterator[tuple[bytes, bool]]:
    import sounddevice as sd

    blocks: queue.Queue[tuple[int, float, bytes]] = queue.Queue(maxsize=24)
    serial = 0

    def capture(data: Any, count: int, timing: Any, status: Any) -> None:
        nonlocal serial
        serial += 2 if status else 1
        item = (serial, time.monotonic(), bytes(data))
        try:
            blocks.put_nowait(item)
        except queue.Full:
            try:
                blocks.get_nowait()
            except queue.Empty:
                pass
            try:
                blocks.put_nowait(item)
            except queue.Full:
                pass

    expected = 1
    stream = _open_input(sd, capture)
    try:
        stream.start()
    except Exception as exc:
        stream.close()
        raise MicrophoneLost(f"Unable to start microphone: {exc}") from exc
    with closing(stream):
        converter = _Resampler(round(getattr(stream, "samplerate", RATE)))
        last_callback = time.monotonic()
        discontinuity = False
        while not stop.is_set():
            try:
                index, timestamp, chunk = blocks.get(timeout=1)
            except queue.Empty:
                if not stream.active:
                    raise MicrophoneLost("Microphone disconnected") from None
                if time.monotonic() - last_callback >= 3:
                    raise MicrophoneLost("Microphone stopped delivering audio") from None
                continue
            last_callback = timestamp
            gap = index != expected or time.monotonic() - timestamp > MAX_AUDIO_AGE
            expected = index + 1
            if gap:
                converter = _Resampler(converter.rate)
                discontinuity = True
            if time.monotonic() - timestamp > MAX_AUDIO_AGE:
                continue
            result = converter.feed(chunk)
            if result:
                yield result, discontinuity
                discontinuity = False

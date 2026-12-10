"""Phone audio is mulaw at 8 kHz. The Live API takes 16-bit PCM at 16 kHz and answers at 24 kHz.

Each direction keeps the resampler's state, so chunk edges do not click.
"""

from __future__ import annotations

import warnings

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)  # Python 3.13 has it in the audioop-lts package
    import audioop

PHONE_RATE = 8000
MODEL_IN_RATE = 16000
MODEL_OUT_RATE = 24000
INPUT_MIME = f"audio/pcm;rate={MODEL_IN_RATE}"


class FromPhone:
    def __init__(self) -> None:
        self._state = None

    def __call__(self, mulaw: bytes) -> bytes:
        pcm, self._state = audioop.ratecv(audioop.ulaw2lin(mulaw, 2), 2, 1, PHONE_RATE, MODEL_IN_RATE, self._state)
        return pcm


class ToPhone:
    def __init__(self) -> None:
        self._state = None
        self._half = b""  # half a sample left over from the last chunk

    def __call__(self, pcm: bytes, rate: int = MODEL_OUT_RATE) -> bytes:
        data = self._half + pcm
        whole = len(data) - len(data) % 2
        self._half = data[whole:]
        low, self._state = audioop.ratecv(data[:whole], 2, 1, rate, PHONE_RATE, self._state)
        return audioop.lin2ulaw(low, 2)

    def reset(self) -> None:
        self._state, self._half = None, b""

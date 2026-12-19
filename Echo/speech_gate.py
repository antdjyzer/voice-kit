"""Timestamp-correlated, fail-closed PCM output gate for GPT Live sideband.

Primary-WebSocket audio has no timestamps and is deliberately unsupported.
This checks candidate speech segments, not semantic completeness of an answer.
The caller supplies the job-status predicate and owns corrective instructions.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import math
import time


@dataclass
class _Audio:
    data: bytes
    start: float
    end: float
    voiced: bool


@dataclass
class _Phrase:
    start: float
    frames: deque = field(default_factory=deque)
    last_voice: float = 0
    received: float = 0
    closed: bool = False
    text: str = ''
    used_text: set = field(default_factory=set)
    blocked: bool = False
    wait_since: float | None = None


class SpeechGate:
    def __init__(self, sample_rate=24000, chunk_ms=2000,
                 transcript_timeout=3.0, silence_ms=600,
                 max_buffer_seconds=12, clock=time.monotonic):
        self.sample_rate = sample_rate
        self.chunk_ms = chunk_ms
        self.transcript_timeout = transcript_timeout
        self.silence_ms = silence_ms
        self.max_bytes = int(sample_rate * 2 * max_buffer_seconds)
        self.clock = clock
        self._phrases = deque()
        self._current = None
        self._texts = []
        self._failures = deque(maxlen=8)
        self._floor = -1
        self._seen_end = -1
        self._last_audio_end = -1
        self._bytes = 0

    @property
    def pending(self):
        return bool(self._failures or any(p.frames for p in self._phrases))

    @property
    def buffered_bytes(self):
        return self._bytes

    def clear(self, drop_before_ms=None):
        """Clear interrupted speech and ignore its late transcript/replay.

        An explicit primary-input start timestamp can move the floor forward.
        Already seen future output is also discarded, never replayed.
        """
        floor = drop_before_ms if self._valid_time(drop_before_ms) else -1
        self._floor = max(self._floor, self._seen_end, floor)
        self._phrases.clear()
        self._current = None
        self._texts.clear()
        self._failures.clear()
        self._bytes = 0

    @staticmethod
    def _valid_time(value):
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0

    def _valid_range(self, start, end):
        return self._valid_time(start) and self._valid_time(end) and end > start

    def _discard_phrase(self, phrase, reason):
        self._bytes -= sum(len(f.data) for f in phrase.frames)
        phrase.frames.clear()
        phrase.blocked = True
        self._failures.append((b'', phrase.text.strip(), reason))

    def add_audio(self, data, start_ms, end_ms, voiced):
        if not data:
            return
        if not self._valid_range(start_ms, end_ms):
            # No fabricated timestamp based on packet arrival or byte count.
            # Report one bounded failure instead of accumulating raw PCM.
            if not self._failures or self._failures[-1][2] != 'missing_audio_timestamps':
                self._failures.append((b'', '', 'missing_audio_timestamps'))
            return
        self._seen_end = max(self._seen_end, end_ms)
        if end_ms <= self._floor or end_ms <= self._last_audio_end:
            return
        # Attach replays may overlap the watermark. Never release a partial old
        # packet; dropping it is preferable to replaying part of an interruption.
        if start_ms < max(self._floor, self._last_audio_end):
            self._last_audio_end = max(self._last_audio_end, end_ms)
            return
        self._last_audio_end = end_ms
        now = self.clock()
        phrase = self._current
        if phrase and start_ms - phrase.last_voice >= self.silence_ms:
            phrase.closed = True
            self._current = phrase = None
        if not phrase:
            if not voiced:
                self._prune_text()
                return
            phrase = _Phrase(start_ms, last_voice=end_ms, received=now)
            self._phrases.append(phrase)
            self._current = phrase
        phrase.received = now
        if voiced:
            phrase.last_voice = end_ms
        if not phrase.blocked:
            phrase.frames.append(_Audio(bytes(data), start_ms, end_ms, bool(voiced)))
            self._bytes += len(data)
        if not voiced and end_ms - phrase.last_voice >= self.silence_ms:
            phrase.closed = True
            self._current = None
        if self._bytes > self.max_bytes:
            # Bounded memory under a missing transcript or prolonged user
            # interruption. Do not resume halfway through this phrase.
            for item in self._phrases:
                if item.frames:
                    self._discard_phrase(item, 'speech_buffer_limit')
        self._prune_text()

    def add_text(self, delta, start_ms, end_ms):
        if not isinstance(delta, str) or not delta:
            return
        if not self._valid_range(start_ms, end_ms):
            # Missing/zero-length transcript cannot certify voiced audio.
            return
        self._seen_end = max(self._seen_end, end_ms)
        if start_ms < self._floor or end_ms <= self._floor:
            return
        item = (start_ms, end_ms, delta)
        if item not in self._texts:
            self._texts.append(item)
        self._prune_text()

    def _prune_text(self):
        starts = [p.frames[0].start for p in self._phrases if p.frames]
        floor = min(starts) if starts else max(self._floor, self._last_audio_end - 2000)
        self._texts = [t for t in self._texts if t[1] > floor][-2048:]
        # Empty completed/blocked phrases cannot grow indefinitely on silence.
        while self._phrases and not self._phrases[0].frames and self._phrases[0] is not self._current:
            self._phrases.popleft()

    @staticmethod
    def _covered(frames, texts):
        """Every voiced timestamp must have transcript coverage, not just a
        nonempty prefix. Silent padding requires no transcript. No clock-skew
        allowance can accidentally approve the untranscribed final word.
        """
        ranges = sorted((s, e) for s, e, _ in texts)
        for frame in frames:
            if not frame.voiced:
                continue
            cursor = frame.start
            for start, end in ranges:
                if end <= cursor:
                    continue
                if start > cursor:
                    break
                cursor = max(cursor, end)
                if cursor >= frame.end:
                    break
            if cursor < frame.end:
                return False
        return True

    def pop_ready(self, now, input_quiet, claim_supported):
        if self._failures:
            return self._failures.popleft()
        self._prune_text()
        if not self._phrases:
            return None
        phrase = self._phrases[0]
        if phrase is self._current and now - phrase.received >= self.silence_ms / 1000:
            phrase.closed = True
            self._current = None
        if not phrase.frames:
            self._prune_text()
            return None
        # Input onset calls clear() in the adapter. Never release over speech.
        if not input_quiet:
            return None
        first = phrase.frames[0].start
        frames = []
        for frame in phrase.frames:
            frames.append(frame)
            if frame.end - first >= self.chunk_ms:
                break
        if not phrase.closed and frames[-1].end - first < self.chunk_ms:
            return None
        if not any(frame.voiced for frame in frames):
            # Trailing silence after an already released chunk needs no
            # transcript or playback; retire it and consider the next phrase.
            for frame in frames:
                phrase.frames.popleft()
                self._bytes -= len(frame.data)
            self._prune_text()
            return self.pop_ready(now, input_quiet, claim_supported)
        # Do not validate one segment with text for a later, unrelated phrase.
        end = frames[-1].end
        texts = [t for t in self._texts if t[0] < end and t[1] > first]
        if not texts or not self._covered(frames, texts):
            if phrase.wait_since is None:
                phrase.wait_since = now
            if now - phrase.wait_since < self.transcript_timeout:
                return None
            self._discard_phrase(phrase, 'missing_output_transcript')
            return self._failures.popleft()
        fresh = [t for t in texts if t not in phrase.used_text]
        candidate = phrase.text + ''.join(t[2] for t in fresh)
        try:
            approved = bool(claim_supported(candidate.strip()))
        except Exception:
            approved = False
        if not approved:
            phrase.text = candidate
            self._discard_phrase(phrase, 'unverified_backend_claim')
            return self._failures.popleft()
        phrase.text = candidate
        phrase.used_text.update(fresh)
        phrase.wait_since = None
        for frame in frames:
            phrase.frames.popleft()
            self._bytes -= len(frame.data)
        result = (b''.join(f.data for f in frames), candidate.strip(), 'approved')
        self._prune_text()
        return result

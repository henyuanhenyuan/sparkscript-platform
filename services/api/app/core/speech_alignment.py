"""Produce time-aligned spoken sentences and a frame taken inside each slice."""
import re
import threading
from functools import lru_cache

SAMPLE_RATE = 16_000
LEADING_AUDIO = int(SAMPLE_RATE * .4)
TRAILING_AUDIO = int(SAMPLE_RATE * .25)
ENDING = re.compile(r"[。！？!?；;]|\.(?!\d)")
CLAUSE = frozenset("，,、：:")


def sentences(tokens, timestamps, offset, limit):
    """Build sentence ranges from model token times. Pauses also close unpunctuated spans."""
    if len(tokens) != len(timestamps):
        return []
    result, parts = [], []
    start = last = None
    timeline=[(token,min(offset+timestamp,limit)) for token,timestamp in zip(tokens,timestamps)
              if token and not token.startswith("<|")]
    for i,(token,point) in enumerate(timeline):
        if start is not None and point - last > 0.7 and not ENDING.fullmatch(token.strip()):
            text = "".join(parts).strip()
            if text:
                result.append((text, start, min(point, last + .28)))
            parts, start = [], None
        if start is None:
            start = point
        parts.append(token)
        last = point
        following=timeline[i+1][1] if i+1<len(timeline) else limit
        long_clause=token.strip() in CLAUSE and (point-start>=8 or point-start>=4 and following-point>=.24)
        if ENDING.search(token) or long_clause:
            text = "".join(parts).strip()
            if text:
                result.append((text,start,min(limit,point+.20)))
            parts, start = [], None
    if parts and (text := "".join(parts).strip()):
        result.append((text,start,min(limit,last+.28)))
    return [(line,from_time,to_time) for line,from_time,to_time in result
            if to_time > from_time and any(letter.isalnum() for letter in line)]


_RECOGNIZER_LOCK = threading.Lock()


@lru_cache(maxsize=1)
def _load_recognizer(directory):
    import sherpa_onnx
    return sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(directory/"model.int8.onnx"),tokens=str(directory/"tokens.txt"),
        num_threads=3,language="zh",use_itn=True,provider="cpu",
    )


def _recognizer(directory):
    with _RECOGNIZER_LOCK:
        return _load_recognizer(directory)


def _audio(path):
    import av
    import numpy as np
    resampler=av.audio.resampler.AudioResampler(format="fltp",layout="mono",rate=SAMPLE_RATE)
    samples=[]
    with av.open(str(path), options={"protocol_whitelist":"file"}) as video:
        if not video.streams.audio:
            return np.empty(0,dtype=np.float32),0.0
        audio_stream = video.streams.audio[0]
        if audio_stream.start_time is not None and audio_stream.time_base is not None:
            origin = max(0.0, audio_stream.start_time * float(audio_stream.time_base)
                         - (video.start_time or 0) / av.time_base)
        else:
            origin = 0.0
        for decoded in video.decode(audio=0):
            samples.extend(chunk.to_ndarray()[0] for chunk in resampler.resample(decoded))
        samples.extend(chunk.to_ndarray()[0] for chunk in resampler.resample(None))
    return np.concatenate(samples).astype(np.float32,copy=False) if samples else np.empty(0,dtype=np.float32),origin


def _segments(samples, directory):
    import sherpa_onnx
    config=sherpa_onnx.VadModelConfig()
    config.sample_rate=SAMPLE_RATE
    config.silero_vad.model=str(directory/"silero_vad.onnx")
    config.silero_vad.min_silence_duration=.36
    config.silero_vad.min_speech_duration=.2
    config.silero_vad.max_speech_duration=24
    vad=sherpa_onnx.VoiceActivityDetector(config,buffer_size_in_seconds=64)
    size=config.silero_vad.window_size
    for i in range(0,len(samples),size):
        vad.accept_waveform(samples[i:i+size].tolist())
        while not vad.empty():
            segment=vad.front
            yield segment.start,segment.samples
            vad.pop()
    vad.flush()
    while not vad.empty():
        segment=vad.front
        yield segment.start,segment.samples
        vad.pop()


def align(path, directory):
    samples, origin=_audio(path)
    if not len(samples):
        return []
    recognizer=_recognizer(directory)
    ranges=[(start,min(start+len(segment),len(samples))) for start,segment in _segments(samples,directory)]
    result=[]
    previous_end=0
    for i,(start,end) in enumerate(ranges):
        is_last = i + 1 >= len(ranges)
        next_start=ranges[i+1][0] if not is_last else len(samples)
        sample_start=max(previous_end,start-LEADING_AUDIO)
        sample_end=min(end+TRAILING_AUDIO,len(samples)) if is_last else min(end+TRAILING_AUDIO,(end+next_start)//2)
        segment=samples[sample_start:sample_end]
        previous_end=sample_end
        if not len(segment):
            continue
        stream=recognizer.create_stream()
        stream.accept_waveform(SAMPLE_RATE,segment)
        recognizer.decode_stream(stream)
        record=stream.result
        if record.text.strip() and (not record.timestamps or len(record.tokens)!=len(record.timestamps)):
            raise ValueError("The speech recognizer returned text without aligned tokens")
        offset=origin+sample_start/SAMPLE_RATE
        result.extend(sentences(record.tokens,record.timestamps,offset,origin+sample_end/SAMPLE_RATE))
    clamped = []
    for i, (text, start, end) in enumerate(result):
        next_begin = result[i + 1][1] if i + 1 < len(result) else end
        final_end = min(end, next_begin) if next_begin > start else end
        if final_end > start:
            clamped.append((text, start, final_end))
    return clamped


def extract_frames(path, directory, slices):
    import av
    goal=iter(slices)
    line=next(goal,None)
    try:
        with av.open(str(path),options={"protocol_whitelist":"file"}) as video:
            if not video.streams.video:
                return
            origin=(video.start_time or 0)/av.time_base
            for frame in video.decode(video=0):
                if frame.time is None:
                    continue
                current=round((frame.time-origin)*1000)
                while line and current >= (line["startMs"]+line["endMs"])/2:
                    if current <= line["endMs"]:
                        picture=frame.to_image().convert("RGB")
                        picture.thumbnail((720, 920))
                        picture.save(directory/f'{line["index"]}.jpg',quality=86)
                        line.update(frameMs=current,hasFrame=True)
                    line=next(goal,None)
                if line is None:
                    break
    except (av.error.FFmpegError, OSError):
        # Screenshots are optional: keep the transcript when this codec has no decoder.
        return

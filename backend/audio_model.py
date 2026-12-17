"""Lazy-loaded audio inference. No model download during API startup.

Whisper is the speech/keyword pipeline. Environmental sound classification is
optional and uses an AudioSet-trained classifier, not SUPERB keyword spotting.
"""
import os
import threading
import numpy as np


class AudioDetector:
    def __init__(self):
        self._whisper = None
        self._sound = None
        self._lock = threading.Lock()
        self.sound_enabled = os.getenv('FIRE_SOUND_CLASSIFIER', '0') == '1'

    @property
    def status(self):
        return {'whisper_loaded': self._whisper is not None,
                'sound_enabled': self.sound_enabled,
                'sound_loaded': self._sound is not None}

    def _load_whisper(self):
        if self._whisper is None:
            from faster_whisper import WhisperModel
            self._whisper = WhisperModel(os.getenv('FIRE_WHISPER_SIZE', 'tiny'),
                                         device='cpu', compute_type='int8')
        return self._whisper

    def _load_sound(self):
        if self._sound is None:
            from transformers import pipeline
            self._sound = pipeline('audio-classification',
                model=os.getenv('FIRE_SOUND_MODEL', 'MIT/ast-finetuned-audioset-10-10-0.4593'),
                device=-1)
        return self._sound

    def analyze(self, samples, sample_rate):
        # Models are not thread-safe under concurrent lazy initialization.
        with self._lock:
            model = self._load_whisper()
            segments, _ = model.transcribe(samples.astype(np.float32), language='ko',
                                            vad_filter=True)
            transcript = ' '.join(s.text.strip() for s in segments).strip()
            sound_events = []
            if self.sound_enabled:
                # Optional: this is a separate model and may download ~hundreds of MB.
                classifier = self._load_sound()
                results = classifier({'array': samples.astype(np.float32),
                                      'sampling_rate': sample_rate}, top_k=5)
                keywords = ('scream', 'screaming', 'shout', 'fire alarm',
                            'smoke detector', 'explosion', 'alarm')
                sound_events = [
                    {'label': r['label'], 'score': float(r['score'])}
                    for r in results
                    if float(r['score']) >= 0.3 and
                    any(k in r['label'].lower() for k in keywords)
                ]
            return {'transcript': transcript, 'sound_events': sound_events}


def extract_audio(path):
    """Decode a video's audio track to 16 kHz mono float32, or None when there is no track."""
    import av
    with av.open(str(path)) as container:
        stream = next((s for s in container.streams if s.type == 'audio'), None)
        if stream is None:
            return None
        resampler = av.AudioResampler(format='s16', layout='mono', rate=16000)
        parts = []

        def take(frames):
            if frames is None:
                return
            if not isinstance(frames, (list, tuple)):
                frames = [frames]
            for fr in frames:
                parts.append(fr.to_ndarray().reshape(-1))

        for packet in container.demux(stream):
            for frame in packet.decode():
                take(resampler.resample(frame))
        take(resampler.resample(None))
    if not parts:
        return None
    data = np.concatenate(parts).astype(np.float32) / 32768.0
    return data[:16000 * 900]


SILENCE_RMS = 0.002


def analyze_chunk(part, noise_comp=True, rate=16000):
    """One window of 16 kHz mono float32 -> {rms, transcript, sound_events}. Silent windows skip the models."""
    rms = float(np.sqrt(np.mean(part ** 2))) if len(part) else 0.0
    item = {'rms': round(rms, 5), 'transcript': '', 'sound_events': []}
    if rms >= SILENCE_RMS and len(part) >= rate // 2:
        work = part
        if noise_comp and rms > 1e-4:
            # background-noise compensation: bring quiet or loud clips to a common level
            work = np.clip(part * min(20.0, 0.05 / rms), -1.0, 1.0)
        out = detector.analyze(work, rate)
        item['transcript'] = out['transcript']
        item['sound_events'] = out['sound_events']
    return item


def analyze_video_audio(path, noise_comp=True, chunk_seconds=8):
    """Speech/keyword pass over a video's audio track in fixed windows."""
    samples = extract_audio(path)
    if samples is None or len(samples) == 0:
        return {'has_audio': False, 'rms': 0.0, 'chunk_seconds': chunk_seconds, 'chunks': []}
    rate, size = 16000, int(chunk_seconds * 16000)
    chunks = []
    for start in range(0, len(samples), size):
        part = samples[start:start + size]
        chunks.append({'start': start / rate, 'end': min(len(samples), start + size) / rate,
                       **analyze_chunk(part, noise_comp, rate)})
    return {'has_audio': True, 'rms': round(float(np.sqrt(np.mean(samples ** 2))), 5),
            'chunk_seconds': chunk_seconds, 'chunks': chunks}


detector = AudioDetector()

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

detector = AudioDetector()

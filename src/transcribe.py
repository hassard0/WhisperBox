#!/usr/bin/env python3
"""
Speech-to-text transcription pipeline.

1. faster-whisper (base.en, int8) for fast on-device STT
2. Optional Gemma 4 E2B post-processing via Ollama for text cleanup

Set USE_GEMMA=1 environment variable to enable Gemma post-processing.
Emits tokens-per-second metrics to the dashboard when available.
"""

import os
import json
import time
import logging
import urllib.request
import urllib.error

logger = logging.getLogger('transcribe')

WHISPER_MODEL = os.environ.get('WHISPER_MODEL', 'base.en')
WHISPER_DEVICE = 'cpu'
WHISPER_COMPUTE = 'int8'
MODEL_CACHE = os.environ.get('HF_HOME', '/opt/voice-keyboard/models/huggingface')

USE_GEMMA = os.environ.get('USE_GEMMA', '0') == '1'
OLLAMA_URL = os.environ.get('OLLAMA_URL', 'http://localhost:11434')
GEMMA_MODEL = os.environ.get('GEMMA_MODEL', 'gemma4:e2b')

# Tell Ollama to never unload models. Prevents cold-load lag between calls.
# Must be a duration string; "-1m" (any negative duration) means "stay forever".
OLLAMA_KEEP_ALIVE = os.environ.get('OLLAMA_KEEP_ALIVE', '-1m')

_whisper_model = None


def _emit_tps(kind, tps):
    try:
        from display import peek_display
        d = peek_display()
        if d is not None:
            d.update_tps(kind, tps)
    except Exception:
        pass


def _get_whisper_model():
    global _whisper_model
    if _whisper_model is None:
        logger.info('Loading Whisper model: %s (%s)', WHISPER_MODEL, WHISPER_COMPUTE)
        from faster_whisper import WhisperModel
        _whisper_model = WhisperModel(
            WHISPER_MODEL,
            device=WHISPER_DEVICE,
            compute_type=WHISPER_COMPUTE,
            download_root=MODEL_CACHE if os.path.isdir(MODEL_CACHE) else None,
        )
        logger.info('Whisper model loaded')
    return _whisper_model


def transcribe_audio(audio):
    """Transcribe a 16kHz mono WAV path or a float32 numpy array."""
    model = _get_whisper_model()

    t0 = time.perf_counter()
    segments, _info = model.transcribe(
        audio,
        beam_size=1,
        language='en',
        vad_filter=True,
        vad_parameters=dict(
            min_silence_duration_ms=300,
            speech_pad_ms=150,
        ),
    )
    segs = list(segments)
    elapsed = time.perf_counter() - t0

    token_count = 0
    for s in segs:
        toks = getattr(s, 'tokens', None)
        if toks:
            token_count += len(toks)
    if token_count == 0:
        token_count = sum(len(s.text.split()) for s in segs)

    if elapsed > 0 and token_count > 0:
        tps = token_count / elapsed
        logger.info('Whisper: %d tokens in %.2fs (%.1f t/s)', token_count, elapsed, tps)
        _emit_tps('whisper', tps)

    text = ' '.join(seg.text.strip() for seg in segs)
    logger.info('Whisper transcribed: "%s"', text[:80])
    return text


def gemma_cleanup(text):
    """Post-process transcribed text with Gemma via Ollama."""
    if not text.strip():
        return text

    prompt = (
        "Fix any speech-to-text errors in the following transcription. "
        "Correct punctuation, capitalization, and obvious word errors. "
        "Return ONLY the corrected text with no explanation or extra text.\n\n"
        f"Transcription: {text}"
    )

    payload = json.dumps({
        'model': GEMMA_MODEL,
        'prompt': prompt,
        'stream': False,
        'keep_alive': OLLAMA_KEEP_ALIVE,
        'options': {
            'temperature': 0.1,
            'num_predict': 256,
        },
    }).encode('utf-8')

    req = urllib.request.Request(
        f'{OLLAMA_URL}/api/generate',
        data=payload,
        headers={'Content-Type': 'application/json'},
    )

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            result = json.loads(resp.read().decode('utf-8'))
            cleaned = result.get('response', text).strip()
            eval_count = result.get('eval_count', 0)
            eval_dur_ns = result.get('eval_duration', 0)
            if eval_count and eval_dur_ns:
                tps = eval_count / (eval_dur_ns / 1e9)
                logger.info('Gemma: %d tokens in %.2fs (%.1f t/s)',
                            eval_count, eval_dur_ns / 1e9, tps)
                _emit_tps('gemma', tps)
            logger.info('Gemma cleaned: "%s"', cleaned[:80])
            return cleaned
    except (urllib.error.URLError, TimeoutError) as e:
        logger.warning('Gemma cleanup failed (%s), using raw transcription', e)
        return text


def transcribe(audio):
    """Full pipeline: Whisper STT + optional Gemma cleanup.
    `audio` may be a WAV path or a float32 numpy array at 16kHz."""
    text = transcribe_audio(audio)
    if USE_GEMMA and text.strip():
        text = gemma_cleanup(text)
    return text


def warm_up():
    """Load Whisper and pin Ollama models into RAM so first real call is fast."""
    # --- Whisper: load + JIT warmup with 1s of silence ---
    try:
        import numpy as np
        t0 = time.time()
        model = _get_whisper_model()
        dummy = np.zeros(16000, dtype=np.float32)
        segments, _ = model.transcribe(dummy, beam_size=1, language='en', vad_filter=False)
        list(segments)
        logger.info('Whisper warmed up in %.2fs', time.time() - t0)
    except Exception as e:
        logger.warning('Whisper warmup failed: %s', e)

    # --- Ollama: preload each model with a trivial prompt ---
    models_to_pin = set()
    if USE_GEMMA:
        models_to_pin.add(GEMMA_MODEL)
    models_to_pin.add(QUERY_MODEL)

    for model_name in models_to_pin:
        try:
            t0 = time.time()
            payload = json.dumps({
                'model': model_name,
                'prompt': 'ok',
                'stream': False,
                'keep_alive': OLLAMA_KEEP_ALIVE,
                'options': {'num_predict': 1},
            }).encode('utf-8')
            req = urllib.request.Request(
                f'{OLLAMA_URL}/api/generate',
                data=payload,
                headers={'Content-Type': 'application/json'},
            )
            with urllib.request.urlopen(req, timeout=180) as resp:
                resp.read()
            logger.info('Ollama pinned %s in %.2fs', model_name, time.time() - t0)
        except Exception as e:
            logger.warning('Ollama preload of %s failed: %s', model_name, e)


QUERY_MODEL = os.environ.get('QUERY_MODEL', 'gemma4:e2b')


def ask(question, model=None):
    """Ask an LLM a question via Ollama and return a spoken-style answer."""
    model = model or QUERY_MODEL
    if not question.strip():
        return ''

    prompt = (
        "You are a helpful voice assistant. Answer the user's question in one or two "
        "short sentences that sound natural when read aloud. No markdown, no lists, "
        "no preamble.\n\n"
        f"Question: {question}\n\nAnswer:"
    )

    payload = json.dumps({
        'model': model,
        'prompt': prompt,
        'stream': False,
        'keep_alive': OLLAMA_KEEP_ALIVE,
        # Gemma 4 is a thinking model; without this it burns num_predict on
        # hidden reasoning tokens and returns an empty `response`.
        'think': False,
        'options': {
            'temperature': 0.3,
            'num_predict': 120,
        },
    }).encode('utf-8')

    req = urllib.request.Request(
        f'{OLLAMA_URL}/api/generate',
        data=payload,
        headers={'Content-Type': 'application/json'},
    )

    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            result = json.loads(resp.read().decode('utf-8'))
            raw = result.get('response', '')
            thinking = result.get('thinking', '')
            answer = raw.strip()
            eval_count = result.get('eval_count', 0)
            eval_dur_ns = result.get('eval_duration', 0)
            if eval_count and eval_dur_ns:
                tps = eval_count / (eval_dur_ns / 1e9)
                logger.info('Query (%s): %d tokens in %.2fs (%.1f t/s) done=%s',
                            model, eval_count, eval_dur_ns / 1e9, tps,
                            result.get('done_reason'))
                _emit_tps('gemma', tps)
            logger.info('Query raw=%r thinking=%r', raw[:200], thinking[:200])
            # If the visible response is empty but the model reasoned in
            # `thinking`, fall back to that so the user hears something.
            if not answer and thinking:
                answer = thinking.strip().split('\n')[-1][:300]
            return answer
    except (urllib.error.URLError, TimeoutError) as e:
        logger.warning('Query to %s failed: %s', model, e)
        return ''

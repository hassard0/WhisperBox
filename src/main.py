#!/usr/bin/env python3
"""
Voice-to-Bluetooth Keyboard

Pipeline:
  capture thread  ── 48kHz PCM chunks ──▶  audio queue
     │
     └── main loop runs VAD over queue, produces WAV file per phrase
             │
             └── transcribe worker thread: Whisper + optional Gemma, then BT HID type

The capture thread is always reading the mic so PortAudio never overflows, even
while Whisper or Gemma is running — so speech during inference isn't lost.
"""

import os
import sys
import time
import wave
import queue
import struct
import logging
import argparse
import threading
from concurrent.futures import ThreadPoolExecutor

import dbus

logger = logging.getLogger('voice-keyboard')

# LCD display (optional)
lcd = None
try:
    from display import run_display_thread
    lcd = run_display_thread()
    logger.info('LCD display started')
except Exception as e:
    logger.warning('LCD display unavailable (%s) - running headless', e)

MIC_RATE = 48000
WHISPER_RATE = 16000
CHANNELS = 1
FORMAT_WIDTH = 2
CHUNK = 1024
SILENCE_DURATION = 1.5       # Allow natural word pauses without cutting phrases short
MAX_RECORD_SECONDS = 30
MIN_RECORD_SECONDS = 0.5
MIN_SPEECH_ENERGY = 40

DEFAULT_THRESHOLD = 150

BT_DBUS_NAME = 'org.voicekeyboard.btkbservice'
BT_DBUS_PATH = '/org/voicekeyboard/btkbservice'

AUDIO_DIR = '/tmp'


def get_bt_service():
    bus = dbus.SystemBus()
    obj = bus.get_object(BT_DBUS_NAME, BT_DBUS_PATH)
    return dbus.Interface(obj, BT_DBUS_NAME)


def rms_of(audio_data):
    samples = struct.unpack('<' + 'h' * (len(audio_data) // 2), audio_data)
    return (sum(s * s for s in samples) / len(samples)) ** 0.5


def is_speech(audio_data, threshold=500):
    return rms_of(audio_data) > threshold


class AudioCapture:
    """Continuously reads the mic into a bounded queue so no samples are lost
    while the transcription thread is busy."""

    def __init__(self, stream):
        self.stream = stream
        # ~15 seconds of audio max. 48000 / 1024 ≈ 47 chunks/s.
        self.q = queue.Queue(maxsize=700)
        self.running = True
        self.enabled = False
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self.running = False

    def set_enabled(self, enabled):
        if enabled and not self.enabled:
            self.drain()
        self.enabled = enabled

    def drain(self):
        while True:
            try:
                self.q.get_nowait()
            except queue.Empty:
                return

    def _run(self):
        while self.running:
            try:
                data = self.stream.read(CHUNK, exception_on_overflow=False)
            except Exception as e:
                logger.warning('Audio read error: %s', e)
                time.sleep(0.01)
                continue
            if not self.enabled:
                continue
            try:
                self.q.put_nowait(data)
            except queue.Full:
                try:
                    self.q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    self.q.put_nowait(data)
                except queue.Full:
                    pass

    def read(self, timeout=0.1):
        try:
            return self.q.get(timeout=timeout)
        except queue.Empty:
            return None


def record_vad(cap, should_continue, threshold=DEFAULT_THRESHOLD):
    """Run VAD over the continuous capture queue. Returns a WAV path or None."""
    frames = []
    recording = False
    silence_start = None
    record_start = None
    peak_rms = 0.0
    last_rms_log = 0.0

    while True:
        if not should_continue():
            if lcd and recording:
                lcd.set_recording(False)
            return None

        data = cap.read(timeout=0.1)
        if data is None:
            continue

        rms = rms_of(data)
        if rms > peak_rms:
            peak_rms = rms
        # Log ambient RMS every 2s while idle to help tune the threshold.
        now = time.time()
        if not recording and now - last_rms_log > 2.0:
            logger.debug('idle rms=%.0f (threshold=%d)', rms, threshold)
            last_rms_log = now

        if rms > threshold:
            if not recording:
                logger.info('Speech detected - recording')
                if lcd:
                    lcd.set_recording(True)
                recording = True
                record_start = time.time()
            silence_start = None
            frames.append(data)
        elif recording:
            frames.append(data)
            if silence_start is None:
                silence_start = time.time()
            elif time.time() - silence_start > SILENCE_DURATION:
                logger.info('Silence detected - stopping')
                break

        if recording and time.time() - record_start > MAX_RECORD_SECONDS:
            logger.info('Max duration reached - stopping')
            break

    if lcd:
        lcd.set_recording(False)

    if not recording or len(frames) < int(MIC_RATE / CHUNK * MIN_RECORD_SECONDS):
        return None

    all_audio = b''.join(frames)
    samples = struct.unpack('<' + 'h' * (len(all_audio) // 2), all_audio)
    avg_energy = (sum(s * s for s in samples) / len(samples)) ** 0.5
    if avg_energy < MIN_SPEECH_ENERGY:
        logger.info('Audio too quiet (energy=%.0f) - skipping', avg_energy)
        return None

    # Downsample 48kHz int16 → 16kHz float32 in-process (no ffmpeg subprocess).
    import numpy as np
    from scipy.signal import resample_poly
    pcm = np.frombuffer(all_audio, dtype=np.int16).astype(np.float32) / 32768.0
    audio_16k = resample_poly(pcm, up=WHISPER_RATE, down=MIC_RATE).astype(np.float32)

    duration = len(frames) * CHUNK / MIC_RATE
    logger.info('Recorded %.1fs (peak rms=%.0f, avg=%.0f, thresh=%d)',
                duration, peak_rms, avg_energy, threshold)
    return audio_16k


PIPER_VOICE = os.environ.get(
    'PIPER_VOICE',
    '/opt/voice-keyboard/models/piper/en_US-lessac-medium.onnx',
)

_tts_lock = threading.Lock()
_tts_mode = None  # 'piper' | 'espeak' | 'none'
_piper_voice = None
_espeak = None


def _init_tts():
    global _tts_mode, _piper_voice, _espeak
    if _tts_mode is not None:
        return
    # Enable the Fusion HAT speaker amp (I2C/GPIO) — ALSA alone won't drive it.
    try:
        from fusion_hat.device import enable_speaker
        enable_speaker()
        logger.info('Fusion HAT speaker enabled')
    except Exception as e:
        logger.warning('Could not enable Fusion HAT speaker: %s', e)
    if os.path.exists(PIPER_VOICE):
        try:
            from piper import PiperVoice
            t0 = time.time()
            _piper_voice = PiperVoice.load(PIPER_VOICE)
            _tts_mode = 'piper'
            logger.info('Piper voice loaded in %.2fs (%s)',
                        time.time() - t0, os.path.basename(PIPER_VOICE))
            return
        except Exception as e:
            logger.warning('Piper Python load failed: %s', e)
    try:
        from fusion_hat.tts import Espeak
        _espeak = Espeak()
        _espeak.set_amp(200)
        _espeak.set_speed(180)
        _tts_mode = 'espeak'
        logger.info('Fusion HAT Espeak TTS ready (fallback)')
    except Exception as e:
        _tts_mode = 'none'
        logger.warning('TTS unavailable: %s', e)


# Persistent WAV path so we avoid tmp file churn; aplay plays from it each call.
_TTS_WAV = '/tmp/voxpi_tts.wav'


def _speak_piper(text):
    """Synthesize with the in-process piper voice and play through aplay."""
    import subprocess, wave
    try:
        t0 = time.time()
        with wave.open(_TTS_WAV, 'wb') as wf:
            _piper_voice.synthesize_wav(text, wf)
        t1 = time.time()
        ap = subprocess.run(
            ['aplay', '-q', _TTS_WAV],
            capture_output=True, timeout=30,
        )
        t2 = time.time()
        logger.info('Piper synth=%.2fs play=%.2fs text=%r', t1 - t0, t2 - t1, text[:40])
        if ap.returncode != 0:
            logger.warning('aplay failed rc=%d stderr=%s',
                           ap.returncode, ap.stderr.decode('utf-8', 'ignore')[:300])
    except Exception as e:
        logger.warning('Piper TTS error: %s', e)


def _speak_blocking(text):
    with _tts_lock:
        _init_tts()
        if _tts_mode == 'piper':
            _speak_piper(text)
        elif _tts_mode == 'espeak' and _espeak:
            try: _espeak.say(text)
            except Exception: pass


def say(text):
    """Fire-and-forget TTS in a background thread."""
    threading.Thread(target=_speak_blocking, args=(text,), daemon=True).start()


def say_sync(text):
    """Speak and block until playback finishes. Use before opening the mic
    so TTS loopback doesn't get picked up as user speech."""
    _speak_blocking(text)


class KeyToggle:
    def __init__(self):
        self._count = 0
        self._lock = threading.Lock()
        self._event = threading.Event()

    def press(self):
        with self._lock:
            self._count += 1
        self._event.set()

    def wait_for_press(self):
        self._event.wait()
        self._event.clear()
        with self._lock:
            return self._count

    def get_count(self):
        with self._lock:
            return self._count


def start_keyboard_listener(key_toggle, query_event):
    """Resilient listener for USB keyboards/macropads. Handles KEY_1 (toggle)
    and KEY_2 (query). Listens on ALL devices that advertise KEY_1 — many
    macropads expose multiple HID endpoints and only one actually fires."""
    try:
        import evdev
        import select
    except ImportError:
        logger.warning('evdev not installed - key toggle unavailable')
        return None

    def _find_devices():
        found = []
        for path in sorted(evdev.list_devices()):
            try:
                d = evdev.InputDevice(path)
            except Exception:
                continue
            caps = d.capabilities()
            if evdev.ecodes.EV_KEY not in caps:
                continue
            keycodes = caps[evdev.ecodes.EV_KEY]
            if evdev.ecodes.KEY_1 in keycodes or evdev.ecodes.KEY_2 in keycodes:
                found.append(d)
        return found

    def _listener():
        devs = []
        while True:
            if not devs:
                devs = _find_devices()
                if not devs:
                    time.sleep(2)
                    continue
                for d in devs:
                    logger.info('Keyboard listener watching: %s (%s)', d.name, d.path)
            fds = {d.fd: d for d in devs}
            try:
                r, _, _ = select.select(fds.keys(), [], [], 1.0)
                for fd in r:
                    for event in fds[fd].read():
                        if event.type != evdev.ecodes.EV_KEY or event.value != 1:
                            continue
                        if event.code == evdev.ecodes.KEY_1:
                            logger.info('[1] key pressed')
                            key_toggle.press()
                        elif event.code == evdev.ecodes.KEY_2:
                            logger.info('[2] key pressed - query mode')
                            query_event.set()
            except OSError as e:
                logger.warning('Keyboard listener device lost (%s), rescanning', e)
                for d in devs:
                    try: d.close()
                    except Exception: pass
                devs = []
                time.sleep(1)
            except Exception as e:
                logger.error('Keyboard listener error: %s', e)
                time.sleep(2)

    thread = threading.Thread(target=_listener, daemon=True)
    thread.start()
    return thread


def start_hat_button_listener(key_toggle, query_event):
    """Listen on the Fusion HAT USR Custom Button (BTN_0).
    Short press (<0.6s) = toggle. Long press (>=0.6s) = query mode."""
    try:
        import evdev
    except ImportError:
        return None

    def _find_hat():
        for path in evdev.list_devices():
            try:
                d = evdev.InputDevice(path)
            except Exception:
                continue
            if 'fusion hat' in d.name.lower() and 'button' in d.name.lower():
                return d
        return None

    def _listener():
        while True:
            dev = _find_hat()
            if dev is None:
                time.sleep(3)
                continue
            logger.info('HAT button listener active: %s (%s)', dev.name, dev.path)
            press_time = None
            try:
                for event in dev.read_loop():
                    if event.type != evdev.ecodes.EV_KEY:
                        continue
                    if event.code != evdev.ecodes.BTN_0:
                        continue
                    if event.value == 1:
                        press_time = time.time()
                    elif event.value == 0 and press_time is not None:
                        held = time.time() - press_time
                        press_time = None
                        if held >= 0.6:
                            logger.info('HAT button long-press (%.2fs) - query mode', held)
                            query_event.set()
                        else:
                            logger.info('HAT button short-press - toggle')
                            key_toggle.press()
            except OSError as e:
                logger.warning('HAT button lost (%s), retrying', e)
                time.sleep(1)
            except Exception as e:
                logger.error('HAT button listener error: %s', e)
                time.sleep(2)

    thread = threading.Thread(target=_listener, daemon=True)
    thread.start()
    return thread


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--vad', action='store_true')
    parser.add_argument('--no-gemma', action='store_true')
    parser.add_argument('--threshold', type=int, default=DEFAULT_THRESHOLD)
    parser.add_argument('--debug', action='store_true')
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format='%(asctime)s [%(name)s] %(levelname)s: %(message)s')

    if args.no_gemma:
        os.environ['USE_GEMMA'] = '0'

    from transcribe import transcribe, transcribe_audio, ask as ask_model, warm_up

    if lcd:
        lcd.set_status('Connecting to BT HID...')
    try:
        bt = get_bt_service()
        logger.info('Connected to Bluetooth HID service')
        if lcd:
            lcd.set_bt_connected(True)
    except dbus.exceptions.DBusException:
        logger.error('Cannot connect to BT HID service. Start bt-hid-keyboard.service.')
        sys.exit(1)

    import pyaudio

    def _find_mic():
        pa_local = pyaudio.PyAudio()
        try:
            for i in range(pa_local.get_device_count()):
                info = pa_local.get_device_info_by_index(i)
                if info['maxInputChannels'] > 0:
                    name = info['name'].lower()
                    if any(tag in name for tag in ('i2s', 'fusion', 'snd_rpi', 'sunfounder')):
                        return pa_local, i, info['name']
            try:
                default_info = pa_local.get_default_input_device_info()
                return pa_local, default_info['index'], default_info['name']
            except IOError:
                pa_local.terminate()
                return None, None, None
        except Exception:
            pa_local.terminate()
            return None, None, None

    pa = None
    mic_index = None
    for attempt in range(15):
        pa, mic_index, mic_name = _find_mic()
        if pa is not None and mic_index is not None:
            logger.info('Using mic: %s (index %d, attempt %d)', mic_name, mic_index, attempt + 1)
            break
        logger.info('No input device yet (attempt %d/15) - waiting for audio stack...', attempt + 1)
        time.sleep(2)
    else:
        logger.error('No input device found after retries.')
        sys.exit(1)

    stream = pa.open(
        format=pyaudio.paInt16,
        channels=CHANNELS,
        rate=MIC_RATE,
        input=True,
        input_device_index=mic_index,
        frames_per_buffer=CHUNK,
    )

    cap = AudioCapture(stream)
    cap.start()

    key_toggle = KeyToggle()
    query_event = threading.Event()
    use_key_toggle = not args.vad
    if use_key_toggle:
        start_keyboard_listener(key_toggle, query_event)
        start_hat_button_listener(key_toggle, query_event)

    logger.info('=== Voice Keyboard Ready ===')
    logger.info('Mode: %s', 'Key toggle [1]' if use_key_toggle else 'Always-on VAD')
    logger.info('Gemma: %s', 'enabled' if os.environ.get('USE_GEMMA') == '1' else 'disabled')
    logger.info('Whisper model: %s', os.environ.get('WHISPER_MODEL', 'base.en'))
    if lcd:
        lcd.set_status('Warming up models...')

    # Pin Whisper and Ollama models into RAM so the first press is fast.
    threading.Thread(target=warm_up, daemon=True).start()

    if lcd:
        lcd.set_status('Press [1] to start' if use_key_toggle else 'Listening...')

    listening_state = {'on': not use_key_toggle}
    cap.set_enabled(listening_state['on'])
    last_toggle_count = key_toggle.get_count()

    if use_key_toggle:
        logger.info('Mic muted. Press [1] to start listening...')
    else:
        if lcd:
            lcd.set_listening(True)

    def _watch_toggle():
        nonlocal last_toggle_count
        while True:
            new_count = key_toggle.wait_for_press()
            presses = new_count - last_toggle_count
            last_toggle_count = new_count
            if presses % 2 == 1:
                listening_state['on'] = not listening_state['on']
                cap.set_enabled(listening_state['on'])
                if listening_state['on']:
                    say('listening')
                    logger.info('Mic UNMUTED - listening')
                    if lcd:
                        lcd.set_listening(True)
                        lcd.set_status('Listening...')
                else:
                    say('paused')
                    logger.info('Mic MUTED - paused')
                    if lcd:
                        lcd.set_listening(False)
                        lcd.set_status('Paused - press [1]')

    if use_key_toggle:
        threading.Thread(target=_watch_toggle, daemon=True).start()

    def _should_continue():
        return listening_state['on']

    transcribe_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='transcribe')
    type_lock = threading.Lock()

    def _process(audio):
        try:
            if lcd:
                lcd.set_status('Transcribing...')
            text = transcribe(audio)
            if text and text.strip():
                with type_lock:
                    logger.info('Typing: "%s"', text)
                    if lcd:
                        lcd.add_transcription(text)
                    bt.type_string(text)
            else:
                logger.info('No text recognized')
        except Exception:
            logger.exception('Transcription pipeline failed')
        finally:
            if lcd and listening_state['on']:
                lcd.set_status('Listening...')

    query_busy = {'on': False}

    def _handle_query():
        if query_busy['on']:
            return
        query_busy['on'] = True
        try:
            was_enabled = cap.enabled
            if lcd:
                lcd.set_query_state('listening')
            # Block on TTS so the speaker→mic loopback doesn't get captured
            # as the user's question.
            say_sync('listening')
            time.sleep(0.3)  # let speaker tail decay before opening the mic
            cap.drain()
            cap.set_enabled(True)
            audio = record_vad(cap, lambda: True, threshold=args.threshold)
            if not was_enabled:
                cap.set_enabled(False)
            if audio is None:
                logger.info('Query: no speech captured')
                if lcd: lcd.set_query_state(None)
                say('I did not catch that')
                return
            question = transcribe_audio(audio)
            if not question.strip():
                if lcd: lcd.set_query_state(None)
                say('I did not catch that')
                return
            logger.info('Query Q: "%s"', question)
            if lcd:
                lcd.add_transcription('Q: ' + question)
                lcd.set_query_state('thinking')
            answer = ask_model(question)
            if not answer:
                if lcd: lcd.set_query_state(None)
                say('sorry, I could not answer that')
                return
            logger.info('Query A: "%s"', answer)
            if lcd:
                lcd.add_transcription('A: ' + answer)
                lcd.set_query_state('speaking')
            say_sync(answer)
        except Exception:
            logger.exception('Query failed')
        finally:
            if lcd:
                lcd.set_query_state(None)
            query_busy['on'] = False

    try:
        while True:
            if query_event.is_set():
                query_event.clear()
                threading.Thread(target=_handle_query, daemon=True).start()

            if not listening_state['on']:
                time.sleep(0.05)
                continue

            audio = record_vad(cap, _should_continue, threshold=args.threshold)
            if audio is None:
                continue
            transcribe_pool.submit(_process, audio)

    except KeyboardInterrupt:
        logger.info('Shutting down')
    finally:
        cap.stop()
        transcribe_pool.shutdown(wait=False, cancel_futures=True)
        stream.stop_stream()
        stream.close()
        pa.terminate()


if __name__ == '__main__':
    main()

#!/usr/bin/env python3
from fusion_hat.tts import Espeak
tts = Espeak()
tts.set_amp(200)
tts.set_speed(150)
tts.say("hello world")
print("DONE")

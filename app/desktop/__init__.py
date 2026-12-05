"""Arthur on the founder's Windows PC: an always-on wake service and a tray app (ADR-0013).

The wake service (`python -m app.desktop.service`) holds the microphone, idles on a cheap energy gate, asks the
wake engine (app.voice.wake_engine, from the voice thread) whether Arthur was called and how sure it is, and only
acts above the confidence gate. The Electron tray app in `desktop/` shows the notch pop-up and the command center.
"""

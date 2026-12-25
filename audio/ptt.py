import threading
from pynput import keyboard

class GlobalPTT:
    def __init__(self, target_key: str = "ctrl_r"):
        self.pressed = threading.Event()
        self._target = getattr(keyboard.Key, target_key, keyboard.Key.ctrl_r)
        self._listener = keyboard.Listener(
            on_press=self._on_press,
            on_release=self._on_release,
        )
        self._listener.daemon = True
        self._listener.start()

    def _on_press(self, key):
        if key == self._target:
            self.pressed.set()

    def _on_release(self, key):
        if key == self._target:
            self.pressed.clear()
"""A small in-memory store for things worked out from saved versions."""

from __future__ import annotations

import threading
from collections import OrderedDict


class Recent:
    """Parsed files, kept for a while. A saved version never changes, so an entry can't go stale."""

    def __init__(self, size: int):
        self.size, self.items, self.lock = size, OrderedDict(), threading.Lock()

    def get(self, key, make):
        with self.lock:
            if key in self.items:
                self.items.move_to_end(key)
                return self.items[key]
        value = make()
        with self.lock:
            self.items[key] = value
            while len(self.items) > self.size:
                self.items.popitem(last=False)
        return value

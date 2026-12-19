"""The image budget: every image sent to the model, retries and write-ups included."""
from __future__ import annotations

from utileefy.media.vision import Moment


class Budget:
    def __init__(self, total: int):
        self.total = max(0, int(total))
        self.left = self.total

    @property
    def spent(self) -> int:
        return self.total - self.left

    def spend(self, n: int) -> int:
        """Take up to n images; returns how many were allowed (never more than are left)."""
        allowed = min(max(0, n), self.left)
        self.left -= allowed
        return allowed

    def plan_first_pass(self, moments: list[Moment]) -> dict[int, int]:
        """Stills per moment id, within what is left (nothing is spent).

        One each in the given (video) order while it lasts, then extra stills
        a layer at a time, earliest first, up to each moment's ask. Moments
        beyond the budget get 0.
        """
        plan = {m.id: 0 for m in moments}
        asks = {m.id: max(1, m.stills) for m in moments}
        left = self.left
        while left > 0:
            gave = False
            for m in moments:
                if left == 0:
                    break
                if plan[m.id] < asks[m.id]:
                    plan[m.id] += 1
                    left -= 1
                    gave = True
            if not gave:
                break
        return plan

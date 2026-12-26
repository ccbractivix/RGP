"""Conservative classification of one playback session's observed events."""


class CompletionObserver:
    def __init__(self) -> None:
        self.started = False
        self.ended = False
        self.interrupted = False
        self.error = False

    def observe(self, event: str) -> None:
        if event == "playing":
            if self.ended:
                self.interrupted = True
            self.started = True
        elif event == "end":
            if self.started and not self.interrupted and not self.error:
                self.ended = True
        elif event == "error":
            self.error = True
        elif event == "interrupted":
            self.interrupted = True
        elif event == "stopped":
            if not self.ended:
                self.interrupted = True
        else:
            raise ValueError(f"Unknown playback event: {event}")

    def completion_verified(self) -> bool:
        return self.started and self.ended and not self.interrupted and not self.error

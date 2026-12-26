import unittest

from completion_observer import CompletionObserver


class CompletionObserverTests(unittest.TestCase):
    def test_only_started_playback_followed_by_end_is_verified(self):
        observer = CompletionObserver()
        observer.observe("end")
        self.assertFalse(observer.completion_verified())
        observer.observe("playing")
        self.assertFalse(observer.completion_verified())
        observer.observe("end")
        self.assertTrue(observer.completion_verified())

    def test_errors_and_interruptions_remain_unverified_even_with_end_event(self):
        for event in ("error", "interrupted"):
            for sequence in (("playing", event, "end"), ("playing", "end", event)):
                with self.subTest(sequence=sequence):
                    observer = CompletionObserver()
                    for item in sequence:
                        observer.observe(item)
                    self.assertFalse(observer.completion_verified())

    def test_unknown_events_are_not_silently_accepted(self):
        with self.assertRaises(ValueError):
            CompletionObserver().observe("unknown")

    def test_stopped_before_end_blocks_completion_but_normal_cleanup_does_not(self):
        stopped = CompletionObserver()
        for event in ("playing", "stopped", "end"):
            stopped.observe(event)
        self.assertFalse(stopped.completion_verified())
        finished = CompletionObserver()
        for event in ("playing", "end", "stopped"):
            finished.observe(event)
        self.assertTrue(finished.completion_verified())

    def test_playing_again_after_end_invalidates_completion(self):
        observer = CompletionObserver()
        for event in ("playing", "end", "playing", "end", "stopped"):
            observer.observe(event)
        self.assertFalse(observer.completion_verified())


if __name__ == "__main__":
    unittest.main()

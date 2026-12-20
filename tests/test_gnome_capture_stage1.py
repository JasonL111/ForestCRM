"""Capture filing and recorder ownership without a display or physical mic."""
from datetime import date
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from unittest import TestCase, main

from forest.gnome.capture_filing import Filing
from forest.gnome.capture_voice import Voice
from forest.vault import Library


class FilingTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        (Path(directory.name) / "people").mkdir()
        self.library = Library(Path(directory.name))
        self.library.create_person("alex", "Alex")
        self.library.create_person("mina", "Mina")
        self.filing = Filing(lambda: self.library, lambda: date(2026, 12, 19))

    def propose(self):
        return self.filing.prepare("Alex moved to Hilltown. Mina moved to Valleytown.", (
            ("alex", {"op": "location", "value": "Hilltown", "source": "Alex moved to Hilltown"}),
            ("mina", {"op": "location", "value": "Valleytown", "source": "Mina moved to Valleytown"}),
            ("mina", {"op": "location", "value": "Hallucination", "source": "A different sentence"}),
        ))

    def locations(self):
        return {person.stem: person.field("location") for person in self.library.scan().people}

    def test_review_does_not_write_and_confirmation_only_files_selection(self):
        chosen, not_chosen = self.propose()
        self.assertEqual(self.locations(), {"alex": "", "mina": ""})
        self.filing.commit((chosen,))
        self.assertEqual(self.locations(), {"alex": "Hilltown", "mina": ""})
        with self.assertRaises(ValueError):
            self.filing.commit((not_chosen,))

    def test_misattributed_evidence_and_changed_revisions_are_omitted(self):
        draft = "Alex moved to Hilltown. Mina moved to Valleytown."
        change = {"op": "location", "value": "Hilltown", "source": "Alex moved to Hilltown"}
        assert not self.filing.prepare(draft, [("mina", change)])
        assert not self.filing.prepare(draft, [("alex", change)], {"alex": "stale"})

    def test_old_rows_and_modified_contacts_are_rejected(self):
        stale = self.propose()[0]
        chosen = self.propose()[0]
        with self.assertRaises(ValueError):
            self.filing.commit((stale,))
        current = next(person for person in self.library.scan().people if person.stem == "alex")
        current.set("location", "Updated elsewhere")
        self.library.save(current)
        with self.assertRaises(ValueError):
            self.filing.commit((chosen,))
        self.assertEqual(self.locations(), {"alex": "Updated elsewhere", "mina": ""})


class Recording:
    seconds = 1

    def __init__(self, on_end):
        self.on_end = on_end
        self.open = False
        self.data = bytearray(b"sample")

    def start(self):
        self.open = True

    def stop(self, wait=False):
        self.open = False
        self.waited = wait
        self.on_end("")

    def audio(self):
        assert not self.open
        return memoryview(self.data)

    def wipe(self):
        assert not self.open
        self.data[:] = bytes(len(self.data))


class VoiceTests(TestCase):
    def setUp(self):
        self.queue = Queue()
        self.messages, self.received = [], []
        self.voice = Voice(lambda *args: self.queue.put(args), self.messages.append,
                           self.received.append, factory=Recording)

    def pump(self):
        f, *args = self.queue.get(timeout=3)
        f(*args)

    def transcribe(self, audio, stop):
        assert bytes(audio) == b"sample" and not stop()
        return "A test transcription."

    def test_model_absence_never_opens_mic_and_finish_closes_before_transcription(self):
        self.voice.start(None)
        self.assertFalse(self.voice.busy)
        self.voice.start(self)
        rec = self.voice.recording
        self.assertTrue(rec.open)
        self.voice.finish()
        self.assertFalse(rec.open)
        self.pump()
        self.pump()
        self.assertEqual(self.received, ["A test transcription."])
        self.assertEqual(rec.data, bytes(6))
        self.assertFalse(self.voice.busy)

    def test_lock_or_leave_stops_and_discards_recording(self):
        self.voice.start(self)
        rec = self.voice.recording
        self.voice.cancel()
        self.assertFalse(rec.open)
        self.assertFalse(self.voice.busy)
        self.assertEqual(rec.data, bytes(6))
        self.pump()
        self.assertEqual(rec.data, bytes(6))
        self.assertEqual(self.received, [])

    def test_blocked_input_wipes_completed_samples_before_join_and_late_chunk_on_end(self):
        class Blocked(Recording):
            def stop(self, wait=False):
                self.waited = wait
                if wait:
                    assert not any(self.data[:4])
                    assert self.data[4:] == b"le"

            def audio(self):
                return memoryview(self.data)[:4]

        self.voice.factory = Blocked
        self.voice.start(self)
        rec = self.voice.recording
        self.voice.cancel()
        assert rec.waited and self.voice.draining
        self.voice.start(self)
        assert not self.voice.busy
        rec.open = False
        rec.on_end("")
        assert not any(rec.data)
        self.pump()
        assert not self.voice.draining and self.messages[-1] == "cancelled"
        assert not self.received

    def test_transcription_already_queued_when_locked_is_ignored(self):
        self.voice.start(self)
        self.voice.finish()
        self.pump()
        self.voice.cancel()
        self.pump()
        self.assertEqual(self.received, [])


if __name__ == "__main__":
    main()

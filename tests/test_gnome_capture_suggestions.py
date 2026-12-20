"""Exercise G12's G11-call contract using synthetic notes and model output."""
import json
from types import SimpleNamespace
from unittest import TestCase, main

from forest.gnome.capture_suggestions import mentioned_contacts, suggest


class SuggestionTests(TestCase):
    def test_sends_only_mentioned_names_and_existing_id_results(self):
        subjects = [
            SimpleNamespace(name="Alex", aliases=["Lex"], stem="alex", disk_hash="rev",
                            body="Sensitive contact note", read_only_reason=""),
            SimpleNamespace(name="Mina", aliases=[], stem="mina", disk_hash="other",
                            body="Another note", read_only_reason=""),
        ]
        draft = "Lex moved to River District."
        contacts = list(mentioned_contacts(draft, subjects))
        self.assertEqual(contacts, [("alex", "rev", ("Lex",))])

        def turn(messages, **kwargs):
            self.assertTrue(kwargs["json_object"] and kwargs["no_thinking"])
            self.assertFalse(kwargs["should_stop"]())
            self.assertEqual(json.loads(messages[-1]["content"]), {
                "draft": draft, "contacts": [{"id": "contact0", "mentions": ["Lex"]}],
            })
            yield '{"suggestions":[{"contact":"contact0","change":{"op":"location","value":'
            yield '"River District"}},{"contact":"missing","change":{"op":"email"}}]}'

        rows, error = suggest(turn, draft, contacts, lambda: False)
        self.assertIsNone(error)
        self.assertEqual(rows, (("alex", {"op": "location", "value": "River District"}),))

    def test_names_are_not_substrings_of_other_latin_names(self):
        person = SimpleNamespace(name="Al", aliases=[" Lex "], stem="a", disk_hash="r",
                                 read_only_reason="")
        self.assertFalse(list(mentioned_contacts("Alex moved to Valley", [person])))
        self.assertEqual(list(mentioned_contacts("LEX搬家了", [person])), [("a", "r", ("LEX",))])

    def test_cancel_discards_stream_even_if_model_keeps_returning_tokens(self):
        stopped = False

        def turn(messages, **kwargs):
            nonlocal stopped
            yield '{"suggestions":'
            stopped = True
            yield '[]}'

        self.assertEqual(suggest(turn, "Lex", [("alex", "rev", ("Lex",))], lambda: stopped),
                         ((), None))

    def test_bad_output_is_not_returned_or_quoted(self):
        class Turn:
            error = "Offline"
            def __call__(self, *args, **kwargs):
                yield "An arbitrary non-JSON reply."

        rows, error = suggest(Turn(), "Lex", [("alex", "rev", ("Lex",))], lambda: False)
        self.assertFalse(rows)
        self.assertTrue(error)
        self.assertNotIn("arbitrary", error)


if __name__ == "__main__":
    main()

"""The reading of YouTube's answers that the chat and the watch page share."""

import unittest

from weave.sources import innertube, watchnext, youtubechat


class OneCopy(unittest.TestCase):
    def test_both_readers_use_it(self):
        for module in (youtubechat, watchnext):
            self.assertIs(module.get_path, innertube.get_path)
            self.assertIs(module.text_of, innertube.text_of)
            self.assertIs(module.web_context, innertube.web_context)

    def test_a_step_down_an_answer(self):
        answer = {"a": [{"b": 1}]}
        self.assertEqual(innertube.get_path(answer, "a", -1, "b"), 1)
        self.assertIsNone(innertube.get_path(answer, "a", 1, "b"))
        self.assertIsNone(innertube.get_path(answer, "a", "b"))

    def test_text_in_each_way_it_is_written(self):
        for found in ("x", {"content": "x"}, {"simpleText": "x"},
                      {"runs": [{"text": "x"}]}):
            self.assertEqual(innertube.text_of(found), "x")
        self.assertEqual(innertube.text_of(None), "")


if __name__ == "__main__":
    unittest.main()

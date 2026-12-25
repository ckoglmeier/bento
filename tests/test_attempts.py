"""The run log needs exact candidate identities, including failed checks."""
import copy
import unittest
from bento_attempts import history


class Attempts(unittest.TestCase):
    def test_pending(self):
        self.assertEqual(history([]), "")

    def test_one(self):
        a = "023456789abcdef12345" * 2
        self.assertEqual(history([(a, True)]),
                         "### Test attempts\n\n1. Pass · `" + a + "`\n")

    def test_all_in_order_including_retries_and_repeats(self):
        a = "a" * 40
        b = "b" * 64
        samples = [(a, False), (b, True), (a, True)]
        before = copy.deepcopy(samples)
        self.assertEqual(history(samples),
                         f"### Test attempts\n\n1. Fail · `{a}`\n2. Pass · `{b}`\n3. Pass · `{a}`\n")
        self.assertEqual(samples, before)

    def test_bad_entries(self):
        a = "a" * 40
        bad = [(), (a,), (a, True, False), None, 7, "xy", {"ref":a, "ok":True}]
        for value in ("A"*40, "c"*39, "d"*41, "e"*63, "f"*65, "g"*40, a+"\n", 1, None):
            bad.append((value, False))
        for value in (1, 0, "pass", None):
            bad.append((a, value))
        for entry in bad:
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                history([(a, True), entry])

if __name__ == "__main__":
    unittest.main()

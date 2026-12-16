"""The fast place-name lookup must agree with the original rule everywhere."""
import unittest

from channel_matching import RULES, _province, _term


def original(identity):
    hits = [(len(term), p) for p, terms in RULES['provinces'].items()
            for term in terms if _term(identity, term)]
    return max(hits)[1] if hits else None


class ProvinceTests(unittest.TestCase):
    def test_same_answer_as_the_original_rule(self):
        terms = [t for values in RULES['provinces'].values() for t in values]
        samples = ['', 'bbc one bbcone', 'cctv-1 cctv1', '\u0131stanbul tv', 'be\u0131jing tv']
        for term in terms:
            for text in (term, term + ' tv', 'x' + term, term + 'x', 'a ' + term + '1 b', '新闻' + term):
                samples.append(text.casefold())
        for text in samples:
            self.assertEqual(_province(text), original(text), text)


if __name__ == '__main__':
    unittest.main()

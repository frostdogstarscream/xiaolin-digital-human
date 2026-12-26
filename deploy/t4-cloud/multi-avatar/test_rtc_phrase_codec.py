import unittest

from rtc_phrase_codec import summary


def good():
    return dict(tags=[dict(status="found", at=i*49172, score=903) for i in range(7)],
                phrases=[dict(cycle=i, reason="scored", matched=50, unmatched=0,
                              opportunities=50, unknown=0, head=4, tail=4) for i in range(1,7)])


class PhraseCodecTests(unittest.TestCase):
    def test_reference_and_endpoint(self):
        data = good()
        self.assertEqual(summary('original', data, 900)['passed'],1)
        data['phrases'][0]['head']=3
        with self.assertRaisesRegex(ValueError,'endpoints'):
            summary('original', data, 900)

    def test_missing_cannot_pass_as_duplicate(self):
        data = good()
        data['tags'][2] = dict(status='missing')
        for q in data['phrases'][1:3]:
            q.update(reason='boundary', matched=0, unknown=50)
            del q['head'], q['tail']
        self.assertEqual(summary('missing', data, 900)['passed'],1)
        self.assertEqual(summary('duplicate', data, 900)['passed'],0)
        data['tags'][2] = dict(status='duplicate')
        self.assertEqual(summary('duplicate', data, 900)['passed'],1)
        data['phrases'][1]['reason']='span'
        self.assertEqual(summary('duplicate', data, 900)['passed'],0)

    def test_malformed(self):
        for key, value in [('score',649), ('score',True), ('at',-1), ('at',400000)]:
            data = good()
            data['tags'][0][key] = value
            with self.assertRaisesRegex(ValueError,'marker'):
                summary('original', data, 900)
        data = good()
        data['phrases'][1]['unmatched']=1
        with self.assertRaisesRegex(ValueError,'opportunities'):
            summary('original', data, 900)
        with self.assertRaisesRegex(ValueError,'packets'):
            summary('original', good(), 0)

    def test_denominator_and_unmatched(self):
        data = good()
        data['phrases'][2].update(head=0,tail=0,matched=0,unmatched=50)
        q = summary('silent', data, 900)
        self.assertEqual((q['passed'],q['matched'],q['unmatched'],q['unknown']),(1,250,50,0))
        del data['phrases'][2]
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            summary('silent', data, 900)


if __name__ == '__main__':
    unittest.main()

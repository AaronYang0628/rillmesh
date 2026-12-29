import datetime
import unittest
from incident_reader import correlate


AT = int(datetime.datetime.fromisoformat("2026-12-20T08:44:18+00:00").timestamp()*1000)
RID = "0123456789abcdef" * 2


def access(status=499, rid=RID, path="/v1/responses", api="upstreamapp"):
    return (f'2026-12-20T08:44:18Z stdout F host - - [date] "POST {path} HTTP/1.1" '
            f'{status} 0 "-" "fixture" 1999 5.496 [application-{api}-8080] [] - - 5.496 - {rid}\n').encode()


class TestCorrelation(unittest.TestCase):
    def match(self, lines, origin=1, upstream=0, delta=2000):
        end = AT + delta
        return correlate({end: [end, 3, 1, 1, origin, 0, 0, upstream, 0]}, lines)[str(end)]

    def test_isolate_and_project(self):
        r = self.match([access(400), access(200), access(api="elsewhere"), access(path="/v1/responses?private=omit")])
        self.assertEqual(r, [AT, "responses", 499, 5496, RID, False])
        self.assertEqual(self.match([access(400)]), "none")
        self.assertEqual(self.match([access()], origin=0), "none")
        self.assertEqual(self.match([access()], delta=10000), "none")
        self.assertEqual(self.match([access()], delta=-1), "none")
        self.assertEqual(self.match([access(503)], origin=0, upstream=1)[2], 503)

    def test_no_guess_on_ambiguity(self):
        self.assertEqual(self.match([access(), access(rid="f"*32)]), "multiple")
        self.assertEqual(self.match([access(rid="ignore-this")]), "unconfirmed")
        self.assertEqual(self.match([access(path="/v1/private")]), "unconfirmed")
        self.assertEqual(self.match([access()], origin=2), "unconfirmed")

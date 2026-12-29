import copy
import unittest
from datetime import datetime, timezone
from brain_frontier_rejected_rollover import classify,digest,SCHEMA,OBS_SCHEMA

def fixture(id, stamp, exp):
    p={"schema":SCHEMA,"authority":{k:"NONE" for k in ("execution","merge","promotion","provider_mutation","training")},
       "sources":{"second_brain":{"candidate_set_sha256":"a"*64}},"handles":[{"x":1}],
       "ouroboros_observation":{"schema":OBS_SCHEMA,"state":"REJECTED","reason":"REVIEW_RECEIPT_REJECTED","artifact":None,
       "authority":{k:"NONE" for k in ("execution","merge","promotion","provider_mutation","training")},
       "claims":{k:False for k in ("private_graph_loaded","production_verified","review_is_accepted_truth","signature_verified")},
       "observation":{"review_sha256":None},"source":{"candidate_set_sha256":"a"*64,"controller_revision":"b"*40},
       "run":{"id":id,"head_sha":"b"*40,"attempt":1,"status":"completed","conclusion":"success","updated_at":stamp,
              "url":f"https://github.com/szl-holdings/szl-ouroboros/actions/runs/{id}"},
       "freshness":{"observed_at":stamp,"expires_at":exp,"max_age_seconds":21600}}}
    return seal(p)

def seal(p):
    o=p["ouroboros_observation"];o.pop("observation_sha256",None);o["observation_sha256"]=digest(o)
    p.pop("snapshot_sha256",None);p["snapshot_sha256"]=digest(p);return p

class TestRollover(unittest.TestCase):
    def setUp(self):
        self.a=fixture(1,"2026-12-26T08:00:00Z","2026-12-26T14:00:00Z")
        self.b=fixture(2,"2026-12-26T10:00:00Z","2026-12-26T16:00:00Z")
        self.kw=dict(old_base="c"*40,new_base="c"*40,now=datetime(2026,12,26,12,tzinfo=timezone.utc),
                     old_rejection=("FIXTURE_REASON","d"*64),new_rejection=("FIXTURE_REASON","d"*64))
    def verdict(self,**kw):
        return classify(self.a,self.b,**(self.kw|kw))
    def test_equal(self):
        original=copy.deepcopy(self.a);self.assertEqual(self.verdict(),"AUDIT_ONLY_CANDIDATE");self.assertEqual(self.a,original)
    def test_missing_reason(self):
        self.assertEqual(self.verdict(old_rejection=None),"REVIEW")
    def test_generic_reason(self):
        self.assertEqual(self.verdict(old_rejection=("REVIEW_RECEIPT_REJECTED","d"*64),new_rejection=("REVIEW_RECEIPT_REJECTED","d"*64)),"REVIEW")
    def test_changed_reason(self):
        self.assertEqual(self.verdict(new_rejection=("OTHER","d"*64)),"REVIEW")
    def test_changed_evidence(self):
        self.assertEqual(self.verdict(new_rejection=("FIXTURE_REASON","e"*64)),"REVIEW")
    def test_changed_base(self):
        self.assertEqual(self.verdict(new_base="d"*40),"REVIEW")
    def test_stale(self):
        self.assertEqual(self.verdict(now=datetime(2026,12,26,14,tzinfo=timezone.utc)),"REVIEW")
    def test_future(self):
        self.assertEqual(self.verdict(now=datetime(2026,12,26,9,tzinfo=timezone.utc)),"REVIEW")
    def test_changed_payloads(self):
        for path,val in [(("handles",),[]),(("sources","second_brain","candidate_set_sha256"),"e"*64),
                         (("authority","execution"),"ALLOW"),(("ouroboros_observation","state"),"ACCEPTED"),
                         (("ouroboros_observation","reason"),"DIFFERENT"),(("ouroboros_observation","artifact"),{"new":1}),
                         (("ouroboros_observation","run","attempt"),2)]:
            with self.subTest(path=path):
                prev=self.b;self.b=copy.deepcopy(prev);node=self.b
                for key in path[:-1]:node=node[key]
                node[path[-1]]=val;seal(self.b)
                self.assertEqual(self.verdict(),"REVIEW");self.b=prev
    def test_tamper(self):
        self.b["handles"]=[];self.assertEqual(self.verdict(),"REVIEW")
    def test_reverse(self):
        self.a,self.b=self.b,self.a;self.assertEqual(self.verdict(),"REVIEW")

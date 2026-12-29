import copy
import hashlib
import unittest
from datetime import timedelta
from scripts import observe_ouroboros_frontier as observer
from scripts.brain_frontier_private_rejection import diagnose
from test_ouroboros_frontier_observation import packet, archive_for, metadata, seal, NOW, SENTINEL


class TestPrivateRejection(unittest.TestCase):
    def setUp(self):
        self.expected,self.run,files = packet(local=True)
        files[observer.EXECUTION_PATH]["provider"]["model_repository"]="SZLHOLDINGS/other"
        seal(files[observer.EXECUTION_PATH])
        self.archive=archive_for(files)
        self.artifact=metadata(self.archive,self.run)
        projected,observed=observer._run_identity(self.run,NOW)
        self.observation=observer._summary(self.expected,"REJECTED","REVIEW_RECEIPT_REJECTED",
                                          run=projected,observed=observed)
    def check(self, **kw):
        args=dict(expected=self.expected,run=self.run,artifact=self.artifact,
                  observation=self.observation,now=NOW)
        args.update(kw)
        return diagnose(self.archive,**args)
    def test_exact_rejection(self):
        result=self.check()
        self.assertEqual(result["reason"],"EXECUTION_PROVIDER_BINDING_INVALID")
        self.assertEqual(result["archive_sha256"],hashlib.sha256(self.archive).hexdigest())
        self.assertEqual(result["observation_sha256"],self.observation["observation_sha256"])
        self.assertNotIn(SENTINEL,str(result))
    def test_public_tamper(self):
        self.observation["run"]["id"]+=1
        self.assertIsNone(self.check())
    def test_wrong_metadata(self):
        for key,value in [("expired",True),("size_in_bytes",len(self.archive)+1),("digest","sha256:"+"0"*64),("name","wrong")]:
            with self.subTest(key=key):
                artifact=copy.deepcopy(self.artifact);artifact[key]=value
                self.assertIsNone(self.check(artifact=artifact))
    def test_stale(self):
        self.assertIsNone(self.check(now=NOW+timedelta(hours=6)))
    def test_new_source(self):
        expected=copy.deepcopy(self.expected);expected["controller_revision"]="f"*40
        self.assertIsNone(self.check(expected=expected))
    def test_valid_not_rejected(self):
        _,_,files=packet(local=True)
        self.archive=archive_for(files);self.artifact=metadata(self.archive,self.run)
        self.assertIsNone(self.check())
    def test_wrong_reason(self):
        _,_,files=packet(local=True)
        files[observer.LOOP_PATH]["authority"]["merge"]="ALLOW";seal(files[observer.LOOP_PATH])
        self.archive=archive_for(files);self.artifact=metadata(self.archive,self.run)
        self.assertIsNone(self.check())


class TestPair(unittest.TestCase):
    def test_verified_pair_and_changed_archive(self):
        from scripts.brain_frontier_private_rejection import classify_pair
        from scripts.brain_frontier_rejected_rollover import digest, SCHEMA
        expected,run,files=packet(local=True)
        files[observer.EXECUTION_PATH]["provider"]["model_repository"]="SZLHOLDINGS/other"
        seal(files[observer.EXECUTION_PATH])
        archive=archive_for(files)
        run["run_attempt"]=1
        second=copy.deepcopy(run);second.update(id=run["id"]+1,updated_at="2026-10-08T21:30:00Z")
        def snapshot(r):
            p,o=observer._run_identity(r,NOW)
            data={"schema":SCHEMA,"authority":observer.NONE_AUTHORITY.copy(),
                  "sources":{"second_brain":{"candidate_set_sha256":expected["candidate_set_sha256"]}},
                  "ouroboros_observation":observer._summary(expected,"REJECTED","REVIEW_RECEIPT_REJECTED",run=p,observed=o)}
            data["snapshot_sha256"]=digest(data)
            return data
        old,new=snapshot(run),snapshot(second)
        args=dict(old_archive=archive,new_archive=archive,old_run=run,new_run=second,
                  old_artifact=metadata(archive,run),new_artifact=dict(metadata(archive,second), id=1000),
                  expected=expected,old_base="c"*40,new_base="c"*40,now=NOW)
        self.assertEqual(classify_pair(old,new,**args),"AUDIT_ONLY_CANDIDATE")
        same_id = dict(args, new_artifact=metadata(archive, second))
        self.assertEqual(classify_pair(old, new, **same_id), "REVIEW")
        rebound = copy.deepcopy(args)
        for field in ("repository", "head_repository"):
            rebound["new_run"][field]["id"] = 78
            rebound["new_artifact"]["workflow_run"][field + "_id"] = 78
        self.assertEqual(classify_pair(old, new, **rebound), "REVIEW")
        files[observer.EXECUTION_PATH]["provider"]["model_repository"]="SZLHOLDINGS/another"
        seal(files[observer.EXECUTION_PATH]);changed=archive_for(files)
        args.update(new_archive=changed,new_artifact=dict(metadata(changed,second), id=1000))
        self.assertEqual(classify_pair(old,new,**args),"REVIEW")

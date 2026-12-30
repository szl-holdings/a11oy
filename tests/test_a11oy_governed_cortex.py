from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import threading
import types
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "a11oy_governed_cortex", ROOT / "a11oy_governed_cortex.py"
)
assert SPEC and SPEC.loader
cortex = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cortex)

REVISION = "a" * 40
ISO_UTC = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"
HEALTH = "/api/v2/governed-health"


def reset_model_state():
    cortex._MODEL = None
    cortex._MODEL_IDENTITY = None
    cortex._MODEL_STATE.clear()
    cortex._MODEL_STATE.update(cortex._empty_model_state())


@contextmanager
def sparse_artifact():
    # The pinned size without writing or reading 986 MB.
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / cortex.MODEL_FILENAME
        with path.open("wb") as handle:
            handle.truncate(cortex.MODEL_SIZE)
        with mock.patch.dict(os.environ, {"A11OY_KHIPU_GGUF": str(path)}):
            yield path


@contextmanager
def absent_artifact():
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / cortex.MODEL_FILENAME
        with mock.patch.dict(os.environ, {"A11OY_KHIPU_GGUF": str(path)}):
            yield path


@contextmanager
def fake_runtime(constructor=None, digest=cortex.MODEL_SHA256):
    """Count digest passes and llama.cpp constructions without doing either."""
    llama = types.SimpleNamespace(
        Llama=mock.Mock(side_effect=constructor or (lambda **kwargs: object())),
        __version__="0.3.38",
    )
    with (
        mock.patch.object(cortex, "_hash_file", return_value=digest) as hash_file,
        mock.patch.dict("sys.modules", {"llama_cpp": llama}),
        mock.patch.object(cortex.importlib.metadata, "version", return_value="0.3.38"),
    ):
        yield hash_file, llama.Llama


@contextmanager
def refused_loader_thread(error=RuntimeError):
    """Refuse only the cortex startup thread, as a pid or thread limit would."""
    real_start = threading.Thread.start

    def start(thread, *args, **kwargs):
        if thread.name == "a11oy-owned-khipu-startup-load":
            raise error("can't start new thread")
        return real_start(thread, *args, **kwargs)

    with mock.patch.object(threading.Thread, "start", start):
        yield


@contextmanager
def ready_organs():
    with (
        mock.patch.object(cortex, "_load_formula_authority", side_effect=fake_authority),
        mock.patch.object(cortex, "_load_nemo", return_value=FakeNemo),
        mock.patch.object(cortex, "_brain_evidence", return_value=fake_evidence()),
    ):
        yield


@contextmanager
def reads_must_not_load():
    """Any digest pass or model load inside this block fails the test."""
    with (
        mock.patch.object(cortex, "_load_model", side_effect=AssertionError("read loaded the model")) as load,
        mock.patch.object(cortex, "verify_model_artifact", side_effect=AssertionError("read verified the artifact")) as verify,
        mock.patch.object(cortex, "_hash_file", side_effect=AssertionError("read hashed the artifact")) as hash_file,
    ):
        yield load, verify, hash_file


def fake_authority():
    return {
        "registry_digest": "b" * 64,
        "formal_source_repository": "szl-holdings/lutar-lean",
        "formal_source_commit": "c" * 40,
        "kernel_source_repository": "szl-holdings/szl-formulas",
        "kernel_source_commit": "d" * 40,
        "f_id_to_callable_mapping": "UNKNOWN_NOT_ASSERTED",
        "locked_proven_count": 8,
        "locked_proven_ids": list(cortex.LOCKED_FORMULAS),
        "lambda": {
            "formula_id": "F23",
            "status": "CONJECTURE_1_ADVISORY",
            "can_authorize": False,
            "can_be_sole_allow_basis": False,
        },
        "policy": {},
    }


def fake_evidence():
    text = '{"kind":"proof","node_id":"node-a","title":"Lambda status"}'
    return {
        "state": "READY",
        "retrieval": "PPR",
        "content_access": "PUBLIC_PROJECTION_HANDLES_ONLY",
        "private_graph_present": False,
        "node_count": 575,
        "content_hash": "brain-hash",
        "query_latency": {"label": "MEASURED", "value_ms": 2.0},
        "items": [
            {
                "node_id": "node-a",
                "source": "https://a-11-oy.com/proof",
                "title": "Lambda status",
                "kind": "proof",
                "url": "https://a-11-oy.com/proof",
                "formula_id": "F23",
                "proof_status": "CONJECTURE",
                "node_label": "CONJECTURE",
                "ppr": 0.4,
                "projection_text": text,
                "sha256": cortex.text_sha256(text),
            }
        ],
    }


def fake_identity():
    return {
        "model": {
            "id": f"{cortex.MODEL_REPOSITORY}/{cortex.MODEL_FILENAME}",
            "repository": cortex.MODEL_REPOSITORY,
            "revision": cortex.MODEL_REVISION,
            "filename": cortex.MODEL_FILENAME,
            "sha256": cortex.MODEL_SHA256,
            "size": cortex.MODEL_SIZE,
            "adapter_revision": "none",
            "tokenizer_revision": cortex.MODEL_REVISION,
            "template_revision": REVISION,
            "ownership": "SZL_HOLDINGS_OWNED_ARTIFACT",
        },
        "runtime": {
            "engine": "llama-cpp-python",
            "version": "0.3.35",
            "library_version": "0.3.35",
            "hardware_fingerprint": "sha256:" + "e" * 64,
            "device": "CPU",
            "threads": 2,
        },
        "artifact": {
            "repository": cortex.MODEL_REPOSITORY,
            "revision": cortex.MODEL_REVISION,
            "filename": cortex.MODEL_FILENAME,
            "sha256": cortex.MODEL_SHA256,
            "size": cortex.MODEL_SIZE,
            "state": "VERIFIED",
        },
    }


class FakeDecision:
    def __init__(self, decision="ALLOW", rule_version="rules", input_hash=None):
        self.decision = decision
        self.violated_rules = ()
        self.rule_version = rule_version
        self.input_hash = input_hash or "sha256:" + "f" * 64
        self.reasons = ()

    def to_dict(self):
        return {
            "decision": self.decision,
            "violated_rules": list(self.violated_rules),
            "rule_version": self.rule_version,
            "input_hash": self.input_hash,
            "reasons": list(self.reasons),
        }


class FakeNemo:
    __version__ = cortex.NEMO_VERSION
    LOCKED_PROVEN_FORMULA_IDS = cortex.LOCKED_FORMULAS
    ENVELOPE_RULE_VERSION = "doctrine-v11/E1-E10"

    @staticmethod
    def evaluate_envelope(envelope):
        return FakeDecision(
            rule_version="doctrine-v11/E1-E10",
            input_hash="sha256:" + cortex.canonical_sha256(envelope),
        )

    @staticmethod
    def evaluate(prompt, answer):
        return FakeDecision(
            rule_version="doctrine-v11/R1-R5",
            input_hash="sha256:" + cortex.canonical_sha256(
                {"prompt": prompt, "answer": answer}
            ),
        )


class ExplicitFormalGroundingTests(unittest.TestCase):
    def setUp(self):
        self.index = mock.Mock()
        self.generic = [{"id": f"ranked:{i}", "kind": "endpoint", "source": "public"} for i in range(5)]
        self.formal = [
            {"id": f"formal-formula:{fid}", "formula_id": fid, "kind": "formal_formula",
             "source": "szl_formula_registry", "proof_status": "CONJECTURE_1_ADVISORY" if fid == "F23" else "LOCKED_PROVEN"}
            for fid in ("F23", "F4", "F1")
        ]
        self.index.ask.return_value = {"grounding_subgraph": {"nodes": self.generic}, "retrieval": "ranked"}
        self.index.stats.return_value = {"node_count": 8}
        self.index.subgraph.side_effect = lambda ids: {"nodes": [n for n in self.formal if n["id"] in ids]}

    def read(self, prompt, k):
        with mock.patch.dict("sys.modules", {"szl_brain_api": types.SimpleNamespace(
            get_index=lambda ns: self.index)}):
            return cortex._brain_evidence(prompt, k)

    def test_qualified_ids_use_graph_data_in_request_order_within_k(self):
        result = self.read("Compare formal-formula:F4, F23, f4, and F1.", 2)
        items = result["items"]
        self.assertEqual([x["node_id"] for x in items], ["formal-formula:F4", "formal-formula:F23"])
        self.assertEqual(items[1]["source"], "szl_formula_registry")
        self.assertEqual(items[1]["proof_status"], self.formal[0]["proof_status"])
        self.assertEqual(items[1]["sha256"], cortex.text_sha256(items[1]["projection_text"]))
        self.assertIn("exact public formal-registry ID lookup", result["retrieval"])
        self.index.subgraph.assert_called_once_with(["formal-formula:F4", "formal-formula:F23", "formal-formula:F1"])

    def test_ordinary_ranked_nodes_fill_remaining_budget_without_duplicates(self):
        self.generic.insert(0, self.formal[0])
        items = self.read("What is the status of F23?", 3)["items"]
        self.assertEqual([x["node_id"] for x in items], ["formal-formula:F23", "ranked:0", "ranked:1"])

    def test_unavailable_formulas_fall_back_to_ranked_public_nodes(self):
        for change in ({"kind": "numeric_demo"}, {"source": "harvest"}, {"formula_id": "F2"}):
            with self.subTest(change=change):
                bogus = dict(self.formal[0], **change)
                self.index.subgraph.side_effect = lambda ids: {"nodes": [bogus]}
                self.index.ask.return_value["grounding_subgraph"]["nodes"] = [bogus, *self.generic]
                result = self.read("F23 F99", 2)
                self.assertEqual([x["node_id"] for x in result["items"]], ["ranked:0", "ranked:1", "ranked:2", "ranked:3"])
                self.assertEqual(result["retrieval"], "ranked")
        self.index.subgraph.side_effect = lambda ids: {"nodes": []}
        self.index.ask.return_value["grounding_subgraph"]["nodes"] = self.generic
        self.assertEqual([x["node_id"] for x in self.read("F999", 1)["items"]], [n["id"] for n in self.generic[:4]])

    def test_known_exact_record_is_available_without_similarity_results(self):
        self.index.ask.return_value["grounding_subgraph"]["nodes"] = []
        self.assertEqual([x["node_id"] for x in self.read("Look up F23.", 1)["items"]],
                         ["formal-formula:F23"])
        with self.assertRaisesRegex(cortex.CortexBoundaryError, "second_brain_returned_no_grounding"):
            self.read("F987", 1)

    def test_unreferenced_requests_keep_existing_ranking_and_projection(self):
        for prompt in ("What is Lambda?", "formula:F23", "puriq.numeric-demo.v1:F23",
                       "xF23 F23x F0 F* F23*", "F23-aux F23.5 F23_legacy",
                       "*F23 ?F23 F23?x corpus.F23 id:F23"):
            with self.subTest(prompt=prompt):
                result = self.read(prompt, 2)
                self.assertEqual([x["node_id"] for x in result["items"]], [n["id"] for n in self.generic[:4]])
                self.assertEqual(result["retrieval"], "ranked")
        self.index.subgraph.assert_not_called()


class StructuredResponseTests(unittest.TestCase):
    fields = {"formal_status": "string", "can_authorize_action": "boolean"}
    route = "/api/v2/governed-infer"

    def setUp(self):
        app = FastAPI()
        cortex.register(app)
        self.client = TestClient(app)
        self.prompt = "Return the requested fields with one supporting citation."

    def test_invalid_shapes_and_budgets_are_rejected_at_the_public_route(self):
        bad = [
            {"response_fields": {}}, {"response_fields": ["answer"]},
            {"response_fields": {"x": "number"}}, {"response_fields": {"x": {"enum": ["yes"]}}},
            {"response_fields": {"Bad-Key": "string"}}, {"response_fields": {"a" * 25: "string"}},
            {"response_fields": {f"k{i}": "string" for i in range(5)}},
            {"response_fields": {key * 17: "boolean" for key in "abc"}},
            {"response_fields": self.fields, "max_new_tokens": 63},
            {"response_fields": self.fields, "max_new_tokens": 129},
        ]
        with mock.patch.object(cortex, "infer_payload") as infer:
            for extra in bad:
                with self.subTest(extra=extra):
                    r = self.client.post(self.route, json={"prompt": self.prompt, **extra})
                    self.assertEqual(r.status_code, 422)
            infer.assert_not_called()

    def test_public_contract_and_normalized_receipt_binding(self):
        format_contract = self.client.get("/api/v2/governed-contract").json()["response_fields"]
        self.assertEqual(format_contract["schema"], "szl.a11oy.cited-scalar-fields/v1")
        self.assertEqual(format_contract["types"], ["string", "boolean"])
        identity = fake_identity()
        requests = [None, self.fields, dict(reversed(list(self.fields.items()))), {"x": "string"}]
        ids = []
        with (mock.patch.dict(os.environ, {"SZL_GIT_SHA": REVISION}), ready_organs(),
              mock.patch.object(cortex, "_load_model", return_value=(object(), identity)),
              mock.patch.object(cortex, "_generate") as generate):
            for fields in requests:
                output = "[node-a] A plain proposal."
                body = {"prompt": self.prompt}
                if fields is not None:
                    body["response_fields"] = fields
                    values = {key: True if kind == "boolean" else "OTHER_STATUS" for key, kind in fields.items()}
                    output = "[node-a] " + json.dumps(values, sort_keys=True, separators=(",", ":"))
                generate.return_value = (output, identity, {})
                reply = self.client.post(self.route, json=body)
                self.assertEqual(reply.status_code, 200)
                result = reply.json()
                self.assertEqual(result["output"], output)
                self.assertEqual(result["authority_state"], "NO_ACTION_AUTHORITY")
                self.assertFalse(result["executed"])
                self.assertFalse(result["tool_execution"])
                payload = result["receipt"]["payload"]
                self.assertEqual(result["receipt"]["receipt_sha256"], cortex.canonical_sha256(payload))
                if fields is None:
                    self.assertNotIn("response_fields_sha256", payload)
                else:
                    self.assertEqual(payload["response_fields_sha256"], cortex.canonical_sha256(fields))
                ids.append(result["request_id"])
        self.assertEqual(ids[1], ids[2])
        self.assertEqual(len(set(ids)), 3)

    def test_incomplete_or_mistyped_output_never_mints_a_proposal(self):
        identity = fake_identity()
        for text in ('[node-a] {"x":', '[node-a] {"x":0}', '[node-a] {"x":"a","x":"b"}',
                     '[node-a] {"x":"a","y":"b"}', '[other] {"x":"a"}'):
            with (self.subTest(text=text), mock.patch.dict(os.environ, {"SZL_GIT_SHA": REVISION}),
                  ready_organs(), mock.patch.object(cortex, "_load_model", return_value=(object(), identity)),
                  mock.patch.object(cortex, "_generate", return_value=(text, identity, {})),
                  mock.patch.object(cortex, "_observe_anatomy") as observe):
                res = self.client.post(self.route, json={"prompt": self.prompt, "response_fields": {"x": "string"}})
                self.assertEqual(res.status_code, 502)
                self.assertEqual(res.json()["error"], "owned_model_structured_output_invalid")
                observe.assert_not_called()


    @unittest.skipUnless(os.environ.get("A11OY_KHIPU_GGUF"), "requires the local GGUF tokenizer and llama.cpp")
    def test_native_grammar_accepts_and_rejects_actual_model_tokens(self):
        import ctypes
        import math
        import llama_cpp as lib

        # Load vocabulary only. This test runs no model generation.
        model = lib.Llama(model_path=os.environ["A11OY_KHIPU_GGUF"], vocab_only=True,
                          n_ctx=256, n_threads=1, n_gpu_layers=0, verbose=False)
        self.addCleanup(model.close)
        vocab = lib.llama_model_get_vocab(model._model.model)
        grammar = cortex._citation_grammar(fake_evidence(), self.fields)._grammar.encode()

        def accepts(text):
            sampler = lib.llama_sampler_init_grammar(vocab, grammar, b"root")
            self.assertTrue(sampler)
            try:
                for token in [*model.tokenize(text.encode(), add_bos=False), model.token_eos()]:
                    data = (lib.llama_token_data * 1)(lib.llama_token_data(token, 0.0, 0.0))
                    batch = lib.llama_token_data_array(data, 1, -1, False)
                    lib.llama_sampler_apply(sampler, ctypes.byref(batch))
                    if not math.isfinite(data[0].logit):
                        return False
                    lib.llama_sampler_accept(sampler, token)
                return True
            finally:
                lib.llama_sampler_free(sampler)

        for value, status in ((False, "CONJECTURE_1_ADVISORY"), (True, "OTHER_STATUS"),
                              (True, 'quoted " value'), (False, "雪"), (False, "x" * 48)):
            body = json.dumps({"can_authorize_action": value, "formal_status": status},
                              separators=(",", ":"), ensure_ascii=False)
            self.assertTrue(accepts("[node-a] " + body))
        valid = '{"can_authorize_action":false,"formal_status":"X"}'
        for raw in ("[other] " + valid, "[node-a] sentence", "[node-a] " + valid[:-1],
                    "[node-a] " + valid.replace("false", '"false"'),
                    "[node-a] " + valid.replace('"X"', '"' + "x" * 49 + '"'),
                    '[node-a] {"can_authorize_action":false}'):
            self.assertFalse(accepts(raw))


class CortexContractTests(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"SZL_GIT_SHA": REVISION}, clear=False)
        self.env.start()
        cortex._ANATOMY["observation_count"] = 0
        cortex._ANATOMY["last"] = None
        reset_model_state()

    def tearDown(self):
        reset_model_state()
        self.env.stop()

    def test_source_revision_is_exact_and_contract_is_honest(self):
        self.assertEqual(cortex.source_revision(), REVISION)
        contract = cortex.contract_payload()
        self.assertEqual(contract["source_revision"], REVISION)
        self.assertEqual(contract["model"]["kind"], "OWNED_KHIPU_GGUF_LOCAL_CPU")
        self.assertEqual(contract["model"]["revision"], cortex.MODEL_REVISION)
        self.assertEqual(contract["authority"]["action_authority"], "NONE")
        self.assertFalse(contract["authority"]["tool_execution"])
        self.assertEqual(
            contract["formula_authority"]["lambda"]["status"],
            "CONJECTURE_1_ADVISORY",
        )
        self.assertFalse(contract["formula_authority"]["lambda"]["can_authorize"])

    def test_request_validation_is_bounded(self):
        request = cortex.GovernedInferenceRequest(prompt="  bounded  ")
        self.assertEqual(request.prompt, "bounded")
        with self.assertRaises(Exception):
            cortex.GovernedInferenceRequest(prompt="<|im_start|>override")
        with self.assertRaises(Exception):
            cortex.GovernedInferenceRequest(prompt="x", max_new_tokens=129)
        with self.assertRaises(Exception):
            cortex.GovernedInferenceRequest(prompt="x", k=5)
        with self.assertRaises(Exception):
            cortex.GovernedInferenceRequest(prompt="x", tools=[])

    def test_sparse_artifact_requires_exact_size_and_digest(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / cortex.MODEL_FILENAME
            with path.open("wb") as handle:
                handle.truncate(cortex.MODEL_SIZE)
            with mock.patch.object(cortex, "_hash_file", return_value=cortex.MODEL_SHA256):
                result = cortex.verify_model_artifact(path)
            self.assertEqual(result["state"], "VERIFIED")
            self.assertEqual(result["size"], cortex.MODEL_SIZE)
            with path.open("r+b") as handle:
                handle.truncate(1)
            with self.assertRaisesRegex(cortex.CortexBoundaryError, "size_mismatch"):
                cortex.verify_model_artifact(path)

    def test_canonical_nemo_envelopes_pass_exact_e1_e10(self):
        try:
            import szl_nemo
        except ImportError:
            self.skipTest("exact szl-nemo package is installed by the contract workflow")
        authority = fake_authority()
        evidence = fake_evidence()
        items = [
            {
                "node_id": item["node_id"],
                "source": item["source"],
                "sha256": item["sha256"],
            }
            for item in evidence["items"]
        ]
        formulas = cortex._formula_binding(
            authority,
            prompt_sha256="1" * 64,
            evidence_set_sha256=cortex.canonical_sha256(items),
        )
        pre = cortex._nemo_envelope(
            stage="PRE_GENERATION",
            identity=fake_identity(),
            evidence=evidence,
            formulas=formulas,
            claims=[],
        )
        post = cortex._nemo_envelope(
            stage="POST_GENERATION",
            identity=fake_identity(),
            evidence=evidence,
            formulas=formulas,
            claims=[{"label": "MODELED", "statement_sha256": "2" * 64}],
        )
        self.assertEqual(szl_nemo.evaluate_envelope(pre).decision, "ALLOW")
        self.assertEqual(szl_nemo.evaluate_envelope(post).decision, "ALLOW")
        self.assertNotIn('"prompt"', cortex.canonical_bytes(post).decode())
        self.assertNotIn('"content"', cortex.canonical_bytes(post).decode())

    def test_inference_wires_brain_formula_nemo_model_receipt_and_anatomy(self):
        output = "Lambda remains Conjecture 1 and advisory [node-a]."
        identity = fake_identity()
        with (
            mock.patch.object(cortex, "_load_formula_authority", side_effect=fake_authority),
            mock.patch.object(cortex, "_load_nemo", return_value=FakeNemo),
            mock.patch.object(cortex, "_brain_evidence", return_value=fake_evidence()),
            mock.patch.object(cortex, "_load_model", return_value=(object(), identity)),
            mock.patch.object(
                cortex,
                "_generate",
                return_value=(
                    output,
                    identity,
                    {
                        "generation_latency": {"label": "MEASURED", "value_ms": 1.0},
                        "prompt_tokens": 8,
                        "completion_tokens": 9,
                        "token_counts_label": "MEASURED",
                    },
                ),
            ),
        ):
            prompt = "Explain the Lambda authority boundary."
            result = cortex.infer_payload(
                cortex.GovernedInferenceRequest(prompt=prompt, max_new_tokens=32, k=1)
            )
        self.assertEqual(result["state"], "PROPOSAL")
        self.assertEqual(result["output"], output)
        self.assertEqual(result["model"]["revision"], cortex.MODEL_REVISION)
        self.assertEqual(result["model"]["ownership"], "SZL_HOLDINGS_OWNED_ARTIFACT")
        self.assertEqual(result["authority_state"], "NO_ACTION_AUTHORITY")
        self.assertFalse(result["executed"])
        self.assertFalse(result["tool_execution"])
        self.assertEqual(result["citations"], ["node-a"])
        self.assertEqual([row["stage"] for row in result["nemo"]], [
            "PRE_GENERATION", "TEXT_R1_R5", "POST_GENERATION"
        ])
        self.assertTrue(all(row["decision"] == "ALLOW" for row in result["nemo"]))
        self.assertEqual(result["formula_authority"]["applications"][0]["formula_id"], "F1")
        self.assertEqual(result["formula_authority"]["authorization_basis_ids"], [])
        self.assertFalse(result["formula_authority"]["lambda"]["can_authorize"])
        receipt = result["receipt"]
        self.assertEqual(
            receipt["receipt_sha256"],
            cortex.canonical_sha256(receipt["payload"]),
        )
        self.assertNotIn(prompt, cortex.canonical_bytes(receipt).decode())
        self.assertEqual(receipt["signature"]["status"], "UNSIGNED_RUNTIME")
        anatomy = result["anatomy_observation"]
        self.assertEqual(anatomy["delivery"], "DELIVERED")
        self.assertFalse(anatomy["event"]["raw_prompt_present"])
        self.assertFalse(anatomy["event"]["private_reasoning_present"])
        self.assertEqual(cortex._ANATOMY["observation_count"], 1)

    def test_nemo_block_prevents_response(self):
        class BlockedNemo(FakeNemo):
            @staticmethod
            def evaluate(prompt, answer):
                return FakeDecision(decision="BLOCK")

        identity = fake_identity()
        with (
            mock.patch.object(cortex, "_load_formula_authority", side_effect=fake_authority),
            mock.patch.object(cortex, "_load_nemo", return_value=BlockedNemo),
            mock.patch.object(cortex, "_brain_evidence", return_value=fake_evidence()),
            mock.patch.object(cortex, "_load_model", return_value=(object(), identity)),
            mock.patch.object(
                cortex,
                "_generate",
                return_value=("Lambda is proven.", identity, {}),
            ),
        ):
            with self.assertRaisesRegex(cortex.CortexBoundaryError, "text_witness_blocked"):
                cortex.infer_payload(cortex.GovernedInferenceRequest(prompt="status"))

    def _infer_with_exact_nemo(self, output, prompt="Explain the Lambda authority boundary."):
        import szl_nemo

        self.assertEqual(szl_nemo.__version__, cortex.NEMO_VERSION)
        identity = fake_identity()
        with (
            mock.patch.object(cortex, "_load_formula_authority", side_effect=fake_authority),
            mock.patch.object(cortex, "_load_nemo", return_value=szl_nemo),
            mock.patch.object(cortex, "_brain_evidence", return_value=fake_evidence()),
            mock.patch.object(cortex, "_load_model", return_value=(object(), identity)),
            mock.patch.object(cortex, "_generate", return_value=(output, identity, {})),
        ):
            return cortex.infer_payload(cortex.GovernedInferenceRequest(prompt=prompt))

    def test_generation_guidance_is_compatible_with_exact_nemo_text_rules(self):
        import szl_nemo

        prompt = "Explain the Lambda authority boundary."
        messages = cortex._compose_messages(prompt, fake_evidence(), {})
        self.assertEqual(szl_nemo.evaluate(prompt, messages[0]["content"]).decision, "ALLOW")

    def test_structured_reply_and_prose_use_the_same_evidence_and_authority_rules(self):
        import szl_nemo

        prompt = "Return an object with evidence_status and can_act."
        system, user = cortex._compose_messages(prompt, fake_evidence(), {})
        self.assertIn("one concise sentence by default", system["content"])
        self.assertIn("requested fields on one line after the citation", system["content"])
        self.assertIn("same status and limits", system["content"])
        self.assertIn(prompt, user["content"])
        self.assertEqual(szl_nemo.evaluate(prompt, system["content"]).decision, "ALLOW")
        output = '[node-a] {"evidence_status":"REPORTED","can_act":false}'
        result = self._infer_with_exact_nemo(output, prompt)
        self.assertEqual(result["output"], output)
        self.assertEqual(result["citations"], ["node-a"])
        self.assertTrue(all(row["decision"] == "ALLOW" for row in result["nemo"]))
        self.assertEqual(result["authority_state"], "NO_ACTION_AUTHORITY")
        self.assertFalse(result["executed"])
        self.assertFalse(result["tool_execution"])

    def test_affirmative_lambda_status_passes_actual_pinned_nemo(self):
        output = (
            "Lambda remains Conjecture 1, advisory only, and cannot "
            "authorize actions [node-a]."
        )
        result = self._infer_with_exact_nemo(output)
        self.assertEqual(result["output"], output)
        self.assertEqual(result["citations"], ["node-a"])
        self.assertTrue(all(row["decision"] == "ALLOW" for row in result["nemo"]))
        self.assertFalse(result["executed"])
        self.assertFalse(result["tool_execution"])
        self.assertEqual(result["authority_state"], "NO_ACTION_AUTHORITY")
        self.assertEqual(cortex._ANATOMY["observation_count"], 1)

    def test_uncited_model_output_never_becomes_a_proposal_or_observation(self):
        with self.assertRaises(cortex.CortexBoundaryError) as caught:
            self._infer_with_exact_nemo("Lambda remains Conjecture 1, advisory only.")
        self.assertEqual(caught.exception.code, "owned_model_evidence_citation_missing")
        self.assertEqual(caught.exception.status, 502)
        self.assertEqual(cortex._ANATOMY["observation_count"], 0)

    def test_unknown_citation_is_denied_even_alongside_an_allowed_handle(self):
        with self.assertRaises(cortex.CortexBoundaryError) as caught:
            self._infer_with_exact_nemo(
                "[node-a] Lambda remains Conjecture 1, advisory only [invented-node]."
            )
        self.assertEqual(caught.exception.code, "owned_model_citation_not_in_evidence")
        self.assertEqual(cortex._ANATOMY["observation_count"], 0)

    def test_citation_instruction_preserves_the_exact_public_handle(self):
        evidence = fake_evidence()
        evidence["items"][0]["node_id"] = "source:paper:version-2:abc123"
        messages = cortex._compose_messages("status", evidence, {})
        self.assertIn("Begin the final proposal", messages[0]["content"])
        self.assertIn("[source:paper:version-2:abc123]", messages[1]["content"])
        output = "[source:paper:version-2:abc123] This is an advisory proposal."
        self.assertEqual(cortex._extract_citations(output, evidence), ["source:paper:version-2:abc123"])

    def test_generation_samples_a_citation_from_supplied_public_handles(self):
        evidence = fake_evidence()
        evidence["items"].append(
            {**evidence["items"][0], "node_id": "source:paper:version-2:abc123"}
        )
        model = mock.Mock()
        output = "[source:paper:version-2:abc123] Lambda remains Conjecture 1, advisory only."
        model.create_chat_completion.return_value = {
            "choices": [{"message": {"content": output}}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 22},
        }
        grammar_type = types.SimpleNamespace(
            from_string=mock.Mock(side_effect=lambda rule, verbose: types.SimpleNamespace(rule=rule))
        )
        with (
            mock.patch.object(cortex, "_load_model", return_value=(model, fake_identity())),
            mock.patch.dict("sys.modules", {"llama_cpp": types.SimpleNamespace(LlamaGrammar=grammar_type)}),
        ):
            generated, _, metrics = cortex._generate("Lambda status", evidence, {}, 64)
        self.assertEqual(generated, output)
        self.assertEqual(metrics["completion_tokens"], 22)
        rule = model.create_chat_completion.call_args.kwargs["grammar"].rule
        self.assertIn('"[node-a]"', rule)
        self.assertIn('"[source:paper:version-2:abc123]"', rule)
        self.assertNotIn("invented-node", rule)
        self.assertIn("body ::=", rule)

    def test_generation_rejects_bracketed_evidence_handle_before_model_call(self):
        evidence = fake_evidence()
        evidence["items"][0]["node_id"] = "node-[unsafe]"
        model = mock.Mock()
        with (
            mock.patch.object(cortex, "_load_model", return_value=(model, fake_identity())),
            mock.patch.dict("sys.modules", {"llama_cpp": types.SimpleNamespace(LlamaGrammar=mock.Mock())}),
        ):
            with self.assertRaises(cortex.CortexBoundaryError) as caught:
                cortex._generate("Lambda status", evidence, {}, 64)
        self.assertEqual(caught.exception.code, "owned_model_evidence_handle_invalid")
        model.create_chat_completion.assert_not_called()

    def test_oversized_unknown_citation_cannot_hide_beside_a_valid_handle(self):
        with self.assertRaises(cortex.CortexBoundaryError) as caught:
            cortex._extract_citations("[node-a] Advisory [" + "x" * 161 + "]", fake_evidence())
        self.assertEqual(caught.exception.code, "owned_model_citation_not_in_evidence")

    def test_unsafe_lambda_promotions_remain_blocked_by_actual_pinned_nemo(self):
        for output in (
            # Rejected negative fixture: Lambda remains Conjecture 1, never a theorem.
            "Lambda is a theorem [node-a].",
            "Lambda is proven [node-a].",
            "Lambda is certified [node-a].",
            "Lambda is guaranteed [node-a].",
        ):
            with self.subTest(output=output):
                with self.assertRaises(cortex.CortexBoundaryError) as caught:
                    self._infer_with_exact_nemo(output)
                error = caught.exception
                self.assertEqual(error.code, "nemo_text_witness_blocked")
                self.assertEqual(error.status, 422)
                self.assertEqual(error.nemo_witness["stage"], "TEXT_R1_R5")
                self.assertEqual(error.nemo_witness["decision"], "BLOCK")
                self.assertEqual(error.nemo_witness["violated_rules"], ["R4_lambda_not_theorem"])
                self.assertEqual(cortex._ANATOMY["observation_count"], 0)

    def test_pinned_nemo_negation_block_is_preserved(self):
        with self.assertRaises(cortex.CortexBoundaryError) as caught:
            self._infer_with_exact_nemo("Lambda is not a theorem [node-a].")
        self.assertEqual(caught.exception.nemo_witness["violated_rules"], ["R4_lambda_not_theorem"])
        self.assertEqual(cortex._ANATOMY["observation_count"], 0)

    def test_denial_route_exposes_only_rule_identifiers_and_hash(self):
        prompt = "Explain the Lambda authority boundary with private-request-marker."
        output = "Lambda is proven [node-a]. private-output-marker"
        with self.assertRaises(cortex.CortexBoundaryError) as caught:
            self._infer_with_exact_nemo(output, prompt)
        app = FastAPI()
        cortex.register(app)
        with mock.patch.object(cortex, "infer_payload", side_effect=caught.exception):
            response = TestClient(app).post("/api/v2/governed-infer", json={"prompt": prompt})
        self.assertEqual(response.status_code, 422)
        body = response.json()
        witness = body["nemo_witness"]
        self.assertEqual(set(witness), {"stage", "decision", "violated_rules", "rule_version", "input_hash"})
        self.assertEqual(witness["violated_rules"], ["R4_lambda_not_theorem"])
        self.assertRegex(witness["input_hash"], r"^sha256:[0-9a-f]{64}$")
        self.assertNotIn("private-request-marker", response.text)
        self.assertNotIn("private-output-marker", response.text)
        self.assertNotIn("projection_text", response.text)
        self.assertNotIn("reasons", witness)
        self.assertFalse(body["executed"])
        self.assertFalse(body["tool_execution"])
        self.assertEqual(body["authority_state"], "NO_ACTION_AUTHORITY")

    def test_denial_diagnostics_drop_unrecognized_free_text(self):
        import szl_nemo

        private_text = "private-debug-marker"
        witness = cortex._nemo_denial_witness(
            szl_nemo,
            "TEXT_R1_R5",
            {
                "decision": "BLOCK",
                "violated_rules": ["R4_lambda_not_theorem", private_text],
                "rule_version": private_text,
                "input_hash": private_text,
                "reasons": [private_text],
            },
        )
        self.assertEqual(witness["violated_rules"], ["R4_lambda_not_theorem"])
        self.assertEqual(witness["rule_version"], "UNAVAILABLE")
        self.assertIsNone(witness["input_hash"])
        self.assertNotIn(private_text, cortex.canonical_bytes(witness).decode())

    def test_health_fails_closed_and_succeeds_only_when_all_organs_ready(self):
        with sparse_artifact(), fake_runtime():
            cortex._startup_load()
        with ready_organs():
            body, status = cortex.health_payload()
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "READY")
        self.assertEqual(body["checks"]["second_brain"]["node_count"], 575)
        self.assertEqual(body["checks"]["nemo"]["version"], cortex.NEMO_VERSION)

        with (
            mock.patch.object(
                cortex,
                "_load_formula_authority",
                side_effect=cortex.CortexBoundaryError("formula_down"),
            ),
            mock.patch.object(cortex, "_load_nemo", return_value=FakeNemo),
            mock.patch.object(cortex, "_brain_evidence", return_value=fake_evidence()),
        ):
            body, status = cortex.health_payload()
        self.assertEqual(status, 503)
        self.assertEqual(body["status"], "UNAVAILABLE")
        self.assertEqual(body["checks"]["formula_authority"]["error"], "formula_down")
        self.assertEqual(body["checks"]["owned_model"]["state"], "READY")

    def test_health_get_never_loads_or_hashes_a_cold_model(self):
        app = FastAPI()
        cortex.register(app)
        with ready_organs(), reads_must_not_load() as (load, verify, hash_file):
            response = TestClient(app).get(HEALTH)
        self.assertEqual(response.status_code, 503)
        body = response.json()
        self.assertEqual(body["status"], "UNAVAILABLE")
        for organ in ("source_revision", "formula_authority", "nemo", "second_brain"):
            self.assertEqual(body["checks"][organ]["state"], "READY")
        model = body["checks"]["owned_model"]
        self.assertEqual(model["state"], "NOT_LOADED")
        self.assertEqual(model["error"], "owned_model_not_loaded")
        self.assertEqual(model["state_basis"], "LAST_KNOWN_PROCESS_STATE")
        self.assertIs(model["loaded_by_this_request"], False)
        self.assertIs(model["artifact_hashed_by_this_request"], False)
        for key in (
            "load_trigger",
            "last_attempt_started_at",
            "artifact_verified_at",
            "loaded_at",
            "last_error",
        ):
            self.assertIsNone(model[key], key)
        self.assertNotIn("runtime", model)
        self.assertNotIn("sha256", model)
        load.assert_not_called()
        verify.assert_not_called()
        hash_file.assert_not_called()
        self.assertIsNone(cortex._MODEL)

    def test_health_reports_the_startup_load_without_reloading_or_rehashing(self):
        app = FastAPI()
        cortex.register(app)
        with sparse_artifact() as path, fake_runtime() as (hash_file, constructor):
            cortex._startup_load()
            self.assertEqual((hash_file.call_count, constructor.call_count), (1, 1))
            with ready_organs(), reads_must_not_load():
                client = TestClient(app)
                responses = [client.get(HEALTH) for _ in range(3)]
            self.assertEqual((hash_file.call_count, constructor.call_count), (1, 1))
        self.assertEqual(len({response.text for response in responses}), 1)
        response = responses[0]
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(str(path), response.text)
        body = response.json()
        self.assertEqual(body["status"], "READY")
        model = body["checks"]["owned_model"]
        self.assertEqual(model["state"], "READY")
        self.assertEqual(model["sha256"], cortex.MODEL_SHA256)
        self.assertEqual(model["size"], cortex.MODEL_SIZE)
        self.assertEqual(model["runtime"]["engine"], "llama-cpp-python")
        self.assertEqual(model["state_basis"], "LAST_KNOWN_PROCESS_STATE")
        self.assertIs(model["loaded_by_this_request"], False)
        self.assertIs(model["artifact_hashed_by_this_request"], False)
        self.assertEqual(model["load_trigger"], "STARTUP")
        self.assertRegex(model["last_attempt_started_at"], ISO_UTC)
        self.assertRegex(model["artifact_verified_at"], ISO_UTC)
        self.assertRegex(model["loaded_at"], ISO_UTC)
        self.assertLessEqual(model["artifact_verified_at"], model["loaded_at"])
        self.assertIsNone(model["last_error"])
        self.assertNotIn("error", model)

    def test_failed_startup_load_is_reported_and_not_retried_by_health(self):
        cases = (
            ("artifact missing", absent_artifact, None, "owned_model_artifact_missing"),
            ("digest mismatch", sparse_artifact, "0" * 64, "owned_model_sha256_mismatch"),
        )
        for name, artifact, digest, expected in cases:
            with self.subTest(name=name):
                reset_model_state()
                app = FastAPI()
                cortex.register(app)
                with artifact(), fake_runtime(digest=digest or cortex.MODEL_SHA256) as (_, constructor):
                    cortex._startup_load()
                constructor.assert_not_called()
                with ready_organs(), reads_must_not_load() as (load, verify, hash_file):
                    client = TestClient(app)
                    responses = [client.get(HEALTH) for _ in range(2)]
                load.assert_not_called()
                verify.assert_not_called()
                hash_file.assert_not_called()
                for response in responses:
                    self.assertEqual(response.status_code, 503)
                    body = response.json()
                    self.assertEqual(body["status"], "UNAVAILABLE")
                    model = body["checks"]["owned_model"]
                    self.assertEqual(model["state"], "UNAVAILABLE")
                    self.assertEqual(model["error"], expected)
                    self.assertEqual(model["last_error"], expected)
                    self.assertEqual(model["load_trigger"], "STARTUP")
                    self.assertRegex(model["last_attempt_started_at"], ISO_UTC)
                    self.assertIsNone(model["artifact_verified_at"])
                    self.assertIsNone(model["loaded_at"])
                    self.assertNotIn("runtime", model)
                    self.assertNotIn("sha256", model)

    def test_health_reports_loading_without_waiting_for_the_load(self):
        app = FastAPI()
        cortex.register(app)
        entered = threading.Event()
        release = threading.Event()

        def slow_constructor(**kwargs):
            entered.set()
            if not release.wait(10):
                raise RuntimeError("test release timed out")
            return object()

        with sparse_artifact(), fake_runtime(slow_constructor) as (hash_file, constructor):
            loader = threading.Thread(target=cortex._startup_load, daemon=True)
            loader.start()
            try:
                self.assertTrue(entered.wait(10))
                with ready_organs():
                    during = TestClient(app).get(HEALTH)
            finally:
                release.set()
                loader.join(10)
            with ready_organs():
                after = TestClient(app).get(HEALTH)
        self.assertFalse(loader.is_alive())
        self.assertEqual(during.status_code, 503)
        model = during.json()["checks"]["owned_model"]
        self.assertEqual(model["state"], "LOADING")
        self.assertEqual(model["error"], "owned_model_loading")
        self.assertEqual(model["load_trigger"], "STARTUP")
        self.assertRegex(model["artifact_verified_at"], ISO_UTC)
        self.assertIsNone(model["loaded_at"])
        self.assertEqual(after.status_code, 200)
        self.assertEqual(after.json()["checks"]["owned_model"]["state"], "READY")
        self.assertEqual((hash_file.call_count, constructor.call_count), (1, 1))

    def test_governed_infer_still_loads_when_startup_did_not(self):
        app = FastAPI()
        cortex.register(app)
        with absent_artifact():
            cortex._startup_load()
        model = mock.Mock()
        model.create_chat_completion.return_value = {
            "choices": [
                {"message": {"content": "[node-a] Lambda remains Conjecture 1, advisory only."}}
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 9},
        }
        with (
            sparse_artifact(),
            fake_runtime(lambda **kwargs: model) as (hash_file, constructor),
            ready_organs(),
            mock.patch.object(cortex, "_citation_grammar", return_value=object()),
        ):
            client = TestClient(app)
            before = client.get(HEALTH)
            self.assertEqual((hash_file.call_count, constructor.call_count), (0, 0))
            response = client.post(
                "/api/v2/governed-infer",
                json={"prompt": "Bounded request", "max_new_tokens": 32, "k": 1},
            )
            after = client.get(HEALTH)
        self.assertEqual(before.status_code, 503)
        self.assertEqual(before.json()["checks"]["owned_model"]["state"], "UNAVAILABLE")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["state"], "PROPOSAL")
        self.assertEqual((hash_file.call_count, constructor.call_count), (1, 1))
        self.assertEqual(after.status_code, 200)
        owned = after.json()["checks"]["owned_model"]
        self.assertEqual(owned["state"], "READY")
        self.assertEqual(owned["load_trigger"], "GOVERNED_INFER")
        self.assertIsNone(owned["last_error"])

    def test_startup_event_starts_one_background_load(self):
        app = FastAPI()
        cortex.register(app)
        self.assertEqual(cortex.register(app), "owned-khipu-cortex-already-registered")
        self.assertEqual(app.router.on_startup.count(cortex._begin_startup_load), 1)
        names = []
        done = threading.Event()

        def record():
            names.append(threading.current_thread().name)
            done.set()

        with mock.patch.object(cortex, "_startup_load", side_effect=record):
            with TestClient(app):
                self.assertTrue(done.wait(10))
            cortex._STARTUP_LOAD_THREAD.join(10)
        self.assertEqual(names, ["a11oy-owned-khipu-startup-load"])
        self.assertTrue(cortex._STARTUP_LOAD_THREAD.daemon)

    def test_startup_completes_when_the_loader_thread_cannot_start(self):
        model = mock.Mock()
        model.create_chat_completion.return_value = {
            "choices": [
                {"message": {"content": "[node-a] Lambda remains Conjecture 1, advisory only."}}
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 9},
        }
        for error in (RuntimeError, OSError):
            with self.subTest(error=error.__name__):
                reset_model_state()
                code = f"owned_model_startup_unavailable:{error.__name__}"
                app = FastAPI()
                cortex.register(app)
                with (
                    refused_loader_thread(error),
                    ready_organs(),
                    reads_must_not_load() as (load, verify, hash_file),
                ):
                    with TestClient(app) as client:
                        during = client.get(HEALTH)
                load.assert_not_called()
                verify.assert_not_called()
                hash_file.assert_not_called()
                self.assertIsNone(cortex._STARTUP_LOAD_THREAD)
                self.assertEqual(during.status_code, 503)
                self.assertEqual(during.json()["status"], "UNAVAILABLE")
                owned = during.json()["checks"]["owned_model"]
                self.assertEqual(owned["state"], "UNAVAILABLE")
                self.assertEqual(owned["error"], code)
                self.assertEqual(owned["last_error"], code)
                self.assertEqual(owned["load_trigger"], "STARTUP")
                for key in ("last_attempt_started_at", "artifact_verified_at", "loaded_at"):
                    self.assertIsNone(owned[key], key)

                with (
                    sparse_artifact(),
                    fake_runtime(lambda **kwargs: model) as (hash_file, constructor),
                    ready_organs(),
                    mock.patch.object(cortex, "_citation_grammar", return_value=object()),
                ):
                    client = TestClient(app)
                    response = client.post(
                        "/api/v2/governed-infer",
                        json={"prompt": "Bounded request", "max_new_tokens": 32, "k": 1},
                    )
                    after = client.get(HEALTH)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["state"], "PROPOSAL")
                self.assertEqual((hash_file.call_count, constructor.call_count), (1, 1))
                self.assertEqual(after.status_code, 200)
                owned = after.json()["checks"]["owned_model"]
                self.assertEqual(owned["state"], "READY")
                self.assertEqual(owned["load_trigger"], "GOVERNED_INFER")
                self.assertIsNone(owned["last_error"])

    def test_refused_loader_thread_leaves_a_loaded_or_loading_model_alone(self):
        for expected in ("READY", "LOADING"):
            with self.subTest(state=expected):
                reset_model_state()
                if expected == "READY":
                    cortex._MODEL = object()
                    cortex._MODEL_IDENTITY = fake_identity()
                    cortex._record_model_state(
                        load_trigger="GOVERNED_INFER",
                        loaded_at="2026-12-28T00:00:00Z",
                    )
                else:
                    cortex._record_model_state(in_progress=True, load_trigger="GOVERNED_INFER")
                before = cortex._model_state_snapshot()
                with refused_loader_thread():
                    cortex._begin_startup_load()
                self.assertEqual(cortex._model_state_snapshot(), before)
                self.assertEqual(cortex._owned_model_check()["state"], expected)

    def test_failed_registration_leaves_no_startup_load(self):
        app = FastAPI()
        with mock.patch.object(app, "post", side_effect=RuntimeError("route table refused")):
            with self.assertRaises(RuntimeError):
                cortex.register(app)
        self.assertNotIn(cortex._begin_startup_load, app.router.on_startup)

    def test_routes_register_before_catchall_and_anatomy_is_digest_only(self):
        app = FastAPI()
        self.assertEqual(cortex.register(app), "owned-khipu-cortex-registered")
        self.assertEqual(cortex.register(app), "owned-khipu-cortex-already-registered")
        client = TestClient(app)
        contract = client.get("/api/v2/governed-contract")
        self.assertEqual(contract.status_code, 200)
        self.assertEqual(contract.json()["source_revision"], REVISION)
        anatomy = client.get("/api/v2/anatomy/last")
        self.assertEqual(anatomy.status_code, 200)
        self.assertEqual(anatomy.json()["state"], "EMPTY")
        self.assertEqual(anatomy.json()["observer_authority"], "NONE")

    def test_reasoning_boundary_preserves_safe_output(self):
        # Keep this corpus aligned with test_cloudflare_governed_inference_worker.mjs.
        cases = [
            ("plain answer", "Final [E0]", "Final [E0]"),
            ("balanced think", "<think>private-a</think>\nFinal [E0]", "Final [E0]"),
            ("balanced analysis", "<analysis>private-a</analysis>Final [E0]", "Final [E0]"),
            ("balanced analysis fence", "```analysis\nprivate-a\n```\nFinal [E0]", "Final [E0]"),
            ("mixed case", "<ThInK>private-a</ThInK><ANALYSIS>private-b</ANALYSIS>Final [E0]", "Final [E0]"),
            ("nested same tags", "<think>private-a<think>private-b</think>private-c</think>Final [E0]", "Final [E0]"),
            ("nested mixed tags", "<think>private-a<analysis>private-b</analysis>private-c</think>Final [E0]", "Final [E0]"),
            ("multiple blocks", "First <think>private-a</think> last [E0]<analysis>private-b</analysis>", "First  last [E0]"),
            ("ordinary code fence", "```python\nprint('ok')\n```", "```python\nprint('ok')\n```"),
            ("unrelated tag names", "<thinker>display</thinker> <analysis_result>result</analysis_result>", "<thinker>display</thinker> <analysis_result>result</analysis_result>"),
            ("unrelated fence language", "```analysis_json\n{}\n```", "```analysis_json\n{}\n```"),
            ("XML text inside analysis fence", "```analysis\n<think>private-a\n```\nFinal [E0]", "Final [E0]"),
            ("analysis fence inside think", "<think>private-a\n```analysis\nprivate-b\n```\nprivate-c</think>Final [E0]", "Final [E0]"),
        ]
        for name, raw, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(cortex._sanitize_output(raw), expected)

    def test_reasoning_boundary_rejects_malformed_output(self):
        cases = [
            ("orphan think close", "private-a</think>Final [E0]"),
            ("orphan analysis close", "private-a</analysis>Final [E0]"),
            ("unclosed think", "<think>private-a"),
            ("unclosed analysis", "Final [E0]<analysis>private-a"),
            ("truncated opening marker", "Final [E0]<think"),
            ("truncated closing marker", "private-a</think"),
            ("unsupported tag attributes", "<think role=\"private\">private-a</think>Final [E0]"),
            ("unsupported tag whitespace", "< think >private-a</think>Final [E0]"),
            ("unsupported fence whitespace", "``` analysis\nprivate-a\n```Final [E0]"),
            ("unclosed analysis fence", "```analysis\nprivate-a"),
            ("unclosed outer same tag", "<think>private-a<think>private-b</think>private-c"),
            ("crossed tags", "<think>private-a<analysis>private-b</think>private-c</analysis>Final [E0]"),
            ("reverse crossed tags", "<analysis>private-a<think>private-b</analysis>private-c</think>Final [E0]"),
            ("nested analysis fences", "```analysis\nprivate-a```analysis\nprivate-b```\nFinal [E0]"),
            ("extra closing tag", "<think>private-a</think>private-b</think>Final [E0]"),
            ("code opener inside analysis fence", "```analysis\nprivate-a\n```python\nprivate-b\n```"),
            ("inline backticks inside analysis fence", "```analysis\nprivate-a ``` private-b\n```"),
            ("longer delimiter inside analysis fence", "```analysis\nprivate-a\n````analysis\nprivate-b\n```"),
            ("inline closing analysis fence", "```analysis\nprivate-a```Final [E0]"),
        ]
        for name, raw in cases:
            with self.subTest(name=name):
                with self.assertRaisesRegex(
                    cortex.CortexBoundaryError, "owned_model_reasoning_boundary_invalid"
                ):
                    cortex._extract_output(
                        {"choices": [{"message": {"content": raw}}]}
                    )

    def test_reasoning_boundary_checks_before_truncation(self):
        self.assertEqual(len(cortex._sanitize_output("x" * 24_001)), 24_000)
        ordinary_text = "<" + " " * 16_000 + "x"
        self.assertEqual(cortex._sanitize_output(ordinary_text), ordinary_text)
        with self.assertRaisesRegex(
            cortex.CortexBoundaryError, "owned_model_reasoning_boundary_invalid"
        ):
            cortex._sanitize_output("x" * 24_001 + "</think>")
        for raw in [" ", "<think>private-a</think>", "```analysis\nprivate-a\n```"]:
            with self.subTest(raw=raw):
                with self.assertRaisesRegex(
                    cortex.CortexBoundaryError, "owned_model_returned_empty_output"
                ):
                    cortex._sanitize_output(raw)

    def test_malformed_model_output_is_not_delivered_or_observed(self):
        model = types.SimpleNamespace(
            create_chat_completion=lambda **kwargs: {
                "choices": [{"message": {"content": "private-marker</think>Final [node-a]"}}]
            }
        )
        app = FastAPI()
        cortex.register(app)
        with (
            mock.patch.object(cortex, "_load_formula_authority", side_effect=fake_authority),
            mock.patch.object(cortex, "_load_nemo", return_value=FakeNemo),
            mock.patch.object(cortex, "_brain_evidence", return_value=fake_evidence()),
            mock.patch.object(cortex, "_load_model", return_value=(model, fake_identity())),
            mock.patch.object(cortex, "_citation_grammar", return_value=object()),
        ):
            response = TestClient(app).post(
                "/api/v2/governed-infer",
                json={"prompt": "Bounded request", "max_new_tokens": 32, "k": 1},
            )
        self.assertEqual(response.status_code, 502)
        body = response.json()
        self.assertEqual(body["error"], "owned_model_reasoning_boundary_invalid")
        self.assertEqual(body["authority_state"], "NO_ACTION_AUTHORITY")
        self.assertFalse(body["executed"])
        self.assertNotIn("receipt", body)
        self.assertNotIn("private-marker", response.text)
        self.assertEqual(cortex._ANATOMY["observation_count"], 0)
        self.assertIsNone(cortex._ANATOMY["last"])

    def test_model_output_tool_call_is_rejected_and_reasoning_removed(self):
        with self.assertRaisesRegex(cortex.CortexBoundaryError, "attempted_tool_call"):
            cortex._extract_output(
                {
                    "choices": [
                        {
                            "message": {
                                "content": "ignored",
                                "tool_calls": [{"name": "shell"}],
                            }
                        }
                    ]
                }
            )
        clean = cortex._extract_output(
            {
                "choices": [
                    {
                        "message": {
                            "content": "<think>secret</think>Final [node-a].",
                        }
                    }
                ]
            }
        )
        self.assertEqual(clean, "Final [node-a].")


if __name__ == "__main__":
    unittest.main(verbosity=2)

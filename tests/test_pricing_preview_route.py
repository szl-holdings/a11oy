# SPDX-License-Identifier: Apache-2.0
import ast
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from routers.pricing_preview import CARD, ROOT, ROUTE, create_pricing_router


class PricingOriginTests(unittest.TestCase):
    @staticmethod
    def client(card_path=None):
        app = FastAPI()
        app.include_router(create_pricing_router(card_path))

        @app.api_route("/api/a11oy/{path:path}", methods=["GET", "HEAD", "POST"])
        def proxy(path: str):
            return JSONResponse({"proxy_path": path}, status_code=404)

        return TestClient(app, follow_redirects=False)

    def test_get_exact_canonical_bytes_for_both_paths(self):
        with self.client() as client:
            for path in (ROUTE, ROUTE + "/"):
                with self.subTest(path=path):
                    result = client.get(path)
                    self.assertEqual(result.status_code, 200)
                    self.assertEqual(result.content, (ROOT / CARD).read_bytes())
                    self.assertEqual(result.headers["content-type"], "application/json")
                    self.assertEqual(result.headers["cache-control"], "no-store")

    def test_head_has_get_length_and_no_body(self):
        with self.client() as client:
            for path in (ROUTE, ROUTE + "/"):
                with self.subTest(path=path):
                    response = client.head(path)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.content, b"")
                    self.assertEqual(int(response.headers["content-length"]), len(client.get(path).content))

    def test_post_and_unrelated_routes_still_reach_proxy(self):
        with self.client() as client:
            for method, path, proxy_path in (
                ("POST", ROUTE, "v1/pricing"),
                ("POST", ROUTE + "/", "v1/pricing/"),
                ("GET", "/api/a11oy/v1/unrelated", "v1/unrelated"),
            ):
                with self.subTest(path=path):
                    response = client.request(method, path)
                    self.assertEqual(response.status_code, 404)
                    self.assertEqual(response.json(), {"proxy_path": proxy_path})

    def test_missing_artifact_fails_closed(self):
        with TemporaryDirectory() as directory, self.client(Path(directory) / "absent.json") as client:
            response = client.get(ROUTE)
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json(), {"state": "UNAVAILABLE"})
            self.assertEqual(response.headers["cache-control"], "no-store")

    def test_entrypoint_registers_before_proxy_and_docker_copies_asset(self):
        tree = ast.parse((ROOT / "serve.py").read_text(encoding="utf-8"))
        registration = [
            index for index, node in enumerate(tree.body)
            if isinstance(node, ast.Expr)
            and ast.unparse(node.value) == "app.include_router(_create_pricing_router())"
        ]
        proxy = [
            index for index, node in enumerate(tree.body)
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "api_proxy"
        ]
        self.assertEqual(len(registration), 1)
        self.assertEqual(len(proxy), 1)
        self.assertLess(registration[0], proxy[0])
        self.assertTrue(any(
            line.startswith("COPY ") and CARD.as_posix() in line and line.endswith("./static/.well-known/")
            for line in (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines()
        ))


if __name__ == "__main__":
    unittest.main()

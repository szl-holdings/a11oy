"""Guard the source-derived HF publication set against API-contract omission."""
from pathlib import Path
import shlex
import unittest

ROOT = Path(__file__).resolve().parents[1]
API_CONTRACT = "docs/api-contract.md"


def docs_copy_sources(dockerfile: str) -> list[str]:
    """Collect explicit sources on the current Dockerfile's docs COPY lines."""
    sources: list[str] = []
    for raw in dockerfile.splitlines():
        line = raw.strip()
        if not line.upper().startswith("COPY "):
            continue
        parts = shlex.split(line)
        if len(parts) < 3 or any(p.startswith("--from=") for p in parts[1:]):
            continue
        if parts[-1] in ("./docs/", "/app/docs/"):
            sources.extend(p for p in parts[1:-1] if not p.startswith("--"))
    return sources


class ApiContractPublicationTest(unittest.TestCase):
    def setUp(self):
        self.dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    def test_api_contract_is_selected_for_publication(self):
        self.assertTrue((ROOT / API_CONTRACT).is_file())
        self.assertEqual(1, docs_copy_sources(self.dockerfile).count(API_CONTRACT))

    def test_missing_copy_source_negative_control(self):
        source_token = f" {API_CONTRACT} ./docs/"
        self.assertEqual(1, self.dockerfile.count(source_token))
        omitted = self.dockerfile.replace(source_token, " ./docs/", 1)
        self.assertNotIn(API_CONTRACT, docs_copy_sources(omitted))


if __name__ == "__main__":
    unittest.main()

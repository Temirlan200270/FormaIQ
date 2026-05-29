import os
import unittest

from formaiq.secrets import bootstrap_secrets


class SecretsBootstrapTests(unittest.TestCase):
    def setUp(self) -> None:
        self._original = {key: os.environ.get(key) for key in ("OPENAI_API_KEY", "GEMINI_API_KEY")}

    def tearDown(self) -> None:
        for key, value in self._original.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_bootstrap_secrets_sets_missing_env_from_mapping(self) -> None:
        os.environ.pop("OPENAI_API_KEY", None)
        os.environ.pop("GEMINI_API_KEY", None)

        bootstrap_secrets(
            {
                "OPENAI_API_KEY": "sk-test",
                "GEMINI_API_KEY": "gem-test",
            }
        )

        self.assertEqual(os.environ.get("OPENAI_API_KEY"), "sk-test")
        self.assertEqual(os.environ.get("GEMINI_API_KEY"), "gem-test")

    def test_bootstrap_secrets_does_not_override_existing_env(self) -> None:
        os.environ["OPENAI_API_KEY"] = "existing"

        bootstrap_secrets({"OPENAI_API_KEY": "sk-new"})

        self.assertEqual(os.environ.get("OPENAI_API_KEY"), "existing")

if __name__ == "__main__":
    unittest.main()

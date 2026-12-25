import unittest

from app.prompts import LLMPrompts


class PromptContractTests(unittest.TestCase):
    def test_every_declared_prompt_has_a_description(self):
        expected = {
            "summarization", "code_generation", "question_answering", "reasoning",
            "chat_summary", "grounded_answer", "safety_review", "compress_context", "rerank",
        }
        self.assertEqual(set(LLMPrompts.get_all_templates()), expected)

    def test_safety_prompt_requires_json_only(self):
        prompt = LLMPrompts.safety_review("answer")
        self.assertIn("valid JSON", prompt)
        self.assertIn("text outside", prompt.lower())

    def test_compressor_and_reranker_cannot_answer_the_question(self):
        compressor = LLMPrompts.compress_context("question", "[1] evidence", 1000)
        reranker = LLMPrompts.rerank("question", "[1] evidence")

        self.assertIn("do not answer the question", compressor.lower())
        self.assertIn("answer the question", reranker.lower())
        self.assertIn("one label per line", reranker)


if __name__ == "__main__":
    unittest.main()

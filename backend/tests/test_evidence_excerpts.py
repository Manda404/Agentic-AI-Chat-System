"""The passage that answers the question must reach the writer, wherever it sits in its chunk."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.agents.context_compression_agent import ContextCompressionAgent
from app.models.chat_models import ChatRequest, SearchResult
from app.workflows.chat_workflow import ChatWorkflow

KEY = "The penalty clause equals 42000 euros."


def passage(position):
    return " ".join(["Neutral filler sentence here."] * position + [KEY] + ["Other tail words."] * 60)


class ExcerptTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.agent = ContextCompressionAgent(None)
        self.terms = self.agent._terms("penalty clause euros")

    def test_relevant_sentence_survives_at_any_position(self):
        for position in (0, 10, 30, 100):
            for budget in (450, 900):
                with self.subTest(position=position, budget=budget):
                    text = self.agent._select_evidence(passage(position), self.terms, budget)
                    self.assertIn(KEY, text)
                    self.assertLessEqual(len(text), budget)

    def test_unpunctuated_text_keeps_the_relevant_part(self):
        text = self.agent._select_evidence("filler word " * 200 + "penalty clause 42000 euros " + "tail word " * 200, self.terms, 450)
        self.assertIn("42000", text)
        self.assertLessEqual(len(text), 450)

    def test_excerpt_keeps_reading_order_and_handles_no_match_or_budget(self):
        text = "Penalty applies first. " + "Filler sentence. " * 60 + "The penalty clause equals 5 euros."
        self.assertEqual(self.agent._select_evidence(text, self.terms, 100),
                         "Penalty applies first. The penalty clause equals 5 euros.")
        self.assertTrue(self.agent._select_evidence(passage(50), {"absent"}, 100).startswith("Neutral"))
        self.assertEqual(self.agent._select_evidence(text, self.terms, 0), "")

    async def evidence_for(self, second_action, question="penalty clause euros?"):
        documents = [SearchResult(document_id=f"d{i}", title=f"T{i}", snippet=passage(80) if i < 3 else f"Other text {i}.",
                                  score=1, source="s", file_name="f") for i in range(1, 6)]
        documents[1].snippet += " Second version."
        search = SimpleNamespace(index_name="x", collection=None, search=AsyncMock(return_value=documents),
                                 get_passage=AsyncMock(side_effect=lambda key, owner_id=None: next(d for d in documents if d.document_id == key)))
        llm = SimpleNamespace(generate=AsyncMock(side_effect=[
            '{"action":"search","query":"penalty clause euros"}', json.dumps(second_action), "42000 euros [1]."]))
        offline = SimpleNamespace(embed_query=AsyncMock(side_effect=RuntimeError()), embed_texts=AsyncMock(side_effect=RuntimeError()))
        memory = SimpleNamespace(get_messages=AsyncMock(return_value=[]), append_message=AsyncMock())
        workflow = ChatWorkflow(memory_service=memory, search_service=search, llm_service=llm, embedding_service=offline, strategy="specialist")
        await workflow.run(ChatRequest(message=question, mode="documents"), user_id="alice")
        prompt = llm.generate.await_args_list[-1].kwargs["prompt"]
        return {item["id"]: item["text"] for item in json.loads(prompt.split("DATA:\n", 1)[1])["evidence"]}

    async def test_finish_read_and_compare_all_give_the_answer_to_the_writer(self):
        for action in ({"action": "finish"}, {"action": "read", "passage_ids": ["d1"]},
                       {"action": "compare", "passage_ids": ["d1", "d2"]}):
            with self.subTest(action=action["action"]):
                self.assertIn(KEY, (await self.evidence_for(action))["d1"])

    async def test_read_uses_the_search_query_when_the_question_is_in_another_language(self):
        evidence = await self.evidence_for({"action": "read", "passage_ids": ["d1"]}, "Combien coûte une rupture anticipée ?")
        self.assertIn(KEY, evidence["d1"])


if __name__ == "__main__":
    unittest.main()

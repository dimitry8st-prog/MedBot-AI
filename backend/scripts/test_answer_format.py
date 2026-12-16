"""Юнит-тесты формата и мета-вопросов (без сети)."""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.core.web_search import WebHit, build_search_queries  # noqa: E402
from app.services.ask_service import (  # noqa: E402
    DISCLAIMER,
    GENERAL_SOURCE,
    ensure_numbered_bold_paragraphs,
    finalize_medical_answer,
)
from app.services.meta_response import is_meta_question  # noqa: E402


def test_ensure_numbered_bold():
    raw = """### Методы:
- tip a
- tip b
"""
    out = ensure_numbered_bold_paragraphs(raw)
    assert "1. *" in out
    assert "###" not in out


def test_finalize_order_source_then_disclaimer():
    raw = "*Насморк*\n\n1. *Симптомы.* Заложенность."
    out = finalize_medical_answer(raw, GENERAL_SOURCE)
    assert out.index("*Источник:*") < out.index(DISCLAIMER)
    assert "не заменяет консультацию врача" in DISCLAIMER
    assert "профессиональная диагностика" in DISCLAIMER


def test_strips_not_found_phrase():
    raw = "*Тема*\n\n1. *Итог.* Информация не найдена в статьях, см. ниже."
    out = finalize_medical_answer(raw, GENERAL_SOURCE)
    assert "Информация не найдена" not in out
    assert "Недостаточно проверяемых источников" in out
    assert "см. рекомендации ниже" not in out


def test_meta_semantic():
    assert is_meta_question("Расскажи о себе пожалуйста")
    assert is_meta_question("для чего ты нужен?")
    assert is_meta_question("/start")
    assert not is_meta_question("лечение насморка")


def test_build_queries_multilang():
    qs = build_search_queries("насморк")
    assert 3 <= len(qs) <= 4


if __name__ == "__main__":
    test_ensure_numbered_bold()
    test_finalize_order_source_then_disclaimer()
    test_strips_not_found_phrase()
    test_meta_semantic()
    test_build_queries_multilang()
    print("ok")


def test_no_generation_or_raw_logs_without_sources(monkeypatch, caplog):
    import logging
    from unittest.mock import Mock
    from app.services import ask_service as service

    rag = Mock()
    rag.search_and_rerank.return_value = []
    client = Mock(side_effect=AssertionError("unexpected model initialization"))
    monkeypatch.setattr(service, "get_rag_engine", lambda: rag)
    monkeypatch.setattr(service, "get_gigachat_client", client)
    search = Mock(return_value=service.DeepWebSearchResult(hits=[], attempted_queries=[], found=False))
    monkeypatch.setattr(service, "deep_medical_web_search", search)
    with caplog.at_level(logging.INFO):
        result = service.ask("боль в груди synthetic-private-marker")
    search.assert_called_once()
    client.assert_not_called()
    assert result.sources == []
    assert result.source_origin == "insufficient_evidence"
    assert "экстренной" in result.answer
    assert "synthetic-private-marker" not in caplog.text

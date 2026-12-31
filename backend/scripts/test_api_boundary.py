"""Loopback API checks with no documents, credentials or model calls."""
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi.testclient import TestClient
from app import main
from app.services.gigachat_client import GigaChatClient, GigaChatError


def test_no_external_answer_by_default(monkeypatch):
    attempted = Mock(side_effect=AssertionError("unexpected outbound request"))
    monkeypatch.setattr(main, "ask", attempted)
    assert main.settings.ENABLE_EXTERNAL_ANSWERS is False
    with TestClient(main.app) as client:
        assert client.post("/api/v1/ask", json={"query": "synthetic"}).status_code == 503
        assert client.post("/api/v1/search", json={"query": "xx", "top_k": 21}).status_code == 422
    attempted.assert_not_called()


def test_origins_and_provider_errors(monkeypatch):
    monkeypatch.setattr(main.settings, "ENABLE_EXTERNAL_ANSWERS", True)
    monkeypatch.setattr(main, "ask", Mock(side_effect=GigaChatError("private-marker")))
    with TestClient(main.app) as client:
        for origin, expected in [("https://test.invalid", 400), ("http://127.0.0.1:3000", 200)]:
            response = client.options("/api/v1/ask", headers={
                "Origin": origin, "Access-Control-Request-Method": "POST"
            })
            assert response.status_code == expected
        response = client.post("/api/v1/ask", json={"query": "synthetic"})
        assert response.status_code == 502 and "private-marker" not in response.text


def test_tls_required():
    assert GigaChatClient(credentials="synthetic").verify_ssl is True
    with pytest.raises(GigaChatError):
        GigaChatClient(credentials="synthetic", verify_ssl=False)


def test_synthetic_index_filters_cosine_and_privacy(tmp_path, monkeypatch, caplog):
    import logging
    import numpy as np
    from app.core import chromadb_client, rag_engine

    monkeypatch.setattr(main.settings, "CHROMADB_DIR", tmp_path)
    vectors = Mock()
    vectors.batch_encode_documents.return_value = np.array([[1., 0.], [0., 1.], [1., 0.]])
    vectors.encode_query.return_value = np.array([1., 0.])
    monkeypatch.setattr(chromadb_client, "get_embedding_service", lambda: vectors)
    store = chromadb_client.ChromaDBClient()
    store.add_documents(main.settings.CHROMADB_COLLECTION_NAME, ["a", "b", "c"], [
        {"source": "X", "specialty": "T"}, {"source": "X", "specialty": "T"},
        {"source": "Y", "specialty": "T"},
    ], ["a", "b", "c"])
    monkeypatch.setattr(rag_engine, "get_chromadb_client", lambda: store)
    with caplog.at_level(logging.INFO):
        hits = rag_engine.RAGEngine().search(
            "private-marker", specialty="T", source_filter="X", top_k=2, min_similarity=0
        )
    assert [h.chunk_id for h in hits] == ["a", "b"]
    assert [h.base_similarity for h in hits] == pytest.approx([1., 0.])
    assert "private-marker" not in caplog.text


def test_synthetic_pdf_round_trip():
    from io import BytesIO
    from pypdf import PdfReader, PdfWriter

    stream = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=200)
    writer.write(stream)
    assert len(PdfReader(stream).pages) == 1


def test_health_does_not_initialize_rag(monkeypatch):
    initialize = Mock(side_effect=AssertionError("unexpected index access"))
    monkeypatch.setattr(main, "get_rag_engine", initialize)
    with TestClient(main.app) as client:
        response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json()["scope"] == "liveness"
    assert "documents" not in response.json()
    initialize.assert_not_called()


@pytest.mark.parametrize("host", ["who.int", "WWW.WHO.INT:443", "iris.who.int."])
def test_who_domain(host):
    from app.core.web_search import _authority
    assert _authority(f"https://{host}/") == 0.9


@pytest.mark.parametrize("host", [
    "notwho.int", "who.int.invalid", "who.int@host.invalid", "invalid@who.int",
    "othercdc.gov", "a..who.int", "[broken",
])
def test_untrusted_domain(host):
    from app.core.web_search import _authority, _AUTHORITATIVE_MIN
    assert _authority(f"https://{host}/") < _AUTHORITATIVE_MIN

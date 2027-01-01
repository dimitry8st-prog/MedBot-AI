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
    monkeypatch.setattr(rag_engine, "get_search_client", lambda: store)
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


@pytest.mark.parametrize("kind", ["absent", "empty", "wrong_model", "wrong_dimension", "cosine"])
def test_unavailable_index_is_not_created_or_rewritten(tmp_path, monkeypatch, kind):
    from app.core import chromadb_client, rag_engine

    monkeypatch.setattr(main.settings, "CHROMADB_DIR", tmp_path)
    load_model = Mock(side_effect=AssertionError("unexpected model initialization"))
    monkeypatch.setattr(chromadb_client, "get_embedding_service", load_model)
    store = chromadb_client.ChromaDBClient()
    name = main.settings.CHROMADB_COLLECTION_NAME
    if kind != "absent":
        meta = {
            "embedding_model": "different" if kind == "wrong_model" else main.settings.EMBEDDING_MODEL,
            "embedding_dimension": 1 if kind == "wrong_dimension" else main.settings.EMBEDDING_DIMENSION,
            "hnsw:space": "cosine" if kind == "cosine" else "l2",
        }
        collection = store.client.create_collection(name, metadata=meta, embedding_function=None)
        if kind != "empty":
            collection.add(ids=["fake"], embeddings=[[1., 0.]], documents=["synthetic"])
    monkeypatch.setattr(rag_engine, "get_search_client", lambda: store)
    monkeypatch.setattr(main, "get_rag_engine", rag_engine.RAGEngine)
    with TestClient(main.app) as client:
        response = client.post("/api/v1/search", json={"query": "synthetic"})
        assert response.status_code == 503
    load_model.assert_not_called()
    if kind == "absent":
        assert not store.client.list_collections()
    else:
        assert store.client.get_collection(name).metadata == meta


def test_http_rejects_missing_or_uninitialized_database(tmp_path, monkeypatch):
    import sqlite3
    from app.core import chromadb_client

    monkeypatch.setattr(main.settings, "CHROMADB_DIR", tmp_path)
    monkeypatch.setattr(chromadb_client, "get_embedding_service", Mock(side_effect=AssertionError))
    chromadb_client.get_search_client.cache_clear()
    database = tmp_path / "chroma.sqlite3"
    with TestClient(main.app) as client:
        assert client.post("/api/v1/search", json={"query": "synthetic"}).status_code == 503
        assert not database.exists()
        with sqlite3.connect(database) as db:
            db.execute("create table marker(value text)")
        assert client.post("/api/v1/search", json={"query": "synthetic"}).status_code == 503
        with sqlite3.connect(database) as db:
            assert db.execute("select name from sqlite_master where type='table'").fetchall() == [("marker",)]
    chromadb_client.get_embedding_service.assert_not_called()


def test_reader_opens_initialized_copy_and_stats_do_not_create_collections(tmp_path, monkeypatch):
    import sqlite3
    from app.core import chromadb_client

    source = tmp_path / "source"
    copy = tmp_path / "copy"
    copy.mkdir()
    monkeypatch.setattr(main.settings, "CHROMADB_DIR", source)
    writer = chromadb_client.ChromaDBClient()
    writer.get_or_create_collection("synthetic")
    with sqlite3.connect(source / "chroma.sqlite3") as db, sqlite3.connect(copy / "chroma.sqlite3") as target:
        db.backup(target)
    monkeypatch.setattr(main.settings, "CHROMADB_DIR", copy)
    reader = chromadb_client.ChromaDBClient(for_search=True)
    assert reader.get_collection_stats("synthetic")["count"] == 0
    with pytest.raises(ValueError):
        reader.get_collection_stats("absent")
    assert [c.name for c in reader.client.list_collections()] == ["synthetic"]


def test_synthetic_provenance_and_legacy_results(tmp_path, monkeypatch):
    from app.core import ingestion, rag_engine
    from app.services import ask_service

    store = Mock()
    monkeypatch.setattr(ingestion, "get_chromadb_client", lambda: store)
    pipeline = ingestion.DocumentIngestionPipeline()
    with pytest.raises(ValueError):
        pipeline.reset_and_ingest(tmp_path)
    store.reset_collection.assert_not_called()
    file = tmp_path / "TEST_demo_case_2024.txt"
    file.write_text("Synthetic example. " * 20)
    old = {"evidence_level": "A", "publication_year": 2024, "source": "minzdrav",
           "filename": file.name, "file_path": str(file)}
    assert pipeline.ingest_file(file, metadata=old)["status"] == "success"
    stored = store.add_documents.call_args.kwargs["metadatas"][0]
    assert stored["source"] == "synthetic"
    assert not {"publication_year", "evidence_level", "file_path"}.intersection(stored)
    store.search.return_value = {"ids": [["a"]], "documents": [["synthetic"]],
                                 "metadatas": [[old]], "distances": [[0.0]]}
    monkeypatch.setattr(rag_engine, "get_search_client", lambda: store)
    engine = rag_engine.RAGEngine()
    hit, = engine.search("synthetic")
    assert hit.metadata["source"] == "synthetic"
    assert hit.source_boost == hit.evidence_boost == 1
    assert "evidence_level" not in hit.metadata and "publication_year" not in hit.metadata
    assert not engine.search("synthetic", source_filter="minzdrav")
    monkeypatch.setattr(ask_service, "get_rag_engine", lambda: engine)
    for name in ("deep_medical_web_search", "get_gigachat_client"):
        monkeypatch.setattr(ask_service, name, Mock(side_effect=AssertionError("unexpected external call")))
    response = ask_service.ask("synthetic evidence query")
    assert response.source_origin == "insufficient_evidence" and not response.sources


@pytest.mark.parametrize("status,count", [("error", 0), ("warning", 0), ("success", 2)])
def test_cli_refuses_partial_index(tmp_path, monkeypatch, status, count):
    from scripts import index_test_documents as cli
    monkeypatch.setattr(cli.settings, "RAW_DIR", tmp_path)
    pipeline, store = Mock(), Mock()
    monkeypatch.setattr(cli, "get_ingestion_pipeline", lambda: pipeline)
    monkeypatch.setattr(cli, "get_chromadb_client", lambda: store)
    with pytest.raises(SystemExit):
        cli.main()
    store.client.list_collections.assert_not_called()
    (tmp_path / "TEST_example.txt").write_text("synthetic")
    store.client.list_collections.return_value = []
    pipeline.ingest_directory.return_value = [{"file": "TEST_example.txt", "chunks": 1, "status": status}]
    store.get_collection_stats.return_value = {"name": "fake", "count": count, "metadata": {}}
    with pytest.raises(SystemExit, match="не подтверждена"):
        cli.main()
    pipeline.reset_and_ingest.assert_not_called()

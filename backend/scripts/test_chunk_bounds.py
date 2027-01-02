"""Citation offsets refer to normalized, paragraph-joined input."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.core.chunking import TextChunker


@pytest.mark.parametrize("overlap", [0, 1, 2, 4])
def test_citation_offsets(overlap):
    text = "1234567890\n\nabcdefghij klm\n\nABCDEFGHIJKLMNO"
    chunks = TextChunker(chunk_size=4, chunk_overlap=overlap).chunk_text(
        text, {"source": "synthetic"}
    )
    assert len(chunks) == 3
    for i, chunk in enumerate(chunks):
        assert chunk.metadata == {"source": "synthetic", "chunk_index": i}
        assert text[chunk.start_char:chunk.end_char] == chunk.text
    if not overlap:
        assert "\n\n".join(chunk.text for chunk in chunks) == text

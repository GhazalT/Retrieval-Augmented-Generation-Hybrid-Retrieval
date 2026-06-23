from __future__ import annotations

import hashlib
import io
import json
import math
import re
import sqlite3
import unicodedata
import uuid
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path

from pypdf import PdfReader


TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
SENTENCE_RE = re.compile(r"(?<=[.!؟?])\s+")
DIACRITICS_RE = re.compile(r"[\u064b-\u065f\u0670\u06d6-\u06ed]")
DENSE_DIMENSIONS = 384
HYBRID_SPARSE_WEIGHT = 0.62
HYBRID_DENSE_WEIGHT = 0.38
OCR_MIN_PAGE_CHARS = 35
EMBEDDING_MODEL_NAME = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
TEXT_TRANSLATION = str.maketrans(
    {
        "\u064a": "\u06cc",
        "\u0649": "\u06cc",
        "\u0643": "\u06a9",
        "\u0629": "\u0647",
        "\u06c0": "\u0647",
        "\u0640": "",
        "\u200c": " ",
        "\u200e": " ",
        "\u200f": " ",
        "_": " ",
    }
)


@dataclass
class Chunk:
    id: str
    source_id: str
    source_name: str
    source_type: str
    locator: str
    text: str


@dataclass
class Source:
    id: str
    name: str
    kind: str
    chunks: int


@lru_cache(maxsize=1)
def dense_embedder():
    try:
        from sentence_transformers import SentenceTransformer

        try:
            return SentenceTransformer(EMBEDDING_MODEL_NAME, local_files_only=True)
        except TypeError:
            return SentenceTransformer(EMBEDDING_MODEL_NAME)
    except Exception:
        return None


def normalize_text(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text).translate(TEXT_TRANSLATION)
    return DIACRITICS_RE.sub("", normalized)


def tokenize(text: str) -> list[str]:
    normalized = normalize_text(text)
    return [token.lower() for token in TOKEN_RE.findall(normalized) if len(token) > 1]


def clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", normalize_text(text)).strip()


def chunk_text(text: str, max_words: int = 180, overlap: int = 35) -> list[str]:
    words = clean_text(text).split()
    if not words:
        return []

    chunks: list[str] = []
    step = max(1, max_words - overlap)
    for start in range(0, len(words), step):
        part = words[start : start + max_words]
        if len(part) >= 12:
            chunks.append(" ".join(part))
    return chunks


def char_ngrams(text: str, minimum: int = 3, maximum: int = 5) -> list[str]:
    compact = re.sub(r"\s+", " ", clean_text(text).lower())
    grams: list[str] = []
    for size in range(minimum, maximum + 1):
        if len(compact) < size:
            continue
        grams.extend(compact[index : index + size] for index in range(len(compact) - size + 1))
    return grams


def hashed_dense_vector(text: str, dimensions: int = DENSE_DIMENSIONS) -> list[float]:
    vector = [0.0] * dimensions
    grams = char_ngrams(text)
    if not grams:
        return vector

    for gram in grams:
        digest = hashlib.blake2b(gram.encode("utf-8"), digest_size=8).digest()
        bucket = int.from_bytes(digest[:4], "little") % dimensions
        sign = -1.0 if digest[4] % 2 else 1.0
        vector[bucket] += sign

    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0:
        return vector
    return [value / norm for value in vector]


def embed_texts(texts: list[str]) -> tuple[list[list[float]], str]:
    embedder = dense_embedder()
    if embedder is not None:
        try:
            vectors = embedder.encode(texts, normalize_embeddings=True, show_progress_bar=False)
            return [[float(value) for value in vector] for vector in vectors], "sentence-transformers"
        except Exception:
            pass
    return [hashed_dense_vector(text) for text in texts], "hashed-char-ngram"


def quote_identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def ocr_pdf_page(file_path: Path, page_index: int) -> str:
    try:
        import fitz as pymupdf
    except Exception:
        try:
            import pymupdf
        except Exception as exc:
            raise RuntimeError(
                "This PDF page looks like a scanned image. Install PyMuPDF plus OCR "
                "(EasyOCR or pytesseract/Tesseract) to read image-only PDFs."
            ) from exc

    document = pymupdf.open(file_path)
    page = document.load_page(page_index)
    pixmap = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), alpha=False)
    image_bytes = pixmap.tobytes("png")
    document.close()

    try:
        import easyocr

        reader = easyocr.Reader(["en", "fa"], gpu=False)
        results = reader.readtext(image_bytes, detail=0, paragraph=True)
        return clean_text(" ".join(results))
    except Exception:
        pass

    try:
        import pytesseract
        from PIL import Image

        image = Image.open(io.BytesIO(image_bytes))
        return clean_text(pytesseract.image_to_string(image, lang="fas+eng"))
    except Exception as exc:
        raise RuntimeError(
            "This PDF page looks like a scanned image, but no OCR engine is available. "
            "Install PyMuPDF and either EasyOCR or pytesseract/Tesseract."
        ) from exc


class RagStore:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.upload_dir = data_dir / "uploads"
        self.index_file = data_dir / "index.json"
        self.sources: dict[str, Source] = {}
        self.chunks: list[Chunk] = []
        self._doc_vectors: list[Counter[str]] = []
        self._dense_vectors: list[list[float]] = []
        self._dense_backend = "hashed-char-ngram"
        self._idf: dict[str, float] = {}

        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        self.load()

    def load(self) -> None:
        if not self.index_file.exists():
            return

        raw = json.loads(self.index_file.read_text(encoding="utf-8"))
        self.sources = {
            item["id"]: Source(**item) for item in raw.get("sources", [])
        }
        self.chunks = [Chunk(**item) for item in raw.get("chunks", [])]
        self._rebuild_vectors()

    def save(self) -> None:
        payload = {
            "sources": [asdict(source) for source in self.sources.values()],
            "chunks": [asdict(chunk) for chunk in self.chunks],
            "retrieval": {
                "mode": "hybrid",
                "sparse": "tf-idf",
                "dense": self._dense_backend,
                "sparse_weight": HYBRID_SPARSE_WEIGHT,
                "dense_weight": HYBRID_DENSE_WEIGHT,
            },
        }
        self.index_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def add_pdf(self, file_path: Path, display_name: str) -> Source:
        reader = PdfReader(str(file_path))
        source_id = str(uuid.uuid4())
        new_chunks: list[Chunk] = []
        ocr_errors: list[str] = []

        for page_number, page in enumerate(reader.pages, start=1):
            page_text = clean_text(page.extract_text() or "")
            if len(page_text) < OCR_MIN_PAGE_CHARS:
                try:
                    ocr_text = ocr_pdf_page(file_path, page_number - 1)
                    if len(ocr_text) > len(page_text):
                        page_text = ocr_text
                except RuntimeError as exc:
                    ocr_errors.append(str(exc))

            for index, text in enumerate(chunk_text(page_text), start=1):
                new_chunks.append(
                    Chunk(
                        id=str(uuid.uuid4()),
                        source_id=source_id,
                        source_name=display_name,
                        source_type="pdf",
                        locator=f"page {page_number}, chunk {index}",
                        text=text,
                    )
                )

        if not new_chunks:
            if ocr_errors:
                raise ValueError(ocr_errors[0])
            raise ValueError("No readable text was found in this PDF.")

        source = Source(source_id, display_name, "pdf", len(new_chunks))
        self.sources[source_id] = source
        self.chunks.extend(new_chunks)
        self._rebuild_vectors()
        self.save()
        return source

    def add_sqlite(self, file_path: Path, display_name: str) -> Source:
        source_id = str(uuid.uuid4())
        new_chunks: list[Chunk] = []

        with sqlite3.connect(file_path) as connection:
            connection.row_factory = sqlite3.Row
            table_rows = connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()

            for table_row in table_rows:
                table_name = table_row["name"]
                quoted_table = quote_identifier(table_name)
                columns = [
                    row["name"]
                    for row in connection.execute(f"PRAGMA table_info({quoted_table})")
                ]
                if not columns:
                    continue

                rows = connection.execute(
                    f"SELECT * FROM {quoted_table} LIMIT 2000"
                ).fetchall()
                for row_index, row in enumerate(rows, start=1):
                    values = []
                    for column in columns:
                        value = row[column]
                        if value is None:
                            continue
                        values.append(f"{column}: {str(value)[:500]}")
                    if values:
                        text = f"Table {table_name}. Row {row_index}. " + "; ".join(values)
                        new_chunks.append(
                            Chunk(
                                id=str(uuid.uuid4()),
                                source_id=source_id,
                                source_name=display_name,
                                source_type="database",
                                locator=f"{table_name} row {row_index}",
                                text=text,
                            )
                        )

        if not new_chunks:
            raise ValueError("No readable rows were found in this SQLite database.")

        source = Source(source_id, display_name, "database", len(new_chunks))
        self.sources[source_id] = source
        self.chunks.extend(new_chunks)
        self._rebuild_vectors()
        self.save()
        return source

    def list_sources(self) -> list[Source]:
        return sorted(self.sources.values(), key=lambda item: item.name.lower())

    def search(self, query: str, limit: int = 6) -> list[tuple[Chunk, float]]:
        if not self.chunks:
            return []

        query_vector = Counter(tokenize(query))
        weighted_query = self._weight(query_vector)
        query_norm = self._norm(weighted_query)

        query_dense, dense_backend = embed_texts([query])
        self._dense_backend = dense_backend
        dense_query = query_dense[0] if query_dense else []

        scored: list[tuple[Chunk, float]] = []
        for index, (chunk, vector) in enumerate(zip(self.chunks, self._doc_vectors)):
            sparse_score = 0.0
            if query_vector and query_norm:
                weighted_doc = self._weight(vector)
                sparse_score = self._cosine(weighted_query, weighted_doc, query_norm)

            dense_score = 0.0
            if index < len(self._dense_vectors) and dense_query:
                dense_score = self._dense_cosine(dense_query, self._dense_vectors[index])

            score = (HYBRID_SPARSE_WEIGHT * sparse_score) + (HYBRID_DENSE_WEIGHT * max(0.0, dense_score))
            if score > 0:
                scored.append((chunk, score))

        scored.sort(key=lambda item: item[1], reverse=True)
        return scored[:limit]

    def answer(self, query: str) -> dict:
        hits = self.search(query)
        if not hits:
            return {
                "answer": "I could not find a grounded answer in the uploaded sources yet.",
                "citations": [],
                "retrieval": self.retrieval_info(),
            }

        query_terms = set(tokenize(query))
        selected_sentences: list[str] = []

        for chunk, _score in hits[:4]:
            sentences = SENTENCE_RE.split(chunk.text)
            ranked = sorted(
                sentences,
                key=lambda sentence: len(query_terms & set(tokenize(sentence))),
                reverse=True,
            )
            for sentence in ranked[:2]:
                sentence = clean_text(sentence)
                if sentence and sentence not in selected_sentences:
                    selected_sentences.append(sentence)
                if len(selected_sentences) >= 5:
                    break
            if len(selected_sentences) >= 5:
                break

        answer = " ".join(selected_sentences[:5])
        if not answer:
            answer = hits[0][0].text[:700]

        return {
            "answer": answer,
            "retrieval": self.retrieval_info(),
            "citations": [
                {
                    "source": chunk.source_name,
                    "type": chunk.source_type,
                    "locator": chunk.locator,
                    "score": round(score, 4),
                    "snippet": chunk.text[:500],
                }
                for chunk, score in hits
            ],
        }

    def retrieval_info(self) -> dict:
        return {
            "mode": "hybrid",
            "sparse": "tf-idf",
            "dense": self._dense_backend,
            "sparse_weight": HYBRID_SPARSE_WEIGHT,
            "dense_weight": HYBRID_DENSE_WEIGHT,
        }

    def _rebuild_vectors(self) -> None:
        self._doc_vectors = [Counter(tokenize(chunk.text)) for chunk in self.chunks]
        document_frequency: defaultdict[str, int] = defaultdict(int)

        for vector in self._doc_vectors:
            for token in vector:
                document_frequency[token] += 1

        total_documents = max(1, len(self._doc_vectors))
        self._idf = {
            token: math.log((1 + total_documents) / (1 + frequency)) + 1
            for token, frequency in document_frequency.items()
        }
        self._dense_vectors, self._dense_backend = embed_texts([chunk.text for chunk in self.chunks])

    def _weight(self, vector: Counter[str]) -> dict[str, float]:
        return {
            token: count * self._idf.get(token, 1.0)
            for token, count in vector.items()
        }

    @staticmethod
    def _norm(vector: dict[str, float]) -> float:
        return math.sqrt(sum(value * value for value in vector.values()))

    def _cosine(
        self,
        query: dict[str, float],
        document: dict[str, float],
        query_norm: float,
    ) -> float:
        shared = set(query) & set(document)
        dot = sum(query[token] * document[token] for token in shared)
        document_norm = self._norm(document)
        if document_norm == 0:
            return 0.0
        return dot / (query_norm * document_norm)

    @staticmethod
    def _dense_cosine(query: list[float], document: list[float]) -> float:
        if not query or not document:
            return 0.0
        length = min(len(query), len(document))
        return sum(query[index] * document[index] for index in range(length))

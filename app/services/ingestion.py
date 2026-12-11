import logging
from pathlib import Path
from typing import Iterable
from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_community.document_loaders import PyPDFLoader, TextLoader
from docx import Document as DocxDocument
import pypdf
from app.services.multimodal import describe_image_bytes

logger = logging.getLogger(__name__)

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
SUPPORTED = {".pdf", ".txt", ".md", ".docx", ".csv", *IMAGE_EXTENSIONS}

MIME_BY_SUFFIX = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


def _extract_pdf_visuals(path: Path, max_images: int = 8) -> list[Document]:
    """Extract embedded images/charts from PDF pages and describe them via vision LLM."""
    visual_docs: list[Document] = []
    try:
        reader = pypdf.PdfReader(str(path))
    except Exception:
        return visual_docs

    processed = 0
    for page_idx, page in enumerate(reader.pages):
        if processed >= max_images:
            break
        try:
            images = list(page.images)
        except Exception:
            continue
        for img_idx, img in enumerate(images):
            if processed >= max_images:
                break
            data = getattr(img, "data", b"") or b""
            # Skip tiny icons/spacers (< 2 KB)
            if len(data) < 2048:
                continue
            name = getattr(img, "name", f"page{page_idx + 1}_img{img_idx + 1}.png")
            suffix = Path(name).suffix.lower()
            mime = MIME_BY_SUFFIX.get(suffix, "image/png")
            try:
                desc = describe_image_bytes(
                    data,
                    mime_type=mime,
                    source_hint=f"{path.name} (page {page_idx + 1}, figure {img_idx + 1})",
                )
                if desc:
                    visual_docs.append(
                        Document(
                            page_content=f"[Visual/Graph from {path.name}, page {page_idx + 1}]\n{desc}",
                            metadata={
                                "source": str(path),
                                "page": page_idx + 1,
                                "modality": "pdf_image",
                            },
                        )
                    )
                    processed += 1
            except Exception as exc:
                logger.warning("Vision analysis skipped for %s page %d image %d: %s", path.name, page_idx + 1, img_idx + 1, exc)
    return visual_docs


def load_file(path: Path) -> list[Document]:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        docs = PyPDFLoader(str(path)).load()
        visual_docs = _extract_pdf_visuals(path)
        return docs + visual_docs
    if suffix in IMAGE_EXTENSIONS:
        raw = path.read_bytes()
        mime = MIME_BY_SUFFIX.get(suffix, "image/png")
        desc = describe_image_bytes(raw, mime_type=mime, source_hint=path.name)
        if not desc:
            raise ValueError("Vision model could not extract content from image")
        return [
            Document(
                page_content=f"[Image/Graph: {path.name}]\n{desc}",
                metadata={"source": str(path), "modality": "image"},
            )
        ]
    if suffix in {".txt", ".md"}:
        return TextLoader(str(path), encoding="utf-8").load()
    if suffix == ".docx":
        doc = DocxDocument(str(path))
        parts = [p.text for p in doc.paragraphs if p.text.strip()]
        for table in doc.tables:
            for row in table.rows:
                cells = [c.text.strip() for c in row.cells if c.text.strip()]
                if cells:
                    parts.append(" | ".join(cells))
        text = "\n".join(parts)
        return [Document(page_content=text, metadata={"source": str(path)})]
    raise ValueError(f"Unsupported file type: {suffix}")


def chunk_documents(docs: Iterable[Document]) -> list[Document]:
    splitter = RecursiveCharacterTextSplitter(chunk_size=900, chunk_overlap=120, add_start_index=True)
    return splitter.split_documents(list(docs))

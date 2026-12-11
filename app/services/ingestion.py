import logging
from pathlib import Path
import re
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


_MD_HEADING_SPLIT_RE = re.compile(r"(?m)^(?=#{1,3}\s+\S)")
_NUM_HEADING_SPLIT_RE = re.compile(r"(?m)^(?=\d+\.\s+[A-Z][^.\n]{2,80}$)")
_PAGE_BANNER_RE = re.compile(r"(?m)^[A-Z0-9\s|–-]{10,}\nPage\s+\d+\s*$")


def _merge_pdf_pages(docs: list[Document]) -> list[Document]:
    """Merge consecutive text pages of the same PDF so sections spanning page breaks stay intact."""
    merged: list[Document] = []
    pdf_groups: dict[str, list[Document]] = {}
    order: list[tuple[str, object]] = []

    for d in docs:
        src = str((d.metadata or {}).get("source", ""))
        modality = (d.metadata or {}).get("modality", "")
        if src.lower().endswith(".pdf") and modality != "pdf_image":
            if src not in pdf_groups:
                pdf_groups[src] = []
                order.append(("pdf", src))
            pdf_groups[src].append(d)
        else:
            order.append(("doc", d))

    for kind, item in order:
        if kind == "doc":
            merged.append(item)  # type: ignore[arg-type]
        else:
            src = str(item)
            pages = pdf_groups[src]
            cleaned_pages = [
                _PAGE_BANNER_RE.sub("", (p.page_content or "")).strip()
                for p in pages
                if (p.page_content or "").strip()
            ]
            meta = dict(pages[0].metadata or {})
            meta.pop("page", None)
            merged.append(Document(page_content="\n\n".join(cleaned_pages), metadata=meta))
    return merged


def chunk_documents(docs: Iterable[Document]) -> list[Document]:
    """Semantic section-aware chunking: keeps Markdown and numbered PDF policy sections intact
    with heading metadata, falling back to recursive splitting only for oversized sections."""
    sub_splitter = RecursiveCharacterTextSplitter(chunk_size=650, chunk_overlap=80, add_start_index=True)
    chunks: list[Document] = []

    for doc in _merge_pdf_pages(list(docs)):
        text = (doc.page_content or "").strip()
        if not text:
            continue
        base_meta = dict(doc.metadata or {})
        doc_title = ""
        first_line = text.splitlines()[0].strip()
        if first_line.startswith("# ") and not first_line.startswith("## "):
            doc_title = first_line.lstrip("# ").strip()

        # 1. Try Markdown headings (## / ###)
        md_sections = [s.strip() for s in _MD_HEADING_SPLIT_RE.split(text) if s.strip()]
        has_md = len(md_sections) > 1 and any(s.startswith("##") for s in md_sections)

        # 2. Otherwise try numbered PDF section headings (e.g. "1. VPN Access", "7. Engineering Reliability...")
        num_sections = [s.strip() for s in _NUM_HEADING_SPLIT_RE.split(text) if s.strip()]
        has_num = (not has_md) and len(num_sections) >= 3

        if has_md or has_num:
            sections = md_sections if has_md else num_sections
            for sec in sections:
                lines = [ln.strip() for ln in sec.splitlines() if ln.strip()]
                if not lines:
                    continue
                header = lines[0]
                if has_md and header.startswith("# ") and not header.startswith("## ") and len(lines) <= 2:
                    doc_title = header.lstrip("# ").strip()
                    continue
                sec_title = header.lstrip("# ").strip()
                meta = {**base_meta, "section": sec_title}
                if doc_title:
                    meta["document_title"] = doc_title

                if len(sec) <= 1050:
                    chunks.append(Document(page_content=sec, metadata=meta))
                else:
                    sub_docs = sub_splitter.split_documents([Document(page_content=sec, metadata=meta)])
                    for sd in sub_docs:
                        content = sd.page_content.strip()
                        if sec_title and sec_title.lower() not in content[:120].lower():
                            content = f"{sec_title}\n{content}"
                        chunks.append(Document(page_content=content, metadata=dict(sd.metadata)))
        else:
            for sd in sub_splitter.split_documents([Document(page_content=text, metadata=base_meta)]):
                chunks.append(sd)

    return chunks

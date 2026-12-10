"""Multimodal vision analysis using Groq's vision model (qwen/qwen3.8-27b) to extract
structured knowledge from images, charts, graphs, tables, and PDF visual figures."""
import base64
import logging
from openai import OpenAI
from app.core.config import get_settings

logger = logging.getLogger(__name__)
settings = get_settings()

_vision_client: OpenAI | None = None

VISION_PROMPT = """Analyze this image thoroughly for an enterprise RAG knowledge base.
Extract ALL information accurately so a text-based search engine can answer detailed questions about it:
1. Type of visual (bar chart, line graph, pie chart, architecture diagram, screenshot, table, policy scan, photo, etc.).
2. All visible text, titles, headings, labels, legends, annotations, and footnotes verbatim.
3. For charts/graphs: list axes, units, every data series, exact numeric values/percentages, highest/lowest points, and key trends.
4. For diagrams/flowcharts: describe every box/component and the directional flow/relationships between them.
5. For tables: reproduce all rows and columns cleanly in markdown format.
Be factual, structured, and complete. Do not invent numbers that are not visible."""


def _get_vision_client() -> OpenAI:
    global _vision_client
    if _vision_client is None:
        if not settings.groq_api_key:
            raise RuntimeError("GROQ_API_KEY is missing")
        _vision_client = OpenAI(
            api_key=settings.groq_api_key,
            base_url="https://api.groq.com/openai/v1",
        )
    return _vision_client


def describe_image_bytes(image_bytes: bytes, mime_type: str = "image/png", source_hint: str = "") -> str:
    """Send an image to the Groq vision model and return a rich structured text description."""
    b64 = base64.b64encode(image_bytes).decode("ascii")
    data_uri = f"data:{mime_type};base64,{b64}"
    prompt = VISION_PROMPT
    if source_hint:
        prompt = f"Source context: {source_hint}\n\n{VISION_PROMPT}"

    client = _get_vision_client()
    resp = client.chat.completions.create(
        model=settings.groq_vision_model,
        temperature=0,
        max_tokens=1500,
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": data_uri}},
                ],
            }
        ],
    )
    return (resp.choices[0].message.content or "").strip()

import time
from pinecone import Pinecone , ServerlessSpec
from langchain_openai import OpenAIEmbeddings
from langchain_pinecone import PineconeEmbeddings, PineconeVectorStore
from app.core.config import get_settings

settings = get_settings()


_embeddings = None
_index = None
_vectorstores: dict[str, PineconeVectorStore] = {}


EMBEDDING_DIMENSIONS = {
    "text-embedding-3-small": 1536,
    "text-embedding-3-large": 3072,
    "text-embedding-ada-002": 1536,
    "all-minilm-l6-v2": 384,
    "llama-text-embed-v2": 1024,
    "multilingual-e5-large": 1024,
}



def get_embedding_dimension(model_name: str | None = None) -> int:
    name = (model_name or settings.embedding_model or "").strip()
    if not name:
        raise RuntimeError("Embedding model is not configured")

    normalized = name.lower()
    if normalized in EMBEDDING_DIMENSIONS:
        return EMBEDDING_DIMENSIONS[normalized]
    if "text-embedding-3-small" in normalized:
        return 1536
    if "text-embedding-3-large" in normalized:
        return 3072
    if "text-embedding-ada-002" in normalized:
        return 1536
    if "all-minilm" in normalized:
        return 384

    raise ValueError(
        f"Unsupported embedding model '{model_name or settings.embedding_model}' for Pinecone. "
        "Add the matching dimension to EMBEDDING_DIMENSIONS."
    )



def get_embeddings():
    global _embeddings
    if _embeddings is None:
        model_name = (settings.embedding_model or "").strip().lower()
        if model_name in {"llama-text-embed-v2", "multilingual-e5-large"}:
            if not settings.pinecone_api_key:
                raise RuntimeError("PINECONE_API_KEY is missing")
            _embeddings = PineconeEmbeddings(
                model=settings.embedding_model,
                pinecone_api_key=settings.pinecone_api_key,
            )
        else:
            if not settings.openai_api_key:
                raise RuntimeError("OPENAI_API_KEY is missing")
            _embeddings = OpenAIEmbeddings(
                model=settings.embedding_model,
                api_key=settings.openai_api_key,
            )
    return _embeddings




def ensure_index():
    if not settings.pinecone_api_key:
        raise RuntimeError("PINECONE_API_KEY is missing")

    desired_dimension = get_embedding_dimension()
    pc = Pinecone(api_key=settings.pinecone_api_key)
    names = [x["name"] for x in pc.list_indexes()]

    if settings.pinecone_index_name in names:
        index_info = pc.describe_index(settings.pinecone_index_name)
        current_dimension = getattr(index_info, "dimension", None)
        if current_dimension is None and isinstance(index_info, dict):
            current_dimension = index_info.get("dimension")

        if current_dimension is not None and current_dimension != desired_dimension:
            pc.delete_index(name=settings.pinecone_index_name)
            while settings.pinecone_index_name in [x["name"] for x in pc.list_indexes()]:
                time.sleep(1)

    if settings.pinecone_index_name not in [x["name"] for x in pc.list_indexes()]:
        pc.create_index(
            name=settings.pinecone_index_name,
            dimension=desired_dimension,
            metric="cosine",
            spec=ServerlessSpec(cloud="aws", region="us-east-1"),
        )
        while not pc.describe_index(settings.pinecone_index_name).status["ready"]:
            time.sleep(1)

    return pc.Index(settings.pinecone_index_name)





def get_vectorstore(namespace: str | None = None):
    global _index
    ns = (namespace or settings.pinecone_namespace).strip()
    if ns not in _vectorstores:
        if _index is None:
            _index = ensure_index()
        _vectorstores[ns] = PineconeVectorStore(
            index=_index,
            embedding=get_embeddings(),
            namespace=ns,
        )
    return _vectorstores[ns]


def get_retriever(namespace: str | None = None):
    return get_vectorstore(namespace=namespace).as_retriever(search_kwargs={"k": settings.top_k})


def similarity_search_with_scores(query: str, namespace: str | None = None, k: int = 5):
    """Return (Document, cosine_similarity_score) pairs for hybrid reranking."""
    store = get_vectorstore(namespace=namespace)
    return store.similarity_search_with_score(query, k=k)


def add_documents(chunks, namespace: str | None = None):
    store = get_vectorstore(namespace=namespace)
    return store.add_documents(chunks)
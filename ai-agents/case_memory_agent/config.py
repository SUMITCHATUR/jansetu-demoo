from dataclasses import dataclass
import os
from pathlib import Path

from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = PROJECT_ROOT / "backend"
BACKEND_ENV_PATH = BACKEND_DIR / ".env"
DEMO_ENV_PATH = BACKEND_DIR / ".env.demo"
JUDGING_ENV_PATH = BACKEND_DIR / ".env.judging"

DEFAULT_EMBEDDING_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
DEFAULT_CHROMA_DIR = str(BACKEND_DIR / "chroma_data")
DEMO_CHROMA_DIR = str(BACKEND_DIR / "chroma_data_demo")
PRODUCTION_COLLECTION_NAME = "historical_grievances"
DEMO_COLLECTION_NAME = "historical_grievances_synthetic"
JUDGING_CHROMA_DIR = str(BACKEND_DIR / "chroma_data_judging")
JUDGING_COLLECTION_NAME = "historical_grievances_evaluation"


def is_demo_mode() -> bool:
    return os.getenv("JANSETU_DEMO_MODE", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


@dataclass(frozen=True)
class CaseMemoryConfig:
    embedding_model_name: str
    chroma_persist_dir: str
    chroma_collection_name: str
    top_k: int
    similarity_threshold: float
    use_gemini_summary: bool
    gemini_model: str
    gemini_timeout_seconds: int


def get_case_memory_config() -> CaseMemoryConfig:
    demo_mode = is_demo_mode()
    judging_mode = os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper() == "JUDGING_MODE"
    if judging_mode:
        if not JUDGING_ENV_PATH.exists():
            raise RuntimeError("Judging mode requires backend/.env.judging.")
        load_dotenv(
            dotenv_path=JUDGING_ENV_PATH,
            override=True,
        )
        if os.getenv("DB_NAME") != "jansetu_judging":
            raise RuntimeError("Judging mode rejected a non-evaluation DB_NAME.")
    elif demo_mode:
        if not DEMO_ENV_PATH.exists():
            raise RuntimeError("Demo mode requires backend/.env.demo.")
        load_dotenv(dotenv_path=DEMO_ENV_PATH, override=True)
        if os.getenv("DB_NAME") != "jansetu_demo":
            raise RuntimeError("Demo mode guard rejected a non-demo DB_NAME.")
    elif BACKEND_ENV_PATH.exists():
        load_dotenv(dotenv_path=BACKEND_ENV_PATH, override=True)

    model_name = (os.getenv("EMBEDDING_MODEL_NAME") or DEFAULT_EMBEDDING_MODEL).strip()
    persist_dir = (
        os.getenv("CHROMA_PERSIST_DIR")
        or (
            JUDGING_CHROMA_DIR
            if judging_mode
            else (DEMO_CHROMA_DIR if demo_mode else DEFAULT_CHROMA_DIR)
        )
    ).strip()
    persist_path = Path(persist_dir)
    if not persist_path.is_absolute():
        persist_path = (PROJECT_ROOT / "backend" / persist_dir).resolve()

    if judging_mode:
        if persist_path != Path(JUDGING_CHROMA_DIR).resolve():
            raise RuntimeError("Judging mode rejected a non-evaluation ChromaDB path.")
        collection_name = (
            os.getenv("CHROMA_COLLECTION_NAME") or JUDGING_COLLECTION_NAME
        ).strip()
        if collection_name != JUDGING_COLLECTION_NAME:
            raise RuntimeError("Judging mode rejected a non-evaluation ChromaDB collection.")
    elif demo_mode:
        if persist_path != Path(DEMO_CHROMA_DIR).resolve():
            raise RuntimeError(
                "Demo mode guard rejected a ChromaDB path outside backend/chroma_data_demo."
            )
        collection_name = (
            os.getenv("CHROMA_COLLECTION_NAME") or DEMO_COLLECTION_NAME
        ).strip()
        if not collection_name.endswith("_synthetic"):
            raise RuntimeError(
                "Demo ChromaDB collection must have a synthetic-data identifier."
            )
    else:
        if persist_path in {
            Path(DEMO_CHROMA_DIR).resolve(),
            Path(JUDGING_CHROMA_DIR).resolve(),
        }:
            raise RuntimeError(
                "Production mode cannot use the demo or judging ChromaDB storage directory."
            )
        collection_name = (
            os.getenv("CHROMA_COLLECTION_NAME") or PRODUCTION_COLLECTION_NAME
        ).strip()
        if (
            collection_name in {DEMO_COLLECTION_NAME, JUDGING_COLLECTION_NAME}
            or collection_name.endswith("_synthetic")
        ):
            raise RuntimeError(
                "Production mode cannot use a synthetic or evaluation ChromaDB collection."
            )

    try:
        top_k = max(1, min(20, int(os.getenv("RAG_TOP_K", "3"))))
    except ValueError:
        top_k = 3

    try:
        threshold = float(os.getenv("RAG_SIMILARITY_THRESHOLD", "0.35"))
        threshold = max(0.0, min(1.0, threshold))
    except ValueError:
        threshold = 0.35

    use_gemini = os.getenv("RAG_USE_GEMINI_SUMMARY", "true").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    gemini_model = (os.getenv("GEMINI_MODEL") or "gemini-3.5-flash-lite").strip()
    try:
        gemini_timeout = max(5, int(os.getenv("GEMINI_TIMEOUT_SECONDS", "60")))
    except ValueError:
        gemini_timeout = 60

    return CaseMemoryConfig(
        embedding_model_name=model_name,
        chroma_persist_dir=str(persist_path),
        chroma_collection_name=collection_name,
        top_k=top_k,
        similarity_threshold=threshold,
        use_gemini_summary=use_gemini,
        gemini_model=gemini_model,
        gemini_timeout_seconds=gemini_timeout,
    )

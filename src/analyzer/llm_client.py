import os
from dotenv import load_dotenv
from groq import Groq

# Load the project's .env file and override older environment variables
load_dotenv(override=True)

MODEL_NAME = "qwen/qwen3.8-27b"

_client: Groq | None = None


def get_groq_client() -> Groq:
    """Return the shared Groq client, initializing it on first use."""
    global _client
    if _client is None:
        api_key = os.environ.get("GROQ_API_KEY")
        if not api_key:
            raise RuntimeError(
                "GROQ_API_KEY is not set. Please set it in your environment or .env file."
            )
        _client = Groq(api_key=api_key)
    return _client


# Preserve module-level client attribute when GROQ_API_KEY is already configured.
client: Groq | None = (
    Groq(api_key=os.environ["GROQ_API_KEY"])
    if os.environ.get("GROQ_API_KEY")
    else None
)


def generate_response(prompt: str) -> str:
    """Generate a response using the Groq-hosted Qwen model."""
    groq_client = client or get_groq_client()
    response = groq_client.chat.completions.create(
        model=MODEL_NAME,
        messages=[
            {
                "role": "user",
                "content": prompt,
            }
        ],
        reasoning_effort="none",
        max_tokens=300,
    )

    return response.choices[0].message.content


def generate_rag_response(
    messages: list[dict[str, str]],
    max_tokens: int = 800,
) -> str:
    """Generate a grounded RAG answer using the existing Groq-hosted Qwen model."""
    groq_client = client or get_groq_client()
    response = groq_client.chat.completions.create(
        model=MODEL_NAME,
        messages=messages,
        reasoning_effort="none",
        max_tokens=max_tokens,
    )

    return response.choices[0].message.content

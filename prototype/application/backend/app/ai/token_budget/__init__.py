from app.ai.interfaces import estimate_tokens


def truncate(text: str, budget: int) -> str:
    if budget <= 0:
        return ""
    return text.encode("utf-8")[:budget].decode("utf-8", errors="ignore")


def bounded(text: str, budget: int) -> list[str]:
    if budget < 4:
        raise ValueError("A Unicode text budget needs at least four bytes")
    result = []
    while estimate_tokens(text) > budget:
        part = truncate(text, budget)
        result.append(part)
        text = text[len(part):]
    if text:
        result.append(text)
    return result

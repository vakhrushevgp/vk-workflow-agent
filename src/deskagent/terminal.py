import unicodedata


def safe_text(value: str, *, multiline: bool = False) -> str:
    """Показать управляющие и форматирующие символы видимыми escape-последовательностями."""
    return "".join(
        char
        if (multiline and char == "\n")
        or unicodedata.category(char) not in {"Cc", "Cf", "Cs", "Zl", "Zp"}
        else ascii(char)[1:-1]
        for char in value
    )
